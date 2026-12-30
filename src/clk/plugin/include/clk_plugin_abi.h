/* Resident Shell (/log/libclk_shell.so) <-> Hot-Reloadable Core (/log/libclk_core.so) ABI.
 *
 * Scheme A (Mirrors stock ManageUserLUT):
 *   1596/1573 (Screen 217): Custom Creative Look
 *   1597/1574 (Screen 727): Manage Creative Look (2 items: Import, Delete)
 *     ├── 1598/1575 (entry leaf) -> opens 1602/1579 (Screen 727: Select Media)
 *     │     ├── 1599/1576 (Screen 749): Slot 1 .clk list
 *     │     └── 1601/1578 (Screen 749): Slot 2 .clk list
 *     └── 1600/1577 (Screen 749): Delete Creative Look
 */
#ifndef A7M4_CLK_PLUGIN_ABI_H
#define A7M4_CLK_PLUGIN_ABI_H

#include <stdint.h>
#include "clk_abi.h"
#include "raw_bridge_abi.h"

#define CLK_PLUGIN_ABI_VERSION  1u

#define CLK_SELECT_ROWS_MAX     (1u + A7M4_CLK_MAX_LOOKS)          /* 48: row0=hidden "--", row1..47=looks */
#define CLK_IMPORT_ROWS_MAX     (3u + A7M4_CLK_MAX_CARD_UI_FILES)  /* 22: row0=hidden, row1=All, row2=Sync, row3..21=files */
#define CLK_DELETE_ROWS_MAX     (2u + A7M4_CLK_MAX_LOOKS)          /* 49: row0=hidden, row1=ClearAll, row2..48=looks */

/* Fixed-address resident dynamic icon slot (owned by libclk_shell.so across hot reloads).
 * NEVER moved in memory while live; created/destroyed strictly on Sony UI thread. */
typedef struct {
    _Alignas(16) uint64_t img_norm[4]; /* 32 B aligned storage for 16 B libra::ImageData */
    _Alignas(16) uint64_t img_sel[4];
    uint32_t res_norm;                 /* 0 = unregistered */
    uint32_t res_sel;                  /* 0 = unregistered */
    uint32_t icon_crc32;               /* Valid CLKI CRC-32 (is_synth=0) or badge hash (is_synth=1) */
    uint8_t  has_norm;
    uint8_t  has_sel;
    uint8_t  is_synth;                 /* 0 = file CLKI chunk, 1 = in-camera synthesized badge */
    uint8_t  pad;
} clk_icon_slot_t;

/* Persistent state owned by libclk_shell.so across hot reloads of libclk_core.so. */
typedef struct {
    uint32_t  abi_version;
    uint32_t  reload_gen;
    uintptr_t appfw_base;
    int       bridge_attached;
    int       relro_hooks_installed;             /* 1 when monolithic plugin owns all 19 RELRO hooks */
    int       dev_mode;                          /* 1 when loaded from /log/libclk_core.so (hot-reload/status enabled) */

    /* Shell-owned permanent Sony menu descriptor objects (never freed across reloads) */
    uint64_t  *select_page_obj;                  /* [24] Screen 217: Custom Creative Look (1596/1573) */
    uint64_t (*select_row_objs)[16];             /* [CLK_SELECT_ROWS_MAX][16] */
    uint64_t  *manage_sub_obj;                   /* [32] Screen 727: Manage Creative Look (1597/1574, 2 children) */
    uint64_t  *import_entry_obj;                 /* [24] Leaf entry inside Manage -> Select Media (1598/1575) */
    uint64_t  *media_sub_obj;                    /* [32] Screen 727: Select Media (1602/1579, Slot 1 & Slot 2) */
    uint64_t  *import_s1_page_obj;               /* [24] Screen 749: Slot 1 .clk list (1599/1576) */
    uint64_t (*import_s1_row_objs)[16];          /* [CLK_IMPORT_ROWS_MAX][16] */
    uint64_t  *import_s2_page_obj;               /* [24] Screen 749: Slot 2 .clk list (1601/1578) */
    uint64_t (*import_s2_row_objs)[16];          /* [CLK_IMPORT_ROWS_MAX][16] */
    uint64_t  *delete_page_obj;                  /* [24] Screen 749: Delete Creative Look (1600/1577) */
    uint64_t (*delete_row_objs)[16];             /* [CLK_DELETE_ROWS_MAX][16] */
    clk_icon_slot_t *icon_slots;                 /* [A7M4_CLK_MAX_LOOKS] Resident dynamic icon pool */
    uint64_t (*merged_cl_rows)[16];              /* [A7M4_CLK_MERGED_ROWS_MAX][16] Stock 498 + .clk mirror rows */

    /* Original stock Creative Look (raw_page=498) callbacks captured before RAM-copy wrap */
    uint32_t (*stock_cl_orig_avail)(void);
    uint32_t (*stock_cl_orig_get)(void);
    void     (*stock_cl_orig_set)(uint32_t val);
    void     (*stock_cl_orig_confirm)(uint32_t item);

    /* ScreenManager* captured from Sony screen controllers (+0x180) on UI thread */
    void     *volatile scr_mgr_cached;

    /* State preserved across 20 ms core hot-reloads */
    volatile uint32_t active_custom;             /* 0=stock Creative Look, 1=custom .clk active */
    volatile uint32_t active_crc32;              /* CRC-32 of active .clk (0 if inactive) */
    volatile uint32_t active_import_slot;        /* Transient slot being browsed in Screen 749 (0=Slot1, 1=Slot2) */
    char              active_name[32];           /* Display name of active .clk */
    char              active_filename[64];       /* Basename inside store_dir */

    /* Configurable paths (defaults set by shell; tests may override) */
    char              store_dir[128];            /* Default: "/cert/clk" */
    char              slot_override[2][128];     /* Optional override mount roots for Slot 1 / Slot 2 */
    char              status_path[128];          /* Default: "/tmp_wbshd/clk_status" */
    char              status_tmp[128];           /* Default: "/tmp_wbshd/clk_status.tmp" */
} clk_host_ctx_t;

typedef struct {
    uint32_t abi_version;
    uint32_t core_version;

    /* RawPluginBridge callbacks */
    void     (*on_layout)(uint32_t *layout_buf);
    void     (*on_set_str)(void *sprite, uint32_t str_id);
    void     (*on_cl_send_ipc)(void *msg, void (*orig)(void *));

    /* Stock Creative Look (498/486) mutual-exclusion & quick-access/Main1 merge wrappers */
    uint32_t (*stock_cl_avail)(void);
    uint32_t (*stock_cl_get)(void);
    void     (*stock_cl_set)(uint32_t val);
    void     (*stock_cl_confirm)(uint32_t item);

    /* Custom Creative Look (1596/1573, Screen 217) callbacks */
    uint32_t (*select_avail)(void);
    uint32_t (*select_get)(void);
    void     (*select_stage)(uint32_t val);
    void     (*select_confirm)(uint32_t item);
    uint32_t (*select_restr)(void);

    /* Manage -> Import Creative Look entry (1598/1575) -> opens Select Media Screen 727 (1602/1579) */
    uint32_t (*import_entry_screen)(void);
    uint32_t (*import_entry_restr)(void);

    /* Select Media -> Slot 1 (1599/1576) & Slot 2 (1601/1578) Screen 749 callbacks (slot = 0 or 1) */
    uint32_t (*import_slot_avail)(uint32_t slot);
    uint32_t (*import_slot_get)(uint32_t slot);
    uint32_t (*import_slot_screen)(uint32_t slot);
    void     (*import_slot_confirm)(uint32_t slot, uint32_t item);
    uint32_t (*import_slot_restr)(uint32_t slot);

    /* Manage -> Delete Creative Look (1600/1577, Screen 749) */
    uint32_t (*delete_avail)(void);
    uint32_t (*delete_get)(void);
    void     (*delete_confirm)(uint32_t item);
    uint32_t (*delete_restr)(void);

    /* Permanent shell-owned RELRO UI & sequence hooks (protected by shell Dekker inflight refcount) */
    uint32_t (*on_scr217_trash)(void *ctrl, void *evt, uint32_t (*orig)(void *, void *));
    uint64_t (*on_scr217_enter)(void *ctrl, void *arg, uint64_t (*orig)(void *, void *));
    uint64_t (*on_scr726_enter)(void *ctrl, void *arg, uint64_t (*orig)(void *, void *));
    uint64_t (*on_fn12_enter)(void *ctrl, void *arg, uint64_t (*orig)(void *, void *));
    uint64_t (*on_fn_belt_enter)(void *ctrl, void *arg, uint64_t (*orig)(void *, void *));
    uint64_t (*on_fn_port_enter)(void *ctrl, void *arg, uint64_t (*orig)(void *, void *));
    uint32_t (*on_scr749_enter)(void *ctrl, void *evt, uint32_t (*orig)(void *, void *));
    uint32_t (*on_scr749_touch)(void *ctrl, void *evt, uint32_t (*orig)(void *, void *));
    uint32_t (*on_scr0007_enter)(void *ctrl, void *evt, uint32_t (*orig)(void *, void *));
    uint32_t (*on_scr0007_back)(void *ctrl, void *evt, uint32_t (*orig)(void *, void *));
    void     (*on_scr0007_dtor0)(void *ctrl, void (*orig)(void *));
    void     (*on_scr0007_dtor1)(void *ctrl, void (*orig)(void *));
    void     (*on_scr0007_view_update)(void *view, void (*orig)(void *));
    uint64_t (*on_seq_trans_run)(void *self, uint64_t (*orig)(void *));
    uint64_t (*on_cl_prop_commit)(uint64_t (*orig)(void));

    /* Clean shutdown before dlclose */
    void     (*shutdown)(void);

    /* Appended RELRO hooks (append-only to preserve v1 struct field offsets) */
    uint64_t (*on_fn_lv12_enter)(void *ctrl, void *arg, uint64_t (*orig)(void *, void *));
    uint64_t (*on_fn_fv_belt_enter)(void *ctrl, void *arg, uint64_t (*orig)(void *, void *));
    uint64_t (*on_fn_port12_enter)(void *ctrl, void *arg, uint64_t (*orig)(void *, void *));
    uint64_t (*on_view_cl_update)(void *view, uint64_t (*orig)(void *));
    uint64_t (*on_view_fn_item_update)(void *view, uint64_t (*orig)(void *));
} clk_core_ops_t;

typedef const clk_core_ops_t *(*clk_core_init_fn)(clk_host_ctx_t *host);

#endif /* A7M4_CLK_PLUGIN_ABI_H */
