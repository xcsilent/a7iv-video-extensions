#ifndef RAW_REC_ABI_H
#define RAW_REC_ABI_H

#include <stddef.h>
#include <stdint.h>
#include "raw_bridge_abi.h"

#ifndef RAWREC_ENABLE_RAW16
#define RAWREC_ENABLE_RAW16 0
#endif
/* Encode RAW16 menu-row layout into ABI version so shell/core mismatch is rejected cleanly. */
#define RAWREC_ABI_VERSION  (4U | ((RAWREC_ENABLE_RAW16 ? 1U : 0U) << 8))
#define RAWREC_MENU_ROWS_MAX 3U
#if RAWREC_ENABLE_RAW16
#define RAWREC_MENU_ROWS    3U
#else
#define RAWREC_MENU_ROWS    2U
#endif
#define RAWREC_CORE_PATH          "/log/librawrec_core.so"
#define RAWREC_CORE_FALLBACK_PATH "/usr/lib/librawrec_core.so"
#define RAWREC_RELOAD_PATH        "/tmp_wbshd/raw_rec_reload"
#define RAWREC_STAGE_FMT          "/tmp_wbshd/librawrec_core_%u.so"

/* Setup > USB 4-row SSD menu IDs (allocated above RAW Rec 1591/1568/5600..5602) */
#define RAWREC_SSD_MENU_COUNT     4U
#define RAWREC_SSD_PAGE_EN        1592U
#define RAWREC_SSD_PAGE_NAME      1593U
#define RAWREC_SSD_PAGE_SPEED     1594U
#define RAWREC_SSD_PAGE_BENCH     1595U
#define RAWREC_SSD_UI_EN          1569U
#define RAWREC_SSD_UI_NAME        1570U
#define RAWREC_SSD_UI_SPEED       1571U
#define RAWREC_SSD_UI_BENCH       1572U
#define RAWREC_SSD_ITEM_EN_OFF    5603U
#define RAWREC_SSD_ITEM_EN_ON     5604U
#define RAWREC_SSD_ITEM_NAME      5605U
#define RAWREC_SSD_ITEM_SPEED     5606U
#define RAWREC_SSD_ITEM_BENCH_ST  5607U
#define RAWREC_SSD_ITEM_BENCH_GO  5608U

#define RAWREC_SSD_STR_BASE       0x0200FFD0U

typedef void (*rawrec_ui_upd4_fn)(void *, void *, void *, void *);
typedef void (*rawrec_ui_upd1_fn)(void *);

/* Permanent state owned by the thin shell (/log/librawrec.so).
 * Lives for the entire appFw.so lifetime and preserves menu objects & session
 * state across 20 ms dlclose/dlopen hot reloads of /log/librawrec_core.so. */
typedef struct {
    uint32_t  abi_version;
    uint32_t  reload_gen;
    uintptr_t appfw_base;
    int       bridge_attached;

    /* Permanent menu structures registered ONCE at boot into Sony's 7 std::maps */
    uint64_t *raw_page_obj;         /* uint64_t[24] */
    uint64_t (*raw_row_objs)[16];   /* uint64_t[RAWREC_MENU_ROWS_MAX][16] */
    uint64_t (*ssd_page_objs)[24];  /* uint64_t[RAWREC_SSD_MENU_COUNT][24] */

    /* Session state preserved across hot reloads */
    volatile int raw_mode;          /* 0=Off, 1=RAW6, [2=RAW16 if RAWREC_ENABLE_RAW16] */
    double   slot_measured_mbs[2];
    int      slot_mounted[2];
    uint64_t slot_mount_ns[2];
    uint32_t last_raw_num[2];
    uint32_t cached_mode_key;
    uint32_t cached_cap_bytes;
    uint32_t cached_drives_mask;
} rawrec_host_ctx_t;

/* Dispatch table returned by librawrec_core.so:rawrec_core_init(host). */
typedef struct {
    uint32_t abi_version;
    uint32_t core_version;

    /* Lifecycle */
    int  (*is_rec_active)(void);
    void (*shutdown)(void);

    /* RawPluginBridge callbacks (invoked under lock-free inflight refcount guard) */
    uint64_t (*on_key)(int handle, void *ev);
    void (*on_layout)(uint32_t *layout_buf);
    void (*on_set_str)(void *sprite, uint32_t str_id);
    void (*on_rec_state)(void *x0, void *x1, void *x2, void *x3, rawrec_ui_upd4_fn orig);
    void (*on_rec_dot)(void *x0, void *x1, void *x2, void *x3, rawrec_ui_upd4_fn orig);
    void (*on_rec_time)(void *x0, void *x1, void *x2, void *x3, rawrec_ui_upd4_fn orig);
    void (*on_rec_frame_lcd)(void *presenter, rawrec_ui_upd1_fn orig);
    void (*on_rec_frame_evf)(void *presenter, rawrec_ui_upd1_fn orig);
    void (*on_power_off)(void);

    /* Sony RAW Rec Menu callbacks */
    uint32_t (*menu_available)(void);
    uint32_t (*menu_get)(void);
    void     (*menu_stage)(uint32_t v);
    void     (*menu_confirm)(uint32_t item);
    uint32_t (*menu_screen_749)(void);
    uint32_t (*menu_restr)(void);

    /* Sony Setup > USB 4-row SSD Menu callbacks */
    uint32_t (*ssd_en_get)(void);
    void     (*ssd_en_confirm)(uint32_t item);
    uint32_t (*ssd_en_restr)(void);
    uint32_t (*ssd_ro_restr)(void);
    void     (*ssd_bench_confirm)(uint32_t item);
    uint32_t (*ssd_bench_restr)(void);
} rawrec_core_ops_t;

typedef const rawrec_core_ops_t *(*rawrec_core_init_fn)(rawrec_host_ctx_t *host);

#endif /* RAW_REC_ABI_H */
