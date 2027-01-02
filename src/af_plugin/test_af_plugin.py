#!/usr/bin/env python3
"""Standalone QEMU-AArch64 regression suite for monolithic libaf.so (AFM1 v1 + Merged Subject Detection).

Verifies:
  1. Strict whitelist ELF gate (inspect_so) on production build/tools/af_plugin/libaf.so & liba7iv_loader.so.
  2. Official 6.02 GLIBC 2.25 ld-2.25.so runtime dlopen + dlsym("a7iv_plugin_init") smoke.
  3. End-to-end AArch64 behavior under qemu-aarch64:
       - Lazy-binding GOT 0x05A580B0 safety (poisoned PLT0 never called, dlsym passthrough).
       - In-place RB-tree wrap of stock Subject Detection (raw_page=537 / ui_id=525):
           * MAP_PAGES[537] repointed to merged page (9 stock rows + up to 16 custom rows 5900..5915)
           * MAP_ITEMS[2314..2322] repointed cleanly; custom rows registered under parent ui_id=525
           * S6 row sanitization on all management rows (r[28]==0x00550029, r[14]==0x3B98, r[8]==0xFFFFFFFF)
       - Chained bridge->on_layout_clk inserts ONLY Manage AF Models (1581) directly after 525 (no 1580),
         verified both with-CLK (chained) and without-CLK (prev==NULL).
       - 34-language AFML resolution + sibling fallback (en, zh-CN, zh-TW, ja, pt-BR->pt) & footer help desc.
       - UI-thread 70x60 GRM icon hot-loading:
           * File AFMI chunk -> GRM RGBA4444 80x60 (xoff=5) norm+sel creation
           * Badge-synthesized 70x60 Sony box badge when no AFMI chunk
           * PREFER_STOCK_ICON -> stock 0x02004215/6 with zero GRM allocation
           * Delete model -> destroys obsolete GRM ImageData slots cleanly (zero leak)
       - Dual-host automatic routing & tear-free sequencing:
           * Human(0) -> AED2 custom (4 files: dic1/2 + dica/b_s2f) -> mount 4 -> SetSubj(1), get()==0x20
           * stage(0x20) strictly blocked from writing stock g_setting_subject_detection
           * AED2(1) -> BED custom (2 files: bed_dic1/2) -> SetSubj(0) -> wait -> umount -> mount 2 -> SetSubj(2)
           * Stock Bird(2319) clicked while BED custom active -> SetSubj(0) -> wait -> umount+unlink -> SetSubj(2)
       - Restricted mode (Playback / HAITA) mount update without SetSubjectDetection.
       - 2-tap Delete All safety + automatic Stock restore + GRM cleanup.
       - Cold-boot active.state CRC-32 recovery for 4-file AED2 model & corrupt state silent fallback.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.af_plugin.pack_afm import (  # noqa: E402
    AF_ICON_PIXEL_BYTES,
    AF_TLV_NOTE,
    DEFAULT_OFFICIAL_SABIN_DIR,
    SLOT_AED2,
    SLOT_BED,
    TARGET_AED2_DIC1,
    TARGET_AED2_DIC2,
    TARGET_AED2_DICA_S2F,
    TARGET_AED2_DICB_S2F,
    TARGET_BED_DIC1,
    TARGET_BED_DIC2,
    AfmI18nEntry,
    AfmTlv,
    encode_afmi_chunk,
    pack_afm,
)
from tools.common.paths import DEFAULT_WSL_DISTRO  # noqa: E402
from tools.common.plugin_build import (  # noqa: E402
    ABI_DIR,
    BASE_SO_CFLAGS,
    LOADER_INC_DIR,
    inspect_so,
    prepare_official_link_libs,
    run_wsl_tool,
)

AF_DIR = Path(__file__).resolve().parent
AF_CORE_C = AF_DIR / "src/af_core.c"
AF_PROD_SO = REPO_ROOT / "build/tools/af_plugin/libaf.so"
LOADER_PROD_SO = REPO_ROOT / "build/tools/plugin_loader/liba7iv_loader.so"

HARNESS_C = r"""
#define _GNU_SOURCE
#include <assert.h>
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include "af_abi.h"
#include "raw_bridge_abi.h"
#include "a7iv_plugin_abi.h"
#include "a7iv_sony_menu.h"

/* Exported real TextSprite::setString(uint) resolved via dlsym(RTLD_DEFAULT, ...) */
static uint32_t g_orig_str_calls = 0u;
static uint32_t g_orig_last_id = 0u;
__attribute__((visibility("default")))
void _ZN2ux6gfxeng10TextSprite9setStringEj(void *sprite, uint32_t id) {
    (void)sprite;
    ++g_orig_str_calls;
    g_orig_last_id = id;
}

/* Exported mock Sony PrFILE2 (libInfraFsys.so) for SD/CFa card path tests */
static uint32_t g_fsys_mock_mask = 0u;
static char     g_fsys_drive_root[2][256]; /* [0]=A:, [1]=B: */
typedef struct {
    char     name[128];
    uint64_t size;
} fsys_mock_ent_t;
typedef struct {
    fsys_mock_ent_t ents[16];
    uint32_t count;
    uint32_t idx;
} fsys_find_state_t;

static uint32_t g_fsys_find_first_calls = 0u;

static int fsys_map_to_posix(const char *fsys_path, char *out, size_t cap) {
    if (!fsys_path || fsys_path[1] != ':' || fsys_path[2] != '/') return -1;
    int di = (fsys_path[0] == 'A') ? 0 : ((fsys_path[0] == 'B') ? 1 : -1);
    if (di < 0 || !g_fsys_drive_root[di][0]) return -1;
    /* Simulate FAT32/exFAT case-insensitive directory lookup under Linux tmpfs */
    char cur[512];
    snprintf(cur, sizeof(cur), "%s", g_fsys_drive_root[di]);
    const char *p = fsys_path + 3;
    while (*p) {
        while (*p == '/') ++p;
        if (!*p) break;
        const char *slash = strchr(p, '/');
        size_t clen = slash ? (size_t)(slash - p) : strlen(p);
        char comp[160];
        if (clen == 0u || clen >= sizeof(comp)) return -1;
        memcpy(comp, p, clen);
        comp[clen] = '\0';
        DIR *dp = opendir(cur);
        if (!dp) return -1;
        struct dirent *de;
        char matched[256];
        matched[0] = '\0';
        while ((de = readdir(dp)) != NULL) {
            if (strcasecmp(de->d_name, comp) == 0) {
                snprintf(matched, sizeof(matched), "%s", de->d_name);
                break;
            }
        }
        closedir(dp);
        if (!matched[0]) return -1;
        size_t cur_len = strlen(cur);
        if (cur_len + 1u + strlen(matched) + 1u > sizeof(cur)) return -1;
        cur[cur_len] = '/';
        strcpy(cur + cur_len + 1u, matched);
        p = slash ? (slash + 1) : (p + clen);
    }
    snprintf(out, cap, "%s", cur);
    return 0;
}

__attribute__((visibility("default")))
uint32_t Fsys_GetMountDrives(void) { return g_fsys_mock_mask; }

__attribute__((visibility("default")))
int Fsys_FindFirst(const char *pattern, uint8_t attr_mask, void *find_buf) {
    (void)attr_mask;
    ++g_fsys_find_first_calls;
    if (!pattern || !find_buf) return -1;
    /* Strip trailing / *.* */
    const char *star = strstr(pattern, "/*.*");
    if (!star) return -1;
    char dir_fsys[256];
    size_t dlen = (size_t)(star - pattern);
    if (dlen >= sizeof(dir_fsys)) return -1;
    memcpy(dir_fsys, pattern, dlen);
    dir_fsys[dlen] = '\0';
    char dir_posix[384];
    if (fsys_map_to_posix(dir_fsys, dir_posix, sizeof(dir_posix)) != 0) return -1;

    DIR *dp = opendir(dir_posix);
    if (!dp) return -1;
    fsys_find_state_t *st = (fsys_find_state_t *)((uint8_t *)find_buf + 0x100u);
    memset(st, 0, sizeof(*st));
    struct dirent *de;
    while ((de = readdir(dp)) != NULL && st->count < 16u) {
        if (de->d_name[0] == '.' && (de->d_name[1] == '\0' || (de->d_name[1] == '.' && de->d_name[2] == '\0'))) continue;
        char fp[768];
        snprintf(fp, sizeof(fp), "%.383s/%.255s", dir_posix, de->d_name);
        struct stat sb;
        if (stat(fp, &sb) != 0 || S_ISDIR(sb.st_mode)) continue;
        snprintf(st->ents[st->count].name, sizeof(st->ents[st->count].name), "%.127s", de->d_name);
        st->ents[st->count].size = (uint64_t)sb.st_size;
        ++st->count;
    }
    closedir(dp);
    if (st->count == 0u) return -1;
    st->idx = 0u;
    *(const char **)((uint8_t *)find_buf + 0x00u) = st->ents[0].name;
    *(uint64_t *)((uint8_t *)find_buf + 0x08u) = st->ents[0].size;
    ((uint8_t *)find_buf)[0x26u] = 0x20u;
    return 0;
}

__attribute__((visibility("default")))
int Fsys_FindNext(void *find_buf) {
    fsys_find_state_t *st = (fsys_find_state_t *)((uint8_t *)find_buf + 0x100u);
    ++st->idx;
    if (st->idx >= st->count) return 2;
    *(const char **)((uint8_t *)find_buf + 0x00u) = st->ents[st->idx].name;
    *(uint64_t *)((uint8_t *)find_buf + 0x08u) = st->ents[st->idx].size;
    ((uint8_t *)find_buf)[0x26u] = 0x20u;
    return 0;
}

__attribute__((visibility("default")))
int Fsys_Open(const char *path, uint64_t *fd_out, int flags) {
    (void)flags;
    char posix_p[384];
    if (fsys_map_to_posix(path, posix_p, sizeof(posix_p)) != 0) return -1;
    int fd = open(posix_p, O_RDONLY);
    if (fd < 0) return -1;
    *fd_out = (uint64_t)(fd + 100);
    return 0;
}

__attribute__((visibility("default")))
int Fsys_Seek(uint64_t handle, int64_t offset, int whence, uint64_t *out_pos) {
    int fd = (int)handle - 100;
    off_t r = lseek(fd, (off_t)offset, whence);
    if (r < 0) return -1;
    if (out_pos) *out_pos = (uint64_t)r;
    return 0;
}

__attribute__((visibility("default")))
int32_t Fsys_Read(uint64_t handle, void *buf, uint32_t size) {
    int fd = (int)handle - 100;
    return (int32_t)read(fd, buf, size);
}

__attribute__((visibility("default")))
int Fsys_Close(uint64_t handle) {
    int fd = (int)handle - 100;
    return close(fd);
}

/* Mock appFw.so mapped at a fixed 160 MiB region */
static uint8_t *g_base = NULL;
static char     g_last_text[128];
static uint32_t g_mock_p939 = 0u, g_mock_p939_sh = 0u, *g_mock_p939_shp = &g_mock_p939_sh;
static uint32_t g_mock_p946 = 0u, g_mock_p946_sh = 0u, *g_mock_p946_shp = &g_mock_p946_sh;
static int      g_mock_tx_depth = 0;
static uint32_t g_mock_page_restr = 0u, g_mock_human_restr = 0u, g_mock_animal_restr = 0u, g_mock_bird_restr = 0u;
static uint32_t g_mock_ui_kicks = 0u;
static uint32_t g_stock_stage_calls = 0u;
static uint32_t g_stock_confirm_calls = 0u;
static uint32_t g_stock_confirm_last = 0u;
static uint32_t g_stock_sw_confirm_calls = 0u;
static uint32_t g_stock_sw_confirm_last = 0u;
static uint32_t g_mock_sw_set_calls = 0u;
static uint32_t g_mock_sw_set_last[3] = { 0u, 0u, 0u };
static uint32_t g_mock_touch_busy = 0u, g_mock_ckey_busy1 = 0u, g_mock_ckey_busy2 = 0u;
static uint8_t  g_mock_haita[32];
static uint32_t g_mock_touch_orig_calls = 0u, g_mock_ckey_orig_calls = 0u;
static uint32_t g_mock_touch_open_scr = 0u, g_mock_ckey_open_scr = 0u;
static uint32_t g_mock_ckey_pre_toast = 0u;
static uint32_t g_mock_clk_fn12_calls = 0u, g_mock_clk_belt_calls = 0u, g_mock_clk_port_calls = 0u;
static uint32_t g_mock_fn0001_calls = 0u, g_mock_fn0104_calls = 0u, g_mock_fn7273_calls = 0u;
static uint32_t g_mock_scr212_orig_calls = 0u, g_mock_prmid1713_orig_calls = 0u;
static int      g_mock_grm_fail_once = 0;
static uint32_t g_mock_sleep_block_ms = 0u;
static int      g_inject_af_on_sleep = 0;
static int      g_inject_af_on_mount = 0;
static uint32_t g_inject_af_release_ms = 0u;

static void *af_release_thread_fn(void *arg) {
    uint32_t ms = (uint32_t)(uintptr_t)arg;
    if (ms > 0u) usleep(ms * 1000u);
    __atomic_store_n(&g_mock_touch_busy, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_mock_page_restr, 0u, __ATOMIC_RELEASE);
    return NULL;
}

static void trigger_temp_af_press(uint32_t hold_ms) {
    __atomic_store_n(&g_mock_touch_busy, 1u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_mock_page_restr, 1u, __ATOMIC_RELEASE);
    if (hold_ms > 0u) {
        pthread_t tid;
        if (pthread_create(&tid, NULL, af_release_thread_fn, (void *)(uintptr_t)hold_ms) == 0) {
            pthread_detach(tid);
        }
    }
}

/* Ordered timeline log */
static char     g_events[96][64];
static uint32_t g_event_count = 0u;
static void log_event(const char *ev) {
    if (g_event_count < 96u) {
        snprintf(g_events[g_event_count++], 64u, "%s", ev);
    }
}

/* Mock std::map<int32_t, const void*> RB-tree nodes (matching a7iv_rb_map_replace_ptr) */
typedef struct rb_node {
    uint64_t color;
    uint64_t parent;
    struct rb_node *left;
    struct rb_node *right;
    uint32_t key;
    uint32_t pad_garbage;
    void    *val;
} rb_node_t;

static rb_node_t g_pages_node537;
static rb_node_t g_pages_node538;
static rb_node_t g_item_nodes[A7IV_AF_STOCK_SUBJ_ROWS];
static rb_node_t g_sw_item_nodes[A7IV_AF_STOCK_SW_ROWS];

/* Mock Sony GRM 70x60 RGBA4444 icon pool */
typedef struct {
    uint32_t res_id;
    uint32_t w;
    uint32_t h;
    uint32_t fmt;
    int      alive;
    uint16_t pixels[A7IV_AF_ICON_STRIDE * A7IV_AF_ICON_H];
} mock_img_t;

static mock_img_t g_mock_imgs[64];
static uint32_t   g_mock_img_next = 0u;
static int        g_grm_live_count = 0;
static int        g_grm_create_calls = 0;
static int        g_grm_dtor_calls = 0;

static void mock_img_ctor(void *img_buf) {
    memset(img_buf, 0, 128u);
}
static void mock_img_dtor(void *img_buf) {
    mock_img_t *m = *(mock_img_t **)img_buf;
    if (m && m->alive) {
        m->alive = 0;
        --g_grm_live_count;
        ++g_grm_dtor_calls;
    }
    *(mock_img_t **)img_buf = NULL;
}
static void mock_create_param_ctor(void *param, uint32_t w, uint32_t h, uint32_t fmt) {
    uint32_t *p = (uint32_t *)param;
    p[0] = w; p[1] = h; p[2] = fmt;
}
static uint32_t mock_resmgr_create_img(const void *param, void *img_buf) {
    const uint32_t *p = (const uint32_t *)param;
    int is_lcd = (p[0] == A7IV_AF_ICON_STRIDE && p[1] == A7IV_AF_ICON_H);
    int is_evf = (p[0] == A7IV_AF_EVF_ICON_STRIDE && p[1] == A7IV_AF_EVF_ICON_H);
    assert(is_lcd || is_evf);
    assert(p[2] == 7u);
    ++g_grm_create_calls;
    if (g_mock_grm_fail_once > 0) {
        --g_mock_grm_fail_once;
        return 0u;
    }
    assert(g_mock_img_next < 64u);
    mock_img_t *m = &g_mock_imgs[g_mock_img_next++];
    memset(m, 0, sizeof(*m));
    m->res_id = (is_evf ? 0x02FF2000u : 0x02FF1000u) + g_mock_img_next;
    m->w = p[0]; m->h = p[1]; m->fmt = p[2];
    m->alive = 1;
    *(mock_img_t **)img_buf = m;
    ++g_grm_live_count;
    return 1u;
}
static void *mock_img_sys_get(void *img_buf) { return *(void **)img_buf; }
static void *mock_gfx_get_int(void *gfx)     { return gfx; }
static int   mock_bmp_lock(void *bmp, int flags, void **out_px) {
    (void)flags;
    mock_img_t *m = (mock_img_t *)bmp;
    *out_px = m->pixels;
    return 0;
}
static void  mock_bmp_unlock(void *bmp) { (void)bmp; }
static uint32_t mock_img_get_resid(const void *img_buf) {
    mock_img_t *m = *(mock_img_t *const *)img_buf;
    return m ? m->res_id : 0u;
}

/* Recorded map insertions */
static uint32_t g_pages_cnt = 0u, g_items_cnt = 0u, g_sub_cnt = 0u, g_cat_cnt = 0u, g_grp_cnt = 0u;
static uint32_t g_bad_r28 = 0u, g_bad_r14 = 0u, g_bad_r8 = 0u;
static uint32_t g_cat_seen[16], g_grp_seen[16];

static void mock_insert_page(void *m, const void *b, const void *e) {
    (void)m;
    const uint64_t *p = (const uint64_t *)b;
    const uint64_t *end = (const uint64_t *)e;
    for (; p + 1 < end; p += 2) ++g_pages_cnt;
}
static void mock_insert_item(void *m, const void *b, const void *e) {
    (void)m;
    const uint64_t *p = (const uint64_t *)b;
    const uint64_t *end = (const uint64_t *)e;
    for (; p + 1 < end; p += 2) {
        ++g_items_cnt;
        uint32_t item_id = (uint32_t)p[0];
        const uint32_t *r = (const uint32_t *)(uintptr_t)p[1];
        if (r[28] != A7IV_SONY_ROW_SAFE_R28) ++g_bad_r28;
        /* Switch 526 rows (6010..6018) inherit stock 538 row[1]; management rows (5920..6007)
         * clear XAVC icons & PRMID; merged 5900..5915 keep PRMID 1713 & icons. */
        if (item_id >= A7IV_AF_ITEM_SW_BASE && item_id < A7IV_AF_ITEM_SW_BASE + A7IV_AF_SW_MAX_CUSTOM) {
            if (r[2] < A7IV_AF_STR_MODEL_BASE || r[2] >= A7IV_AF_STR_MODEL_BASE + A7IV_AF_MAX_MODELS) ++g_bad_r8;
        } else if (item_id >= A7IV_AF_ITEM_IMPORT_S1_BASE) {
            if (r[14] != 0x3B98u) ++g_bad_r14;
            if (r[8]  != 0xFFFFFFFFu) ++g_bad_r8;
        } else {
            if (r[14] != A7IV_AF_STOCK_SUBJ_PRMID) ++g_bad_r14;
            if (r[4]  < A7IV_AF_STR_DESC_BASE || r[4] >= A7IV_AF_STR_DESC_BASE + A7IV_AF_MAX_MODELS) ++g_bad_r8;
        }
    }
}
static void mock_insert_noop(void *m, const void *b, const void *e) { (void)m; (void)b; (void)e; }
static void mock_insert_sub(void *m, const void *b, const void *e) {
    (void)m;
    const uint64_t *p = (const uint64_t *)b;
    const uint64_t *end = (const uint64_t *)e;
    for (; p + 1 < end; p += 2) ++g_sub_cnt;
}
static void mock_insert_cat(void *m, const void *b, const void *e) {
    (void)m;
    const uint32_t *p = (const uint32_t *)b;
    const uint32_t *end = (const uint32_t *)e;
    for (; p + 1 < end; p += 2) {
        if (g_cat_cnt < 16u) g_cat_seen[g_cat_cnt] = p[1];
        ++g_cat_cnt;
    }
}
static void mock_insert_grp(void *m, const void *b, const void *e) {
    (void)m;
    const uint32_t *p = (const uint32_t *)b;
    const uint32_t *end = (const uint32_t *)e;
    for (; p + 1 < end; p += 2) {
        if (g_grp_cnt < 16u) g_grp_seen[g_grp_cnt] = p[1];
        ++g_grp_cnt;
    }
}

/* Mock Sony stock Subject Detection callbacks */
static uint32_t mock_stock_subj_avail(void) { return 1u; }
static uint32_t mock_stock_subj_get(void) {
    return *(const volatile uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA);
}
static void mock_stock_subj_stage(uint32_t val) {
    ++g_stock_stage_calls;
    *(volatile uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = val;
    /* Mirrors real stock sub_1CB0298 which synchronously calls PRMID 1713 HasExclusion (0x054C8510)! */
    typedef uint64_t (*prmid_fn)(void);
    prmid_fn h = (prmid_fn)(uintptr_t)(*(const volatile uint64_t *)(g_base + A7IV_AF_PRMID1713_SLOT_VA));
    if (h) (void)h();
}
static void mock_stock_subj_confirm(uint32_t item) {
    ++g_stock_confirm_calls;
    g_stock_confirm_last = item;
    if (item == A7IV_AF_STOCK_ITEM_HUMAN) *(volatile uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = 0u;
    else if (item == A7IV_AF_STOCK_ITEM_ANIMAL) *(volatile uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = 1u;
    else if (item == A7IV_AF_STOCK_ITEM_BIRD) *(volatile uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = 2u;
}
static void mock_stock_sw_confirm(uint32_t item) {
    /* Mirrors real stock sub_1CDC454 which aborts on unknown item IDs! */
    assert(item >= 2323u && item < 2323u + A7IV_AF_STOCK_SW_ROWS);
    ++g_stock_sw_confirm_calls;
    g_stock_sw_confirm_last = item;
}

/* Mock Sony text, transaction, restriction & ModelApi functions */
static void mock_set_text(void *sprite, const char *s) {
    (void)sprite;
    snprintf(g_last_text, sizeof(g_last_text), "%s", s ? s : "");
}
static void mock_poison_plt0(void *sprite, uint32_t id) {
    (void)sprite; (void)id;
    fprintf(stderr, "FATAL: Lazy-binding PLT0 sentinel was called!\n");
    abort();
}
static uint32_t *mock_p939_val(void)    { return &g_mock_p939; }
static uint32_t **mock_p939_sh(void)    { return &g_mock_p939_shp; }
static uint32_t *mock_p946_val(void)    { return &g_mock_p946; }
static uint32_t **mock_p946_sh(void)    { return &g_mock_p946_shp; }
static void mock_tx_begin(void *tx)     { (void)tx; ++g_mock_tx_depth; }
static void mock_tx_end(void *tx)       { (void)tx; --g_mock_tx_depth; }
static void *mock_prop_set(void *h, const uint32_t *v) {
    uint32_t **vp = (uint32_t **)h;
    uint32_t ***sp = (uint32_t ***)((uint8_t *)h + 8u);
    *vp[0] = *v;
    **sp[0] = *v;
    return h;
}
static void mock_prop_commit(void *h)   { (void)h; }
static uint32_t mock_page_restr(void)   { return __atomic_load_n(&g_mock_page_restr, __ATOMIC_ACQUIRE); }
static uint32_t mock_human_restr(void)  { return g_mock_human_restr; }
static uint32_t mock_animal_restr(void) { return g_mock_animal_restr; }
static uint32_t mock_bird_restr(void)   { return g_mock_bird_restr; }
static void mock_api_ctor(void *ctx)    { (void)ctx; }
static void mock_api_dtor(void *ctx)    { (void)ctx; }
static void mock_api_set_subj(void *ctx, uint32_t val) {
    (void)ctx;
    assert(val <= 2u); /* Mirrors infra_SetDetectionTargetMode(0/1/2) hard assert! */
    *(volatile uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = val;
    char ev[32];
    snprintf(ev, sizeof(ev), "SetSubj:%u", val);
    log_event(ev);
}
static void mock_ui_notify(void *u, uint32_t a) { (void)u; (void)a; ++g_mock_ui_kicks; }
static void mock_model_lock(void) {}
static void mock_model_unlock(void) {}
static uint8_t *mock_get_haita(void) { return g_mock_haita; }
static uint32_t *mock_touch_busy_ptr(void) { return &g_mock_touch_busy; }
static uint32_t *mock_ckey_busy1_ptr(void) { return &g_mock_ckey_busy1; }
static uint32_t *mock_ckey_busy2_ptr(void) { return &g_mock_ckey_busy2; }
static uint8_t mock_ckey_guard(void *p) { (void)p; return 0u; }
static void mock_ckey_pre_toast(void *ctrl) { (void)ctrl; ++g_mock_ckey_pre_toast; }
static void mock_touch_open_scr(void *ctrl, const uint32_t *s, const uint32_t *n1, const uint32_t *n2) {
    (void)ctrl; (void)n1; (void)n2; g_mock_touch_open_scr = *s;
}
static void mock_ckey_open_scr(void *ctrl, const uint32_t *s, const uint32_t *n1, const uint32_t *n2) {
    (void)ctrl; (void)n1; (void)n2; g_mock_ckey_open_scr = *s;
}
static void mock_api_set_sw(void *ctx, uint32_t h_off, uint32_t a_off, uint32_t b_off) {
    (void)ctx;
    ++g_mock_sw_set_calls;
    g_mock_sw_set_last[0] = h_off;
    g_mock_sw_set_last[1] = a_off;
    g_mock_sw_set_last[2] = b_off;
    *(volatile uint32_t *)(g_base + A7IV_AF_SW_HUMAN_VA)  = h_off;
    *(volatile uint32_t *)(g_base + A7IV_AF_SW_ANIMAL_VA) = a_off;
    *(volatile uint32_t *)(g_base + A7IV_AF_SW_BIRD_VA)   = b_off;
}
static uint32_t mock_stock_sw_screen(void) { return 183u; }
static uint64_t mock_touch_1373_orig(void *ctrl) { (void)ctrl; ++g_mock_touch_orig_calls; return 1u; }
static uint64_t mock_ckey_1373_orig(void *ctrl, void *ev) { (void)ctrl; (void)ev; ++g_mock_ckey_orig_calls; return 1u; }
static uint64_t mock_prmid1713_orig(void) { ++g_mock_prmid1713_orig_calls; return 1u; }
static uint64_t mock_scr212_orig(void *c, void *a) { (void)c; (void)a; ++g_mock_scr212_orig_calls; return 1u; }
static uint64_t mock_clk_fn12_enter(void *c, void *a) { (void)c; (void)a; ++g_mock_clk_fn12_calls; return 1u; }
static uint64_t mock_clk_fn_belt_enter(void *c, void *a) { (void)c; (void)a; ++g_mock_clk_belt_calls; return 1u; }
static uint64_t mock_clk_fn_port_enter(void *c, void *a) { (void)c; (void)a; ++g_mock_clk_port_calls; return 1u; }
static uint64_t mock_fn0001_enter(void *c, void *a) { (void)c; (void)a; ++g_mock_fn0001_calls; return 1u; }
static uint64_t mock_fn0104_enter(void *c, void *a) { (void)c; (void)a; ++g_mock_fn0104_calls; return 1u; }
static uint64_t mock_fn7273_enter(void *c, void *a) { (void)c; (void)a; ++g_mock_fn7273_calls; return 1u; }
static void mock_fn_icon_orig(void *a1, void *a2, void *a3, void *a4) {
    (void)a1; (void)a3;
    int is_evf = (*(const uint32_t *)a4 == 1u);
    *(uint32_t *)((uint8_t *)a2 + 60) = is_evf ? A7IV_AF_EVF_FN_HUMAN : A7IV_AF_STOCK_ICON_HUMAN_NORM;
}
static void mock_osd_icon_orig(void *a1, void *a2, void *a3, void *a4) {
    (void)a1; (void)a3;
    uint32_t st = ((const uint32_t *)a4)[10];
    int is_evf = (*(const uint32_t *)a4 == 1u);
    if (st == 2u) {
        *(uint32_t *)((uint8_t *)a2 + 60) = 0x02002F51u;
    } else if (st == 1u) {
        *(uint32_t *)((uint8_t *)a2 + 60) = is_evf ? A7IV_AF_OSD_EVF_ON_HUMAN : A7IV_AF_OSD_LCD_ON_HUMAN;
    } else {
        *(uint32_t *)((uint8_t *)a2 + 60) = is_evf ? A7IV_AF_OSD_EVF_OFF_HUMAN : A7IV_AF_OSD_LCD_OFF_HUMAN;
    }
}

/* Mock mount/umount/usleep */
static uint32_t g_mount_calls = 0u, g_umount_calls = 0u, g_sleep_calls = 0u;
static int g_mount_active[A7IV_AFM_TARGET_COUNT];

static int target_idx_from_dst(const char *dst) {
    for (uint32_t tid = 0u; tid < A7IV_AFM_TARGET_COUNT; ++tid) {
        const char *fn = a7iv_afm_target_filename(tid);
        if (fn && strstr(dst, fn)) return (int)tid;
    }
    return -1;
}

static int mock_mount_bind(const char *src, const char *dst) {
    struct stat st;
    assert(stat(src, &st) == 0 && st.st_size > 0);
    ++g_mount_calls;
    int tid = target_idx_from_dst(dst);
    assert(tid >= 0);
    g_mount_active[tid] = 1;
    char ev[64];
    snprintf(ev, sizeof(ev), "Mount:%s", a7iv_afm_target_filename((uint32_t)tid));
    log_event(ev);
    if (__atomic_exchange_n(&g_inject_af_on_mount, 0, __ATOMIC_ACQ_REL) != 0) {
        trigger_temp_af_press(g_inject_af_release_ms);
    }
    return 0;
}

static int mock_umount(const char *dst) {
    int tid = target_idx_from_dst(dst);
    if (tid >= 0 && g_mount_active[tid]) {
        g_mount_active[tid] = 0;
        ++g_umount_calls;
        char ev[64];
        snprintf(ev, sizeof(ev), "Umount:%s", a7iv_afm_target_filename((uint32_t)tid));
        log_event(ev);
        return 0;
    }
    errno = EINVAL;
    return -1;
}

static void mock_usleep(uint32_t usec) {
    ++g_sleep_calls;
    char ev[32];
    snprintf(ev, sizeof(ev), "Sleep:%u", usec);
    log_event(ev);
    if (__atomic_exchange_n(&g_inject_af_on_sleep, 0, __ATOMIC_ACQ_REL) != 0) {
        trigger_temp_af_press(g_inject_af_release_ms);
    }
    if (g_mock_sleep_block_ms > 0u) {
        usleep(g_mock_sleep_block_ms * 1000u);
    }
}

/* Emit an AArch64 absolute jump trampoline: LDR X16, .+8; BR X16; .quad target */
static void emit_trampoline(uintptr_t site, void *target) {
    uint32_t *c = (uint32_t *)site;
    c[0] = 0x58000050u;
    c[1] = 0xD61F0200u;
    uint64_t addr = (uint64_t)(uintptr_t)target;
    memcpy(&c[2], &addr, sizeof(addr));
    __builtin___clear_cache((char *)site, (char *)(site + 16u));
}

static uint32_t g_prev_clk_layout_calls = 0u;
static void mock_prev_clk_layout(uint32_t *d) {
    (void)d;
    ++g_prev_clk_layout_calls;
}

static void init_stock_rb_maps(void) {
    memset(&g_pages_node537, 0, sizeof(g_pages_node537));
    memset(&g_pages_node538, 0, sizeof(g_pages_node538));
    g_pages_node537.key = A7IV_AF_STOCK_SUBJ_RAW_PAGE;
    g_pages_node537.pad_garbage = 0xDEADBEEFu; /* Ensure 32-bit key compare works! */
    g_pages_node537.val = (void *)(g_base + A7IV_AF_STOCK_SUBJ_PAGE_VA);
    g_pages_node538.key = A7IV_AF_STOCK_SW_RAW_PAGE;
    g_pages_node538.pad_garbage = 0xBEEFCAFEu;
    g_pages_node538.val = (void *)(g_base + A7IV_AF_STOCK_SW_PAGE_VA);
    g_pages_node537.right = &g_pages_node538;
    *(rb_node_t **)(g_base + A7IV_SONY_MAP_PAGES_VA + 0x10u) = &g_pages_node537;

    /* Balanced-ish BST for stock items 2314..2322 + 2323..2330 */
    memset(g_item_nodes, 0, sizeof(g_item_nodes));
    memset(g_sw_item_nodes, 0, sizeof(g_sw_item_nodes));
    for (uint32_t r = 0u; r < A7IV_AF_STOCK_SUBJ_ROWS; ++r) {
        uint64_t *stock_row = (uint64_t *)(g_base + A7IV_AF_STOCK_SUBJ_ROWS_VA + r * 128u);
        uint32_t *r32 = (uint32_t *)stock_row;
        memset(stock_row, 0, 128u);
        r32[0] = 2314u + r;
        r32[1] = 2314u + r;
        r32[14] = A7IV_AF_STOCK_SUBJ_PRMID;
        r32[28] = A7IV_SONY_ROW_SAFE_R28;
        g_item_nodes[r].key = 2314u + r;
        g_item_nodes[r].pad_garbage = 0xCAFE0000u + r;
        g_item_nodes[r].val = (void *)stock_row;
        if (r > 0u) g_item_nodes[r - 1u].right = &g_item_nodes[r];
    }
    for (uint32_t r = 0u; r < A7IV_AF_STOCK_SW_ROWS; ++r) {
        uint64_t *sw_row = (uint64_t *)(g_base + A7IV_AF_STOCK_SW_ROWS_VA + r * 128u);
        uint32_t *r32 = (uint32_t *)sw_row;
        memset(sw_row, 0, 128u);
        r32[0] = 2323u + r;
        r32[1] = 2323u + r;
        r32[8] = 0xFFFFFFFFu;
        r32[9] = 0xFFFFFFFFu;
        r32[26] = (r == 1u || r == 3u || r == 4u) ? 0x00010001u : 0u;
        r32[28] = A7IV_SONY_ROW_SAFE_R28;
        g_sw_item_nodes[r].key = 2323u + r;
        g_sw_item_nodes[r].pad_garbage = 0xFACE0000u + r;
        g_sw_item_nodes[r].val = (void *)sw_row;
        if (r == 0u) g_item_nodes[A7IV_AF_STOCK_SUBJ_ROWS - 1u].right = &g_sw_item_nodes[0];
        else g_sw_item_nodes[r - 1u].right = &g_sw_item_nodes[r];
    }
    *(rb_node_t **)(g_base + A7IV_SONY_MAP_ITEMS_VA + 0x10u) = &g_item_nodes[0];

    /* Stock Subject Detection page descriptor @ 0x0591C7E0 */
    uint64_t *sp = (uint64_t *)(g_base + A7IV_AF_STOCK_SUBJ_PAGE_VA);
    memset(sp, 0, 24u * 8u);
    ((uint32_t *)sp)[21] = A7IV_AF_STOCK_SUBJ_ROWS;
    sp[11] = (uint64_t)(uintptr_t)(g_base + A7IV_AF_STOCK_SUBJ_ROWS_VA);
    sp[14] = (uint64_t)(uintptr_t)mock_stock_subj_avail;
    sp[15] = (uint64_t)(uintptr_t)mock_stock_subj_get;
    sp[16] = (uint64_t)(uintptr_t)mock_stock_subj_stage;
    sp[17] = (uint64_t)(uintptr_t)mock_stock_subj_confirm;

    /* Stock Switch Subject Detection Setting page descriptor @ 0x05948AB8 */
    uint64_t *swp = (uint64_t *)(g_base + A7IV_AF_STOCK_SW_PAGE_VA);
    memset(swp, 0, 24u * 8u);
    ((uint32_t *)swp)[21] = A7IV_AF_STOCK_SW_ROWS;
    swp[11] = (uint64_t)(uintptr_t)(g_base + A7IV_AF_STOCK_SW_ROWS_VA);
    swp[17] = (uint64_t)(uintptr_t)mock_stock_sw_confirm;
    swp[19] = (uint64_t)(uintptr_t)mock_stock_sw_screen;

    /* Pre-populate all 10 RELRO slots (AF-owned exact preimage; all 6 Fn slots chainable) */
    *(uint64_t *)(g_base + A7IV_AF_TOUCH_1373_SLOT_VA)    = (uint64_t)(uintptr_t)(g_base + A7IV_AF_TOUCH_1373_ORIG_VA);
    *(uint64_t *)(g_base + A7IV_AF_CKEY_1373_SLOT_VA)     = (uint64_t)(uintptr_t)(g_base + A7IV_AF_CKEY_1373_ORIG_VA);
    *(uint64_t *)(g_base + A7IV_AF_PRMID1713_SLOT_VA)     = (uint64_t)(uintptr_t)(g_base + A7IV_AF_PRMID1713_ORIG_VA);
    *(uint64_t *)(g_base + A7IV_AF_SCR212_ENTER_SLOT_VA)  = (uint64_t)(uintptr_t)(g_base + A7IV_AF_SCR212_ENTER_ORIG_VA);
    *(uint64_t *)(g_base + A7IV_AF_FN12_ENTER_SLOT_VA)    = (uint64_t)(uintptr_t)mock_clk_fn12_enter;
    *(uint64_t *)(g_base + A7IV_AF_FN_BELT_ENTER_SLOT_VA) = (uint64_t)(uintptr_t)mock_clk_fn_belt_enter;
    *(uint64_t *)(g_base + A7IV_AF_FN_PORT_ENTER_SLOT_VA) = (uint64_t)(uintptr_t)mock_clk_fn_port_enter;
    *(uint64_t *)(g_base + A7IV_AF_FN0001_ENTER_SLOT_VA)  = (uint64_t)(uintptr_t)mock_fn0001_enter;
    *(uint64_t *)(g_base + A7IV_AF_FN0104_ENTER_SLOT_VA)  = (uint64_t)(uintptr_t)mock_fn0104_enter;
    *(uint64_t *)(g_base + A7IV_AF_FN7273_ENTER_SLOT_VA)  = (uint64_t)(uintptr_t)mock_fn7273_enter;
}

static void setup_mock_appfw(void) {
    const size_t sz = 0x09000000u;
    g_base = (uint8_t *)mmap(NULL, sz, PROT_READ | PROT_WRITE | PROT_EXEC,
                             MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(g_base != MAP_FAILED);

    *(uint32_t *)(g_base + A7IV_AP_EXT_STATE_OFFSET) = 1u;
    *(uint32_t *)(g_base + A7IV_AF_SYSTEM_MODE_VA) = 2u; /* Still */
    *(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = 0u; /* Start on Human */
    *(uint32_t *)(g_base + A7IV_AF_SW_HUMAN_VA)    = 0u; /* Enabled */
    *(uint32_t *)(g_base + A7IV_AF_SW_ANIMAL_VA)   = 0u; /* Enabled */
    *(uint32_t *)(g_base + A7IV_AF_SW_BIRD_VA)     = 0u; /* Enabled */
    *(uint8_t  *)(g_base + A7IV_AF_PRMID873_WAIT_PON_VA) = 0u;
    *(uint32_t *)(g_base + 0x07FF05A0u) = 25u;           /* Simplified Chinese */
    memset(g_mock_haita, 0, sizeof(g_mock_haita));

    /* Poisoned XAVC row template */
    uint32_t *xavc_row = (uint32_t *)(g_base + A7IV_SONY_ROW_TPL_XAVC_VA);
    xavc_row[8]  = 0x02003A78u;
    xavc_row[9]  = 0x02003A79u;
    xavc_row[14] = 1324u;
    xavc_row[28] = 0x000B0029u;

    init_stock_rb_maps();

    /* Poison lazy-binding GOT slot 0x05A580B0 with PLT0 sentinel */
    *(uint64_t *)(g_base + A7IV_AF_SET_STR_ID_GOT_VA) = (uint64_t)(uintptr_t)mock_poison_plt0;

    /* Install trampolines */
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_SET_STR_TEXT_PLT_VA), (void *)mock_set_text);
    emit_trampoline((uintptr_t)(g_base + A7IV_SONY_INSERT_PAGE_VA),    (void *)mock_insert_page);
    emit_trampoline((uintptr_t)(g_base + A7IV_SONY_INSERT_ITEM_VA),    (void *)mock_insert_item);
    emit_trampoline((uintptr_t)(g_base + A7IV_SONY_INSERT_PARENT_VA),  (void *)mock_insert_noop);
    emit_trampoline((uintptr_t)(g_base + A7IV_SONY_INSERT_RAW_UI_VA),  (void *)mock_insert_noop);
    emit_trampoline((uintptr_t)(g_base + A7IV_SONY_INSERT_UI_RAW_VA),  (void *)mock_insert_noop);
    emit_trampoline((uintptr_t)(g_base + A7IV_SONY_INSERT_INDEX_VA),   (void *)mock_insert_noop);
    emit_trampoline((uintptr_t)(g_base + A7IV_SONY_INSERT_INVERSE_VA), (void *)mock_insert_noop);
    emit_trampoline((uintptr_t)(g_base + 0x01CD148Cu),                 (void *)mock_insert_sub);
    emit_trampoline((uintptr_t)(g_base + 0x01CD16E0u),                 (void *)mock_insert_cat);
    emit_trampoline((uintptr_t)(g_base + 0x01CD1B88u),                 (void *)mock_insert_grp);

    emit_trampoline((uintptr_t)(g_base + 0x028F17D8u), (void *)mock_p939_val);
    emit_trampoline((uintptr_t)(g_base + 0x028F17ECu), (void *)mock_p939_sh);
    emit_trampoline((uintptr_t)(g_base + 0x028F18F0u), (void *)mock_p946_val);
    emit_trampoline((uintptr_t)(g_base + 0x028F1904u), (void *)mock_p946_sh);
    emit_trampoline((uintptr_t)(g_base + 0x0221C9C4u), (void *)mock_tx_begin);
    emit_trampoline((uintptr_t)(g_base + 0x0221C9E8u), (void *)mock_tx_end);
    emit_trampoline((uintptr_t)(g_base + 0x0221CD00u), (void *)mock_prop_commit);
    emit_trampoline((uintptr_t)(g_base + 0x0221CD34u), (void *)mock_prop_commit);
    emit_trampoline((uintptr_t)(g_base + 0x0221DAD8u), (void *)mock_prop_set);
    emit_trampoline((uintptr_t)(g_base + 0x0221DBCCu), (void *)mock_prop_set);

    emit_trampoline((uintptr_t)(g_base + A7IV_AF_STOCK_SUBJ_RESTR_VA),    (void *)mock_page_restr);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_STOCK_SUBJ_HUMAN_R_VA),  (void *)mock_human_restr);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_STOCK_SUBJ_ANIMAL_R_VA), (void *)mock_animal_restr);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_STOCK_SUBJ_BIRD_R_VA),   (void *)mock_bird_restr);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_MODEL_API_CTOR_VA),      (void *)mock_api_ctor);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_MODEL_API_DTOR_VA),      (void *)mock_api_dtor);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_MODEL_API_SET_SUBJ_VA),  (void *)mock_api_set_subj);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_MODEL_API_SET_SW_VA),    (void *)mock_api_set_sw);
    emit_trampoline((uintptr_t)(g_base + 0x01F02684u),                    (void *)mock_ui_notify);
    emit_trampoline((uintptr_t)(g_base + 0x02EE71E8u),                    (void *)mock_model_lock);
    emit_trampoline((uintptr_t)(g_base + 0x02EE6EC4u),                    (void *)mock_model_unlock);
    emit_trampoline((uintptr_t)(g_base + 0x028F7BB8u),                    (void *)mock_get_haita);
    emit_trampoline((uintptr_t)(g_base + 0x01B8CBF4u),                    (void *)mock_touch_busy_ptr);
    emit_trampoline((uintptr_t)(g_base + 0x01B94CF4u),                    (void *)mock_touch_open_scr);
    emit_trampoline((uintptr_t)(g_base + 0x01B8C4ACu),                    (void *)mock_ckey_busy1_ptr);
    emit_trampoline((uintptr_t)(g_base + 0x01B8C4C4u),                    (void *)mock_ckey_busy2_ptr);
    emit_trampoline((uintptr_t)(g_base + 0x01B8AB44u),                    (void *)mock_ckey_guard);
    emit_trampoline((uintptr_t)(g_base + 0x01BA08DCu),                    (void *)mock_ckey_pre_toast);
    emit_trampoline((uintptr_t)(g_base + 0x01B8ED18u),                    (void *)mock_ckey_open_scr);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_TOUCH_1373_ORIG_VA),     (void *)mock_touch_1373_orig);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_CKEY_1373_ORIG_VA),      (void *)mock_ckey_1373_orig);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_PRMID1713_ORIG_VA),      (void *)mock_prmid1713_orig);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_SCR212_ENTER_ORIG_VA),   (void *)mock_scr212_orig);

    /* Sony GRM icon PLTs */
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_IMGDATA_CTOR_VA),      (void *)mock_img_ctor);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_IMGDATA_DTOR_VA),      (void *)mock_img_dtor);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_CREATE_IMG_PARAM_VA),  (void *)mock_create_param_ctor);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_RESMGR_CREATE_IMG_VA), (void *)mock_resmgr_create_img);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_IMGDATA_SYS_GET_VA),   (void *)mock_img_sys_get);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_GFXIMG_GET_INT_VA),    (void *)mock_gfx_get_int);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_BMP_WRITE_LOCK_VA),    (void *)mock_bmp_lock);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_BMP_WRITE_UNLOCK_VA),  (void *)mock_bmp_unlock);
    emit_trampoline((uintptr_t)(g_base + A7IV_AF_IMGDATA_GET_RESID_VA), (void *)mock_img_get_resid);
}

static uint32_t *make_mock_layout(void) {
    uint32_t *d = (uint32_t *)calloc(2u + 1009u * 2u, sizeof(uint32_t));
    assert(d != NULL);
    d[1] = 1u;
    uint32_t *tab = d + 2u;
    tab[0] = 1u;
    uint32_t *grp = tab + 1u;
    grp[2] = 4u;
    grp[3u + 0u] = 524u;
    grp[3u + 2u] = 525u; /* Subject Detection anchor */
    grp[3u + 4u] = 526u;
    grp[3u + 6u] = 527u;
    return d;
}

int main(int argc, char **argv) {
    assert(argc == 6);
    const char *so_path    = argv[1];
    const char *store_dir  = argv[2];
    const char *tmp_dir    = argv[3];
    const char *slot1_dir  = argv[4];
    const char *status_p   = argv[5];

    setup_mock_appfw();

    void *h = dlopen(so_path, RTLD_NOW | RTLD_LOCAL);
    assert(h != NULL);

    typedef int (*init_fn)(uintptr_t, void *);
    typedef void (*cfg_fn)(const char *, const char *, const char *, const char *,
                           const char *, const char *, uint64_t,
                           int (*)(const char *, const char *), int (*)(const char *), void (*)(uint32_t));
    typedef void (*wait_fn)(void);
    typedef void (*get_pages_fn)(uint64_t **, uint64_t **, uint64_t **, uint64_t **,
                                 uint64_t **, uint64_t **, uint64_t **);
    typedef uint64_t *(*get_rows_fn)(void);
    typedef void (*shutdown_fn)(void);

    init_fn      plugin_init = (init_fn)dlsym(h, "a7iv_plugin_init");
    cfg_fn       test_cfg    = (cfg_fn)dlsym(h, "af_test_configure");
    wait_fn      wait_idle   = (wait_fn)dlsym(h, "af_test_wait_idle");
    get_pages_fn get_pages   = (get_pages_fn)dlsym(h, "af_test_get_pages");
    get_rows_fn  get_rows    = (get_rows_fn)dlsym(h, "af_test_get_merged_rows");
    get_rows_fn  get_sw_page = (get_rows_fn)dlsym(h, "af_test_get_sw_page");
    get_rows_fn  get_sw_rows = (get_rows_fn)dlsym(h, "af_test_get_sw_rows");
    shutdown_fn  shutdown_fn_p = (shutdown_fn)dlsym(h, "af_test_shutdown");
    assert(plugin_init && test_cfg && wait_idle && get_pages && get_rows && get_sw_page && get_sw_rows && shutdown_fn_p);

    a7iv_raw_plugin_bridge_t bridge;
    memset(&bridge, 0, sizeof(bridge));
    int fake_upd = 1;
    bridge.ui_updater = &fake_upd;
    bridge.on_layout_clk = mock_prev_clk_layout;

    test_cfg(store_dir, tmp_dir, "/usr/sabin", status_p, slot1_dir, "",
             A7IV_AF_CERT_MIN_FREE_BYTES, mock_mount_bind, mock_umount, mock_usleep);

    /* 1. Boot init & verify merged 537/525 RB-tree replacement + S6 cleanliness */
    assert(plugin_init((uintptr_t)g_base, &bridge) == 0);
    assert(g_pages_cnt == 4u); /* import_entry, s1, s2, delete */
    assert(g_sub_cnt == 2u);   /* manage, media */
    assert(g_cat_cnt == 6u && g_grp_cnt == 6u);
    for (uint32_t i = 0u; i < 6u; ++i) {
        assert(g_cat_seen[i] == A7IV_AF_STOCK_SUBJ_CAT_ID);
        assert(g_grp_seen[i] == A7IV_AF_STOCK_SUBJ_GRP_ID);
    }
    assert(g_bad_r28 == 0u && g_bad_r14 == 0u && g_bad_r8 == 0u);

    uint64_t *merged_p = NULL, *imp_e = NULL, *s1_p = NULL, *s2_p = NULL, *del_p = NULL;
    get_pages(&merged_p, &imp_e, &s1_p, &s2_p, &del_p, NULL, NULL);
    assert(g_pages_node537.val == (void *)merged_p);
    assert(((uint32_t *)merged_p)[21] == A7IV_AF_STOCK_SUBJ_ROWS); /* 0 models -> 9 rows */
    uint64_t (*mrows)[16] = (uint64_t (*)[16])get_rows();
    for (uint32_t r = 0u; r < A7IV_AF_STOCK_SUBJ_ROWS; ++r) {
        assert(g_item_nodes[r].val == (void *)mrows[r]);
    }

    /* 2. Lazy-binding GOT 0x05A580B0 hook */
    typedef void (*set_str_id_fn)(void *, uint32_t);
    set_str_id_fn got_fn = (set_str_id_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_SET_STR_ID_GOT_VA));
    assert((void *)got_fn != (void *)mock_poison_plt0);
    got_fn(NULL, 0x02001234u);
    assert(g_orig_str_calls == 1u && g_orig_last_id == 0x02001234u);
    got_fn(NULL, A7IV_AF_STR_TITLE_MANAGE);
    assert(strcmp(g_last_text, "\xEE\x99\xA2" "管理识别模型") == 0);
    *(uint32_t *)(g_base + 0x07FF05A0u) = 0u;
    got_fn(NULL, A7IV_AF_STR_TITLE_MANAGE);
    assert(strcmp(g_last_text, "\xEE\x99\xA2" "Manage AF Models") == 0);
    *(uint32_t *)(g_base + 0x07FF05A0u) = 25u;

    /* 3. Chained layout injection: ONLY 1581 (Manage AF Models) after 525 (NO 1580!) */
    uint32_t *layout = make_mock_layout();
    bridge.on_layout_clk(layout);
    assert(g_prev_clk_layout_calls == 1u);
    uint32_t *grp = layout + 2u + 1u;
    assert(grp[2] == 5u);
    assert(grp[3u + 2u * 1u] == 525u);
    assert(grp[3u + 2u * 2u] == A7IV_AF_UI_MANAGE);
    assert(grp[3u + 2u * 3u] == 526u);
    /* Idempotent */
    bridge.on_layout_clk(layout);
    assert(grp[2] == 5u);
    free(layout);

    /* 4. Open Select Media -> scan Slot 1 (3 models: a_car_aed2, b_car_bed, c_plane_stock) */
    typedef uint32_t (*u32_fn)(void);
    typedef void (*confirm_fn)(uint32_t);
    typedef void (*stage_fn)(uint32_t);
    u32_fn imp_screen = (u32_fn)(uintptr_t)imp_e[19];
    g_mock_p946 = A7IV_AF_UI_IMPORT_ENTRY;
    g_mock_p939 = A7IV_AF_UI_IMPORT_ENTRY;
    assert(imp_screen() == 727u);
    assert(g_mock_p946 == A7IV_AF_UI_MEDIA_SUB && g_mock_p939 == A7IV_AF_UI_MEDIA_SUB);
    assert(g_mock_tx_depth == 0);
    assert(((uint32_t *)s1_p)[21] == 1u + 3u);

    /* Import all 3 models from Slot 1 */
    confirm_fn s1_confirm = (confirm_fn)(uintptr_t)s1_p[17];
    for (uint32_t k = 1u; k <= 3u; ++k) {
        s1_confirm(A7IV_AF_ITEM_IMPORT_S1_BASE + k);
        wait_idle();
    }
    assert(((uint32_t *)merged_p)[21] == A7IV_AF_STOCK_SUBJ_ROWS + 3u);

    /* 5. Verify 34-language AFML + sibling fallback + footer help desc + 70x60 GRM icons */
    u32_fn subj_avail = (u32_fn)(uintptr_t)merged_p[14];
    u32_fn subj_get   = (u32_fn)(uintptr_t)merged_p[15];
    stage_fn subj_stage = (stage_fn)(uintptr_t)merged_p[16];
    confirm_fn subj_confirm = (confirm_fn)(uintptr_t)merged_p[17];

    assert(subj_avail() == 1u);
    /* Check icon allocations:
     *   idx 0 (a_car_aed2.afm): AFMI file chunk -> 2 GRM images (norm+sel)
     *   idx 1 (b_car_bed.afm):  synthesized 70x60 badge "CAR" -> 2 GRM images (norm+sel)
     *   idx 2 (c_plane.afm):    PREFER_STOCK_ICON (Airplane) -> stock 0x02004213/4 (0 GRM images!) */
    assert(g_grm_live_count == 4);
    uint32_t r0_norm = ((uint32_t *)mrows[9])[8],  r0_sel = ((uint32_t *)mrows[9])[9];
    uint32_t r1_norm = ((uint32_t *)mrows[10])[8], r1_sel = ((uint32_t *)mrows[10])[9];
    uint32_t r2_norm = ((uint32_t *)mrows[11])[8], r2_sel = ((uint32_t *)mrows[11])[9];
    assert(r0_norm >= 0x02FF1000u && r0_sel >= 0x02FF1000u && r0_norm != r0_sel);
    assert(r1_norm >= 0x02FF1000u && r1_sel >= 0x02FF1000u && r1_norm != r1_sel);
    assert(r2_norm == A7IV_AF_STOCK_ICON_PLANE_NORM && r2_sel == A7IV_AF_STOCK_ICON_PLANE_SEL);
    /* Verify synthesized 70x60 badge actually drew non-zero pixels inside xoff=5..74 */
    int nz_px = 0;
    for (uint32_t i = 0u; i < A7IV_AF_ICON_STRIDE * A7IV_AF_ICON_H; ++i) {
        if (g_mock_imgs[2].pixels[i] != 0u) ++nz_px;
    }
    assert(nz_px > 200);

    /* Multilingual check on idx 0 (a_car_aed2.afm): zh-CN(25), zh-TW(24), ja(1), pt-BR(32)->pt(6), en(0) */
    *(uint32_t *)(g_base + 0x07FF05A0u) = 25u;
    got_fn(NULL, A7IV_AF_STR_MODEL_BASE + 0u);
    assert(strcmp(g_last_text, "汽车") == 0);
    got_fn(NULL, A7IV_AF_STR_DESC_BASE + 0u);
    assert(strcmp(g_last_text, "检测汽车与车辆目标。") == 0);

    *(uint32_t *)(g_base + 0x07FF05A0u) = 24u;
    got_fn(NULL, A7IV_AF_STR_MODEL_BASE + 0u);
    assert(strcmp(g_last_text, "汽車") == 0);

    *(uint32_t *)(g_base + 0x07FF05A0u) = 1u; /* ja */
    got_fn(NULL, A7IV_AF_STR_MODEL_BASE + 0u);
    assert(strcmp(g_last_text, "車") == 0);

    *(uint32_t *)(g_base + 0x07FF05A0u) = 32u; /* pt-BR -> sibling pt(6) */
    got_fn(NULL, A7IV_AF_STR_MODEL_BASE + 0u);
    assert(strcmp(g_last_text, "Carro") == 0);

    *(uint32_t *)(g_base + 0x07FF05A0u) = 0u; /* en -> default */
    got_fn(NULL, A7IV_AF_STR_MODEL_BASE + 0u);
    assert(strcmp(g_last_text, "Car") == 0);
    got_fn(NULL, A7IV_AF_STR_DESC_BASE + 0u);
    assert(strcmp(g_last_text, "Detects cars and vehicles.") == 0);

    /* 6. Stage guard (P0 #1): custom values 0x20..0x2F AND browsing stock 0/1/2 while custom active
     *    must NEVER write stock g_setting_subject_detection or trigger PRMID 1713 false external exit! */
    uint32_t prev_st = g_stock_stage_calls;
    subj_stage(A7IV_AF_CUSTOM_VAL_BASE + 0u);
    assert(g_stock_stage_calls == prev_st);
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == 0u);

    /* 7. Dual-host switch A: Human(0) -> AED2 custom (idx 0, 4 files) -> NO unload sleep, straight to Animal(1)! */
    g_event_count = 0u;
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 0u);
    wait_idle();
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_ANIMAL);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 1);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC2] == 1);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DICA_S2F] == 1);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DICB_S2F] == 1);
    assert(g_event_count == 5u);
    assert(strcmp(g_events[0], "Mount:aed2_dic1.bin") == 0);
    assert(strcmp(g_events[3], "Mount:aed2_dicb_s2f.bin") == 0);
    assert(strcmp(g_events[4], "SetSubj:1") == 0);

    /* P0 #1 live-browse regression: hovering Human(0)/Animal(1)/Bird(2) in 525 menu while AED2 active
     * must NOT invoke stock_stage or trigger external exit/unmount! */
    prev_st = g_stock_stage_calls;
    subj_stage(A7IV_AF_SUBJ_VAL_HUMAN);
    subj_stage(A7IV_AF_SUBJ_VAL_ANIMAL);
    subj_stage(A7IV_AF_SUBJ_VAL_BIRD);
    assert(g_stock_stage_calls == prev_st);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 1);

    /* P1 #1 pre-umount failure rollback: temporarily hide b_car_bed.afm -> activate fails (-102)
     * -> must keep previously mounted a_car_aed2 active (NOT stranded as Stock)! */
    char bed_store_p[320], bed_bak_p[320];
    snprintf(bed_store_p, sizeof(bed_store_p), "%s/b_car_bed.afm", store_dir);
    snprintf(bed_bak_p, sizeof(bed_bak_p), "%s/b_car_bed.afm.bak", store_dir);
    assert(rename(bed_store_p, bed_bak_p) == 0);
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 1u);
    wait_idle();
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u); /* Rolled back cleanly to still-mounted AED2! */
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 1);
    assert(rename(bed_bak_p, bed_store_p) == 0);

    /* P0 #3 rapid switch race: queue restore_stock then immediately activate BED before worker drains;
     * g_mounted_slot must stay AED2 until worker actually unmounts so unload->sleep->umount still runs! */
    g_event_count = 0u;
    g_mock_sleep_block_ms = 25u;
    subj_confirm(A7IV_AF_STOCK_ITEM_HUMAN);
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 1u);
    wait_idle();
    g_mock_sleep_block_ms = 0u;
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_BIRD);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 1u);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 0);
    assert(g_mount_active[A7IV_AFM_TARGET_BED_DIC1] == 1);
    assert(g_mount_active[A7IV_AFM_TARGET_BED_DIC2] == 1);
    assert(strcmp(g_events[0], "SetSubj:0") == 0);
    assert(strcmp(g_events[1], "Sleep:220000") == 0);
    assert(strcmp(g_events[g_event_count - 1u], "SetSubj:2") == 0);

    /* Switch back to AED2 then BED cleanly to keep step 8/9 exact assertions */
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 0u);
    wait_idle();
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u);

    /* 8. Dual-host switch B: AED2(1) -> BED custom (idx 1, 2 files) -> SetSubj(0) -> Sleep -> Umount 4 -> Mount 2 -> SetSubj(2)! */
    g_event_count = 0u;
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 1u);
    wait_idle();
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_BIRD);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 1u);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 0);
    assert(g_mount_active[A7IV_AFM_TARGET_BED_DIC1] == 1);
    assert(g_mount_active[A7IV_AFM_TARGET_BED_DIC2] == 1);
    assert(g_event_count >= 9u);
    assert(strcmp(g_events[0], "SetSubj:0") == 0);
    assert(strcmp(g_events[1], "Sleep:220000") == 0);
    assert(strcmp(g_events[g_event_count - 1u], "SetSubj:2") == 0);

    /* 9. Click stock Bird (2319) while BED custom active -> unloads 2->0 -> umounts+unlinks -> SetSubj(2) stock Bird! */
    g_event_count = 0u;
    subj_confirm(A7IV_AF_STOCK_ITEM_BIRD);
    wait_idle();
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_BIRD);
    assert(subj_get() == A7IV_AF_SUBJ_VAL_BIRD);
    assert(g_mount_active[A7IV_AFM_TARGET_BED_DIC1] == 0);
    assert(strcmp(g_events[0], "SetSubj:0") == 0);
    assert(strcmp(g_events[1], "Sleep:220000") == 0);
    assert(strcmp(g_events[g_event_count - 1u], "SetSubj:2") == 0);
    /* Tmp file must be unlinked on restore */
    char tmp_bed1[320];
    snprintf(tmp_bed1, sizeof(tmp_bed1), "%s/bed_dic1.bin", tmp_dir);
    struct stat st_chk;
    assert(stat(tmp_bed1, &st_chk) != 0);

    /* 10. Restricted mode (Playback sys_mode=4): mounts AED2 without calling SetSubjectDetection */
    *(uint32_t *)(g_base + A7IV_AF_SYSTEM_MODE_VA) = 4u;
    g_event_count = 0u;
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 0u);
    wait_idle();
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 1);
    for (uint32_t i = 0u; i < g_event_count; ++i) {
        assert(strncmp(g_events[i], "SetSubj:", 8) != 0);
    }
    *(uint32_t *)(g_base + A7IV_AF_SYSTEM_MODE_VA) = 2u;
    *(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = A7IV_AF_SUBJ_VAL_ANIMAL;

    /* 11. Cold-boot restore of 4-file AED2 active.state (fresh process simulation) */
    shutdown_fn_p();
    memset(g_mount_active, 0, sizeof(g_mount_active));
    g_grm_live_count = 0;
    g_mock_img_next = 0u;
    *(uint64_t *)(g_base + A7IV_AF_SET_STR_ID_GOT_VA) = (uint64_t)(uintptr_t)mock_poison_plt0;
    init_stock_rb_maps();
    a7iv_raw_plugin_bridge_t bridge2;
    memset(&bridge2, 0, sizeof(bridge2));
    bridge2.ui_updater = &fake_upd;
    bridge2.on_layout_clk = NULL; /* Also test without libclk.so */
    test_cfg(store_dir, tmp_dir, "/usr/sabin", status_p, slot1_dir, "",
             A7IV_AF_CERT_MIN_FREE_BYTES, mock_mount_bind, mock_umount, mock_usleep);
    assert(plugin_init((uintptr_t)g_base, &bridge2) == 0);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 1);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC2] == 1);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DICA_S2F] == 1);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DICB_S2F] == 1);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u);

    /* Layout works with prev==NULL too, and materializes 4 GRM icon images on UI thread */
    uint32_t *layout2 = make_mock_layout();
    bridge2.on_layout_clk(layout2);
    assert((layout2 + 2u + 1u)[2] == 5u);
    assert(g_grm_live_count == 4);
    free(layout2);

    /* 12. Switch Setting 526 (raw_page=538) wrap, Screen 184, on_af_sw_get/set & switch.state */
    uint64_t *sw_p = get_sw_page();
    assert(g_pages_node538.val == (void *)sw_p);
    assert(((uint32_t *)sw_p)[21] == A7IV_AF_STOCK_SW_ROWS + 3u);
    u32_fn sw_screen = (u32_fn)(uintptr_t)sw_p[19];
    assert(sw_screen() == A7IV_AF_SW_SCREEN_DYNAMIC); /* 184 when store_count > 0 */
    assert(bridge2.on_af_sw_get && bridge2.on_af_sw_set);
    assert(bridge2.on_af_sw_get(0, NULL) == 1u);
    assert(bridge2.on_af_sw_get(1, NULL) == 1u);
    assert(bridge2.on_af_sw_get(2, NULL) == 1u);
    assert(bridge2.on_af_sw_get(3, NULL) == 1u);
    assert(bridge2.on_af_sw_get(4, NULL) == 1u);
    assert(bridge2.on_af_sw_get(5, NULL) == 1u);
    /* Uncheck Stock Bird (idx=2) and Custom 1 b_car_bed (idx=4) */
    g_mock_sw_set_calls = 0u;
    bridge2.on_af_sw_set(0, 1u, NULL);
    bridge2.on_af_sw_set(1, 1u, NULL);
    bridge2.on_af_sw_set(2, 0u, NULL);
    bridge2.on_af_sw_set(3, 1u, NULL);
    bridge2.on_af_sw_set(4, 0u, NULL);
    bridge2.on_af_sw_set(5, 1u, NULL);
    wait_idle();
    assert(g_mock_sw_set_calls == 1u);
    assert(g_mock_sw_set_last[0] == 0u && g_mock_sw_set_last[1] == 0u && g_mock_sw_set_last[2] == 1u);
    assert(bridge2.on_af_sw_get(2, NULL) == 0u);
    assert(bridge2.on_af_sw_get(4, NULL) == 0u);

    /* P1 #6: g_merged_sw_page[17] confirm wrapper must toggle custom 6010..6018 safely without
     * invoking stock sub_1CDC454 (which aborts on unknown IDs), while forwarding stock 2323..2330! */
    confirm_fn sw_confirm = (confirm_fn)(uintptr_t)sw_p[17];
    g_stock_sw_confirm_calls = 0u;
    assert(bridge2.on_af_sw_get(3, NULL) == 1u);
    sw_confirm(A7IV_AF_ITEM_SW_BASE + 0u); /* toggle Custom 0 OFF */
    assert(g_stock_sw_confirm_calls == 0u);
    assert(bridge2.on_af_sw_get(3, NULL) == 0u);
    sw_confirm(A7IV_AF_ITEM_SW_BASE + 0u); /* toggle Custom 0 back ON */
    assert(bridge2.on_af_sw_get(3, NULL) == 1u);
    sw_confirm(2324u); /* Stock Human row -> forwarded to stock orig */
    assert(g_stock_sw_confirm_calls == 1u && g_stock_sw_confirm_last == 2324u);
    wait_idle();

    /* 13. Live View Fn 12-tile & OSD status bar icon hooks (LCD 70x60 & EVF 58x50, ON/OFF, stock class) */
    assert(bridge2.on_af_fn_icon && bridge2.on_af_osd_icon);
    uint8_t icon_out[128];
    uint32_t icon_arg[40];
    /* Active = Custom 0 (a_car_aed2, AED2 hw=1, AFMI icon) */
    memset(icon_out, 0, sizeof(icon_out));
    memset(icon_arg, 0, sizeof(icon_arg));
    icon_arg[0] = 0u; icon_arg[10] = A7IV_AF_SUBJ_VAL_ANIMAL;
    bridge2.on_af_fn_icon(NULL, icon_out, NULL, icon_arg, mock_fn_icon_orig);
    uint32_t fn_lcd_id = *(uint32_t *)(icon_out + 60);
    assert(fn_lcd_id >= 0x02FF1000u && fn_lcd_id < 0x02FF2000u);

    icon_arg[0] = 1u; /* EVF 58x50 */
    bridge2.on_af_fn_icon(NULL, icon_out, NULL, icon_arg, mock_fn_icon_orig);
    uint32_t fn_evf_id = *(uint32_t *)(icon_out + 60);
    assert(fn_evf_id >= 0x02FF2000u);

    /* OSD LCD ON / OFF, EVF ON / OFF, Playback a4[10]==2 passthrough */
    memset(icon_arg, 0, sizeof(icon_arg));
    icon_arg[0] = 0u; icon_arg[10] = 1u; icon_arg[18] = A7IV_AF_SUBJ_VAL_ANIMAL;
    bridge2.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    assert(*(uint32_t *)(icon_out + 60) == fn_lcd_id);

    icon_arg[0] = 0u; icon_arg[10] = 0u; icon_arg[18] = A7IV_AF_SUBJ_VAL_ANIMAL;
    bridge2.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    uint32_t osd_lcd_off = *(uint32_t *)(icon_out + 60);
    assert(osd_lcd_off >= 0x02FF1000u && osd_lcd_off != fn_lcd_id);

    icon_arg[0] = 1u; icon_arg[10] = 1u; icon_arg[18] = A7IV_AF_SUBJ_VAL_ANIMAL;
    bridge2.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    assert(*(uint32_t *)(icon_out + 60) == fn_evf_id);

    icon_arg[0] = 1u; icon_arg[10] = 0u; icon_arg[18] = A7IV_AF_SUBJ_VAL_ANIMAL;
    bridge2.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    uint32_t osd_evf_off = *(uint32_t *)(icon_out + 60);
    assert(osd_evf_off >= 0x02FF2000u && osd_evf_off != fn_evf_id);

    icon_arg[0] = 0u; icon_arg[10] = 2u; /* Playback mode untouched */
    bridge2.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    assert(*(uint32_t *)(icon_out + 60) == 0x02002F51u);

    /* 14. Touch OSD 1373 & Custom Key 1373 single-tap sequential cycle + optimistic Screen 808 toast */
    typedef uint64_t (*touch_1373_fn)(void *);
    typedef uint64_t (*ckey_1373_fn)(void *, void *);
    touch_1373_fn touch_1373 = (touch_1373_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_TOUCH_1373_SLOT_VA));
    ckey_1373_fn  ckey_1373  = (ckey_1373_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_CKEY_1373_SLOT_VA));
    uint8_t fake_ctrl[64];
    memset(fake_ctrl, 0, sizeof(fake_ctrl));

    /* Currently Custom 0 (pos=3). Custom 1 (pos=4) is unchecked -> next must skip to Custom 2 (c_plane, pos=5)! */
    g_mock_touch_open_scr = 0u;
    g_mock_p946 = 0u;
    assert(touch_1373(fake_ctrl) == 1u);
    assert(g_mock_p946 == 1373u && g_mock_touch_open_scr == 808u);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 2u); /* Optimistic immediate for Screen 808 toast! */
    wait_idle();
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_BIRD);
    assert(g_mount_active[A7IV_AFM_TARGET_BED_DIC1] == 1);

    /* Verify PREFER_STOCK_ICON (Airplane) on Fn 12-tile & OSD LCD/EVF ON/OFF */
    memset(icon_arg, 0, sizeof(icon_arg));
    icon_arg[0] = 0u; icon_arg[10] = A7IV_AF_SUBJ_VAL_BIRD;
    bridge2.on_af_fn_icon(NULL, icon_out, NULL, icon_arg, mock_fn_icon_orig);
    assert(*(uint32_t *)(icon_out + 60) == A7IV_AF_STOCK_ICON_PLANE_NORM);
    icon_arg[0] = 1u;
    bridge2.on_af_fn_icon(NULL, icon_out, NULL, icon_arg, mock_fn_icon_orig);
    assert(*(uint32_t *)(icon_out + 60) == A7IV_AF_EVF_FN_PLANE);
    icon_arg[0] = 0u; icon_arg[10] = 1u; icon_arg[18] = A7IV_AF_SUBJ_VAL_BIRD;
    bridge2.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    assert(*(uint32_t *)(icon_out + 60) == A7IV_AF_OSD_LCD_ON_PLANE);
    icon_arg[0] = 1u; icon_arg[10] = 0u; icon_arg[18] = A7IV_AF_SUBJ_VAL_BIRD;
    bridge2.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    assert(*(uint32_t *)(icon_out + 60) == A7IV_AF_OSD_EVF_OFF_PLANE);

    /* Next Custom Key 1373 tap: Custom 2 (pos=5) wraps to Stock Human (pos=0)! */
    g_mock_ckey_open_scr = 0u;
    g_mock_ckey_pre_toast = 0u;
    assert(ckey_1373(fake_ctrl, NULL) == 1u);
    assert(g_mock_ckey_pre_toast == 1u && g_mock_ckey_open_scr == 808u && g_mock_p946 == 1373u);
    assert(subj_get() == A7IV_AF_SUBJ_VAL_HUMAN);
    wait_idle();
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_HUMAN);
    assert(g_mount_active[A7IV_AFM_TARGET_BED_DIC1] == 0);

    /* Stock Human -> Touch 1373 -> Stock Animal (sync) -> Touch 1373 -> skips unchecked Bird -> Custom 0! */
    assert(touch_1373(fake_ctrl) == 1u);
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_ANIMAL);
    assert(subj_get() == A7IV_AF_SUBJ_VAL_ANIMAL);
    assert(touch_1373(fake_ctrl) == 1u);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u);
    wait_idle();
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 1);

    /* HAITA[20]=1 delegates Touch 1373 to stock orig without cycling */
    g_mock_haita[20] = 1u;
    g_mock_touch_orig_calls = 0u;
    assert(touch_1373(fake_ctrl) == 1u);
    assert(g_mock_touch_orig_calls == 1u);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u);
    g_mock_haita[20] = 0u;

    /* 15. All 6 Fn RELRO slots (chaining over libclk.so) + Scr212 enter hook */
    typedef uint64_t (*enter_fn)(void *, void *);
    enter_fn fn12_h   = (enter_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_FN12_ENTER_SLOT_VA));
    enter_fn belt_h   = (enter_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_FN_BELT_ENTER_SLOT_VA));
    enter_fn port_h   = (enter_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_FN_PORT_ENTER_SLOT_VA));
    enter_fn fn0001_h = (enter_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_FN0001_ENTER_SLOT_VA));
    enter_fn fn0104_h = (enter_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_FN0104_ENTER_SLOT_VA));
    enter_fn fn7273_h = (enter_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_FN7273_ENTER_SLOT_VA));
    enter_fn s212_h   = (enter_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_SCR212_ENTER_SLOT_VA));
    g_mock_clk_fn12_calls = g_mock_clk_belt_calls = g_mock_clk_port_calls = g_mock_scr212_orig_calls = 0u;
    g_mock_fn0001_calls = g_mock_fn0104_calls = g_mock_fn7273_calls = 0u;
    assert(fn12_h(fake_ctrl, NULL) == 1u && g_mock_clk_fn12_calls == 1u);
    assert(belt_h(fake_ctrl, NULL) == 1u && g_mock_clk_belt_calls == 1u);
    assert(port_h(fake_ctrl, NULL) == 1u && g_mock_clk_port_calls == 1u);
    assert(fn0001_h(fake_ctrl, NULL) == 1u && g_mock_fn0001_calls == 1u);
    assert(fn0104_h(fake_ctrl, NULL) == 1u && g_mock_fn0104_calls == 1u);
    assert(fn7273_h(fake_ctrl, NULL) == 1u && g_mock_fn7273_calls == 1u);
    assert(s212_h(fake_ctrl, NULL) == 1u && g_mock_scr212_orig_calls == 1u);

    /* P1 #5: Aux icon negative cache prevents per-frame GRM churn on partial GRM failure */
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 1u); /* b_car_bed (synthesized badge -> fresh aux CRC) */
    wait_idle();
    g_mock_grm_fail_once = 1; /* Fail first aux icon creation (lcd_off), let evf_on/off succeed */
    int creates_before = g_grm_create_calls;
    memset(icon_arg, 0, sizeof(icon_arg));
    icon_arg[0] = 0u; icon_arg[10] = 0u; icon_arg[18] = A7IV_AF_SUBJ_VAL_BIRD;
    bridge2.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    int creates_after_1 = g_grm_create_calls;
    assert(creates_after_1 > creates_before);
    /* Subsequent frames must hit negative cache -> ZERO additional GRM create calls! */
    bridge2.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    bridge2.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    assert(g_grm_create_calls == creates_after_1);

    /* Switch back to Custom 0 (AED2) for PRMID 1713 external exit tests */
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 0u);
    wait_idle();

    /* 16. PRMID 1713 external change auto-exit (wait_pon==0) vs warm-resume preservation (wait_pon==1)
     *     16a: Same-host recall (P0 #2): external recall lands on Animal(1) while AED2 custom active
     *          -> MUST unload(0) -> sleep -> umount -> reload(1) so CP loads stock Animal weights! */
    typedef uint64_t (*prmid_fn)(void);
    prmid_fn prmid1713_h = (prmid_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_PRMID1713_SLOT_VA));
    *(uint8_t *)(g_base + A7IV_AF_PRMID873_WAIT_PON_VA) = 1u;
    assert(prmid1713_h() == 1u);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u); /* Preserved on warm resume! */
    *(uint8_t *)(g_base + A7IV_AF_PRMID873_WAIT_PON_VA) = 0u;
    *(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = A7IV_AF_SUBJ_VAL_ANIMAL; /* Same-host recall -> Animal(1)! */
    g_event_count = 0u;
    assert(prmid1713_h() == 1u);
    assert(subj_get() == A7IV_AF_SUBJ_VAL_ANIMAL);
    wait_idle();
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 0);
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_ANIMAL);
    assert(g_event_count >= 7u);
    assert(strcmp(g_events[0], "SetSubj:0") == 0);
    assert(strcmp(g_events[1], "Sleep:220000") == 0);
    assert(strcmp(g_events[g_event_count - 1u], "SetSubj:1") == 0);

    /* 16b: Different-host recall: activate AED2 again, external recall -> Human(0)
     *      -> MUST unmount_only WITHOUT calling SetSubj! */
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 0u);
    wait_idle();
    *(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = A7IV_AF_SUBJ_VAL_HUMAN;
    g_event_count = 0u;
    assert(prmid1713_h() == 1u);
    /* Next OSD icon call immediately uses Stock Human AND triggers unmount_only without clobbering HW! */
    memset(icon_arg, 0, sizeof(icon_arg));
    icon_arg[0] = 0u; icon_arg[10] = 1u; icon_arg[18] = A7IV_AF_SUBJ_VAL_HUMAN;
    bridge2.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    assert(*(uint32_t *)(icon_out + 60) == A7IV_AF_OSD_LCD_ON_HUMAN);
    wait_idle();
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 0);
    assert(subj_get() == A7IV_AF_SUBJ_VAL_HUMAN);
    for (uint32_t i = 0u; i < g_event_count; ++i) {
        assert(strncmp(g_events[i], "SetSubj:", 8) != 0); /* Different-host exit must NOT clobber recalled target! */
    }

    /* P1 #2: Overwrite-importing currently active .afm must re-stage, re-bind, and refresh active.state CRC! */
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 0u);
    wait_idle();
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u);
    /* Re-scan Slot 1 and re-import a_car_aed2.afm (same filename, simulating updated model overwrite) */
    g_mock_p946 = A7IV_AF_UI_IMPORT_ENTRY;
    g_mock_p939 = A7IV_AF_UI_IMPORT_ENTRY;
    assert(imp_screen() == 727u);
    g_event_count = 0u;
    s1_confirm(A7IV_AF_ITEM_IMPORT_S1_BASE + 1u);
    wait_idle();
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 1);
    assert(g_event_count >= 7u); /* Unload -> Sleep -> Umount -> Mount -> SetSubj(1) */
    assert(strcmp(g_events[0], "SetSubj:0") == 0);
    assert(strcmp(g_events[g_event_count - 1u], "SetSubj:1") == 0);

    /* 17. 1-tap Delete All -> immediately cleans store & switch.state, restores Stock, frees GRM slots, 526 reverts to 183! */
    confirm_fn del_confirm = (confirm_fn)(uintptr_t)del_p[17];
    del_confirm(A7IV_AF_ITEM_DELETE_BASE + 1u);
    assert(((uint32_t *)merged_p)[21] == A7IV_AF_STOCK_SUBJ_ROWS);
    wait_idle();
    assert(sw_screen() == 183u);
    assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 0);
    assert(subj_avail() == 1u); /* Triggers UI-thread icon cleanup */
    assert(g_grm_live_count == 0);

    /* 18. PrFILE2 SD (media_type=3) & CFa (media_type=9) direct +25 drive resolution WITHOUT mpr_msidconv!
     *     Slot 1 = CFa (drive 'A', mtype=9) -> Sony/PRO/AF/
     *     Slot 2 = SD  (drive 'B', mtype=3) -> PRIVATE/SONY/PRO/AF/ + SONY/PRO/AF/ (cross-card path) */
    shutdown_fn_p();
    memset(g_mount_active, 0, sizeof(g_mount_active));
    *(uint64_t *)(g_base + A7IV_AF_SET_STR_ID_GOT_VA) = (uint64_t)(uintptr_t)mock_poison_plt0;
    init_stock_rb_maps();
    /* Populate Sony media slot table @ 0x07FDB188 (stride 0x70): +25=drive, +28=mtype, +40=ready */
    memset(g_base + 0x07FDB188u, 0, 0xE0u);
    *(uint8_t  *)(g_base + 0x07FDB188u + 25u) = 'A';
    *(uint32_t *)(g_base + 0x07FDB188u + 28u) = 9u; /* CFa */
    *(uint32_t *)(g_base + 0x07FDB188u + 40u) = 1u;
    *(uint8_t  *)(g_base + 0x07FDB188u + 0x70u + 25u) = 'b'; /* lowercase test -> normalized 'B' */
    *(uint32_t *)(g_base + 0x07FDB188u + 0x70u + 28u) = 3u;  /* SD */
    *(uint32_t *)(g_base + 0x07FDB188u + 0x70u + 40u) = 1u;
    g_fsys_mock_mask = 0x3u; /* A: and B: mounted */
    snprintf(g_fsys_drive_root[0], sizeof(g_fsys_drive_root[0]), "%s_cfa", slot1_dir);
    snprintf(g_fsys_drive_root[1], sizeof(g_fsys_drive_root[1]), "%s_sd", slot1_dir);
    a7iv_raw_plugin_bridge_t bridge3;
    memset(&bridge3, 0, sizeof(bridge3));
    bridge3.ui_updater = &fake_upd;
    /* Pass empty slot overrides so af_scan_slot_locked runs real PrFILE2 path! */
    test_cfg(store_dir, tmp_dir, "/usr/sabin", status_p, "", "",
             A7IV_AF_CERT_MIN_FREE_BYTES, mock_mount_bind, mock_umount, mock_usleep);
    assert(plugin_init((uintptr_t)g_base, &bridge3) == 0);
    g_mock_p946 = A7IV_AF_UI_IMPORT_ENTRY;
    g_mock_p939 = A7IV_AF_UI_IMPORT_ENTRY;
    g_fsys_find_first_calls = 0u;
    assert(imp_screen() == 727u);
    /* P1 #3: PrFILE2 scans only 4 distinct paths per mounted slot (8 total, not 12) */
    assert(g_fsys_find_first_calls == 8u);
    /* Slot 1 (CFa) found 1 .afm in Sony/PRO/AF; Slot 2 (SD) found 3 .afm across PRIVATE/SONY/PRO/AF & SONY/PRO/AF
     * (including spaced "Car (2026).afm" and UTF-8 Chinese "汽车模型.afm", while skipping macOS "._dot.afm") */
    assert(((uint32_t *)s1_p)[21] == 1u + 1u);
    assert(((uint32_t *)s2_p)[21] == 1u + 3u);
    /* Verify af_status telemetry includes drive letters, media types & relro=1 (all 10 RELRO slots!) */
    FILE *sfp = fopen(status_p, "r");
    assert(sfp != NULL);
    char sline[512];
    assert(fgets(sline, sizeof(sline), sfp) != NULL);
    fclose(sfp);
    assert(strstr(sline, "s1=1:1:A:9:0:0") != NULL);
    assert(strstr(sline, "s2=3:1:B:3:0:0") != NULL);
    assert(strstr(sline, "fmask=0x3") != NULL);
    assert(strstr(sline, "relro=1") != NULL);
    /* Verify PrFILE2 card list resolves AFML localized Chinese name via Fsys_Seek! */
    *(uint32_t *)(g_base + 0x07FF05A0u) = 25u; /* zh-CN */
    u32_fn s2_open_scr = (u32_fn)(uintptr_t)s2_p[19];
    assert(s2_open_scr() == 749u);
    set_str_id_fn got_fn3 = (set_str_id_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_SET_STR_ID_GOT_VA));
    int saw_zh_car = 0;
    for (uint32_t k = 0u; k < 3u; ++k) {
        got_fn3(NULL, A7IV_AF_STR_CARD_FILE_BASE + k);
        if (strcmp(g_last_text, "[AED2] 汽车") == 0) saw_zh_car = 1;
    }
    assert(saw_zh_car == 1);
    /* Synchronous import via PrFILE2: completes BEFORE confirm returns (no wait_idle needed!),
     * and Slot 2 status immediately shows "已导入" (not stale "导入中..."). */
    confirm_fn s2_confirm = (confirm_fn)(uintptr_t)s2_p[17];
    for (uint32_t k = 1u; k <= 3u; ++k) {
        s2_confirm(A7IV_AF_ITEM_IMPORT_S2_BASE + k);
    }
    assert(((uint32_t *)merged_p)[21] == A7IV_AF_STOCK_SUBJ_ROWS + 3u);
    got_fn3(NULL, A7IV_AF_STR_IMPORT_S2_ST);
    assert(strcmp(g_last_text, "已导入") == 0);

    /* 19. P1 #7: g_store_count > 9 (10 models) aligns 526 checkbox cap (9) and 1373 cycle cap (3+9) */
    shutdown_fn_p();
    /* Clear store_dir and create 10 valid .afm files m00.afm..m09.afm */
    char src_afm_p[320];
    snprintf(src_afm_p, sizeof(src_afm_p), "%s/PRIVATE/SONY/PRO/AF/b_car_bed.afm", slot1_dir);
    uint8_t *afm_copy = (uint8_t *)malloc(A7IV_AFM_MAX_FILE_SIZE);
    assert(afm_copy != NULL);
    int sfd = open(src_afm_p, O_RDONLY);
    assert(sfd >= 0);
    ssize_t afm_sz = read(sfd, afm_copy, A7IV_AFM_MAX_FILE_SIZE);
    close(sfd);
    assert(afm_sz > (ssize_t)A7IV_AFM_HEADER_SIZE);
    DIR *sdp = opendir(store_dir);
    assert(sdp != NULL);
    struct dirent *sde;
    while ((sde = readdir(sdp)) != NULL) {
        if (sde->d_name[0] == '.') continue;
        char rp[384];
        snprintf(rp, sizeof(rp), "%s/%s", store_dir, sde->d_name);
        unlink(rp);
    }
    closedir(sdp);
    for (int i = 0; i < 10; ++i) {
        char mp[320];
        snprintf(mp, sizeof(mp), "%s/m%02d.afm", store_dir, i);
        int mfd = open(mp, O_WRONLY | O_CREAT | O_TRUNC, 0644);
        assert(mfd >= 0 && write(mfd, afm_copy, (size_t)afm_sz) == afm_sz);
        close(mfd);
    }
    free(afm_copy);
    memset(g_mount_active, 0, sizeof(g_mount_active));
    *(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = 0u;
    *(uint32_t *)(g_base + A7IV_AF_SW_HUMAN_VA)    = 0u;
    *(uint32_t *)(g_base + A7IV_AF_SW_ANIMAL_VA)   = 0u;
    *(uint32_t *)(g_base + A7IV_AF_SW_BIRD_VA)     = 0u;
    *(uint64_t *)(g_base + A7IV_AF_SET_STR_ID_GOT_VA) = (uint64_t)(uintptr_t)mock_poison_plt0;
    init_stock_rb_maps();
    a7iv_raw_plugin_bridge_t bridge4;
    memset(&bridge4, 0, sizeof(bridge4));
    bridge4.ui_updater = &fake_upd;
    test_cfg(store_dir, tmp_dir, "/usr/sabin", status_p, "", "",
             A7IV_AF_CERT_MIN_FREE_BYTES, mock_mount_bind, mock_umount, mock_usleep);
    assert(plugin_init((uintptr_t)g_base, &bridge4) == 0);
    assert(((uint32_t *)merged_p)[21] == A7IV_AF_STOCK_SUBJ_ROWS + 10u);
    assert(((uint32_t *)sw_p)[21] == A7IV_AF_STOCK_SW_ROWS + 9u); /* Capped at 9 custom rows in 526 */
    /* Activate 10th model (idx=9) via 525 menu, then tap Touch 1373 -> must wrap cleanly to Human(0)! */
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 9u);
    wait_idle();
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 9u);
    touch_1373_fn touch4 = (touch_1373_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_TOUCH_1373_SLOT_VA));
    assert(touch4(fake_ctrl) == 1u);
    assert(subj_get() == A7IV_AF_SUBJ_VAL_HUMAN);
    wait_idle();
    /* Cycle all 12 positions (3 stock + 9 custom) -> returns to Human(0), never lands on idx=9! */
    for (int step = 0; step < 12; ++step) {
        assert(touch4(fake_ctrl) == 1u);
        uint32_t v = subj_get();
        assert(v != A7IV_AF_CUSTOM_VAL_BASE + 9u);
        wait_idle();
    }
    assert(subj_get() == A7IV_AF_SUBJ_VAL_HUMAN);

    /* 20. S1/AF-ON immediate-focus race regression (OSD switch -> immediate AF press):
     *     Must wait for AF release and complete target reload instead of getting stuck on Human(0)
     *     or leaving split-brain state! */
    shutdown_fn_p();
    /* Restore the 3 standard fixture models (0=a_car_aed2, 1=b_car_bed, 2=c_plane) */
    {
        DIR *cdp = opendir(store_dir);
        assert(cdp != NULL);
        struct dirent *cde;
        while ((cde = readdir(cdp)) != NULL) {
            if (cde->d_name[0] == '.') continue;
            char rp[384];
            snprintf(rp, sizeof(rp), "%s/%s", store_dir, cde->d_name);
            unlink(rp);
        }
        closedir(cdp);
        const char *fnames[3] = { "a_car_aed2.afm", "b_car_bed.afm", "c_plane.afm" };
        uint8_t *cpbuf = (uint8_t *)malloc(A7IV_AFM_MAX_FILE_SIZE);
        assert(cpbuf != NULL);
        for (int i = 0; i < 3; ++i) {
            char sp[320], dp[320];
            snprintf(sp, sizeof(sp), "%s/PRIVATE/SONY/PRO/AF/%s", slot1_dir, fnames[i]);
            snprintf(dp, sizeof(dp), "%s/%s", store_dir, fnames[i]);
            int f1 = open(sp, O_RDONLY);
            assert(f1 >= 0);
            ssize_t r = read(f1, cpbuf, A7IV_AFM_MAX_FILE_SIZE);
            close(f1);
            assert(r > (ssize_t)A7IV_AFM_HEADER_SIZE);
            int f2 = open(dp, O_WRONLY | O_CREAT | O_TRUNC, 0644);
            assert(f2 >= 0 && write(f2, cpbuf, (size_t)r) == r);
            close(f2);
        }
        free(cpbuf);
    }
    memset(g_mount_active, 0, sizeof(g_mount_active));
    *(uint32_t *)(g_base + A7IV_AF_SYSTEM_MODE_VA) = 2u;
    *(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = A7IV_AF_SUBJ_VAL_HUMAN;
    *(uint32_t *)(g_base + A7IV_AF_SW_HUMAN_VA)    = 0u;
    *(uint32_t *)(g_base + A7IV_AF_SW_ANIMAL_VA)   = 0u;
    *(uint32_t *)(g_base + A7IV_AF_SW_BIRD_VA)     = 0u;
    g_mock_touch_busy = 0u;
    g_mock_page_restr = 0u;
    *(uint64_t *)(g_base + A7IV_AF_SET_STR_ID_GOT_VA) = (uint64_t)(uintptr_t)mock_poison_plt0;
    init_stock_rb_maps();
    a7iv_raw_plugin_bridge_t bridge5;
    memset(&bridge5, 0, sizeof(bridge5));
    bridge5.ui_updater = &fake_upd;
    test_cfg(store_dir, tmp_dir, "/usr/sabin", status_p, "", "",
             A7IV_AF_CERT_MIN_FREE_BYTES, mock_mount_bind, mock_umount, mock_usleep);
    assert(plugin_init((uintptr_t)g_base, &bridge5) == 0);
    typedef void (*set_wait_fn)(uint32_t, uint32_t, uint32_t);
    set_wait_fn set_wait_limits = (set_wait_fn)dlsym(h, "af_test_set_wait_limits");
    touch_1373_fn touch5 = (touch_1373_fn)(uintptr_t)(*(uint64_t *)(g_base + A7IV_AF_TOUCH_1373_SLOT_VA));

    /* 20a: Active = Custom 0 (a_car_aed2, AED2 hw=1). Tap OSD -> Custom 1 (b_car_bed, BED hw=2),
     *      and user immediately presses AF during the 220 ms CP-unload sleep window, then releases after 60 ms.
     *      MUST finish switching to Bird(2)/Custom 1 instead of staying stranded on Human(0)! */
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 0u);
    wait_idle();
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_ANIMAL);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u);

    g_event_count = 0u;
    g_inject_af_release_ms = 60u;
    __atomic_store_n(&g_inject_af_on_sleep, 1, __ATOMIC_RELEASE);
    assert(touch5(fake_ctrl) == 1u); /* Cycles Custom 0 -> Custom 1 (b_car_bed) */
    wait_idle();
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_BIRD);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 1u);
    assert(g_mount_active[A7IV_AFM_TARGET_BED_DIC1] == 1);
    assert(strcmp(g_events[g_event_count - 1u], "SetSubj:2") == 0);

    /* 20b: Active = Human(0). Tap confirm -> Custom 2 (c_plane, BED hw=2),
     *      user presses AF right as bind-mount completes, releases after 60 ms.
     *      MUST finish switching to Airplane instead of staying on Human(0)! */
    subj_confirm(A7IV_AF_STOCK_ITEM_HUMAN);
    wait_idle();
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_HUMAN);
    g_event_count = 0u;
    g_inject_af_release_ms = 60u;
    __atomic_store_n(&g_inject_af_on_mount, 1, __ATOMIC_RELEASE);
    subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 2u); /* c_plane (BED, PREFER_STOCK_ICON Airplane) */
    wait_idle();
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_BIRD);
    assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 2u);
    memset(icon_arg, 0, sizeof(icon_arg));
    icon_arg[0] = 0u; icon_arg[10] = 1u; icon_arg[18] = A7IV_AF_SUBJ_VAL_BIRD;
    bridge5.on_af_osd_icon(NULL, icon_out, NULL, icon_arg, mock_osd_icon_orig);
    assert(*(uint32_t *)(icon_out + 60) == A7IV_AF_OSD_LCD_ON_PLANE);

    /* 20c: Active = Custom 2 (BED hw=2). Restore to Stock Bird(2), user presses AF during 220 ms unload sleep,
     *      releases after 60 ms -> MUST land on Stock Bird(2), NOT stranded on Human(0)! */
    g_event_count = 0u;
    g_inject_af_release_ms = 60u;
    __atomic_store_n(&g_inject_af_on_sleep, 1, __ATOMIC_RELEASE);
    subj_confirm(A7IV_AF_STOCK_ITEM_BIRD);
    wait_idle();
    assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_BIRD);
    assert(subj_get() == A7IV_AF_SUBJ_VAL_BIRD);
    assert(g_mount_active[A7IV_AFM_TARGET_BED_DIC1] == 0);
    assert(strcmp(g_events[g_event_count - 1u], "SetSubj:2") == 0);

    /* 20d: Timeout / permanent HAITA block in shooting mode must NOT leave split-brain state!
     *      When AF/HAITA remains held past timeout, mounts & active state must cleanly roll back to Stock. */
    if (set_wait_limits) {
        set_wait_limits(5000u, 60u, 60u);
        subj_confirm(A7IV_AF_STOCK_ITEM_HUMAN);
        wait_idle();
        __atomic_store_n(&g_mock_touch_busy, 1u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_mock_page_restr, 1u, __ATOMIC_RELEASE);
        subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 0u); /* Try to activate Car AED2 while AF stays held */
        wait_idle();
        __atomic_store_n(&g_mock_touch_busy, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_mock_page_restr, 0u, __ATOMIC_RELEASE);
        /* Hardware stayed Human(0), so plugin must NOT keep stale mounts or active_custom=1! */
        assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_HUMAN);
        assert(subj_get() == A7IV_AF_SUBJ_VAL_HUMAN);
        assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 0);
        /* Verify stock stage is NOT blocked by stale g_active_custom_atomic */
        uint32_t st_before = g_stock_stage_calls;
        subj_stage(A7IV_AF_SUBJ_VAL_ANIMAL);
        assert(g_stock_stage_calls == st_before + 1u);

        /* 20e: Phase-1 unload blocked past timeout keeps previously mounted Custom 0 intact! */
        *(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) = A7IV_AF_SUBJ_VAL_HUMAN;
        subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 0u);
        wait_idle();
        assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_ANIMAL);
        assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u);
        assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 1);
        __atomic_store_n(&g_mock_touch_busy, 1u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_mock_page_restr, 1u, __ATOMIC_RELEASE);
        subj_confirm(A7IV_AF_ITEM_MERGED_BASE + 2u); /* Try switch AED2 -> Plane while AF stays held */
        wait_idle();
        __atomic_store_n(&g_mock_touch_busy, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&g_mock_page_restr, 0u, __ATOMIC_RELEASE);
        assert(*(uint32_t *)(g_base + A7IV_AF_SUBJ_GLOBAL_VA) == A7IV_AF_SUBJ_VAL_ANIMAL);
        assert(subj_get() == A7IV_AF_CUSTOM_VAL_BASE + 0u);
        assert(g_mount_active[A7IV_AFM_TARGET_AED2_DIC1] == 1);
        assert(g_mount_active[A7IV_AFM_TARGET_BED_DIC1] == 0);

        set_wait_limits(25000u, 15000u, 4000u);
    }

    shutdown_fn_p();
    printf("AF_PLUGIN_QEMU_ALL_PASS\n");
    return 0;
}
"""

LD225_SMOKE_C = r"""
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    for (int i = 1; i < argc; ++i) {
        void *h = dlopen(argv[i], RTLD_NOW | RTLD_LOCAL);
        if (!h) {
            fprintf(stderr, "dlopen(%s) failed: %s\n", argv[i], dlerror());
            return 1;
        }
        const char *sym = (i == 1) ? "a7iv_loader_init" : "a7iv_plugin_init";
        if (!dlsym(h, sym)) {
            fprintf(stderr, "dlsym(%s, %s) failed: %s\n", argv[i], sym, dlerror());
            return 1;
        }
        dlclose(h);
    }
    printf("LD225_SMOKE_PASS\n");
    return 0;
}
"""


def run_tests(distro: str = DEFAULT_WSL_DISTRO) -> None:
    if not AF_PROD_SO.is_file():
        raise FileNotFoundError(f"Production libaf.so not built yet: {AF_PROD_SO}")
    if not LOADER_PROD_SO.is_file():
        raise FileNotFoundError(f"Production liba7iv_loader.so not built yet: {LOADER_PROD_SO}")

    print("[1/3] Running strict ELF whitelist gate on production libaf.so & liba7iv_loader.so...")
    af_info = inspect_so(AF_PROD_SO, allowed_exports={"a7iv_plugin_init"})
    ld_info = inspect_so(LOADER_PROD_SO, allowed_exports={"a7iv_loader_init"})
    print(f"      libaf.so:          {af_info['bytes']} B, exports={af_info['exports']}, glibc={af_info['glibc_versions']}")
    print(f"      liba7iv_loader.so: {ld_info['bytes']} B, exports={ld_info['exports']}, glibc={ld_info['glibc_versions']}")

    with tempfile.TemporaryDirectory(prefix="af_plugin_test_") as td:
        tmp = Path(td)
        link_dir = tmp / "link_libs"
        prepare_official_link_libs(link_dir)
        slot1 = tmp / "slot1"
        card_af_dir = slot1 / "PRIVATE/SONY/PRO/AF"
        card_af_dir.mkdir(parents=True)

        # Build 3 test .afm v1 fixtures:
        #   0. a_car_aed2.afm: AED2 4-file + AFMI 70x60 icon + AFML multi-lang + AFMX TLV
        #   1. b_car_bed.afm:  BED 2-file + badge="CAR" (synthesized 70x60 Sony box badge)
        #   2. c_plane.afm:    BED 2-file + PREFER_STOCK_ICON + subject_class=airplane (0x02004213/4)
        aed1 = (DEFAULT_OFFICIAL_SABIN_DIR / "aed2_dic1.bin").read_bytes()
        aed2 = (DEFAULT_OFFICIAL_SABIN_DIR / "aed2_dic2.bin").read_bytes()
        s2fa = (DEFAULT_OFFICIAL_SABIN_DIR / "aed2_dica_s2f.bin").read_bytes()
        s2fb = (DEFAULT_OFFICIAL_SABIN_DIR / "aed2_dicb_s2f.bin").read_bytes()
        bed1 = (DEFAULT_OFFICIAL_SABIN_DIR / "bed_dic1.bin").read_bytes()
        bed2 = (DEFAULT_OFFICIAL_SABIN_DIR / "bed_dic2.bin").read_bytes()

        ic_chunk = encode_afmi_chunk(bytes([(i * 19 + 3) & 0xFF for i in range(AF_ICON_PIXEL_BYTES)]))
        (card_af_dir / "a_car_aed2.afm").write_bytes(
            pack_afm(
                SLOT_AED2,
                "Car",
                {
                    TARGET_AED2_DIC1: aed1,
                    TARGET_AED2_DIC2: aed2,
                    TARGET_AED2_DICA_S2F: s2fa,
                    TARGET_AED2_DICB_S2F: s2fb,
                },
                default_desc="Detects cars and vehicles.",
                badge="CAR",
                author="SilentX",
                subject_class=1,
                icon_chunk=ic_chunk,
                i18n_entries=[
                    AfmI18nEntry(1, "車", "自動車を検出します。"),
                    AfmI18nEntry(6, "Carro", "Deteta carros."),
                    AfmI18nEntry(24, "汽車", "偵測汽車與車輛目標。"),
                    AfmI18nEntry(25, "汽车", "检测汽车与车辆目标。"),
                ],
                ext_tlvs=[AfmTlv(AF_TLV_NOTE, b"AED2 car dual-dict test")],
            )
        )
        (card_af_dir / "b_car_bed.afm").write_bytes(
            pack_afm(
                SLOT_BED,
                "Car BED",
                {TARGET_BED_DIC1: bed1, TARGET_BED_DIC2: bed2},
                default_desc="BED car baseline.",
                badge="CAR",
            )
        )
        (card_af_dir / "c_plane.afm").write_bytes(
            pack_afm(
                SLOT_BED,
                "Airplane",
                {TARGET_BED_DIC1: bed1, TARGET_BED_DIC2: bed2},
                default_desc="Detects airplanes.",
                subject_class=2,
                prefer_stock_icon=True,
            )
        )

        # Also prepare PrFILE2 mock roots for Step 18 (CFa in Slot 1 + SD in Slot 2)
        cfa_dir = tmp / "slot1_cfa/Sony/PRO/AF"
        cfa_dir.mkdir(parents=True)
        (cfa_dir / "cfa_car.afm").write_bytes((card_af_dir / "a_car_aed2.afm").read_bytes())
        sd_dir_std = tmp / "slot1_sd/PRIVATE/SONY/PRO/AF"
        sd_dir_alt = tmp / "slot1_sd/SONY/PRO/AF"
        sd_dir_std.mkdir(parents=True)
        sd_dir_alt.mkdir(parents=True)
        (sd_dir_std / "Car (2026).afm").write_bytes((card_af_dir / "a_car_aed2.afm").read_bytes())
        (sd_dir_std / "汽车模型.afm").write_bytes((card_af_dir / "b_car_bed.afm").read_bytes())
        (sd_dir_std / "._mac_appledouble.afm").write_bytes(b"AppleDoubleJunk")
        (sd_dir_alt / "sd_plane.afm").write_bytes((card_af_dir / "c_plane.afm").read_bytes())

        # [2/3] Official 6.02 GLIBC 2.25 ld-2.25.so runtime dlopen smoke
        print("[2/3] Running official 6.02 ld-2.25.so dlopen smoke under qemu-aarch64...")
        smoke_c = tmp / "smoke.c"
        smoke_bin = tmp / "smoke_aarch64"
        smoke_c.write_text(LD225_SMOKE_C, encoding="utf-8")
        run_wsl_tool(
            "aarch64-linux-gnu-gcc",
            [
                "-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                "-I", LOADER_INC_DIR,
                smoke_c,
                "-o", smoke_bin,
                "-Wl,--no-as-needed",
                link_dir / "libdl.so.2",
                link_dir / "libc.so.6",
                "-Wl,--dynamic-linker=/lib/ld-linux-aarch64.so.1",
            ],
            distro=distro,
        )
        out_smoke = run_wsl_tool(
            "qemu-aarch64",
            [
                link_dir / "ld-linux-aarch64.so.1",
                "--library-path", link_dir,
                smoke_bin,
                LOADER_PROD_SO,
                AF_PROD_SO,
            ],
            distro=distro,
        )
        if "LD225_SMOKE_PASS" not in out_smoke:
            raise AssertionError(f"ld-2.25.so smoke failed:\n{out_smoke}")
        print(f"      {out_smoke.strip()}")

        # [3/3] Full functional QEMU-AArch64 test
        print("[3/3] Building & executing full AArch64 functional harness under qemu-aarch64...")
        af_test_so = tmp / "libaf_test.so"
        run_wsl_tool(
            "aarch64-linux-gnu-gcc",
            [
                *BASE_SO_CFLAGS,
                "-DAF_PLUGIN_TEST",
                "-I", ABI_DIR,
                "-I", LOADER_INC_DIR,
                AF_CORE_C,
                "-o", af_test_so,
                "-Wl,--no-as-needed",
                link_dir / "libdl.so.2",
                link_dir / "libpthread.so.0",
                link_dir / "libc.so.6",
                "-lgcc",
            ],
            distro=distro,
        )

        harness_c = tmp / "harness.c"
        harness_bin = tmp / "harness_aarch64"
        harness_c.write_text(HARNESS_C, encoding="utf-8")
        run_wsl_tool(
            "aarch64-linux-gnu-gcc",
            [
                "-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                "-rdynamic",
                "-I", ABI_DIR,
                "-I", LOADER_INC_DIR,
                harness_c,
                "-o", harness_bin,
                "-ldl", "-lpthread",
            ],
            distro=distro,
        )

        store_dir = tmp / "cert_af"
        tmp_dir = tmp / "tmp_wbshd_af"
        status_p = tmp / "af_status"
        store_dir.mkdir()
        tmp_dir.mkdir()
        out_fn = run_wsl_tool(
            "qemu-aarch64",
            [
                "-L", "/usr/aarch64-linux-gnu",
                harness_bin,
                af_test_so,
                store_dir,
                tmp_dir,
                slot1,
                status_p,
            ],
            distro=distro,
        )
        if "AF_PLUGIN_QEMU_ALL_PASS" not in out_fn:
            raise AssertionError(f"QEMU functional test failed:\n{out_fn}")
        print(f"      {out_fn.strip()}")
    print("[PASS] All libaf.so ELF gate, ld-2.25.so smoke, and QEMU-AArch64 functional tests passed!")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--distro", default=DEFAULT_WSL_DISTRO)
    args = parser.parse_args()
    run_tests(distro=args.distro)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
