/*
 * ILCE-7M4 Permanent Thin Shell (/log/librawrec.so) for 20 ms Hot-Reloadable Core.
 *
 * Loaded ONCE at boot by appFw.so:
 *   1. Permanently owns RawPluginBridge trampolines and Sony's 7 menu map objects
 *      (RAW Rec 1591/1568 + Setup > USB SSD 4-row menus 1592..1595 / 1569..1572)
 *      so appFw.so NEVER holds dangling pointers across hot reloads.
 *   2. Protects all callbacks with a lock-free SEQ_CST atomic inflight refcount
 *      so UI/Key threads suffer zero mutex contention and zero deadlock risk.
 *   3. Loads /log/librawrec_core.so by copying it to /tmp_wbshd/librawrec_core_<gen>.so
 *      (zero SIGBUS when overwriting over SFTP; bypasses glibc path/inode cache)
 *      and hot-reloads in ~20 ms whenever /tmp_wbshd/raw_rec_reload appears.
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <link.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "rawrec_abi.h"

#define RAW_BRIDGE_MAGIC   A7M4_AP_RAW_BRIDGE_MAGIC
/* NOT 1590: appFw sub_1C10F20 (0x1C10FF8/0x1C11004) returns raw page 1590 as the
 * "unresolved UI menu" sentinel; registering 1590 hijacks every unmapped UI id. */
#define RAW_MENU_PAGE      1591U
#define RAW_MENU_ID        1568U
#define RAW_MENU_ITEM0     5600U
#define RAW_STR_BASE       0x0200FFE0U
#define RAW_RESTR_ENABLED  4230U
#define RAW_RESTR_DISABLED 4234U

#ifndef RAWREC_STATUS_PATH
#define RAWREC_STATUS_PATH "/tmp_wbshd/raw_rec_status"
/* Distinct temp file prevents concurrent truncate/rename collision with running core's STATUS_TMP. */
#define RAWREC_STATUS_TMP  "/tmp_wbshd/raw_rec_shell_status.tmp"
#endif

typedef a7m4_raw_plugin_bridge_t raw_plugin_bridge_t;

static uint64_t g_raw_page_obj[24];
static uint64_t g_raw_row_objs[RAWREC_MENU_ROWS_MAX][16];

/* Permanent Setup > USB 4-row SSD menu objects (registered ONCE at boot) */
static uint64_t g_ssd_page_objs[RAWREC_SSD_MENU_COUNT][24];
static uint64_t g_ssd_en_rows[2][16];
static uint64_t g_ssd_name_rows[1][16];
static uint64_t g_ssd_speed_rows[1][16];
static uint64_t g_ssd_bench_rows[2][16];

static rawrec_host_ctx_t g_host = {
    .abi_version       = RAWREC_ABI_VERSION,
    .reload_gen        = 0U,
    .appfw_base        = 0U,
    .bridge_attached   = 0,
    .raw_page_obj      = g_raw_page_obj,
    .raw_row_objs      = g_raw_row_objs,
    .ssd_page_objs     = g_ssd_page_objs,
    .raw_mode          = 0,
    .slot_measured_mbs = { -1.0, -1.0 },
    .slot_mounted      = { 0, 0 },
    .slot_mount_ns     = { 0ULL, 0ULL },
    .last_raw_num      = { 0U, 0U },
    .cached_mode_key    = 0x0B20U,
    .cached_cap_bytes   = 0U,
    .cached_drives_mask = 0U,
};

static const rawrec_core_ops_t *volatile g_ops = NULL;
static volatile int g_inflight = 0;
static void *g_core_handle = NULL;
static char g_core_stage_path[128] = "";
static int g_shell_started = 0;
static pthread_mutex_t g_reload_mu = PTHREAD_MUTEX_INITIALIZER;

static const char *g_core_src_path      = RAWREC_CORE_PATH;
static const char *g_core_fallback_path = RAWREC_CORE_FALLBACK_PATH;
static const char *g_reload_ctl_path    = RAWREC_RELOAD_PATH;
static const char *g_status_path     = RAWREC_STATUS_PATH;
static const char *g_status_tmp      = RAWREC_STATUS_TMP;
static const char *g_stage_fmt       = RAWREC_STAGE_FMT;

static uint64_t shell_now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static void shell_write_status(const char *fmt, ...) {
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (n <= 0) return;
    if ((size_t)n >= sizeof(buf)) n = (int)(sizeof(buf) - 1U);
    int fd = open(g_status_tmp, O_WRONLY | O_CREAT | O_TRUNC, 0666);
    if (fd < 0) return;
    ssize_t wr = write(fd, buf, (size_t)n);
    (void)wr;
    close(fd);
    rename(g_status_tmp, g_status_path);
}

/* Lock-free ARM64 SEQ_CST Dekker handshake with shell_reload_core() */
static inline const rawrec_core_ops_t *shell_enter_core(void) {
    __atomic_fetch_add(&g_inflight, 1, __ATOMIC_SEQ_CST);
    const rawrec_core_ops_t *ops = __atomic_load_n(&g_ops, __ATOMIC_SEQ_CST);
    if (!ops) {
        __atomic_fetch_sub(&g_inflight, 1, __ATOMIC_RELEASE);
        return NULL;
    }
    return ops;
}

static inline void shell_leave_core(void) {
    __atomic_fetch_sub(&g_inflight, 1, __ATOMIC_RELEASE);
}

/* ---------- Permanent RawPluginBridge Trampolines ---------- */
static uint64_t shell_on_key(int handle, void *ev) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return 0ULL;
    uint64_t rc = ops->on_key ? ops->on_key(handle, ev) : 0ULL;
    shell_leave_core();
    return rc;
}

static void shell_on_layout(uint32_t *d) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return;
    if (ops->on_layout) ops->on_layout(d);
    shell_leave_core();
}

static void shell_on_set_str(void *sprite, uint32_t str_id) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (ops && ops->on_set_str) {
        ops->on_set_str(sprite, str_id);
        shell_leave_core();
        return;
    }
    if (ops) shell_leave_core();
    if (g_host.appfw_base) {
        typedef void (*set_id_fn)(void *, uint32_t);
        set_id_fn set_id = (set_id_fn)(g_host.appfw_base + 0x1716EE0U);
        set_id(sprite, str_id);
    }
}

static void shell_on_rec_state(void *x0, void *x1, void *x2, void *x3, rawrec_ui_upd4_fn orig) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (ops && ops->on_rec_state) {
        ops->on_rec_state(x0, x1, x2, x3, orig);
        shell_leave_core();
        return;
    }
    if (ops) shell_leave_core();
    if (orig) orig(x0, x1, x2, x3);
}

static void shell_on_rec_dot(void *x0, void *x1, void *x2, void *x3, rawrec_ui_upd4_fn orig) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (ops && ops->on_rec_dot) {
        ops->on_rec_dot(x0, x1, x2, x3, orig);
        shell_leave_core();
        return;
    }
    if (ops) shell_leave_core();
    if (orig) orig(x0, x1, x2, x3);
}

static void shell_on_rec_time(void *x0, void *x1, void *x2, void *x3, rawrec_ui_upd4_fn orig) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (ops && ops->on_rec_time) {
        ops->on_rec_time(x0, x1, x2, x3, orig);
        shell_leave_core();
        return;
    }
    if (ops) shell_leave_core();
    if (orig) orig(x0, x1, x2, x3);
}

static void shell_on_rec_frame_lcd(void *presenter, rawrec_ui_upd1_fn orig) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (ops && ops->on_rec_frame_lcd) {
        ops->on_rec_frame_lcd(presenter, orig);
        shell_leave_core();
        return;
    }
    if (ops) shell_leave_core();
    if (orig) orig(presenter);
}

static void shell_on_rec_frame_evf(void *presenter, rawrec_ui_upd1_fn orig) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (ops && ops->on_rec_frame_evf) {
        ops->on_rec_frame_evf(presenter, orig);
        shell_leave_core();
        return;
    }
    if (ops) shell_leave_core();
    if (orig) orig(presenter);
}

static void shell_on_power_off(void) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return;
    if (ops->on_power_off) ops->on_power_off();
    shell_leave_core();
}

/* Silent swallow for our 4 Setup > USB SSD leaves and RAW Rec leaf when non-clickable or disabled
 * (prevents bogus inherited File Format caution popups). */
static uint64_t shell_on_leaf_caution(const void *leaf) {
    if (leaf == (const void *)g_raw_page_obj) return 1ULL;
    for (uint32_t i = 0U; i < RAWREC_SSD_MENU_COUNT; ++i) {
        if (leaf == (const void *)g_ssd_page_objs[i]) return 1ULL;
    }
    return 0ULL;
}

/* ---------- Permanent Sony Menu Trampolines (RAW Rec) ---------- */
static uint32_t shell_menu_available(void) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return 1U;
    uint32_t rc = ops->menu_available ? ops->menu_available() : 1U;
    shell_leave_core();
    return rc;
}

static uint32_t shell_menu_get(void) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return (uint32_t)g_host.raw_mode;
    uint32_t rc = ops->menu_get ? ops->menu_get() : (uint32_t)g_host.raw_mode;
    shell_leave_core();
    return rc;
}

static void shell_menu_stage(uint32_t v) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return;
    if (ops->menu_stage) ops->menu_stage(v);
    shell_leave_core();
}

static void shell_menu_confirm(uint32_t item) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return;
    if (ops->menu_confirm) ops->menu_confirm(item);
    shell_leave_core();
}

static uint32_t shell_menu_screen_749(void) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return 749U;
    uint32_t rc = ops->menu_screen_749 ? ops->menu_screen_749() : 749U;
    shell_leave_core();
    return rc;
}

static uint32_t shell_menu_restr(void) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (ops && ops->menu_restr) {
        uint32_t rc = ops->menu_restr();
        shell_leave_core();
        return rc;
    }
    if (ops) shell_leave_core();
    if (g_host.appfw_base) {
        typedef uint32_t (*restr_fn)(void);
        restr_fn native_restr = (restr_fn)(g_host.appfw_base + 0x1C83604U);
        return native_restr();
    }
    return 0U;
}

/* ---------- Permanent Sony Menu Trampolines (Setup > USB 4 SSD rows) ---------- */
static uint32_t shell_ssd_always_avail(void) { return 1U; }
static uint32_t shell_ssd_zero_get(void) { return 0U; }
static void shell_ssd_noop_stage(uint32_t v) { (void)v; }
static void shell_ssd_noop_confirm(uint32_t item) { (void)item; }

static uint32_t shell_ssd_en_get(void) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return 0U;
    uint32_t rc = ops->ssd_en_get ? ops->ssd_en_get() : 0U;
    shell_leave_core();
    return rc;
}

static void shell_ssd_en_confirm(uint32_t item) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return;
    if (ops->ssd_en_confirm) ops->ssd_en_confirm(item);
    shell_leave_core();
}

static uint32_t shell_ssd_en_restr(void) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return 1U;
    uint32_t rc = ops->ssd_en_restr ? ops->ssd_en_restr() : 0U;
    shell_leave_core();
    return rc;
}

static uint32_t shell_ssd_ro_restr(void) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return 1U;
    uint32_t rc = ops->ssd_ro_restr ? ops->ssd_ro_restr() : 1U;
    shell_leave_core();
    return rc;
}

static void shell_ssd_bench_confirm(uint32_t item) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return;
    if (ops->ssd_bench_confirm) ops->ssd_bench_confirm(item);
    shell_leave_core();
}

static uint32_t shell_ssd_bench_restr(void) {
    const rawrec_core_ops_t *ops = shell_enter_core();
    if (!ops) return 1U;
    uint32_t rc = ops->ssd_bench_restr ? ops->ssd_bench_restr() : 1U;
    shell_leave_core();
    return rc;
}

/* ---------- Core Staging, Loading & Hot Reload ---------- */
static int copy_file_exact(const char *src, const char *dst) {
    int in_fd = open(src, O_RDONLY);
    if (in_fd < 0) return -1;
    unlink(dst);
    int out_fd = open(dst, O_WRONLY | O_CREAT | O_TRUNC, 0755);
    if (out_fd < 0) {
        close(in_fd);
        return -1;
    }
    unsigned char buf[16384];
    int ok = 1;
    for (;;) {
        ssize_t r = read(in_fd, buf, sizeof(buf));
        if (r == 0) break;
        if (r < 0) {
            if (errno == EINTR) continue;
            ok = 0;
            break;
        }
        ssize_t off = 0;
        while (off < r) {
            ssize_t w = write(out_fd, buf + off, (size_t)(r - off));
            if (w < 0) {
                if (errno == EINTR) continue;
                ok = 0;
                break;
            }
            off += w;
        }
        if (!ok) break;
    }
    close(out_fd);
    close(in_fd);
    if (!ok) {
        unlink(dst);
        return -1;
    }
    return 0;
}

static int shell_reload_core_locked(int is_initial) {
    uint64_t t0 = shell_now_ns();
    const rawrec_core_ops_t *cur = __atomic_load_n(&g_ops, __ATOMIC_SEQ_CST);
    __atomic_store_n(&g_ops, NULL, __ATOMIC_SEQ_CST);
    while (__atomic_load_n(&g_inflight, __ATOMIC_SEQ_CST) > 0) {
        struct timespec slp = { 0, 500000L }; /* 0.5 ms */
        nanosleep(&slp, NULL);
    }
    if (cur && cur->is_rec_active && cur->is_rec_active()) {
        __atomic_store_n(&g_ops, cur, __ATOMIC_SEQ_CST);
        shell_write_status("state=ERROR op=reload error=rec_active_cannot_reload gen=%u\n", g_host.reload_gen);
        return -1;
    }

    if (cur && cur->shutdown) {
        cur->shutdown();
    }
    if (g_core_handle) {
        dlclose(g_core_handle);
        g_core_handle = NULL;
    }
    if (g_core_stage_path[0] != '\0') {
        unlink(g_core_stage_path);
        g_core_stage_path[0] = '\0';
    }

    const char *core_src = g_core_src_path;
    if (access(core_src, R_OK) != 0 && g_core_fallback_path && access(g_core_fallback_path, R_OK) == 0) {
        core_src = g_core_fallback_path;
    }
    uint32_t next_gen = g_host.reload_gen + 1U;
    char stage[128];
    snprintf(stage, sizeof(stage), g_stage_fmt, next_gen);
    if (copy_file_exact(core_src, stage) != 0) {
        shell_write_status("state=%s op=reload gen=%u error=core_missing path=%s\n",
                           is_initial ? "SHELL_NO_CORE" : "ERROR", g_host.reload_gen, core_src);
        return -1;
    }

    void *h = dlopen(stage, RTLD_NOW | RTLD_LOCAL);
    if (!h) {
        const char *err = dlerror();
        unlink(stage);
        shell_write_status("state=ERROR op=reload gen=%u error=dlopen_failed detail=%s\n",
                           g_host.reload_gen, err ? err : "unknown");
        return -1;
    }

    rawrec_core_init_fn init_fn = (rawrec_core_init_fn)dlsym(h, "rawrec_core_init");
    if (!init_fn) {
        dlclose(h);
        unlink(stage);
        shell_write_status("state=ERROR op=reload gen=%u error=missing_rawrec_core_init\n", g_host.reload_gen);
        return -1;
    }

    g_host.reload_gen = next_gen;
    const rawrec_core_ops_t *new_ops = init_fn(&g_host);
    if (!new_ops || new_ops->abi_version != RAWREC_ABI_VERSION) {
        if (new_ops && new_ops->shutdown) {
            new_ops->shutdown();
        }
        dlclose(h);
        unlink(stage);
        shell_write_status("state=ERROR op=reload gen=%u error=abi_mismatch got=%u want=%u\n",
                           next_gen, new_ops ? new_ops->abi_version : 0U, RAWREC_ABI_VERSION);
        return -1;
    }

    g_core_handle = h;
    snprintf(g_core_stage_path, sizeof(g_core_stage_path), "%s", stage);
    __atomic_store_n(&g_ops, new_ops, __ATOMIC_SEQ_CST);

    double ms = (double)(shell_now_ns() - t0) * 1e-6;
    if (!is_initial) {
        shell_write_status(
            "state=RELOADED op=reload gen=%u version=%u reload_ms=%.2f pid=%d bridge=%d raw_mode=%d\n",
            g_host.reload_gen, new_ops->core_version, ms, (int)getpid(),
            g_host.bridge_attached, (int)g_host.raw_mode);
    }
    return 0;
}

/* ---------- One-Time appFw.so Bridge & Sony 7-Map Menu Registration ---------- */
typedef void (*sony_insert_fn)(void *, const void *, const void *);

static void shell_init_row_clean(uint64_t row_dst[16], const uint64_t *row_tpl,
                                 uint32_t item_id, uint32_t str_id, uint32_t val,
                                 uint16_t visible_flag, uint16_t restr_id) {
    for (uint32_t i = 0U; i < 16U; ++i) row_dst[i] = row_tpl[i];
    uint32_t *r = (uint32_t *)row_dst;
    r[0] = r[1] = item_id;
    r[2]  = str_id;
    r[3]  = 0xFFFFFFFFU;
    r[4]  = 0xFFFFFFFFU;
    r[8]  = 0xFFFFFFFFU;
    r[9]  = 0xFFFFFFFFU;
    r[13] = val;
    r[14] = 0x3B98U;
    r[16] = 0x3B98U;
    for (uint32_t i = 68U; i < 108U; i += 2U) {
        *(uint16_t *)((unsigned char *)r + i) = visible_flag;
    }
    /* Clear XAVC HS 4K's post-confirm notice dialog ID at +0x72 (0x000B = "Play back XAVC HS 4:2:2 10bit"
     * dlg_etc051 -> aborts on non-34 menu IDs) to Sony's standard no-dialog value 0x0055. */
    r[28] = 0x00550029U;
    *(uint16_t *)((unsigned char *)r + 116U) = restr_id;
}

static void shell_register_menu_7maps(uintptr_t base, uint32_t raw_page, uint32_t ui_id,
                                      uint64_t page_obj[24], uint64_t (*row_objs)[16],
                                      uint32_t row_count) {
    sony_insert_fn insert_page    = (sony_insert_fn)(base + 0x1CD0D90U);
    sony_insert_fn insert_item    = (sony_insert_fn)(base + 0x1CD0FE4U);
    sony_insert_fn insert_parent  = (sony_insert_fn)(base + 0x1CD1934U);
    sony_insert_fn insert_raw_ui  = (sony_insert_fn)(base + 0x1CD253CU);
    sony_insert_fn insert_ui_raw  = (sony_insert_fn)(base + 0x1CD2730U);
    sony_insert_fn insert_index   = (sony_insert_fn)(base + 0x1CD29F8U);
    sony_insert_fn insert_inverse = (sony_insert_fn)(base + 0x1CD2BECU);

    uint64_t rows[2U * 4U];
    uint32_t parents[2U * 4U];
    uint32_t indices[2U * 4U];
    for (uint32_t n = 0U; n < row_count; ++n) {
        uint32_t item_id = ((const uint32_t *)row_objs[n])[0];
        rows[2U * n]      = (uint64_t)item_id;
        rows[2U * n + 1U] = (uint64_t)(uintptr_t)row_objs[n];
        parents[2U * n]      = item_id;
        parents[2U * n + 1U] = ui_id;
        indices[2U * n]      = item_id;
        indices[2U * n + 1U] = item_id;
    }
    uint64_t page_pair[2] = { raw_page, (uint64_t)(uintptr_t)page_obj };
    uint32_t fwd[2] = { raw_page, ui_id };
    uint32_t rev[2] = { ui_id, raw_page };
    insert_page((void *)(base + 0x7614238U), page_pair, page_pair + 2);
    insert_item((void *)(base + 0x7614148U), rows, rows + 2U * row_count);
    insert_parent((void *)(base + 0x7614208U), parents, parents + 2U * row_count);
    insert_raw_ui((void *)(base + 0x7614358U), fwd, fwd + 2);
    insert_ui_raw((void *)(base + 0x7614388U), rev, rev + 2);
    insert_index((void *)(base + 0x76142F8U), indices, indices + 2U * row_count);
    insert_inverse((void *)(base + 0x7614328U), indices, indices + 2U * row_count);
}

static void shell_init_ssd_page_base(uint64_t dst[24], const uint64_t *page_tpl,
                                     const uint32_t *usb_leaf_tpl, uint32_t title_str_id,
                                     uint64_t (*rows_ptr)[16], uint32_t row_count,
                                     uint64_t get_fn, uint64_t confirm_fn,
                                     uint64_t screen_fn, uint64_t restr_fn) {
    for (uint32_t i = 0U; i < 24U; ++i) dst[i] = page_tpl[i];
    uint32_t *p = (uint32_t *)dst;
    /* Copy exact Still/Movie/S&Q/Auto visibility bitmap from stock USB Connection Mode (leaf_1113) */
    for (uint32_t i = 10U; i <= 20U; ++i) p[i] = usb_leaf_tpl[i];
    p[0]  = title_str_id;
    p[3]  = 0xFFFFFFFFU;
    p[6]  = 0x02FF0004U;
    p[7]  = 0x02FF0005U;
    p[8]  = 0x000004CFU; /* 1231: uses screen_fn (749) when non-NULL, else silent non-clickable */
    p[21] = row_count;
    p[24] = 0xFFFFFFFFU;
    p[25] = 0x3B98U;
    p[26] = 0x4E21U;
    p[46] = 0x00004E21U;
    dst[11] = (uint64_t)(uintptr_t)rows_ptr;
    dst[14] = (uint64_t)(uintptr_t)shell_ssd_always_avail;
    dst[15] = get_fn;
    dst[16] = (uint64_t)(uintptr_t)shell_ssd_noop_stage;
    dst[17] = confirm_fn;
    ((unsigned char *)p)[144] = 0U;
    dst[19] = screen_fn;
    dst[20] = 0ULL;
    dst[21] = restr_fn;
    dst[22] = 0ULL;
}

static int shell_dl_find_appfw_cb(struct dl_phdr_info *info, size_t size, void *data) {
    (void)size;
    if (info && info->dlpi_name && strstr(info->dlpi_name, "appFw.so") != NULL) {
        *(uintptr_t *)data = (uintptr_t)info->dlpi_addr;
        return 1;
    }
    return 0;
}

static void shell_attach_appfw_bridge(void) {
    uintptr_t base = 0;
    dl_iterate_phdr(shell_dl_find_appfw_cb, &base);
    if (!base) return;
    if (*(const volatile uint32_t *)(base + 0x8F60000U) != 1U) return;
    g_host.appfw_base = base;

    const uint64_t *page_tpl = (const uint64_t *)(base + 0x594DF48U);
    const uint64_t *row_tpl  = (const uint64_t *)(base + 0x4007870U);
    const uint32_t *usb_leaf_tpl = (const uint32_t *)(base + 0x59112E8U); /* stock leaf_1113 */

    /* 1. Register Movie-mode RAW Rec menu (raw_page=1591, ui_id=1568, items=5600..5602) */
    for (uint32_t i = 0U; i < 24U; ++i) g_raw_page_obj[i] = page_tpl[i];
    for (uint32_t n = 0U; n < RAWREC_MENU_ROWS; ++n) {
        shell_init_row_clean(g_raw_row_objs[n], row_tpl,
                             RAW_MENU_ITEM0 + n, RAW_STR_BASE + 1U + n, n,
                             1U, (n == 0U) ? RAW_RESTR_ENABLED : RAW_RESTR_DISABLED);
    }
    uint32_t *p = (uint32_t *)g_raw_page_obj;
    p[0]  = RAW_STR_BASE;
    p[3]  = 0xFFFFFFFFU;
    p[6]  = 0x02FF0004U;
    p[7]  = 0x02FF0005U;
    p[21] = RAWREC_MENU_ROWS;
    p[24] = 0xFFFFFFFFU;
    p[25] = 0x3B98U;
    p[26] = 0x4E21U;
    g_raw_page_obj[11] = (uint64_t)(uintptr_t)g_raw_row_objs;
    g_raw_page_obj[14] = (uint64_t)(uintptr_t)shell_menu_available;
    g_raw_page_obj[15] = (uint64_t)(uintptr_t)shell_menu_get;
    g_raw_page_obj[16] = (uint64_t)(uintptr_t)shell_menu_stage;
    g_raw_page_obj[17] = (uint64_t)(uintptr_t)shell_menu_confirm;
    ((unsigned char *)p)[144] = 0U;
    g_raw_page_obj[19] = (uint64_t)(uintptr_t)shell_menu_screen_749;
    g_raw_page_obj[20] = 0ULL;
    g_raw_page_obj[21] = (uint64_t)(uintptr_t)shell_menu_restr;
    g_raw_page_obj[22] = 0ULL;
    shell_register_menu_7maps(base, RAW_MENU_PAGE, RAW_MENU_ID,
                              g_raw_page_obj, g_raw_row_objs, RAWREC_MENU_ROWS);

    /* 2. Register Setup > USB 4 SSD menu items (1592..1595 / 1569..1572) */
    /* 2a. SSD External Rec (Off / On) */
    shell_init_row_clean(g_ssd_en_rows[0], row_tpl, RAWREC_SSD_ITEM_EN_OFF, RAWREC_SSD_STR_BASE + 4U, 0U, 1U, RAW_RESTR_ENABLED);
    shell_init_row_clean(g_ssd_en_rows[1], row_tpl, RAWREC_SSD_ITEM_EN_ON,  RAWREC_SSD_STR_BASE + 5U, 1U, 1U, RAW_RESTR_ENABLED);
    shell_init_ssd_page_base(g_ssd_page_objs[0], page_tpl, usb_leaf_tpl, RAWREC_SSD_STR_BASE + 0U,
                             g_ssd_en_rows, 2U,
                             (uint64_t)(uintptr_t)shell_ssd_en_get,
                             (uint64_t)(uintptr_t)shell_ssd_en_confirm,
                             (uint64_t)(uintptr_t)shell_menu_screen_749,
                             (uint64_t)(uintptr_t)shell_ssd_en_restr);
    shell_register_menu_7maps(base, RAWREC_SSD_PAGE_EN, RAWREC_SSD_UI_EN,
                              g_ssd_page_objs[0], g_ssd_en_rows, 2U);

    /* 2b. SSD Name (read-only, silently non-clickable via p[8]=0x4CF + screen_fn=0 + on_leaf_caution) */
    shell_init_row_clean(g_ssd_name_rows[0], row_tpl, RAWREC_SSD_ITEM_NAME, RAWREC_SSD_STR_BASE + 6U, 0U, 1U, RAW_RESTR_ENABLED);
    shell_init_ssd_page_base(g_ssd_page_objs[1], page_tpl, usb_leaf_tpl, RAWREC_SSD_STR_BASE + 1U,
                             g_ssd_name_rows, 1U,
                             (uint64_t)(uintptr_t)shell_ssd_zero_get,
                             (uint64_t)(uintptr_t)shell_ssd_noop_confirm,
                             0ULL,
                             (uint64_t)(uintptr_t)shell_ssd_ro_restr);
    shell_register_menu_7maps(base, RAWREC_SSD_PAGE_NAME, RAWREC_SSD_UI_NAME,
                              g_ssd_page_objs[1], g_ssd_name_rows, 1U);

    /* 2c. USB Link Speed (read-only, silently non-clickable) */
    shell_init_row_clean(g_ssd_speed_rows[0], row_tpl, RAWREC_SSD_ITEM_SPEED, RAWREC_SSD_STR_BASE + 7U, 0U, 1U, RAW_RESTR_ENABLED);
    shell_init_ssd_page_base(g_ssd_page_objs[2], page_tpl, usb_leaf_tpl, RAWREC_SSD_STR_BASE + 2U,
                             g_ssd_speed_rows, 1U,
                             (uint64_t)(uintptr_t)shell_ssd_zero_get,
                             (uint64_t)(uintptr_t)shell_ssd_noop_confirm,
                             0ULL,
                             (uint64_t)(uintptr_t)shell_ssd_ro_restr);
    shell_register_menu_7maps(base, RAWREC_SSD_PAGE_SPEED, RAWREC_SSD_UI_SPEED,
                              g_ssd_page_objs[2], g_ssd_speed_rows, 1U);

    /* 2d. SSD Speed Test (row 0 hidden live status right-col; row 1 visible "Start Speed Test" in Screen 749) */
    shell_init_row_clean(g_ssd_bench_rows[0], row_tpl, RAWREC_SSD_ITEM_BENCH_ST, RAWREC_SSD_STR_BASE + 8U, 0U, 0U, RAW_RESTR_ENABLED);
    shell_init_row_clean(g_ssd_bench_rows[1], row_tpl, RAWREC_SSD_ITEM_BENCH_GO, RAWREC_SSD_STR_BASE + 9U, 1U, 1U, RAW_RESTR_ENABLED);
    shell_init_ssd_page_base(g_ssd_page_objs[3], page_tpl, usb_leaf_tpl, RAWREC_SSD_STR_BASE + 3U,
                             g_ssd_bench_rows, 2U,
                             (uint64_t)(uintptr_t)shell_ssd_zero_get,
                             (uint64_t)(uintptr_t)shell_ssd_bench_confirm,
                             (uint64_t)(uintptr_t)shell_menu_screen_749,
                             (uint64_t)(uintptr_t)shell_ssd_bench_restr);
    shell_register_menu_7maps(base, RAWREC_SSD_PAGE_BENCH, RAWREC_SSD_UI_BENCH,
                              g_ssd_page_objs[3], g_ssd_bench_rows, 2U);

    raw_plugin_bridge_t *bridge = (raw_plugin_bridge_t *)(base + A7M4_AP_RAW_BRIDGE_OFFSET);
    bridge->on_set_str       = shell_on_set_str;
    bridge->on_layout        = shell_on_layout;
    bridge->on_key           = shell_on_key;
    bridge->on_rec_state     = (void (*)(void *, void *, void *, void *, void *))shell_on_rec_state;
    bridge->on_rec_dot       = (void (*)(void *, void *, void *, void *, void *))shell_on_rec_dot;
    bridge->on_rec_time      = (void (*)(void *, void *, void *, void *, void *))shell_on_rec_time;
    bridge->on_rec_frame_lcd = (void (*)(void *, void *))shell_on_rec_frame_lcd;
    bridge->on_rec_frame_evf = (void (*)(void *, void *))shell_on_rec_frame_evf;
    bridge->on_power_off     = shell_on_power_off;
    bridge->usb_ssd_locked   = 0U;
    bridge->on_leaf_caution  = shell_on_leaf_caution;
    __sync_synchronize();
    bridge->magic = RAW_BRIDGE_MAGIC;
    g_host.bridge_attached = 1;
}

static void *shell_supervisor_thread(void *arg) {
    (void)arg;
    struct timespec slp = { 0, 50000000L }; /* 50 ms */
    for (;;) {
        if (access(g_reload_ctl_path, F_OK) == 0) {
            unlink(g_reload_ctl_path);
            pthread_mutex_lock(&g_reload_mu);
            (void)shell_reload_core_locked(0);
            pthread_mutex_unlock(&g_reload_mu);
        }
        nanosleep(&slp, NULL);
    }
    return NULL;
}

#ifndef RAWREC_SHELL_TEST
__attribute__((constructor))
static void rawrec_shell_init(void) {
    if (g_shell_started) return;
    g_shell_started = 1;
    shell_attach_appfw_bridge();

    /* Load core synchronously at boot before returning so UI hooks are active from frame 0 */
    pthread_mutex_lock(&g_reload_mu);
    (void)shell_reload_core_locked(1);
    pthread_mutex_unlock(&g_reload_mu);

    pthread_attr_t attr;
    if (pthread_attr_init(&attr) == 0) {
        pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
        pthread_t tid;
        (void)pthread_create(&tid, &attr, shell_supervisor_thread, NULL);
        pthread_attr_destroy(&attr);
    }
}
#endif
