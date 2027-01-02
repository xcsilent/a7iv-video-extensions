#!/usr/bin/env python3
"""Standalone QEMU-AArch64 regression suite for liba7iv_loader.so, production monolithic
librawrec.so / libclk.so entry points, official 6.02 ld-2.25.so smoke, and a7iv_dev_hotreload.h.

Tests:
  1. Strict whitelist ELF gate (inspect_so) on all 3 production binaries:
       - build/tools/plugin_loader/liba7iv_loader.so
       - build/tools/raw_rec/librawrec.so
       - build/tools/clk/libclk.so
  2. Official 6.02 GLIBC 2.25 dynamic linker (`build/official/extracted/nflasha7/lib/ld-2.25.so`)
     runtime dlopen + dlsym smoke on all 3 production 4 KB-aligned binaries.
  3. End-to-end production plugin initialization via real `a7iv_plugin_init(fake_base, bridge)`:
       - Loads real `build/tools/raw_rec/librawrec.so` and `build/tools/clk/libclk.so`
       - Verifies Sony 7-map inserts (RAW 1591 + 4 SSD 1592..1595 + CLK 1596..1602 + 47 merged rows),
         S6 row sanitization (r[28]==0x00550029u, r[14]==0x3B98u on 0x04007870-derived rows),
         15-slot RELRO install, and every RawPluginBridge callback pointer populated.
  4. Loader behavior against compiled AArch64 mock plugins:
       - Unready ext_state rejection does NOT latch g_loader_ran (retry succeeds once ready==1)
       - Loader initializes bridge->magic even in subset builds (--no-rawrec)
       - /usr/lib fallback, /log override, /log broken ELF / missing symbol no silent fallback
       - /log/disable_<name> and /log/disable_plugins kill switches
  5. a7iv_dev_hotreload.h against compiled AArch64 mock cores:
       - Initial load (gen=1 seen inside new_init) + live reload (gen=2 seen inside new_init)
       - Bad ELF Stage-1 rejection, pre_reload_guard before & after drain, drain timeout,
         quiesce failure abort, watch-first inotify pre-existing + live triggers.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.common.paths import DEFAULT_WSL_DISTRO, to_wsl_path
from tools.common.plugin_build import ABI_DIR, LOADER_INC_DIR, inspect_so, prepare_official_link_libs, run_wsl_tool

LOADER_DIR = Path(__file__).resolve().parent
LOADER_SO = REPO_ROOT / "build/tools/plugin_loader/liba7iv_loader.so"
RAWREC_SO = REPO_ROOT / "build/tools/raw_rec/librawrec.so"
CLK_SO = REPO_ROOT / "build/tools/clk/libclk.so"
AF_SO = REPO_ROOT / "build/tools/af_plugin/libaf.so"

MOCK_PLUGIN_C = r"""
#include <stdint.h>
#include "raw_bridge_abi.h"

__attribute__((visibility("default")))
int a7iv_plugin_init(uintptr_t appfw_base, void *bridge) {
    (void)appfw_base;
    a7iv_raw_plugin_bridge_t *b = (a7iv_raw_plugin_bridge_t *)bridge;
    if (!b || b->magic != A7IV_AP_RAW_BRIDGE_MAGIC) return -1;
    b->reserved_u32 |= (uint32_t)(MOCK_TAG);
    return 0;
}
"""

MOCK_NO_SYM_C = r"""
__attribute__((visibility("default")))
int unrelated_symbol(void) { return 42; }
"""

MOCK_CORE_C = r"""
#include <stdint.h>

typedef struct {
    uint32_t version;
    int (*get_val)(void);
    void (*shutdown)(void);
} mock_core_ops_t;

typedef struct {
    uint32_t ver;
    uint32_t seen_gen;
    uint32_t *rt_gen_ptr;
} mock_host_t;

static int mock_get_val(void) { return MOCK_CORE_VER; }
static void mock_shutdown(void) {}

static const mock_core_ops_t g_ops = {
    .version  = MOCK_CORE_VER,
    .get_val  = mock_get_val,
    .shutdown = mock_shutdown,
};

__attribute__((visibility("default")))
const void *mock_core_init(void *host_ctx) {
    if (host_ctx) {
        mock_host_t *h = (mock_host_t *)host_ctx;
        h->seen_gen = h->rt_gen_ptr ? *h->rt_gen_ptr : 0u;
        __atomic_store_n(&h->ver, (uint32_t)MOCK_CORE_VER, __ATOMIC_RELEASE);
    }
    return &g_ops;
}
"""

# Smoke harness linked against official 6.02 GLIBC 2.25 and executed under official ld-2.25.so!
OFFICIAL_GLIBC225_SMOKE_C = r"""
#define _GNU_SOURCE
#include <assert.h>
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include "a7iv_plugin_abi.h"
#include "a7iv_sony_menu.h"
#include "raw_bridge_abi.h"
#include "clk_abi.h"

typedef struct mock_rb_node {
    uint64_t color_or_pad;
    struct mock_rb_node *parent;
    struct mock_rb_node *left;
    struct mock_rb_node *right;
    uint32_t key;
    uint32_t pad_hi;
    void    *val;
} mock_rb_node_t;

static uint32_t g_ins_page_cnt = 0u;
static uint32_t g_ins_item_cnt = 0u;
static uint32_t g_ins_parent_cnt = 0u;
static uint32_t g_ins_raw_ui_cnt = 0u;
static uint32_t g_ins_ui_raw_cnt = 0u;
static uint32_t g_ins_index_cnt = 0u;
static uint32_t g_ins_inv_cnt = 0u;
static uint32_t g_ins_sub_cnt = 0u;
static uint32_t g_ins_cat_cnt = 0u;
static uint32_t g_ins_grp_cnt = 0u;
static uint32_t g_raw_rows_checked = 0u;
static uint32_t g_clk_xavc_rows_checked = 0u;

static void mock_insert_page(void *m, const void *b, const void *e) {
    (void)m;
    g_ins_page_cnt += (uint32_t)(((const uint64_t *)e - (const uint64_t *)b) / 2);
}
static void mock_insert_item(void *m, const void *b, const void *e) {
    (void)m;
    const uint64_t *p = (const uint64_t *)b;
    const uint64_t *end = (const uint64_t *)e;
    while (p < end) {
        uint32_t id = (uint32_t)p[0];
        const uint32_t *rw = (const uint32_t *)(uintptr_t)p[1];
        /* Every registered row MUST have r[28] sanitized to 0x00550029u (S6 fix) */
        assert(rw[28] == 0x00550029u);
        if (id >= 5600u && id <= 5608u) {
            assert(rw[8] == 0xFFFFFFFFu && rw[9] == 0xFFFFFFFFu && rw[14] == 0x3B98u);
            ++g_raw_rows_checked;
        }
        if ((id >= A7IV_CLK_ITEM_IMPORT_S1_BASE && id < A7IV_CLK_ITEM_IMPORT_S1_BASE + 22u) ||
            (id >= A7IV_CLK_ITEM_IMPORT_S2_BASE && id < A7IV_CLK_ITEM_IMPORT_S2_BASE + 22u) ||
            (id >= A7IV_CLK_ITEM_DELETE_BASE && id < A7IV_CLK_ITEM_DELETE_BASE + 49u)) {
            assert(rw[8] == 0xFFFFFFFFu && rw[9] == 0xFFFFFFFFu && rw[14] == 0x3B98u);
            ++g_clk_xavc_rows_checked;
        }
        ++g_ins_item_cnt;
        p += 2;
    }
}
static void mock_insert_parent(void *m, const void *b, const void *e) {
    (void)m;
    g_ins_parent_cnt += (uint32_t)(((const uint32_t *)e - (const uint32_t *)b) / 2);
}
static void mock_insert_raw_ui(void *m, const void *b, const void *e) {
    (void)m;
    g_ins_raw_ui_cnt += (uint32_t)(((const uint32_t *)e - (const uint32_t *)b) / 2);
}
static void mock_insert_ui_raw(void *m, const void *b, const void *e) {
    (void)m;
    g_ins_ui_raw_cnt += (uint32_t)(((const uint32_t *)e - (const uint32_t *)b) / 2);
}
static void mock_insert_index(void *m, const void *b, const void *e) {
    (void)m;
    g_ins_index_cnt += (uint32_t)(((const uint32_t *)e - (const uint32_t *)b) / 2);
}
static void mock_insert_inv(void *m, const void *b, const void *e) {
    (void)m;
    g_ins_inv_cnt += (uint32_t)(((const uint32_t *)e - (const uint32_t *)b) / 2);
}
static void mock_insert_sub(void *m, const void *b, const void *e) {
    (void)m;
    g_ins_sub_cnt += (uint32_t)(((const uint64_t *)e - (const uint64_t *)b) / 2);
}
static void mock_insert_cat(void *m, const void *b, const void *e) {
    (void)m;
    g_ins_cat_cnt += (uint32_t)(((const uint32_t *)e - (const uint32_t *)b) / 2);
}
static void mock_insert_grp(void *m, const void *b, const void *e) {
    (void)m;
    g_ins_grp_cnt += (uint32_t)(((const uint32_t *)e - (const uint32_t *)b) / 2);
}

static uint32_t mock_stock_avail(void) { return 1u; }
static uint32_t mock_stock_get(void) { return 0u; }
static void mock_stock_set(uint32_t v) { (void)v; }
static void mock_stock_confirm(uint32_t v) { (void)v; }

static void emit_trampoline(void *at, void *target) {
    uint32_t *ins = (uint32_t *)at;
    ins[0] = 0x58000050u; /* ldr x16, #8 */
    ins[1] = 0xD61F0200u; /* br  x16 */
    *(uint64_t *)(ins + 2) = (uint64_t)(uintptr_t)target;
    __builtin___clear_cache((char *)at, (char *)at + 16);
}

int main(int argc, char **argv) {
    assert(argc == 4);
    const char *loader_so = argv[1];
    const char *rawrec_so = argv[2];
    const char *clk_so = argv[3];

    /* 1. Verify production liba7iv_loader.so dlopen + unready rejection + retry safety */
    void *lh = dlopen(loader_so, RTLD_NOW | RTLD_LOCAL);
    assert(lh != NULL);
    a7iv_loader_init_fn loader_init = (a7iv_loader_init_fn)dlsym(lh, A7IV_LOADER_ENTRY_SYM);
    assert(loader_init != NULL);
    assert(loader_init(0, NULL) == -1);

    /* Map sparse fake appFw.so image with RWX trampolines & mock templates */
    const size_t map_len = 0x09000000UL;
    uint8_t *base = mmap(NULL, map_len, PROT_READ | PROT_WRITE | PROT_EXEC,
                         MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    assert(base != MAP_FAILED);

    volatile uint32_t *ext_ready = (volatile uint32_t *)(base + A7IV_AP_EXT_STATE_OFFSET);
    a7iv_raw_plugin_bridge_t *bridge = (a7iv_raw_plugin_bridge_t *)(base + A7IV_AP_RAW_BRIDGE_OFFSET);

    /* Before ext_ready == 1, loader must reject and NOT latch g_loader_ran */
    *ext_ready = 0u;
    assert(loader_init((uintptr_t)base, bridge) == -1);
    *ext_ready = 1u;
    /* Retry once ready -> succeeds and populates bridge->magic even with no plugins in /log or /usr/lib */
    assert(loader_init((uintptr_t)base, bridge) == 0);
    assert(bridge->magic == A7IV_AP_RAW_BRIDGE_MAGIC);

    /* Wire Sony insert_* trampolines & populate leaked 0x04007870 XAVC template (S6 repro) */
    emit_trampoline(base + A7IV_SONY_INSERT_PAGE_VA,    (void *)mock_insert_page);
    emit_trampoline(base + A7IV_SONY_INSERT_ITEM_VA,    (void *)mock_insert_item);
    emit_trampoline(base + A7IV_SONY_INSERT_PARENT_VA,  (void *)mock_insert_parent);
    emit_trampoline(base + A7IV_SONY_INSERT_RAW_UI_VA,  (void *)mock_insert_raw_ui);
    emit_trampoline(base + A7IV_SONY_INSERT_UI_RAW_VA,  (void *)mock_insert_ui_raw);
    emit_trampoline(base + A7IV_SONY_INSERT_INDEX_VA,   (void *)mock_insert_index);
    emit_trampoline(base + A7IV_SONY_INSERT_INVERSE_VA, (void *)mock_insert_inv);
    emit_trampoline(base + 0x01CD148CU,                 (void *)mock_insert_sub);
    emit_trampoline(base + 0x01CD16E0U,                 (void *)mock_insert_cat);
    emit_trampoline(base + 0x01CD1B88U,                 (void *)mock_insert_grp);

    uint32_t *xavc_tpl = (uint32_t *)(base + A7IV_SONY_ROW_TPL_XAVC_VA);
    xavc_tpl[8]  = 0x02003A78u;
    xavc_tpl[9]  = 0x02003A79u;
    xavc_tpl[14] = 0x52Cu;
    xavc_tpl[28] = 0x000B0029u; /* dlg_etc051 abort bomb */

    uint64_t (*stock_rows)[16] = (uint64_t (*)[16])(base + A7IV_CLK_STOCK_CL_ROWS_VA);
    static mock_rb_node_t item_nodes[19];
    memset(item_nodes, 0, sizeof(item_nodes));
    for (uint32_t r = 0u; r < 19u; ++r) {
        uint32_t *w = (uint32_t *)stock_rows[r];
        w[0] = w[1] = 2124u + r;
        w[14] = 1680u;
        w[28] = 0x00550029u;
        item_nodes[r].key = 2124u + r;
        item_nodes[r].val = (void *)stock_rows[r];
        if (r > 0u) item_nodes[r - 1u].right = &item_nodes[r];
    }
    *(void **)(base + A7IV_SONY_MAP_ITEMS_VA + 0x10U) = &item_nodes[0];

    uint64_t *stock_page = (uint64_t *)(base + A7IV_CLK_STOCK_CL_PAGE_VA);
    ((uint32_t *)stock_page)[21] = 19u;
    stock_page[11] = (uint64_t)(uintptr_t)stock_rows;
    stock_page[14] = (uint64_t)(uintptr_t)mock_stock_avail;
    stock_page[15] = (uint64_t)(uintptr_t)mock_stock_get;
    stock_page[16] = (uint64_t)(uintptr_t)mock_stock_set;
    stock_page[17] = (uint64_t)(uintptr_t)mock_stock_confirm;
    static mock_rb_node_t page_node;
    memset(&page_node, 0, sizeof(page_node));
    page_node.key = A7IV_CLK_STOCK_CL_RAW_PAGE;
    page_node.val = (void *)stock_page;
    *(void **)(base + A7IV_SONY_MAP_PAGES_VA + 0x10U) = &page_node;

    /* Populate all 20 expected RELRO vtable originals so libclk.so installs atomically */
    const struct { uint32_t slot; uint32_t orig; } relro_tbl[20] = {
        { 0x058B84E0u, 0x022464E0u }, { 0x059A5680u, 0x02246A80u }, { 0x059A50D0u, 0x02218CF8u },
        { 0x059A2010u, 0x021BC104u }, { 0x059A1ED8u, 0x021AF0CCu }, { 0x059A1F40u, 0x021B5ABCu },
        { 0x059A2078u, 0x021BEFA8u }, { 0x059B2BA0u, 0x023E9DD8u }, { 0x059B2C08u, 0x023ECF48u },
        { 0x0584FF98u, 0x018767A8u }, { 0x05850FF0u, 0x0187B95Cu }, { 0x0589E940u, 0x02220D10u },
        { 0x0589EAF0u, 0x0221F7D4u }, { 0x058C31D0u, 0x023B9500u }, { 0x058C3200u, 0x023B957Cu },
        { 0x059B0A98u, 0x023B96A0u }, { 0x059B0AA0u, 0x023B96D8u }, { 0x05998800u, 0x01E8A120u },
        { 0x059CB6B8u, 0x034896A8u }, { 0x054C7EE0u, 0x0287D1DCu },
    };
    for (int i = 0; i < 20; ++i) {
        *(uint64_t *)(base + relro_tbl[i].slot) = (uint64_t)(uintptr_t)(base + relro_tbl[i].orig);
    }

    /* 2. Execute REAL production build/tools/raw_rec/librawrec.so:a7iv_plugin_init() */
    void *rh = dlopen(rawrec_so, RTLD_NOW | RTLD_LOCAL);
    assert(rh != NULL);
    a7iv_plugin_init_fn raw_init = (a7iv_plugin_init_fn)dlsym(rh, A7IV_PLUGIN_ENTRY_SYM);
    assert(raw_init != NULL);
    assert(raw_init((uintptr_t)base, bridge) == 0);
    assert(bridge->on_key != NULL && bridge->on_layout != NULL && bridge->on_set_str != NULL);
    assert(bridge->on_rec_state != NULL && bridge->on_rec_dot != NULL && bridge->on_rec_time != NULL);
    assert(bridge->on_rec_frame_lcd != NULL && bridge->on_rec_frame_evf != NULL);
    assert(bridge->on_power_off != NULL && bridge->on_leaf_caution != NULL);
    /* RAW (2 rows) + SSD (2+1+1+2 = 6 rows) = 8 rows checked and sanitized */
    assert(g_ins_page_cnt == 5u && g_raw_rows_checked == 8u);

    /* 3. Execute REAL production build/tools/clk/libclk.so:a7iv_plugin_init() */
    void *ch = dlopen(clk_so, RTLD_NOW | RTLD_LOCAL);
    assert(ch != NULL);
    a7iv_plugin_init_fn clk_init = (a7iv_plugin_init_fn)dlsym(ch, A7IV_PLUGIN_ENTRY_SYM);
    assert(clk_init != NULL);
    assert(clk_init((uintptr_t)base, bridge) == 0);
    assert(bridge->on_layout_clk != NULL && bridge->on_set_str_clk != NULL && bridge->on_cl_send_ipc != NULL);
    assert(g_ins_page_cnt == 10u && g_ins_sub_cnt == 2u && g_ins_cat_cnt == 7u && g_ins_grp_cnt == 7u);
    /* Import S1 (22) + Import S2 (22) + Delete (49) = 93 XAVC-derived rows S6-sanitized */
    assert(g_clk_xavc_rows_checked == 93u);
    /* All 20 RELRO hooks installed (live pointers replaced) */
    for (int i = 0; i < 20; ++i) {
        assert(*(uint64_t *)(base + relro_tbl[i].slot) != (uint64_t)(uintptr_t)(base + relro_tbl[i].orig));
    }

    printf("OFFICIAL_GLIBC225_PROD_PLUGINS_PASS\n");
    return 0;
}
"""

HARNESS_C = r"""
#define _GNU_SOURCE
#include <assert.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#define A7IV_LOADER_TEST 1
#include "a7iv_loader.c"
#include "a7iv_dev_hotreload.h"

typedef struct {
    uint32_t version;
    int (*get_val)(void);
    void (*shutdown)(void);
} mock_core_ops_t;

typedef struct {
    uint32_t ver;
    uint32_t seen_gen;
    uint32_t *rt_gen_ptr;
} mock_host_t;

static void touch_file(const char *path) {
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    assert(fd >= 0);
    close(fd);
}

static void write_bytes(const char *path, const char *data) {
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0755);
    assert(fd >= 0);
    ssize_t n = write(fd, data, strlen(data));
    assert(n == (ssize_t)strlen(data));
    close(fd);
}

static void copy_file(const char *src, const char *dst) {
    assert(a7iv_dev_copy_atomic(src, dst) == 0);
}

static int g_guard_allow = 1;
static int g_guard_fail_on_second = 0;
static int g_guard_calls = 0;
static int g_quiesce_rc = 0;
static int g_after_reload_calls = 0;

static int test_guard(const void *cur, void *ctx) {
    (void)cur; (void)ctx;
    ++g_guard_calls;
    if (g_guard_fail_on_second && g_guard_calls >= 2) return 0;
    return g_guard_allow;
}

static int test_quiesce(const void *cur, void *ctx) {
    (void)cur; (void)ctx;
    return g_quiesce_rc;
}

static void test_shutdown(const void *ops) {
    const mock_core_ops_t *o = (const mock_core_ops_t *)ops;
    if (o && o->shutdown) o->shutdown();
}

static void test_after_reload(const void *ops, void *ctx, int is_initial) {
    (void)ops; (void)ctx; (void)is_initial;
    ++g_after_reload_calls;
}

static int read_status(const char *path, char *buf, size_t cap) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) return -1;
    ssize_t n = read(fd, buf, cap - 1u);
    close(fd);
    if (n < 0) return -1;
    buf[n] = '\0';
    return (int)n;
}

int main(int argc, char **argv) {
    assert(argc == 2);
    const char *work_dir = argv[1];

    /* Map fake appFw.so sparse address space so base + 0x08F60000 is valid */
    const size_t map_len = 0x09000000UL;
    uint8_t *fake_base = mmap(NULL, map_len, PROT_READ | PROT_WRITE,
                              MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    assert(fake_base != MAP_FAILED);
    volatile uint32_t *ext_ready = (volatile uint32_t *)(fake_base + A7IV_AP_EXT_STATE_OFFSET);
    a7iv_raw_plugin_bridge_t *bridge = (a7iv_raw_plugin_bridge_t *)(fake_base + A7IV_AP_RAW_BRIDGE_OFFSET);

    char dir_log[256], dir_usr[256], p_a[320], p_b[320], src_buf[320];
    snprintf(dir_log, sizeof(dir_log), "%s/log", work_dir);
    snprintf(dir_usr, sizeof(dir_usr), "%s/usr", work_dir);
    mkdir(dir_log, 0755);
    mkdir(dir_usr, 0755);

    /* Case 2a: /usr fallback loads rawrec (0x01) + clk (0x02); unready call MUST NOT latch */
    snprintf(src_buf, sizeof(src_buf), "%s/rawrec_usr.so", work_dir);
    snprintf(p_a, sizeof(p_a), "%s/librawrec.so", dir_usr);
    copy_file(src_buf, p_a);
    snprintf(src_buf, sizeof(src_buf), "%s/clk_usr.so", work_dir);
    snprintf(p_b, sizeof(p_b), "%s/libclk.so", dir_usr);
    copy_file(src_buf, p_b);

    *ext_ready = 0u;
    memset(bridge, 0, sizeof(*bridge));
    a7iv_loader_test_reset(dir_log, dir_usr);
    assert(a7iv_loader_init((uintptr_t)fake_base, bridge) == -1);
    assert(bridge->reserved_u32 == 0u);

    /* Without calling test_reset: retry after ext_ready becomes 1 MUST succeed & set bridge->magic */
    *ext_ready = 1u;
    assert(a7iv_loader_init((uintptr_t)fake_base, bridge) == 0);
    assert(bridge->magic == A7IV_AP_RAW_BRIDGE_MAGIC && bridge->reserved_u32 == 0x03u);

    /* Case 2b: /log override beats /usr (rawrec_log=0x10) */
    snprintf(src_buf, sizeof(src_buf), "%s/rawrec_log.so", work_dir);
    snprintf(p_a, sizeof(p_a), "%s/librawrec.so", dir_log);
    copy_file(src_buf, p_a);
    bridge->reserved_u32 = 0u;
    a7iv_loader_test_reset(dir_log, dir_usr);
    assert(a7iv_loader_init((uintptr_t)fake_base, bridge) == 0);
    assert(bridge->reserved_u32 == 0x12u);

    /* Case 2c: /log broken ELF MUST NOT silently fall back to /usr; clk still loads */
    char dir_log_c[256], dir_log_d[256];
    snprintf(dir_log_c, sizeof(dir_log_c), "%s/log_c", work_dir);
    snprintf(dir_log_d, sizeof(dir_log_d), "%s/log_d", work_dir);
    mkdir(dir_log_c, 0755);
    mkdir(dir_log_d, 0755);
    snprintf(p_a, sizeof(p_a), "%s/librawrec.so", dir_log_c);
    write_bytes(p_a, "NOT_AN_ELF_FILE");
    bridge->reserved_u32 = 0u;
    a7iv_loader_test_reset(dir_log_c, dir_usr);
    assert(a7iv_loader_init((uintptr_t)fake_base, bridge) == 0);
    assert(bridge->reserved_u32 == 0x02u);

    /* Case 2d: /log ELF missing a7iv_plugin_init MUST NOT fall back to /usr */
    snprintf(p_a, sizeof(p_a), "%s/librawrec.so", dir_log_d);
    snprintf(src_buf, sizeof(src_buf), "%s/no_sym.so", work_dir);
    copy_file(src_buf, p_a);
    bridge->reserved_u32 = 0u;
    a7iv_loader_test_reset(dir_log_d, dir_usr);
    assert(a7iv_loader_init((uintptr_t)fake_base, bridge) == 0);
    assert(bridge->reserved_u32 == 0x02u);

    snprintf(p_a, sizeof(p_a), "%s/librawrec.so", dir_log);
    unlink(p_a);

    /* Case 2e: /log/disable_clk skips clk only */
    snprintf(p_a, sizeof(p_a), "%s/disable_clk", dir_log);
    touch_file(p_a);
    bridge->reserved_u32 = 0u;
    a7iv_loader_test_reset(dir_log, dir_usr);
    assert(a7iv_loader_init((uintptr_t)fake_base, bridge) == 0);
    assert(bridge->reserved_u32 == 0x01u);
    unlink(p_a);

    /* Case 2f: /log/disable_plugins skips all */
    snprintf(p_a, sizeof(p_a), "%s/disable_plugins", dir_log);
    touch_file(p_a);
    bridge->reserved_u32 = 0u;
    a7iv_loader_test_reset(dir_log, dir_usr);
    assert(a7iv_loader_init((uintptr_t)fake_base, bridge) == 0);
    assert(bridge->reserved_u32 == 0x00u);
    unlink(p_a);

    /* Case 2g: Subset install (remove librawrec.so from /usr -> bridge->magic still set, clk loads) */
    snprintf(p_a, sizeof(p_a), "%s/librawrec.so", dir_usr);
    unlink(p_a);
    memset(bridge, 0, sizeof(*bridge));
    a7iv_loader_test_reset(dir_log, dir_usr);
    assert(a7iv_loader_init((uintptr_t)fake_base, bridge) == 0);
    assert(bridge->magic == A7IV_AP_RAW_BRIDGE_MAGIC && bridge->reserved_u32 == 0x02u);

    /* 3. Verify a7iv_dev_hotreload.h (native Linux /tmp for inotify reliability under WSL2) */
    char dir_hr[256], core_log[320], status_path[320], trig_path[320];
    snprintf(dir_hr, sizeof(dir_hr), "/tmp/a7iv_hr_%d", (int)getpid());
    mkdir(dir_hr, 0755);
    snprintf(core_log, sizeof(core_log), "%s/libosd_core.so", dir_hr);
    snprintf(status_path, sizeof(status_path), "%s/osd_status", dir_hr);
    snprintf(trig_path, sizeof(trig_path), "%s/osd_reload", dir_hr);

    snprintf(src_buf, sizeof(src_buf), "%s/core_v1.so", work_dir);
    copy_file(src_buf, core_log);

    a7iv_dev_hotreload_t rt;
    mock_host_t host = { 0u, 0u, &rt.reload_gen };
    a7iv_dev_hotreload_cfg_t cfg = {
        .plugin_name           = "osd",
        .core_log_path         = core_log,
        .core_usr_path         = NULL,
        .reload_dir            = dir_hr,
        .reload_file           = "osd_reload",
        .stage_dir             = dir_hr,
        .status_path           = status_path,
        .init_symbol           = "mock_core_init",
        .drain_timeout_ms      = 50u,
        .host_ctx              = &host,
        .pre_reload_guard      = test_guard,
        .quiesce_before_unload = test_quiesce,
        .call_shutdown         = test_shutdown,
        .on_after_reload       = test_after_reload,
    };
    assert(a7iv_dev_init(&rt, &cfg) == 0);
    assert(a7iv_dev_reload(&rt, 1) == 0);
    /* P1-3 fix verification: new_init saw reload_gen == 1 on cold boot */
    assert(host.ver == 1u && host.seen_gen == 1u && rt.reload_gen == 1u && g_after_reload_calls == 1);

    /* 3a: Bad ELF rejected in Stage 1, old core stays live */
    write_bytes(core_log, "CORRUPT_SO");
    assert(a7iv_dev_reload(&rt, 0) == -1);
    {
        const mock_core_ops_t *o = (const mock_core_ops_t *)a7iv_dev_enter(&rt);
        assert(o && o->get_val() == 1);
        a7iv_dev_leave(&rt);
    }

    /* 3b: pre_reload_guard rejects cleanly (before Stage 1) */
    snprintf(src_buf, sizeof(src_buf), "%s/core_v2.so", work_dir);
    copy_file(src_buf, core_log);
    g_guard_allow = 0;
    assert(a7iv_dev_reload(&rt, 0) == -1);
    g_guard_allow = 1;

    /* 3b2: P1-3 TOCTOU verification: guard passes pre-Stage-1, fails post-drain -> restores old ops */
    g_guard_calls = 0;
    g_guard_fail_on_second = 1;
    assert(a7iv_dev_reload(&rt, 0) == -1);
    g_guard_fail_on_second = 0;
    {
        char sbuf[256];
        assert(read_status(status_path, sbuf, sizeof(sbuf)) > 0);
        assert(strstr(sbuf, "guard_rejected_after_drain") != NULL);
        const mock_core_ops_t *o = (const mock_core_ops_t *)a7iv_dev_enter(&rt);
        assert(o && o->get_val() == 1);
        a7iv_dev_leave(&rt);
    }

    /* 3c: inflight drain timeout restores old ops without dlclose */
    const mock_core_ops_t *pinned = (const mock_core_ops_t *)a7iv_dev_enter(&rt);
    assert(pinned != NULL);
    assert(a7iv_dev_reload(&rt, 0) == -1);
    a7iv_dev_leave(&rt);
    {
        char sbuf[256];
        assert(read_status(status_path, sbuf, sizeof(sbuf)) > 0);
        assert(strstr(sbuf, "drain_timeout") != NULL);
        const mock_core_ops_t *o = (const mock_core_ops_t *)a7iv_dev_enter(&rt);
        assert(o && o->get_val() == 1);
        a7iv_dev_leave(&rt);
    }

    /* 3d: quiesce failure aborts swap and restores old ops */
    g_quiesce_rc = -1;
    assert(a7iv_dev_reload(&rt, 0) == -1);
    g_quiesce_rc = 0;

    /* 3e: Watch-first inotify thread consumes pre-existing trigger (v1 -> v2, new_init sees gen=2) */
    touch_file(trig_path);
    assert(a7iv_dev_start_watcher(&rt) == 0);
    for (int i = 0; i < 400 && __atomic_load_n(&host.ver, __ATOMIC_ACQUIRE) != 2u; ++i) usleep(5000);
    assert(host.ver == 2u && host.seen_gen == 2u && rt.reload_gen == 2u);
    {
        char sbuf[256] = {0};
        for (int i = 0; i < 200; ++i) {
            if (read_status(status_path, sbuf, sizeof(sbuf)) > 0 &&
                strstr(sbuf, "state=RELOADED") != NULL && strstr(sbuf, "gen=2") != NULL) {
                break;
            }
            usleep(5000);
        }
        assert(strstr(sbuf, "state=RELOADED") != NULL && strstr(sbuf, "gen=2") != NULL);
    }

    /* 3f: Live inotify trigger reloads v2 -> v3 (new_init sees gen=3) */
    snprintf(src_buf, sizeof(src_buf), "%s/core_v3.so", work_dir);
    copy_file(src_buf, core_log);
    touch_file(trig_path);
    for (int i = 0; i < 400 && __atomic_load_n(&host.ver, __ATOMIC_ACQUIRE) != 3u; ++i) usleep(5000);
    assert(host.ver == 3u && host.seen_gen == 3u && rt.reload_gen == 3u);
    {
        const mock_core_ops_t *o = (const mock_core_ops_t *)a7iv_dev_enter(&rt);
        assert(o && o->get_val() == 3);
        a7iv_dev_leave(&rt);
    }

    unlink(core_log);
    unlink(status_path);
    unlink(trig_path);
    if (rt.stage_path[0]) unlink(rt.stage_path);
    rmdir(dir_hr);

    munmap(fake_base, map_len);
    printf("QEMU_PLUGIN_LOADER_AND_DEV_HOTRELOAD_PASS\n");
    return 0;
}
"""


def run_test(distro: str = DEFAULT_WSL_DISTRO) -> None:
    for so_path, exports, req_needed in (
        (LOADER_SO, {"a7iv_loader_init"}, {"libdl.so.2", "libc.so.6"}),
        (RAWREC_SO, {"a7iv_plugin_init"}, {"libdl.so.2", "libpthread.so.0", "libc.so.6"}),
        (CLK_SO,    {"a7iv_plugin_init"}, {"libdl.so.2", "libpthread.so.0", "libc.so.6"}),
        (AF_SO,     {"a7iv_plugin_init"}, {"libdl.so.2", "libpthread.so.0", "libc.so.6"}),
    ):
        if not so_path.is_file():
            raise FileNotFoundError(f"Build missing production plugin first: {so_path}")
        info = inspect_so(so_path, allowed_exports=exports, required_needed=req_needed)
        print(f"[Gate 1] {so_path.name:<18} OK: {info['bytes']:>6} B, exports={info['exports']}, needed={info['needed']}")

    with tempfile.TemporaryDirectory(prefix="a7iv_loader_test_") as td:
        tmp = Path(td)
        # 1. Official 6.02 ld-2.25.so + GLIBC 2.25 runtime smoke executing REAL production a7iv_plugin_init()
        link_dir = tmp / "glibc225-libs"
        prepare_official_link_libs(link_dir)
        link_dir_arg = to_wsl_path(link_dir) if os.name == "nt" else str(link_dir)
        smoke_c = tmp / "prod_smoke.c"
        smoke_elf = tmp / "prod_smoke"
        smoke_c.write_text(OFFICIAL_GLIBC225_SMOKE_C, encoding="utf-8")
        run_wsl_tool(
            "aarch64-linux-gnu-gcc",
            [
                "-O2", "-std=gnu11", "-U_FORTIFY_SOURCE", "-D_FORTIFY_SOURCE=0",
                "-mno-outline-atomics", "-Wall", "-Wextra", "-Werror",
                "-I", ABI_DIR, "-I", LOADER_INC_DIR,
                "-L", link_dir,
                f"-Wl,-rpath-link={link_dir_arg}",
                "-o", smoke_elf, smoke_c,
                "-Wl,--no-as-needed",
                "-l:libdl.so.2", "-l:libpthread.so.0", "-l:libc.so.6", "-l:ld-linux-aarch64.so.1",
            ],
            distro,
        )
        ld225 = link_dir / "ld-linux-aarch64.so.1"
        assert ld225.is_file(), f"Missing official 6.02 dynamic linker: {ld225}"
        smoke_out = run_wsl_tool(
            "qemu-aarch64",
            [ld225, "--library-path", link_dir, smoke_elf, LOADER_SO, RAWREC_SO, CLK_SO],
            distro,
        )
        print("[Gate 2a / official ld-2.25.so]", smoke_out.strip())
        assert "OFFICIAL_GLIBC225_PROD_PLUGINS_PASS" in smoke_out, smoke_out

        # 2. Loader matrix + a7iv_dev_hotreload.h fault injection harness
        mock_plugin_c = tmp / "mock_plugin.c"
        mock_nosym_c = tmp / "mock_nosym.c"
        mock_core_c = tmp / "mock_core.c"
        harness_c = tmp / "harness.c"
        mock_plugin_c.write_text(MOCK_PLUGIN_C, encoding="utf-8")
        mock_nosym_c.write_text(MOCK_NO_SYM_C, encoding="utf-8")
        mock_core_c.write_text(MOCK_CORE_C, encoding="utf-8")
        harness_c.write_text(HARNESS_C, encoding="utf-8")

        so_flags = ["-O2", "-fPIC", "-shared", "-Wall", "-Wextra", "-Werror", "-I", ABI_DIR, "-I", LOADER_INC_DIR]
        for out_name, tag in [("rawrec_usr.so", "0x01"), ("clk_usr.so", "0x02"), ("rawrec_log.so", "0x10")]:
            run_wsl_tool("aarch64-linux-gnu-gcc", [*so_flags, f"-DMOCK_TAG={tag}", "-o", tmp / out_name, mock_plugin_c], distro)
        run_wsl_tool("aarch64-linux-gnu-gcc", [*so_flags, "-o", tmp / "no_sym.so", mock_nosym_c], distro)
        for ver in (1, 2, 3):
            run_wsl_tool("aarch64-linux-gnu-gcc", [*so_flags, f"-DMOCK_CORE_VER={ver}", "-o", tmp / f"core_v{ver}.so", mock_core_c], distro)

        harness_elf = tmp / "test_loader_harness"
        run_wsl_tool(
            "aarch64-linux-gnu-gcc",
            [
                "-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                "-I", ABI_DIR, "-I", LOADER_INC_DIR, "-I", LOADER_DIR / "src",
                "-o", harness_elf, harness_c, "-ldl", "-lpthread",
            ],
            distro,
        )

        out = run_wsl_tool("qemu-aarch64", ["-L", "/usr/aarch64-linux-gnu", harness_elf, tmp], distro)
        print("[Gate 2b / loader & dev_hotreload]", out.strip())
        assert "QEMU_PLUGIN_LOADER_AND_DEV_HOTRELOAD_PASS" in out, out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--distro", default=DEFAULT_WSL_DISTRO)
    args = parser.parse_args()
    run_test(distro=args.distro)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
