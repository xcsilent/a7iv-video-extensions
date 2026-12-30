/*
 * ILCE-7M4 Monolithic Custom Creative Look Plugin (/usr/lib/libclk.so or /log/libclk.so).
 *
 * Loaded once at boot by liba7iv_loader.so via a7iv_plugin_init(appfw_base, bridge).
 * Scheme A (Mirrors stock ManageUserLUT with zero persistent media-slot row):
 *   - Pure C11, linked strictly against libc / libpthread / libdl (GLIBC <= 2.25).
 *   - Internal library at /cert/clk/ (47 looks <= 94 KB); zero auto-scanning of SD/CFA cards.
 *   - Native Sony UI integration:
 *       1573 (Screen 217): Custom Creative Look (translucent preview + 8-slider ST slot 0 backup/restore; FL2/FL3 free)
 *       1574 (Screen 727): Manage Creative Look (only 2 items, matching ManageUserLUT)
 *         ├── 1575 (entry leaf) -> transitions Screen 727 to Select Media (1579)
 *         │     ├── 1576 (Screen 749): Slot 1 .clk list (Import All / Sync / single file)
 *         │     └── 1578 (Screen 749): Slot 2 .clk list (Import All / Sync / single file)
 *         └── 1577 (Screen 749): Delete Creative Look (/cert/clk .clk)
 *   - Card access uses Sony's native libInfraFsys.so (PrFILE2) via RTLD_NOLOAD (zero DT_NEEDED).
 *   - Strict mutual exclusion with stock Creative Look (486) and automatic grey-out sync with
 *     stock restriction 0x01C636C4 (Movie Log Shooting / S-Log3 / Picture Profile).
 */

#define _GNU_SOURCE
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include "clk_plugin_abi.h"
#include "lut_uipc_abi.h"
#include "a7iv_plugin_abi.h"
#include "a7iv_sony_menu.h"

#define CLK_PLUGIN_VERSION          1u
#define CLK_CORE_VERSION            CLK_PLUGIN_VERSION
#define CLK_RESTR_ENABLED           4230u
#define CLK_STATE_MAGIC             0x534B4C43u /* "CLKS" */
#define CLK_STATE_VERSION           1u
#define CLK_SLIDERS_MAGIC           0x534C4B43u /* "CKLS" */
#define CLK_SLIDERS_VERSION         1u
#define CLK_STOCK_CL_ST_VAL         0u          /* MapSelToLookIdx(0) -> ST slot 0 (backed up & restored) */
#define CLK_STOCK_CL_OFF_VAL        16u         /* row[18] in 0x03FDE270 = "OFF" (0x0200A0D7) */
#define CLK_STOCK_CL_FL2_VAL        17u         /* Legacy/stock FL2 (never written by Creative Look+) */
#define CLK_STOCK_CL_GLOBAL_VA      0x07FEEA70u /* g_creative_style_plus (sub_28F7680) */
#define CLK_STOCK_FL2_COL19_VA      0x03FDE5DAu /* g_CreativeLook_OptionTable row 6 (FL2) col19 u16 */
#define CLK_SLIDER_VAL_ARR_VA       0x0802D750u /* 8 slider val_arr[18] bases, stride 0x1F8 */
#define CLK_SLIDER_DESC_ARR_VA      0x0802D798u /* 8 slider desc_arr[18] bases, stride 0x1F8 (+0x10 = default_val) */
#define CLK_SLIDER_VAL_STRIDE       0x1F8u
#define CLK_MODEL_API_CTOR_VA       0x0258271Cu /* ModelApi context ctor */
#define CLK_MODEL_API_DTOR_VA       0x0258272Cu /* ModelApi context dtor */
#define CLK_MODEL_API_SET_CL_VA     0x025D643Cu /* ap_ModelApi_SetCreativeStylePlus(ctx, val) */
#define CLK_MODEL_API_SET_SLIDER_VA 0x0267BC68u /* 8 slider setters, uniform stride 0x1E4 */
#define CLK_MODEL_API_SLIDER_STRIDE 0x1E4u
#define CLK_SCR217_TRASH_SLOT_VA    0x058B84E0u /* scr7036_0029_controller Trash/? handler slot */
#define CLK_SCR217_TRASH_ORIG_VA    0x022464E0u /* stock In-Camera Guide (0x203) handler */
#define CLK_SCR217_ENTER_SLOT_VA    0x059A5680u /* scr7036_0029_controller::on_enter vtable slot */
#define CLK_SCR217_ENTER_ORIG_VA    0x02246A80u /* scr7036_0029_controller::on_enter */
#define CLK_SCR726_ENTER_SLOT_VA    0x059A50D0u /* scr7001_1003_controller::on_enter vtable slot */
#define CLK_SCR726_ENTER_ORIG_VA    0x02218CF8u /* scr7001_1003_controller::on_enter */
#define CLK_FN12_ENTER_SLOT_VA      0x059A2010u /* scr0135_0102_controller::on_enter vtable slot (For-Viewfinder Fn 12-tile) */
#define CLK_FN12_ENTER_ORIG_VA      0x021BC104u /* scr0135_0102_controller::on_enter */
#define CLK_FN_LV12_ENTER_SLOT_VA   0x059A1ED8u /* scr0135_0001_controller::on_enter vtable slot (LiveView Fn 12-tile, sid=194) */
#define CLK_FN_LV12_ENTER_ORIG_VA   0x021AF0CCu /* scr0135_0001_controller::on_enter */
#define CLK_FN_BELT_ENTER_SLOT_VA   0x059A1F40u /* scr0135_0002_controller::on_enter vtable slot (LiveView Fn SubBelt) */
#define CLK_FN_BELT_ENTER_ORIG_VA   0x021B5ABCu /* scr0135_0002_controller::on_enter */
#define CLK_FN_FV_BELT_ENTER_SLOT   0x059A2078u /* scr0135_0104_controller::on_enter vtable slot (For-Viewfinder Fn SubBelt) */
#define CLK_FN_FV_BELT_ENTER_ORIG   0x021BEFA8u /* scr0135_0104_controller::on_enter */
#define CLK_FN_PORT12_ENTER_SLOT_VA 0x059B2BA0u /* scr7273_0001_controller::on_enter vtable slot (Portrait/Movie Fn 12-tile, sid=202) */
#define CLK_FN_PORT12_ENTER_ORIG_VA 0x023E9DD8u /* scr7273_0001_controller::on_enter */
#define CLK_FN_PORT_ENTER_SLOT_VA   0x059B2C08u /* scr7273_0002_controller::on_enter vtable slot (portrait/video Fn SubBelt) */
#define CLK_FN_PORT_ENTER_ORIG_VA   0x023ECF48u /* scr7273_0002_controller::on_enter */
#define CLK_VIEW_CL_UPDATE_SLOT_VA  0x0584FF98u /* view_creative_look::update vtable slot (+0x160) */
#define CLK_VIEW_CL_UPDATE_ORIG_VA  0x018767A8u /* view_creative_look::update (For-Viewfinder / LiveView / EVF HUD) */
#define CLK_VIEW_FN_ITEM_SLOT_VA    0x05850FF0u /* view_fn_menu_item::update vtable slot (+0x150) */
#define CLK_VIEW_FN_ITEM_ORIG_VA    0x0187B95Cu /* view_fn_menu_item::update (For-Viewfinder / LiveView / Portrait Fn 12-tile) */
#define CLK_VIEW_IMAGE_UPDATE_VA    0x01887460u /* view_icon::update (child icon widget at view_creative_look + 544) */
#define CLK_SPRITE_SET_IMG_OFF_VA   0x01716980u /* ux::gfxeng::Sprite::setRectImageOffset(u16, float, float) */
#define CLK_SPRITE_SET_RECT_SZ_VA   0x017183A0u /* ux::gfxeng::Sprite::setRectSize(u16, float, float, float, float, bool) */
#define CLK_SCR217_SID              217u        /* Screen 217 ID (Custom Creative Look) */
#define CLK_SCR217_CLOSE_VA         0x022462D0u /* scr7036_0029_controller close screen */
#define CLK_SEQ_TRANS_RUN_SLOT_VA    0x059CB6B8u /* sequence_mode_transition::run (Bulk4063) slot */
#define CLK_SEQ_TRANS_RUN_ORIG_VA    0x034896A8u /* ap_SequenceTransition_Run */
#define CLK_SEQ_TRANS_MODE_OFF       63340u      /* *((u32*)self + 15835): target system_mode (0=Off,1=Boot,2=Still,3=Movie,4..6=Play) */
#define CLK_SEQ_TRANS_SUBMODE_OFF    63348u      /* *((u32*)self + 15837): target system_mode_option (0=Normal Rec/Play) */
#define CLK_SEQ_TRANS_CL_OFF         64756u      /* *((u32*)self + 16189): snapshot of g_creative_style_plus */
#define CLK_PRMID1680_COMMIT_SLOT_VA 0x054C7EE0u /* off_54B43E0[6*1680+0]: called by sub_256D4EC(1680) on ALL CL writes */
#define CLK_PRMID1680_COMMIT_ORIG_VA 0x0287D1DCu /* sub_287D1DC(): returns 1 */
#define CLK_PRMID_873_WAIT_PON_VA    0x07FE6158u /* PRMID 873: is_waiting_power_on_completed (u8: 1 inside SCR0039_BOOT) */
#define CLK_SCR749_ENTER_SLOT_VA    0x0589E940u /* scr7001_1005_controller primary ENTER/confirm slot */
#define CLK_SCR749_ENTER_ORIG_VA    0x02220D10u
#define CLK_SCR749_TOUCH_SLOT_VA    0x0589EAF0u /* scr7001_1005_controller secondary confirm/touch slot */
#define CLK_SCR749_TOUCH_ORIG_VA    0x0221F7D4u
#define CLK_SCR_OPEN_HELPER_VA      0x023B4AFCu /* open_screen(ctrl, &sid, &none, &none) */
#define CLK_SCR7246_0007_SID        0x00000176u /* scr7246_0007 (sid=374) Manage User LUT delete confirm */
#define CLK_SCR_NONE_SID            0x000004CFu /* 1231 = none */
#define CLK_SCR7246_0007_ENTER_SLOT 0x058C31D0u /* scr7246_0007 ENTER handler slot */
#define CLK_SCR7246_0007_ENTER_ORIG 0x023B9500u
#define CLK_SCR7246_0007_BACK_SLOT  0x058C3200u /* scr7246_0007 BACK/MENU handler slot */
#define CLK_SCR7246_0007_BACK_ORIG  0x023B957Cu
#define CLK_SCR7246_0007_DTOR0_SLOT 0x059B0A98u /* scr7246_0007 base destructor slot */
#define CLK_SCR7246_0007_DTOR0_ORIG 0x023B96A0u
#define CLK_SCR7246_0007_DTOR1_SLOT 0x059B0AA0u /* scr7246_0007 deleting destructor slot */
#define CLK_SCR7246_0007_DTOR1_ORIG 0x023B96D8u
#define CLK_SCR7246_0007_VIEW_SLOT  0x05998800u /* scr7246_0007 view on_update slot */
#define CLK_SCR7246_0007_VIEW_ORIG  0x01E8A120u
#define CLK_SCR7246_0007_CLOSE_VA   0x023B94E8u /* scr7246_0007 close screen */
#define CLK_GET_FOCUS_ID_VA         0x01B302F8u /* focus_mgr(+0x1A0) -> focused btn ID (6=Cancel, 7=OK) */
#define CLK_VIEW_GET_WIDGET_VA      0x01B3DA74u /* view_string *get_widget(void **elem_ptr) */
#define CLK_WIDGET_STR_RESET_VA     0x01856B5Cu /* reset_str(widget + 0x58) */
#define CLK_MODEL_LOCK_VA           0x02EE71E8u
#define CLK_MODEL_UNLOCK_VA         0x02EE6EC4u
#define CLK_PROP946_GET_VA          0x028F18F0u /* PRM 946: active menu_id in Screen 749 */
#define CLK_PROP951_GET_VA          0x028F19B8u /* PRM 951: focused item_id in Screen 217/749 */

/* Native dynamic icon PLTs in official v6.02 appFw.so (verified in ap_ext_menu.c) */
#define CLK_IMGDATA_CTOR_VA         0x01715380u /* libra::ImageData::ImageData() */
#define CLK_IMGDATA_DTOR_VA         0x01715BC0u /* libra::ImageData::~ImageData() */
#define CLK_CREATE_IMG_PARAM_VA     0x017172B0u /* libra::CreateImageParam::CreateImageParam(u16,u16,int) */
#define CLK_RESMGR_CREATE_IMG_VA    0x01715FD0u /* ux::resmgr::ResourceManager::createImage(param*, img*) */
#define CLK_IMGDATA_SYS_GET_VA      0x01714DD0u /* libra::ImageData::sys_getImageData() */
#define CLK_GFXIMG_GET_INT_VA       0x01715510u /* ux::core::GraphicsImage::sys_getInternalObject(void*) */
#define CLK_BMP_WRITE_LOCK_VA       0x01717830u /* BMP_WriteLockBits(bmp, -1, &pixels) */
#define CLK_BMP_WRITE_UNLOCK_VA     0x01716D20u /* BMP_WriteUnlockBits(bmp) */
#define CLK_IMGDATA_GET_RESID_VA    0x01716900u /* libra::ImageData::getResID() const */

typedef uint32_t (*fsys_get_mount_drives_fn)(void);
typedef int      (*fsys_find_first_fn)(const char *pattern, uint8_t attr_mask, void *find_buf);
typedef int      (*fsys_find_next_fn)(void *find_buf);
typedef int      (*fsys_open_fn)(const char *path, uint64_t *fd_out, int flags);
typedef int32_t  (*fsys_read_fn)(uint64_t fd, void *buf, uint32_t size);
typedef int      (*fsys_close_fn)(uint64_t fd);

typedef struct {
    void                     *dl_fsys;
    void                     *dl_mpr;
    fsys_get_mount_drives_fn  get_drives;
    fsys_find_first_fn        find_first;
    fsys_find_next_fn         find_next;
    fsys_open_fn              open_fn;
    fsys_read_fn              read_fn;
    fsys_close_fn             close_fn;
    const void               *mpr_msidconv;
    int                       fsys_ok;
} clk_fsys_api_t;

typedef struct {
    char     filename[64];
    char     name[32];
    char     full_path[256]; /* Either POSIX path or PrFILE2 "A:/PRIVATE/SONY/PRO/CLK/foo.clk" */
    uint32_t crc32;
    uint32_t file_size;      /* 2560 (v1) or 3872 (with CLKI chunk) */
    uint32_t icon_crc32;     /* Valid CLKI CRC-32 when has_icon == 1; 0 otherwise */
    uint16_t flags;
    uint8_t  has_icon;       /* 1 = valid CLKI chunk present, 0 = fallback to stock ST */
    uint8_t  via_fsys;       /* 0 = POSIX /cert/clk or override dir, 1 = Sony libInfraFsys.so */
} clk_entry_t;

typedef struct {
    clk_entry_t files[A7M4_CLK_MAX_LOOKS];
    uint32_t    count;
    int         mounted;
    char        status[48];
} clk_slot_scan_t;

typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t active;
    uint32_t crc32;
    uint32_t saved_stock_valid;
    uint32_t saved_stock_look;
    char     filename[64];
    int8_t   saved_st_sliders[A7M4_CLK_SLIDER_COUNT];
} clk_state_disk_t;

typedef struct {
    uint32_t crc32;
    int8_t   sliders[A7M4_CLK_SLIDER_COUNT];
    uint8_t  valid;
    uint8_t  pad[3];
} clk_slider_override_t;

typedef struct {
    uint32_t              magic;
    uint32_t              version;
    uint32_t              count;
    uint32_t              reserved;
    clk_slider_override_t entries[A7M4_CLK_MAX_LOOKS];
} clk_sliders_disk_t;

static clk_host_ctx_t *g_host = NULL;
static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static clk_fsys_api_t  g_fsys;

static clk_entry_t g_store[A7M4_CLK_MAX_LOOKS];
static uint32_t    g_store_count = 0u;
static int         g_active_idx  = -1;
static a7m4_clk_recipe_v1_t g_active_recipe;
static int         g_active_recipe_loaded = 0;

static clk_slider_override_t g_slider_overrides[A7M4_CLK_MAX_LOOKS];
static uint32_t              g_slider_override_count = 0u;

static int         g_saved_stock_valid = 0;
static uint32_t    g_saved_stock_look  = CLK_STOCK_CL_ST_VAL;
static int8_t      g_saved_st_sliders[A7M4_CLK_SLIDER_COUNT] = { 0, 0, 0, 0, 0, 4, 3, 0 };
static int         g_saved_st_defaults_valid = 0;
static int8_t      g_saved_st_defaults[A7M4_CLK_SLIDER_COUNT] = { 0, 0, 0, 0, 0, 4, 3, 0 };

static uint32_t    g_cp_pushed_active = 0u;
static uint32_t    g_cp_pushed_crc32  = 0u;
static uint32_t    g_cp_tx_count      = 0u;
static int32_t     g_cp_last_err      = 0;
static int         g_cold_boot_init   = 0;
static int         g_boot_sync_pending = 0;      /* Cold-boot only: suppresses NVRAM-init PRMID 1680 commits until first sync */
static int         g_cp_resync_pending = 0;      /* Runtime UIPC retry only: NEVER suppresses PRMID 1680 external-exit detection */
static int         g_stale_fl2_healed  = 0;
static int         g_desc_defaults_synced = 0;
static int         g_clk_self_writing  = 0;
static int         g_ext_cl_write_pending = 0;
static int         g_close_scr217_pending = 0;
static int         g_icons_dirty          = 1;
static int         g_merged_last_show     = -1;
static uint32_t    g_merged_last_count    = 0xFFFFFFFFu;
static int         g_scr217_from_reg_menu = 0;   /* Latched on fresh Screen 217 entry (preserved across 217->218->217) */
static int         g_in_scr726_enter      = 0;   /* Active during scr7001_1003_on_enter before active slot settles */
static int         g_in_scr217_enter      = 0;   /* Active during scr7036_0029_on_enter while top_sid is transiently 1231 */
static pthread_t   g_ui_tid;                     /* Sony UI thread ID recorded on first UI callback */
static int         g_ui_tid_valid         = 0;   /* 1 once g_ui_tid is published (acquire/release) */
static uint64_t    g_icon_neg_keys[A7M4_CLK_MAX_LOOKS];
static uint32_t    g_icon_neg_count       = 0u;
static uint8_t     g_synth_mask2x[A7M4_CLK_ICON_H * 2u * A7M4_CLK_ICON_W * 2u];

typedef enum {
    CLK_DEL_MODE_NONE     = 0,
    CLK_DEL_MODE_ONE_217  = 1,
    CLK_DEL_MODE_ONE_749  = 2,
    CLK_DEL_MODE_ALL_749  = 3,
    CLK_DEL_MODE_SYNC_749 = 4,
} clk_del_mode_t;

static clk_slot_scan_t g_slot_scan[2];
static uint64_t        g_scr217_trash_orig = 0u;
static int             g_scr217_trash_hooked = 0;
static uint64_t        g_scr217_enter_orig = 0u;
static int             g_scr217_enter_hooked = 0;
static uint64_t        g_scr726_enter_orig = 0u;
static int             g_scr726_enter_hooked = 0;
static uint64_t        g_fn12_enter_orig = 0u;
static int             g_fn12_enter_hooked = 0;
static uint64_t        g_fn_lv12_enter_orig = 0u;
static int             g_fn_lv12_enter_hooked = 0;
static uint64_t        g_fn_belt_enter_orig = 0u;
static int             g_fn_belt_enter_hooked = 0;
static uint64_t        g_fn_fv_belt_enter_orig = 0u;
static int             g_fn_fv_belt_enter_hooked = 0;
static uint64_t        g_fn_port12_enter_orig = 0u;
static int             g_fn_port12_enter_hooked = 0;
static uint64_t        g_fn_port_enter_orig = 0u;
static int             g_fn_port_enter_hooked = 0;
static uint64_t        g_view_cl_update_orig = 0u;
static int             g_view_cl_update_hooked = 0;
static uint64_t        g_view_fn_item_orig = 0u;
static int             g_view_fn_item_hooked = 0;
static uint64_t        g_scr749_enter_orig = 0u;
static int             g_scr749_enter_hooked = 0;
static uint64_t        g_scr749_touch_orig = 0u;
static int             g_scr749_touch_hooked = 0;
static uint64_t        g_scr0007_enter_orig = 0u;
static int             g_scr0007_enter_hooked = 0;
static uint64_t        g_scr0007_back_orig = 0u;
static int             g_scr0007_back_hooked = 0;
static uint64_t        g_scr0007_dtor0_orig = 0u;
static int             g_scr0007_dtor0_hooked = 0;
static uint64_t        g_scr0007_dtor1_orig = 0u;
static int             g_scr0007_dtor1_hooked = 0;
static uint64_t        g_scr0007_view_orig = 0u;
static int             g_scr0007_view_hooked = 0;
static uint64_t        g_seq_trans_run_orig = 0u;
static int             g_seq_trans_run_hooked = 0;
static uint64_t        g_cl_prop_commit_orig = 0u;
static int             g_cl_prop_commit_hooked = 0;

static clk_del_mode_t  g_del_pending_mode = CLK_DEL_MODE_NONE;
static int             g_del_pending_idx = -1;
static uint32_t        g_del_pending_crc32 = 0u;
static uint32_t        g_del_pending_count = 0u;
static char            g_del_pending_name[32];

/* ---------- IEEE 802.3 CRC-32 (bit-exact match to Python zlib.crc32) ---------- */
static uint32_t clk_crc32_update(uint32_t crc, const uint8_t *data, size_t len) {
    crc = ~crc;
    for (size_t i = 0u; i < len; ++i) {
        crc ^= (uint32_t)data[i];
        for (int b = 0; b < 8; ++b) {
            uint32_t mask = (uint32_t)-(int32_t)(crc & 1u);
            crc = (crc >> 1) ^ (0xEDB88320u & mask);
        }
    }
    return ~crc;
}

static uint32_t clk_recipe_compute_crc32(const uint8_t raw[A7M4_CLK_FILE_SIZE]) {
    uint32_t c = clk_crc32_update(0u, raw, 60u);
    return clk_crc32_update(c, raw + 64u, A7M4_CLK_FILE_SIZE - 64u);
}

static int clk_validate_icon_chunk(const uint8_t *chunk_raw, size_t chunk_len, uint32_t *out_icon_crc) {
    if (!chunk_raw || chunk_len != A7M4_CLK_ICON_CHUNK_SIZE) return -1;
    const a7m4_clk_icon_chunk_v1_t *ic = (const a7m4_clk_icon_chunk_v1_t *)chunk_raw;
    if (ic->magic != A7M4_CLK_ICON_MAGIC) return -2;
    if (ic->version != A7M4_CLK_ICON_VERSION) return -3;
    if (ic->format != A7M4_CLK_ICON_FMT_IDX4_DUAL) return -4;
    if (ic->width != A7M4_CLK_ICON_W || ic->height != A7M4_CLK_ICON_H) return -5;
    if (ic->payload_bytes != A7M4_CLK_ICON_PAYLOAD_BYTES) return -6;
    uint32_t calc = clk_crc32_update(0u, chunk_raw, 12u);
    calc = clk_crc32_update(calc, chunk_raw + 16u, A7M4_CLK_ICON_CHUNK_SIZE - 16u);
    if (calc != ic->crc32) return -7;
    if (out_icon_crc) *out_icon_crc = ic->crc32;
    return 0;
}

static int clk_entry_content_eq(const clk_entry_t *a, const clk_entry_t *b) {
    if (!a || !b) return 0;
    return a->crc32 == b->crc32 &&
           a->file_size == b->file_size &&
           a->has_icon == b->has_icon &&
           (!a->has_icon || a->icon_crc32 == b->icon_crc32);
}

static int clk_parse_and_validate_buf(const uint8_t *raw, size_t len,
                                      const char *fallback_filename,
                                      clk_entry_t *out_entry) {
    if (!raw || (len != A7M4_CLK_FILE_SIZE && len != A7M4_CLK_FILE_WITH_ICON_SIZE)) return -4;
    const a7m4_clk_recipe_v1_t *r = (const a7m4_clk_recipe_v1_t *)raw;
    if (r->magic != A7M4_CLK_MAGIC) return -1;
    if (r->version != A7M4_CLK_VERSION) return -2;
    uint32_t calc = clk_recipe_compute_crc32(raw);
    if (calc != r->crc32) return -3;

    uint8_t has_icon = 0u;
    uint32_t icon_crc = 0u;
    if (len == A7M4_CLK_FILE_WITH_ICON_SIZE) {
        /* Graceful degradation: corrupt CLKI chunk falls back to stock ST without dropping valid recipe. */
        if (clk_validate_icon_chunk(raw + A7M4_CLK_FILE_SIZE, A7M4_CLK_ICON_CHUNK_SIZE, &icon_crc) == 0) {
            has_icon = 1u;
        }
    }

    if (out_entry) {
        memset(out_entry, 0, sizeof(*out_entry));
        out_entry->crc32 = r->crc32;
        out_entry->file_size = (uint32_t)len;
        out_entry->icon_crc32 = icon_crc;
        out_entry->flags = r->flags;
        out_entry->has_icon = has_icon;
        if (fallback_filename) {
            snprintf(out_entry->filename, sizeof(out_entry->filename), "%s", fallback_filename);
        }
        size_t nlen = 0u;
        while (nlen < A7M4_CLK_NAME_BYTES && r->name[nlen] != '\0') ++nlen;
        if (nlen > 0u) {
            memcpy(out_entry->name, r->name, nlen);
            out_entry->name[nlen] = '\0';
        } else if (fallback_filename && fallback_filename[0] != '\0') {
            snprintf(out_entry->name, sizeof(out_entry->name), "%s", fallback_filename);
            char *dot = strrchr(out_entry->name, '.');
            if (dot && dot != out_entry->name) *dot = '\0';
        } else {
            snprintf(out_entry->name, sizeof(out_entry->name), "Look_%08X", r->crc32);
        }
    }
    return 0;
}

/* ---------- File I/O Helpers ---------- */
static int clk_has_ext_ci(const char *name) {
    if (!name || name[0] == '.') return 0;
    size_t n = strlen(name);
    if (n < 5u) return 0;
    const char *ext = name + (n - 4u);
    return ext[0] == '.' &&
           (ext[1] == 'c' || ext[1] == 'C') &&
           (ext[2] == 'l' || ext[2] == 'L') &&
           (ext[3] == 'k' || ext[3] == 'K');
}

static int clk_is_dir(const char *path) {
    DIR *dp = opendir(path);
    if (!dp) return 0;
    closedir(dp);
    return 1;
}

static int clk_read_clk_file(const char *path, uint8_t buf[A7M4_CLK_FILE_MAX_SIZE], size_t *out_len) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) return -1;
    off_t sz = lseek(fd, 0, SEEK_END);
    if ((sz != (off_t)A7M4_CLK_FILE_SIZE && sz != (off_t)A7M4_CLK_FILE_WITH_ICON_SIZE) ||
        lseek(fd, 0, SEEK_SET) != 0) {
        close(fd);
        return -2;
    }
    size_t want = (size_t)sz;
    size_t got = 0u;
    while (got < want) {
        ssize_t r = read(fd, buf + got, want - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            close(fd);
            return -3;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    close(fd);
    if (got != want) return -4;
    if (out_len) *out_len = want;
    return 0;
}

static int clk_write_atomic(const char *dir, const char *tmp_name, const char *dst_path,
                            const void *data, size_t len) {
    char tmp_path[256];
    snprintf(tmp_path, sizeof(tmp_path), "%.127s/%.63s", dir, tmp_name);
    int fd = open(tmp_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return -1;
    const uint8_t *p = (const uint8_t *)data;
    size_t off = 0u;
    int rc = 0;
    while (off < len) {
        ssize_t w = write(fd, p + off, len - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            rc = -1;
            break;
        }
        off += (size_t)w;
    }
    if (rc == 0 && fsync(fd) != 0) rc = -1;
    if (close(fd) != 0) rc = -1;
    if (rc != 0) {
        unlink(tmp_path);
        return -1;
    }
    if (rename(tmp_path, dst_path) != 0) {
        unlink(tmp_path);
        return -1;
    }
    int dfd = open(dir, O_RDONLY | O_DIRECTORY);
    if (dfd >= 0) {
        /* Best-effort directory sync (ignore EINVAL/EROFS on VFAT). */
        (void)fsync(dfd);
        close(dfd);
    }
    return 0;
}

static void clk_sanitize_filename(const char *in, char out[64]) {
    size_t j = 0u;
    for (size_t i = 0u; in && in[i] != '\0' && j < 58u; ++i) {
        unsigned char c = (unsigned char)in[i];
        if (c == '/' || c == '\\' || c == '\0' || c < 0x20u) continue;
        if (c == '.' && j == 0u) continue;
        out[j++] = (char)c;
    }
    out[j] = '\0';
    if (j == 0u) {
        snprintf(out, 64u, "look.clk");
        return;
    }
    if (!clk_has_ext_ci(out)) {
        if (j > 59u) j = 59u;
        memcpy(out + j, ".clk", 5u);
    }
}

static int clk_entry_cmp(const void *a, const void *b) {
    const clk_entry_t *ea = (const clk_entry_t *)a;
    const clk_entry_t *eb = (const clk_entry_t *)b;
    int c = strcmp(ea->name, eb->name);
    if (c != 0) return c;
    return strcmp(ea->filename, eb->filename);
}

/* ---------- Status, Language & UI Notification ---------- */
/* ---------- Phase-2 AP -> CP Chunked 'CLK1' UIPC Transport ---------- */
static int32_t clk_uipc_send_msg(const uint32_t words[14]) {
    if (!g_host || !g_host->appfw_base) {
        return 0; /* Host unit-test harness: no CP present */
    }
    typedef int32_t (*valloc_fn)(uint32_t qid, void **msg, uint32_t sz, uint32_t tmo);
    typedef int32_t (*snd_fn)(uint32_t qid, void *msg);
    typedef int32_t (*free_fn)(uint32_t qid, void *msg);
    valloc_fn osal_valloc = (valloc_fn)(g_host->appfw_base + A7M4_AP_OSAL_VALLOC_MSG_VA);
    snd_fn    osal_snd    = (snd_fn)(g_host->appfw_base + A7M4_AP_OSAL_SND_MSG_VA);
    free_fn   osal_free   = (free_fn)(g_host->appfw_base + A7M4_AP_OSAL_FREE_MSG_VA);

    void *buf = NULL;
    int32_t rc = osal_valloc(A7M4_MLUT_AP_REMOTE_QID, &buf, A7M4_MLUT_MSG_BYTES, 1u);
    if (rc != 0 || !buf) {
        return (rc != 0) ? rc : -1;
    }
    memcpy(buf, words, A7M4_MLUT_MSG_BYTES);
    rc = osal_snd(A7M4_MLUT_AP_REMOTE_QID, buf);
    if (rc != 0) {
        (void)osal_free(A7M4_MLUT_AP_REMOTE_QID, buf);
    }
    return rc;
}

static void clk_cp_push_recipe_locked(const a7m4_clk_recipe_v1_t *r) {
    if (!r) return;
    if (g_cp_pushed_active && g_cp_pushed_crc32 == r->crc32) return;

    const uint8_t *raw = (const uint8_t *)r;
    uint32_t msg[14];
    int32_t err = 0;
    for (uint32_t off = 0u; off < A7M4_CLK_FILE_SIZE; off += A7M4_CLK_UIPC_CHUNK_BYTES) {
        uint32_t len = A7M4_CLK_FILE_SIZE - off;
        if (len > A7M4_CLK_UIPC_CHUNK_BYTES) len = A7M4_CLK_UIPC_CHUNK_BYTES;
        memset(msg, 0, sizeof(msg));
        msg[0] = A7M4_CLK_UIPC_MAGIC;
        msg[1] = A7M4_CLK_UIPC_OP_CHUNK;
        msg[2] = off;
        msg[3] = len;
        memcpy(&msg[4], raw + off, len);
        err = clk_uipc_send_msg(msg);
        if (err != 0) break;
    }
    if (err == 0) {
        memset(msg, 0, sizeof(msg));
        msg[0] = A7M4_CLK_UIPC_MAGIC;
        msg[1] = A7M4_CLK_UIPC_OP_COMMIT;
        msg[2] = r->crc32;
        msg[3] = (uint32_t)r->flags;
        err = clk_uipc_send_msg(msg);
    }
    g_cp_last_err = err;
    g_cp_tx_count++;
    if (err == 0) {
        g_cp_pushed_active = 1u;
        g_cp_pushed_crc32 = r->crc32;
    }
}

static void clk_cp_push_off_locked(void) {
    uint32_t msg[14];
    memset(msg, 0, sizeof(msg));
    msg[0] = A7M4_CLK_UIPC_MAGIC;
    msg[1] = A7M4_CLK_UIPC_OP_OFF;
    int32_t err = clk_uipc_send_msg(msg);
    g_cp_last_err = err;
    g_cp_tx_count++;
    g_cp_pushed_active = 0u;
    g_cp_pushed_crc32 = 0u;
}

static void clk_write_status_locked(const char *op) {
    if (!g_host || g_host->status_path[0] == '\0') return;
    /* Skip status file writes in release mode (/usr/lib/libclk.so)
     * to avoid unnecessary tmpfs I/O on every UI preview/press; keep enabled in dev mode
     * (/log/libclk.so) and in host unit tests that override status_path. */
    if (!g_host->dev_mode && strcmp(g_host->status_path, A7M4_CLK_STATUS_PATH) == 0) return;
    char buf[512];
    int n = snprintf(
        buf, sizeof(buf),
        "state=OK op=%s gen=%u version=%u store_count=%u active=%u active_idx=%d "
        "active_crc=0x%08X active_name=%s s1=%d:%u s2=%d:%u cp_tx=%u cp_err=%d\n",
        op ? op : "sync",
        g_host->reload_gen,
        CLK_CORE_VERSION,
        g_store_count,
        g_host->active_custom,
        g_active_idx,
        g_host->active_crc32,
        g_host->active_name[0] ? g_host->active_name : "-",
        g_slot_scan[0].mounted, g_slot_scan[0].count,
        g_slot_scan[1].mounted, g_slot_scan[1].count,
        g_cp_tx_count, g_cp_last_err);
    if (n <= 0) return;
    if ((size_t)n >= sizeof(buf)) n = (int)(sizeof(buf) - 1u);
    int fd = open(g_host->status_tmp, O_WRONLY | O_CREAT | O_TRUNC, 0666);
    if (fd < 0) return;
    ssize_t w = write(fd, buf, (size_t)n);
    (void)w;
    close(fd);
    rename(g_host->status_tmp, g_host->status_path);
}

static void clk_kick_ui(void) {
    if (!g_host || !g_host->appfw_base || !g_host->bridge_attached) return;
    const a7m4_raw_plugin_bridge_t *bridge =
        (const a7m4_raw_plugin_bridge_t *)(g_host->appfw_base + A7M4_AP_RAW_BRIDGE_OFFSET);
    void *upd = bridge->ui_updater;
    if (!upd) return;
    typedef void (*ui_notify_fn)(void *);
    ui_notify_fn notify = (ui_notify_fn)(g_host->appfw_base + 0x1F02684U);
    notify(upd);
}

static uint32_t clk_get_lang(void) {
    if (!g_host || !g_host->appfw_base) return 0u;
    return *(const volatile uint32_t *)(g_host->appfw_base + 0x7FF05A0U);
}

static const char *clk_tr(const char *en, const char *sc, const char *tc) {
    uint32_t lang = clk_get_lang();
    if (lang == 25u) return sc;
    if (lang == 24u) return tc;
    return en;
}

/* ---------- /cert/clk Persistence ---------- */
static void clk_sync_menu_row_counts_locked(void) {
    if (!g_host) return;
    if (g_host->select_page_obj) {
        ((uint32_t *)g_host->select_page_obj)[21] = 1u + g_store_count;
    }
    if (g_host->delete_page_obj) {
        ((uint32_t *)g_host->delete_page_obj)[21] = 2u + g_store_count;
    }
    uint64_t *slot_pages[2] = { g_host->import_s1_page_obj, g_host->import_s2_page_obj };
    for (uint32_t s = 0u; s < 2u; ++s) {
        if (!slot_pages[s]) continue;
        uint32_t cnt = g_slot_scan[s].count;
        uint32_t vis = cnt > A7M4_CLK_MAX_CARD_UI_FILES ? A7M4_CLK_MAX_CARD_UI_FILES : cnt;
        ((uint32_t *)slot_pages[s])[21] = (cnt > 0u) ? (3u + vis) : 1u;
    }
}

static void clk_save_state_locked(void) {
    if (!g_host) return;
    clk_state_disk_t st;
    memset(&st, 0, sizeof(st));
    st.magic             = CLK_STATE_MAGIC;
    st.version           = CLK_STATE_VERSION;
    st.active            = g_host->active_custom ? 1u : 0u;
    st.crc32             = g_host->active_crc32;
    st.saved_stock_valid = g_saved_stock_valid ? 1u : 0u;
    st.saved_stock_look  = g_saved_stock_look;
    snprintf(st.filename, sizeof(st.filename), "%s", g_host->active_filename);
    memcpy(st.saved_st_sliders, g_saved_st_sliders, sizeof(st.saved_st_sliders));

    char path[256];
    snprintf(path, sizeof(path), "%.127s/active.state", g_host->store_dir);
    (void)clk_write_atomic(g_host->store_dir, ".state.tmp", path, &st, sizeof(st));
}

static const int8_t k_clk_slider_lo[A7M4_CLK_SLIDER_COUNT]  = { -9, -9, -9, 0, -9, 0, 1, 0 };
static const int8_t k_clk_slider_hi[A7M4_CLK_SLIDER_COUNT]  = {  9,  9,  9, 9,  9, 9, 5, 9 };
static const int8_t k_clk_slider_def[A7M4_CLK_SLIDER_COUNT] = {  0,  0,  0, 0,  0, 4, 3, 0 };

static int8_t clk_clamp_slider(uint32_t i, int32_t v) {
    if (v < (int32_t)k_clk_slider_lo[i]) v = (int32_t)k_clk_slider_lo[i];
    if (v > (int32_t)k_clk_slider_hi[i]) v = (int32_t)k_clk_slider_hi[i];
    return (int8_t)v;
}

static void clk_compute_recipe_default_sliders(const a7m4_clk_recipe_v1_t *r,
                                               int8_t out[A7M4_CLK_SLIDER_COUNT]) {
    int has_sliders = (r && ((r->flags & A7M4_CLK_FLAG_SLIDERS) != 0u));
    for (uint32_t i = 0u; i < A7M4_CLK_SLIDER_COUNT; ++i) {
        int32_t v = (int32_t)k_clk_slider_def[i];
        if (has_sliders && (((r->slider_mask >> i) & 1u) != 0u)) {
            v = (int32_t)r->sliders[i];
        }
        out[i] = clk_clamp_slider(i, v);
    }
}

static int clk_find_slider_override_locked(uint32_t crc32) {
    for (uint32_t i = 0u; i < g_slider_override_count; ++i) {
        if (g_slider_overrides[i].valid && g_slider_overrides[i].crc32 == crc32) {
            return (int)i;
        }
    }
    return -1;
}

static void clk_save_sliders_locked(void) {
    if (!g_host) return;
    clk_sliders_disk_t disk;
    memset(&disk, 0, sizeof(disk));
    disk.magic   = CLK_SLIDERS_MAGIC;
    disk.version = CLK_SLIDERS_VERSION;
    uint32_t n = g_slider_override_count;
    if (n > A7M4_CLK_MAX_LOOKS) n = A7M4_CLK_MAX_LOOKS;
    disk.count = n;
    for (uint32_t i = 0u; i < n; ++i) {
        disk.entries[i] = g_slider_overrides[i];
    }
    char path[256];
    snprintf(path, sizeof(path), "%.127s/sliders.state", g_host->store_dir);
    (void)clk_write_atomic(g_host->store_dir, ".sliders.tmp", path, &disk, sizeof(disk));
}

static void clk_load_sliders_at_boot_locked(void) {
    g_slider_override_count = 0u;
    memset(g_slider_overrides, 0, sizeof(g_slider_overrides));
    if (!g_host) return;
    char path[256];
    snprintf(path, sizeof(path), "%.127s/sliders.state", g_host->store_dir);
    int fd = open(path, O_RDONLY);
    if (fd < 0) return;
    clk_sliders_disk_t disk;
    memset(&disk, 0, sizeof(disk));
    ssize_t r = read(fd, &disk, sizeof(disk));
    close(fd);
    if (r != (ssize_t)sizeof(disk) ||
        disk.magic != CLK_SLIDERS_MAGIC ||
        disk.version != CLK_SLIDERS_VERSION) {
        return;
    }
    uint32_t n = disk.count;
    if (n > A7M4_CLK_MAX_LOOKS) n = A7M4_CLK_MAX_LOOKS;
    for (uint32_t i = 0u; i < n; ++i) {
        if (!disk.entries[i].valid || disk.entries[i].crc32 == 0u) continue;
        if (clk_find_slider_override_locked(disk.entries[i].crc32) >= 0) continue;
        clk_slider_override_t ent;
        memset(&ent, 0, sizeof(ent));
        ent.crc32 = disk.entries[i].crc32;
        ent.valid = 1u;
        for (uint32_t k = 0u; k < A7M4_CLK_SLIDER_COUNT; ++k) {
            ent.sliders[k] = clk_clamp_slider(k, (int32_t)disk.entries[i].sliders[k]);
        }
        g_slider_overrides[g_slider_override_count++] = ent;
    }
}

static int clk_find_store_by_crc_locked(uint32_t crc32);

static void clk_prune_slider_overrides_locked(void) {
    uint32_t dst = 0u;
    int changed = 0;
    for (uint32_t i = 0u; i < g_slider_override_count; ++i) {
        if (g_slider_overrides[i].valid &&
            clk_find_store_by_crc_locked(g_slider_overrides[i].crc32) >= 0) {
            if (dst != i) g_slider_overrides[dst] = g_slider_overrides[i];
            ++dst;
        } else {
            changed = 1;
        }
    }
    if (changed) {
        if (dst < g_slider_override_count) {
            memset(&g_slider_overrides[dst], 0,
                   (g_slider_override_count - dst) * sizeof(clk_slider_override_t));
        }
        g_slider_override_count = dst;
        clk_save_sliders_locked();
    }
}

static void clk_resolve_effective_sliders_locked(const a7m4_clk_recipe_v1_t *r,
                                                 int8_t out[A7M4_CLK_SLIDER_COUNT]) {
    if (r) {
        int idx = clk_find_slider_override_locked(r->crc32);
        if (idx >= 0) {
            for (uint32_t i = 0u; i < A7M4_CLK_SLIDER_COUNT; ++i) {
                out[i] = clk_clamp_slider(i, (int32_t)g_slider_overrides[idx].sliders[i]);
            }
            return;
        }
    }
    clk_compute_recipe_default_sliders(r, out);
}

static int clk_read_live_st_sliders_unlocked(int8_t out[A7M4_CLK_SLIDER_COUNT]) {
    if (!g_host || !g_host->appfw_base) return 0;
    uintptr_t base = g_host->appfw_base;
    typedef void (*lock_fn)(void *);
    lock_fn do_lock   = (lock_fn)(base + CLK_MODEL_LOCK_VA);
    lock_fn do_unlock = (lock_fn)(base + CLK_MODEL_UNLOCK_VA);

    uint8_t lk[16];
    memset(lk, 0, sizeof(lk));
    do_lock(lk);
    for (uint32_t i = 0u; i < A7M4_CLK_SLIDER_COUNT; ++i) {
        int32_t raw_v = *(const volatile int32_t *)(base + CLK_SLIDER_VAL_ARR_VA + i * CLK_SLIDER_VAL_STRIDE);
        out[i] = clk_clamp_slider(i, raw_v);
    }
    do_unlock(lk);
    return 1;
}

/* Update ST (slot 0) descriptor default_val (desc_arr[0] + 0x10) so BOTH Screen 218's default
 * triangle indicator (0x224A86C) and Reset/Trash dialog (dlg_set086 -> 0x267CA34) use the active
 * .clk recipe's declared defaults while custom mode is active, and restore stock ST defaults on exit.
 * MUST be called OUTSIDE g_mu. */
static void clk_write_st_desc_defaults_unlocked(const int8_t defs[A7M4_CLK_SLIDER_COUNT], int capture_orig) {
    if (!g_host || !g_host->appfw_base || !defs) return;
    uintptr_t base = g_host->appfw_base;
    typedef void (*lock_fn)(void *);
    lock_fn do_lock   = (lock_fn)(base + CLK_MODEL_LOCK_VA);
    lock_fn do_unlock = (lock_fn)(base + CLK_MODEL_UNLOCK_VA);

    int8_t orig_defs[A7M4_CLK_SLIDER_COUNT];
    uint8_t lk[16];
    memset(lk, 0, sizeof(lk));
    do_lock(lk);
    for (uint32_t i = 0u; i < A7M4_CLK_SLIDER_COUNT; ++i) {
        volatile int32_t *def_p =
            (volatile int32_t *)(base + CLK_SLIDER_DESC_ARR_VA + i * CLK_SLIDER_VAL_STRIDE + 0x10u);
        if (capture_orig) {
            orig_defs[i] = clk_clamp_slider(i, *def_p);
        }
        *def_p = (int32_t)clk_clamp_slider(i, (int32_t)defs[i]);
    }
    do_unlock(lk);

    if (capture_orig) {
        pthread_mutex_lock(&g_mu);
        if (!g_saved_st_defaults_valid) {
            memcpy(g_saved_st_defaults, orig_defs, sizeof(orig_defs));
            g_saved_st_defaults_valid = 1;
        }
        pthread_mutex_unlock(&g_mu);
    }
}

static void clk_sync_active_desc_defaults_if_needed_unlocked(void) {
    if (!g_host || !g_host->appfw_base) return;
    if (__atomic_load_n(&g_host->active_custom, __ATOMIC_ACQUIRE) == 0u) return;
    if (__atomic_load_n(&g_desc_defaults_synced, __ATOMIC_ACQUIRE)) return;

    int8_t defs[A7M4_CLK_SLIDER_COUNT];
    int have_recipe = 0;
    int need_capture = 0;
    pthread_mutex_lock(&g_mu);
    if (g_host && g_host->active_custom && g_active_recipe_loaded) {
        clk_compute_recipe_default_sliders(&g_active_recipe, defs);
        have_recipe = 1;
        need_capture = !g_saved_st_defaults_valid;
    }
    pthread_mutex_unlock(&g_mu);
    if (have_recipe) {
        clk_write_st_desc_defaults_unlocked(defs, need_capture);
        __atomic_store_n(&g_desc_defaults_synced, 1, __ATOMIC_RELEASE);
    }
}

/* Capture live ST (slot 0) 8 sliders for the currently active .clk recipe before switching away
 * or exiting to stock Creative Look. Persists /cert/clk/sliders.state only when modified.
 * MUST be called OUTSIDE g_mu. */
static void clk_capture_active_sliders_unlocked(int persist_disk) {
    if (!g_host || !g_host->appfw_base) return;
    if (__atomic_load_n(&g_host->active_custom, __ATOMIC_ACQUIRE) == 0u) return;

    int8_t live[A7M4_CLK_SLIDER_COUNT];
    if (!clk_read_live_st_sliders_unlocked(live)) return;

    pthread_mutex_lock(&g_mu);
    if (g_host && g_host->active_custom && g_active_recipe_loaded) {
        uint32_t crc = g_active_recipe.crc32;
        int8_t defs[A7M4_CLK_SLIDER_COUNT];
        clk_compute_recipe_default_sliders(&g_active_recipe, defs);
        int eq_def = (memcmp(live, defs, sizeof(live)) == 0);
        int idx = clk_find_slider_override_locked(crc);
        int dirty = 0;

        if (eq_def) {
            if (idx >= 0) {
                for (uint32_t j = (uint32_t)idx + 1u; j < g_slider_override_count; ++j) {
                    g_slider_overrides[j - 1u] = g_slider_overrides[j];
                }
                --g_slider_override_count;
                memset(&g_slider_overrides[g_slider_override_count], 0, sizeof(clk_slider_override_t));
                dirty = 1;
            }
        } else {
            if (idx >= 0) {
                if (memcmp(g_slider_overrides[idx].sliders, live, sizeof(live)) != 0) {
                    memcpy(g_slider_overrides[idx].sliders, live, sizeof(live));
                    dirty = 1;
                }
            } else {
                uint32_t dst = g_slider_override_count;
                if (dst >= A7M4_CLK_MAX_LOOKS) {
                    /* Evict oldest override entry to stay bounded by 47 looks */
                    memmove(&g_slider_overrides[0], &g_slider_overrides[1],
                            (A7M4_CLK_MAX_LOOKS - 1u) * sizeof(clk_slider_override_t));
                    dst = A7M4_CLK_MAX_LOOKS - 1u;
                } else {
                    ++g_slider_override_count;
                }
                memset(&g_slider_overrides[dst], 0, sizeof(clk_slider_override_t));
                g_slider_overrides[dst].crc32 = crc;
                g_slider_overrides[dst].valid = 1u;
                memcpy(g_slider_overrides[dst].sliders, live, sizeof(live));
                dirty = 1;
            }
        }
        if (dirty && persist_disk) {
            clk_save_sliders_locked();
        }
    }
    pthread_mutex_unlock(&g_mu);
}

static int clk_is_stock_fl2_enabled(uintptr_t base) {
    if (g_host && g_host->merged_cl_rows) {
        /* Row 6 inside g_merged_cl_rows is stock FL2 (item=2130, val=17); col19 is at +106. */
        uint16_t col19 = 0u;
        memcpy(&col19, (const unsigned char *)g_host->merged_cl_rows[6] + 106u, sizeof(col19));
        return col19 != 0u ? 1 : 0;
    }
    if (!base) return 0;
    return (*(const volatile uint16_t *)(base + CLK_STOCK_FL2_COL19_VA)) != 0u ? 1 : 0;
}

static uint32_t clk_sanitize_stock_look(uintptr_t base, uint32_t val) {
    if (val == CLK_STOCK_CL_FL2_VAL && !clk_is_stock_fl2_enabled(base)) {
        return CLK_STOCK_CL_ST_VAL;
    }
    if (val > 18u) {
        return CLK_STOCK_CL_ST_VAL;
    }
    return val;
}

static void clk_set_ap_cl_and_sliders_unlocked(uint32_t look_val, const int8_t *sliders_opt) {
    if (!g_host || !g_host->appfw_base) return;
    uintptr_t base = g_host->appfw_base;
    typedef void (*api_ctx_fn)(void *);
    typedef void (*api_set_u32_fn)(void *, uint32_t);
    typedef void (*api_set_i8_fn)(void *, int8_t);
    api_ctx_fn     api_ctor = (api_ctx_fn)(base + CLK_MODEL_API_CTOR_VA);
    api_ctx_fn     api_dtor = (api_ctx_fn)(base + CLK_MODEL_API_DTOR_VA);
    api_set_u32_fn set_cl   = (api_set_u32_fn)(base + CLK_MODEL_API_SET_CL_VA);

    uint8_t api_ctx[64];
    __atomic_fetch_add(&g_clk_self_writing, 1, __ATOMIC_SEQ_CST);
    memset(api_ctx, 0, sizeof(api_ctx));
    api_ctor(api_ctx);
    set_cl(api_ctx, look_val);
    api_dtor(api_ctx);

    if (sliders_opt) {
        for (uint32_t i = 0u; i < A7M4_CLK_SLIDER_COUNT; ++i) {
            int8_t v = clk_clamp_slider(i, (int32_t)sliders_opt[i]);
            api_set_i8_fn set_slider =
                (api_set_i8_fn)(base + CLK_MODEL_API_SET_SLIDER_VA + i * CLK_MODEL_API_SLIDER_STRIDE);
            memset(api_ctx, 0, sizeof(api_ctx));
            api_ctor(api_ctx);
            set_slider(api_ctx, v);
            api_dtor(api_ctx);
        }
    }
    __atomic_fetch_sub(&g_clk_self_writing, 1, __ATOMIC_SEQ_CST);
}

/* Snapshot stock g_creative_style_plus and ST (slot 0) 8 sliders BEFORE entering .clk mode.
 * MUST be called OUTSIDE g_mu (acquires Sony's model lock). */
static void clk_capture_stock_backup_if_needed_unlocked(void) {
    if (!g_host || !g_host->appfw_base) return;
    pthread_mutex_lock(&g_mu);
    int already_saved = g_saved_stock_valid;
    pthread_mutex_unlock(&g_mu);
    if (already_saved) return;

    uintptr_t base = g_host->appfw_base;
    typedef void (*lock_fn)(void *);
    lock_fn do_lock   = (lock_fn)(base + CLK_MODEL_LOCK_VA);
    lock_fn do_unlock = (lock_fn)(base + CLK_MODEL_UNLOCK_VA);

    uint8_t lk[16];
    memset(lk, 0, sizeof(lk));
    do_lock(lk);
    uint32_t raw_look = *(const volatile uint32_t *)(base + CLK_STOCK_CL_GLOBAL_VA);
    int8_t st_sliders[A7M4_CLK_SLIDER_COUNT];
    for (uint32_t i = 0u; i < A7M4_CLK_SLIDER_COUNT; ++i) {
        int32_t raw_v = *(const volatile int32_t *)(base + CLK_SLIDER_VAL_ARR_VA + i * CLK_SLIDER_VAL_STRIDE);
        st_sliders[i] = clk_clamp_slider(i, raw_v);
    }
    do_unlock(lk);

    uint32_t clean_look = clk_sanitize_stock_look(base, raw_look);
    pthread_mutex_lock(&g_mu);
    if (!g_saved_stock_valid) {
        g_saved_stock_valid = 1;
        g_saved_stock_look  = clean_look;
        memcpy(g_saved_st_sliders, st_sliders, sizeof(st_sliders));
    }
    pthread_mutex_unlock(&g_mu);
}

/* Sync Sony AP ModelApi to ST (sel=0 -> slot 0, leaving FL2/FL3 slots 16/17 untouched),
 * update desc_arr[0].default_val to the recipe's defaults (for Screen 218 marker & Reset),
 * and optionally apply the saved per-look slider override (or recipe defaults). MUST be called OUTSIDE g_mu. */
static void clk_sync_ap_model_unlocked(const a7m4_clk_recipe_v1_t *r, int apply_sliders) {
    if (r) {
        int8_t defs[A7M4_CLK_SLIDER_COUNT];
        int need_capture = 0;
        clk_compute_recipe_default_sliders(r, defs);
        pthread_mutex_lock(&g_mu);
        need_capture = !g_saved_st_defaults_valid;
        pthread_mutex_unlock(&g_mu);
        clk_write_st_desc_defaults_unlocked(defs, need_capture);
        __atomic_store_n(&g_desc_defaults_synced, 1, __ATOMIC_RELEASE);
    }
    if (!apply_sliders || !r) {
        clk_set_ap_cl_and_sliders_unlocked(CLK_STOCK_CL_ST_VAL, NULL);
        return;
    }
    int8_t vals[A7M4_CLK_SLIDER_COUNT];
    pthread_mutex_lock(&g_mu);
    clk_resolve_effective_sliders_locked(r, vals);
    pthread_mutex_unlock(&g_mu);
    clk_set_ap_cl_and_sliders_unlocked(CLK_STOCK_CL_ST_VAL, vals);
}

/* Losslessly restore ST (slot 0) sliders + descriptor defaults and optionally restore the pre-.clk
 * stock Creative Look when leaving custom .clk mode (delete/clear/sync/stock-select). MUST be called OUTSIDE g_mu. */
static void clk_restore_stock_ap_model_unlocked(int restore_look_id) {
    if (!g_host || !g_host->appfw_base) return;
    uintptr_t base = g_host->appfw_base;
    int valid = 0;
    uint32_t target_look = CLK_STOCK_CL_ST_VAL;
    int8_t sliders[A7M4_CLK_SLIDER_COUNT];
    int8_t orig_defs[A7M4_CLK_SLIDER_COUNT];

    pthread_mutex_lock(&g_mu);
    memcpy(orig_defs, g_saved_st_defaults_valid ? g_saved_st_defaults : k_clk_slider_def, sizeof(orig_defs));
    if (g_saved_stock_valid) {
        valid = 1;
        target_look = clk_sanitize_stock_look(base, g_saved_stock_look);
        memcpy(sliders, g_saved_st_sliders, sizeof(sliders));
        g_saved_stock_valid = 0;
        g_saved_stock_look  = CLK_STOCK_CL_ST_VAL;
        memcpy(g_saved_st_sliders, k_clk_slider_def, sizeof(g_saved_st_sliders));
        clk_save_state_locked();
    }
    pthread_mutex_unlock(&g_mu);

    clk_write_st_desc_defaults_unlocked(orig_defs, 0);
    __atomic_store_n(&g_desc_defaults_synced, 0, __ATOMIC_RELEASE);

    if (valid) {
        /* Restore ST (slot 0) original 8 sliders first while g_creative_style_plus == ST(0). */
        clk_set_ap_cl_and_sliders_unlocked(CLK_STOCK_CL_ST_VAL, sliders);
        if (restore_look_id && target_look != CLK_STOCK_CL_ST_VAL) {
            clk_set_ap_cl_and_sliders_unlocked(target_look, NULL);
        }
        return;
    }

    /* Defensive self-heal (no saved active.state backup): if NVRAM still holds stale FL2 (17), heal to ST (0). */
    if (restore_look_id && !clk_is_stock_fl2_enabled(base)) {
        uint32_t cur = *(const volatile uint32_t *)(base + CLK_STOCK_CL_GLOBAL_VA);
        if (cur == CLK_STOCK_CL_FL2_VAL) {
            clk_set_ap_cl_and_sliders_unlocked(CLK_STOCK_CL_ST_VAL, NULL);
        }
    }
}

/* One-shot self-heal if Sony NVRAM still contains stale 17 (FL2) while no custom .clk is active
 * and stock FL2 is disabled. MUST be called OUTSIDE g_mu. */
static void clk_heal_stale_fl2_if_needed_unlocked(void) {
    if (!g_host || !g_host->appfw_base) return;
    if (__atomic_load_n(&g_stale_fl2_healed, __ATOMIC_ACQUIRE)) return;
    uintptr_t base = g_host->appfw_base;
    if (clk_is_stock_fl2_enabled(base)) {
        __atomic_store_n(&g_stale_fl2_healed, 1, __ATOMIC_RELEASE);
        return;
    }
    uint32_t cur = *(const volatile uint32_t *)(base + CLK_STOCK_CL_GLOBAL_VA);
    if (cur != CLK_STOCK_CL_FL2_VAL) {
        __atomic_store_n(&g_stale_fl2_healed, 1, __ATOMIC_RELEASE);
        return;
    }
    __atomic_store_n(&g_stale_fl2_healed, 1, __ATOMIC_RELEASE);
    if (__atomic_load_n(&g_host->active_custom, __ATOMIC_ACQUIRE) != 0u) {
        a7m4_clk_recipe_v1_t snap;
        int loaded = 0;
        pthread_mutex_lock(&g_mu);
        if (g_active_recipe_loaded) {
            snap = g_active_recipe;
            loaded = 1;
        }
        pthread_mutex_unlock(&g_mu);
        if (loaded) {
            clk_sync_ap_model_unlocked(&snap, 1);
        }
    } else {
        clk_set_ap_cl_and_sliders_unlocked(CLK_STOCK_CL_ST_VAL, NULL);
    }
}

static int clk_load_active_recipe_locked(int idx) {
    if (!g_host || idx < 0 || (uint32_t)idx >= g_store_count) return -1;
    char path[256];
    snprintf(path, sizeof(path), "%.127s/%.63s", g_host->store_dir, g_store[idx].filename);
    uint8_t raw[A7M4_CLK_FILE_MAX_SIZE];
    size_t raw_len = 0u;
    if (clk_read_clk_file(path, raw, &raw_len) != 0) return -1;
    if (clk_parse_and_validate_buf(raw, raw_len, g_store[idx].filename, NULL) != 0) return -1;
    memcpy(&g_active_recipe, raw, A7M4_CLK_FILE_SIZE);
    g_active_recipe_loaded = 1;
    g_active_idx = idx;
    g_host->active_custom = 1u;
    g_host->active_crc32  = g_store[idx].crc32;
    snprintf(g_host->active_name, sizeof(g_host->active_name), "%s", g_store[idx].name);
    snprintf(g_host->active_filename, sizeof(g_host->active_filename), "%s", g_store[idx].filename);
    if (g_cold_boot_init) {
        __atomic_store_n(&g_boot_sync_pending, 1, __ATOMIC_RELEASE);
        __atomic_store_n(&g_cp_resync_pending, 0, __ATOMIC_RELEASE);
    } else {
        __atomic_store_n(&g_boot_sync_pending, 0, __ATOMIC_RELEASE);
        __atomic_store_n(&g_cp_resync_pending, 0, __ATOMIC_RELEASE);
        __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
        clk_cp_push_recipe_locked(&g_active_recipe);
        if (!g_cp_pushed_active) {
            __atomic_store_n(&g_cp_resync_pending, 1, __ATOMIC_RELEASE);
        }
    }
    return 0;
}

static void clk_clear_active_locked(void) {
    int was_active = (g_host && g_host->active_custom) || g_cp_pushed_active;
    g_active_idx = -1;
    g_active_recipe_loaded = 0;
    __atomic_store_n(&g_boot_sync_pending, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_cp_resync_pending, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
    if (g_host) {
        g_host->active_custom = 0u;
        g_host->active_crc32  = 0u;
        g_host->active_name[0] = '\0';
        g_host->active_filename[0] = '\0';
    }
    if (was_active && !g_cold_boot_init) {
        clk_cp_push_off_locked();
    }
}

static void clk_flush_deferred_cp_sync_locked(const char *op) {
    int boot_pending   = __atomic_load_n(&g_boot_sync_pending, __ATOMIC_ACQUIRE);
    int resync_pending = __atomic_load_n(&g_cp_resync_pending, __ATOMIC_ACQUIRE);
    if (!boot_pending && !resync_pending) return;
    if (g_active_recipe_loaded && g_host && g_host->active_custom) {
        if (resync_pending) {
            g_cp_pushed_active = 0u;
            g_cp_pushed_crc32  = 0u;
        }
        clk_cp_push_recipe_locked(&g_active_recipe);
        if (g_cp_pushed_active) {
            __atomic_store_n(&g_boot_sync_pending, 0, __ATOMIC_RELEASE);
            __atomic_store_n(&g_cp_resync_pending, 0, __ATOMIC_RELEASE);
            if (boot_pending) {
                __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
            }
            clk_write_status_locked(boot_pending ? (op ? op : "boot_cp_sync") : "retry_cp_sync");
        }
    } else {
        __atomic_store_n(&g_boot_sync_pending, 0, __ATOMIC_RELEASE);
        __atomic_store_n(&g_cp_resync_pending, 0, __ATOMIC_RELEASE);
        if (boot_pending) {
            __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
        }
    }
}

static int clk_find_store_by_crc_locked(uint32_t crc32) {
    for (uint32_t i = 0u; i < g_store_count; ++i) {
        if (g_store[i].crc32 == crc32) return (int)i;
    }
    return -1;
}

static int clk_find_store_by_filename_locked(const char *filename) {
    for (uint32_t i = 0u; i < g_store_count; ++i) {
        if (strcmp(g_store[i].filename, filename) == 0) return (int)i;
    }
    return -1;
}

static void clk_reload_internal_store_locked(void) {
    if (!g_host) return;
    mkdir(g_host->store_dir, 0755);

    uint32_t prev_active = g_host->active_custom;
    uint32_t prev_crc    = g_host->active_crc32;
    char prev_file[64];
    snprintf(prev_file, sizeof(prev_file), "%s", g_host->active_filename);

    g_store_count = 0u;
    DIR *dp = opendir(g_host->store_dir);
    if (dp) {
        struct dirent *de;
        uint8_t raw[A7M4_CLK_FILE_MAX_SIZE];
        while ((de = readdir(dp)) != NULL) {
            if (!clk_has_ext_ci(de->d_name)) continue;
            if (g_store_count >= A7M4_CLK_MAX_LOOKS) break;
            char full[512];
            snprintf(full, sizeof(full), "%.127s/%.255s", g_host->store_dir, de->d_name);
            size_t raw_len = 0u;
            if (clk_read_clk_file(full, raw, &raw_len) != 0) continue;
            clk_entry_t ent;
            if (clk_parse_and_validate_buf(raw, raw_len, de->d_name, &ent) != 0) continue;
            g_store[g_store_count++] = ent;
        }
        closedir(dp);
    }

    if (g_store_count > 1u) {
        qsort(g_store, g_store_count, sizeof(clk_entry_t), clk_entry_cmp);
    }
    g_icons_dirty = 1;
    g_icon_neg_count = 0u;
    g_merged_last_show = -1;
    g_merged_last_count = 0xFFFFFFFFu;

    if (prev_active) {
        int idx = clk_find_store_by_crc_locked(prev_crc);
        if (idx < 0 && prev_file[0] != '\0') {
            idx = clk_find_store_by_filename_locked(prev_file);
        }
        if (idx >= 0) {
            if (clk_load_active_recipe_locked(idx) != 0) {
                clk_clear_active_locked();
            }
        } else {
            clk_clear_active_locked();
        }
    } else {
        g_active_idx = -1;
    }

    clk_sync_menu_row_counts_locked();
}

static void clk_load_state_at_boot_locked(void) {
    if (!g_host) return;
    g_saved_stock_valid = 0;
    g_saved_stock_look  = CLK_STOCK_CL_ST_VAL;
    memcpy(g_saved_st_sliders, k_clk_slider_def, sizeof(g_saved_st_sliders));

    char path[256];
    snprintf(path, sizeof(path), "%.127s/active.state", g_host->store_dir);
    int fd = open(path, O_RDONLY);
    if (fd >= 0) {
        clk_state_disk_t st;
        memset(&st, 0, sizeof(st));
        ssize_t r = read(fd, &st, sizeof(st));
        close(fd);
        if (st.magic == CLK_STATE_MAGIC &&
            st.version == CLK_STATE_VERSION &&
            r == (ssize_t)sizeof(clk_state_disk_t)) {
            if (st.active) {
                g_host->active_custom = 1u;
                g_host->active_crc32  = st.crc32;
                st.filename[sizeof(st.filename) - 1u] = '\0';
                snprintf(g_host->active_filename, sizeof(g_host->active_filename), "%s", st.filename);
            }
            if (st.saved_stock_valid) {
                g_saved_stock_valid = 1;
                g_saved_stock_look  = clk_sanitize_stock_look(g_host->appfw_base, st.saved_stock_look);
                for (uint32_t i = 0u; i < A7M4_CLK_SLIDER_COUNT; ++i) {
                    g_saved_st_sliders[i] = clk_clamp_slider(i, (int32_t)st.saved_st_sliders[i]);
                }
            }
        }
    }
    clk_reload_internal_store_locked();
    clk_load_sliders_at_boot_locked();
}

/* ---------- Runtime Sony libInfraFsys.so (PrFILE2) Resolution (Zero DT_NEEDED) ---------- */
static void clk_fsys_resolve_locked(void) {
    if (g_fsys.fsys_ok) return;
    if (!g_fsys.dl_fsys) {
        g_fsys.dl_fsys = dlopen("/usr/lib/libInfraFsys.so", RTLD_LAZY | RTLD_NOLOAD);
    }
    void *fh = g_fsys.dl_fsys ? g_fsys.dl_fsys : RTLD_DEFAULT;
    g_fsys.get_drives = (fsys_get_mount_drives_fn)dlsym(fh, "Fsys_GetMountDrives");
    g_fsys.find_first = (fsys_find_first_fn)dlsym(fh, "Fsys_FindFirst");
    g_fsys.find_next  = (fsys_find_next_fn)dlsym(fh, "Fsys_FindNext");
    g_fsys.open_fn    = (fsys_open_fn)dlsym(fh, "Fsys_Open");
    g_fsys.read_fn    = (fsys_read_fn)dlsym(fh, "Fsys_Read");
    g_fsys.close_fn   = (fsys_close_fn)dlsym(fh, "Fsys_Close");
    if (g_fsys.get_drives && g_fsys.find_first && g_fsys.find_next &&
        g_fsys.open_fn && g_fsys.read_fn && g_fsys.close_fn) {
        g_fsys.fsys_ok = 1;
    }
    if (!g_fsys.mpr_msidconv) {
        if (!g_fsys.dl_mpr) {
            g_fsys.dl_mpr = dlopen("/usr/lib/libmpr.so", RTLD_LAZY | RTLD_NOLOAD);
        }
        void *mh = g_fsys.dl_mpr ? g_fsys.dl_mpr : RTLD_DEFAULT;
        g_fsys.mpr_msidconv = dlsym(mh, "_ZN3mpr10g_msidconvE");
    }
}

static void clk_fsys_release_locked(void) {
    if (g_fsys.dl_fsys) {
        dlclose(g_fsys.dl_fsys);
        g_fsys.dl_fsys = NULL;
    }
    if (g_fsys.dl_mpr) {
        dlclose(g_fsys.dl_mpr);
        g_fsys.dl_mpr = NULL;
    }
    g_fsys.fsys_ok = 0;
    g_fsys.mpr_msidconv = NULL;
}

static char clk_fsys_resolve_slot_drive_locked(uint32_t phys_slot, uint32_t mask) {
    if (phys_slot > 1u || mask == 0u) return 0;
    if (g_host && g_host->appfw_base) {
        if (!g_fsys.mpr_msidconv) {
            /* Fail-closed in camera runtime: never guess 'A'+phys_slot when mpr_msidconv is unavailable. */
            return 0;
        }
        uint32_t media_id = *(const volatile uint32_t *)(g_host->appfw_base + 0x7FDB188U + (phys_slot ? 0x70U : 0U));
        if (media_id == 0u || media_id == 0xFFFFFFFFu) {
            /* Media slot is empty: never fall back to the other slot's drive letter. */
            return 0;
        }
        const unsigned char *tbl = (const unsigned char *)g_fsys.mpr_msidconv;
        for (uint32_t i = 0u; i < 4u; ++i) {
            uint32_t mid = *(const volatile uint32_t *)(tbl + i * 128u + 124u);
            unsigned char drv = tbl[i * 128u];
            if (mid == media_id && drv >= 'A' && drv <= 'Z') {
                if (mask & (1u << (drv - 'A'))) return (char)drv;
            }
        }
        return 0;
    }
    if (mask & (1u << phys_slot)) return (char)('A' + phys_slot);
    return 0;
}

/* ---------- Mode C Dynamic Select-Row Icons (UI-thread ONLY, Shell-owned resident pool) ---------- */
static const uint16_t k_sony_box_pal_norm[16] = {
    0x0000u, 0x0004u, 0x0009u, 0x000Du, 0x000Fu, 0x222Fu, 0x333Fu, 0x444Fu,
    0x555Fu, 0x666Fu, 0x777Fu, 0x888Fu, 0x999Fu, 0xAAAFu, 0xCCCFu, 0xDDDFu,
};

static const uint16_t k_sony_box_pal_sel[16] = {
    0x0000u, 0x0004u, 0x0009u, 0x000Du, 0x000Fu, 0x210Fu, 0x311Fu, 0x421Fu,
    0x521Fu, 0x631Fu, 0x731Fu, 0x842Fu, 0x942Fu, 0xA52Fu, 0xC53Fu, 0xD63Fu,
};

/* Compact 5x7 uppercase glyph bitmap (rows bit4..bit0 = left..right): 0..9, A..Z, +, - */
static const uint8_t k_clk_font5x7[38][7] = {
    { 0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E }, /* 0 */
    { 0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E }, /* 1 */
    { 0x0E, 0x11, 0x01, 0x06, 0x08, 0x10, 0x1F }, /* 2 */
    { 0x1E, 0x01, 0x01, 0x0E, 0x01, 0x01, 0x1E }, /* 3 */
    { 0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02 }, /* 4 */
    { 0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E }, /* 5 */
    { 0x0E, 0x10, 0x1E, 0x11, 0x11, 0x11, 0x0E }, /* 6 */
    { 0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08 }, /* 7 */
    { 0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E }, /* 8 */
    { 0x0E, 0x11, 0x11, 0x0F, 0x01, 0x01, 0x0E }, /* 9 */
    { 0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11 }, /* A */
    { 0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E }, /* B */
    { 0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E }, /* C */
    { 0x1C, 0x12, 0x11, 0x11, 0x11, 0x12, 0x1C }, /* D */
    { 0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F }, /* E */
    { 0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10 }, /* F */
    { 0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0E }, /* G */
    { 0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11 }, /* H */
    { 0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E }, /* I */
    { 0x07, 0x02, 0x02, 0x02, 0x12, 0x12, 0x0C }, /* J */
    { 0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11 }, /* K */
    { 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F }, /* L */
    { 0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11 }, /* M */
    { 0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11 }, /* N */
    { 0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E }, /* O */
    { 0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10 }, /* P */
    { 0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D }, /* Q */
    { 0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11 }, /* R */
    { 0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E }, /* S */
    { 0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04 }, /* T */
    { 0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E }, /* U */
    { 0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04 }, /* V */
    { 0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11 }, /* W */
    { 0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11 }, /* X */
    { 0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04 }, /* Y */
    { 0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F }, /* Z */
    { 0x00, 0x04, 0x04, 0x1F, 0x04, 0x04, 0x00 }, /* + */
    { 0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00 }, /* - */
};

static int clk_glyph_index(char c) {
    if (c >= '0' && c <= '9') return (int)(c - '0');
    if (c >= 'A' && c <= 'Z') return 10 + (int)(c - 'A');
    if (c >= 'a' && c <= 'z') return 10 + (int)(c - 'a');
    if (c == '+') return 36;
    return 37; /* '-' */
}

static char clk_ascii_upper(char c) {
    return (c >= 'a' && c <= 'z') ? (char)(c - 'a' + 'A') : c;
}

static int clk_is_upper(char c) { return c >= 'A' && c <= 'Z'; }
static int clk_is_lower(char c) { return c >= 'a' && c <= 'z'; }
static int clk_is_digit(char c) { return c >= '0' && c <= '9'; }
static int clk_is_alnum(char c) { return clk_is_upper(c) || clk_is_lower(c) || clk_is_digit(c); }

/* Mirror Python derive_badge_label(): 1-3 char uppercase ASCII badge, "CL" fallback. */
static void clk_derive_badge_label(const char *name, char out[4]) {
    char compact[32];
    size_t clen = 0u;
    if (name) {
        for (size_t i = 0u; name[i] != '\0' && clen + 1u < sizeof(compact); ++i) {
            if (clk_is_alnum(name[i])) {
                compact[clen++] = clk_ascii_upper(name[i]);
            }
        }
    }
    compact[clen] = '\0';
    if (clen == 0u) {
        out[0] = 'C'; out[1] = 'L'; out[2] = '\0'; out[3] = '\0';
        return;
    }
    if (clen <= 3u) {
        for (size_t i = 0u; i < clen; ++i) out[i] = compact[i];
        out[clen] = '\0';
        return;
    }

    /* Extract token starts (word boundaries, CamelCase, letter<->digit transitions) */
    char toks[4];
    size_t tcnt = 0u;
    int prev_kind = 0; /* 0=sep, 1=upper, 2=lower, 3=digit */
    for (size_t i = 0u; name[i] != '\0' && tcnt < 3u; ++i) {
        char ch = name[i];
        int kind = clk_is_upper(ch) ? 1 : (clk_is_lower(ch) ? 2 : (clk_is_digit(ch) ? 3 : 0));
        if (kind == 0) {
            prev_kind = 0;
            continue;
        }
        int is_start = 0;
        if (prev_kind == 0) {
            is_start = 1;
        } else if (kind == 3 && prev_kind != 3) {
            is_start = 1;
        } else if (kind != 3 && prev_kind == 3) {
            is_start = 1;
        } else if (kind == 1 && prev_kind == 2) {
            is_start = 1;
        } else if (kind == 1 && prev_kind == 1 && name[i + 1u] != '\0' && clk_is_lower(name[i + 1u])) {
            is_start = 1;
        }
        if (is_start) {
            toks[tcnt++] = clk_ascii_upper(ch);
        }
        prev_kind = kind;
    }
    if (tcnt >= 2u) {
        for (size_t i = 0u; i < tcnt; ++i) out[i] = toks[i];
        out[tcnt] = '\0';
        return;
    }
    out[0] = compact[0];
    out[1] = compact[1];
    out[2] = '\0';
    out[3] = '\0';
}

/* Synthesize a pure Sony stock-style 70x35 dual-palette CLKI icon in-memory for legacy
 * 2,560 B .clk files (zero disk I/O, shares the exact same blitter & palettes as file CLKI). */
static void clk_synth_sony_box_chunk_locked(const char *badge, a7m4_clk_icon_chunk_v1_t *out) {
    const uint32_t w2 = A7M4_CLK_ICON_W * 2u; /* 140 */
    const uint32_t h2 = A7M4_CLK_ICON_H * 2u; /* 70 */
    memset(g_synth_mask2x, 0, sizeof(g_synth_mask2x));

    /* 1. Outer square frame (2x: x=38..100, y=12..62, 4 px stroke, subtle 2 px chamfered corners) */
    for (uint32_t y = 12u; y <= 62u; ++y) {
        for (uint32_t x = 38u; x <= 100u; ++x) {
            int on_border = (x < 42u || x > 96u || y < 16u || y > 58u);
            if (!on_border) continue;
            /* Chamfer outer 2 px corners */
            uint32_t dx = (x < 40u) ? (40u - x) : ((x > 98u) ? (x - 98u) : 0u);
            uint32_t dy = (y < 14u) ? (14u - y) : ((y > 60u) ? (y - 60u) : 0u);
            if (dx + dy > 2u) continue;
            /* Clear top-right corner gap for the 4-point Sony star */
            if (x >= 82u && y <= 28u) continue;
            g_synth_mask2x[y * w2 + x] = 255u;
        }
    }

    /* 2. Sony 4-point star at (95, 15) with outer_r=12, inner_r=4 */
    for (int y = 3; y <= 27; ++y) {
        int ay = (y >= 15) ? (y - 15) : (15 - y);
        for (int x = 83; x <= 107; ++x) {
            int ax = (x >= 95) ? (x - 95) : (95 - x);
            if ((ax + 2 * ay <= 12) || (2 * ax + ay <= 12)) {
                g_synth_mask2x[(uint32_t)y * w2 + (uint32_t)x] = 255u;
            }
        }
    }

    /* 3. Centered bold badge glyphs inside inner box (center (69, 39)) */
    size_t blen = strlen(badge);
    if (blen == 0u) { badge = "CL"; blen = 2u; }
    if (blen > 3u) blen = 3u;
    uint32_t sx = (blen <= 2u) ? 4u : 3u;
    uint32_t sy = 4u;
    uint32_t gw = 5u * sx;
    uint32_t gh = 7u * sy;
    uint32_t gap = (blen <= 2u) ? 4u : 2u;
    uint32_t total_w = (uint32_t)blen * gw + ((uint32_t)blen - 1u) * gap;
    int x0 = 69 - (int)(total_w / 2u);
    int y0 = 39 - (int)(gh / 2u);
    for (size_t gi = 0u; gi < blen; ++gi) {
        const uint8_t *rows = k_clk_font5x7[clk_glyph_index(badge[gi])];
        int gx = x0 + (int)(gi * (gw + gap));
        for (uint32_t ry = 0u; ry < 7u; ++ry) {
            uint8_t bits = rows[ry];
            for (uint32_t rx = 0u; rx < 5u; ++rx) {
                if ((bits & (1u << (4u - rx))) == 0u) continue;
                int px = gx + (int)(rx * sx);
                int py = y0 + (int)(ry * sy);
                for (uint32_t dy = 0u; dy < sy; ++dy) {
                    for (uint32_t dx = 0u; dx < sx; ++dx) {
                        int fx = px + (int)dx;
                        int fy = py + (int)dy;
                        if (fx >= 0 && fx < (int)w2 && fy >= 0 && fy < (int)h2) {
                            g_synth_mask2x[(uint32_t)fy * w2 + (uint32_t)fx] = 255u;
                        }
                    }
                }
            }
        }
    }

    /* 4. Downsample 2x -> 1x (70x35) and apply 1 px dark outline + AA halo */
    uint8_t fg[A7M4_CLK_ICON_H][A7M4_CLK_ICON_W];
    for (uint32_t y = 0u; y < A7M4_CLK_ICON_H; ++y) {
        for (uint32_t x = 0u; x < A7M4_CLK_ICON_W; ++x) {
            uint32_t s = (uint32_t)g_synth_mask2x[(2u * y) * w2 + (2u * x)] +
                         (uint32_t)g_synth_mask2x[(2u * y) * w2 + (2u * x + 1u)] +
                         (uint32_t)g_synth_mask2x[(2u * y + 1u) * w2 + (2u * x)] +
                         (uint32_t)g_synth_mask2x[(2u * y + 1u) * w2 + (2u * x + 1u)];
            fg[y][x] = (uint8_t)(s >> 2);
        }
    }

    memset(out, 0, sizeof(*out));
    out->magic = A7M4_CLK_ICON_MAGIC;
    out->version = A7M4_CLK_ICON_VERSION;
    out->format = A7M4_CLK_ICON_FMT_IDX4_DUAL;
    out->width = A7M4_CLK_ICON_W;
    out->height = A7M4_CLK_ICON_H;
    out->payload_bytes = A7M4_CLK_ICON_PAYLOAD_BYTES;
    memcpy(out->pal_norm, k_sony_box_pal_norm, sizeof(k_sony_box_pal_norm));
    memcpy(out->pal_sel, k_sony_box_pal_sel, sizeof(k_sony_box_pal_sel));

    size_t pi = 0u;
    for (uint32_t y = 0u; y < A7M4_CLK_ICON_H; ++y) {
        for (uint32_t x = 0u; x < A7M4_CLK_ICON_W; x += 2u) {
            uint8_t pair_idx[2];
            for (uint32_t sub = 0u; sub < 2u; ++sub) {
                uint32_t cx = x + sub;
                uint8_t v = fg[y][cx];
                if (v >= 36u) {
                    uint32_t lvl = 5u + (((uint32_t)(v - 36u) * 10u + 99u) / 199u);
                    if (lvl > 15u) lvl = 15u;
                    pair_idx[sub] = (uint8_t)lvl;
                } else {
                    uint32_t nc = 0u;
                    if (y > 0u && fg[y - 1u][cx] > nc) nc = fg[y - 1u][cx];
                    if (y + 1u < A7M4_CLK_ICON_H && fg[y + 1u][cx] > nc) nc = fg[y + 1u][cx];
                    if (cx > 0u && fg[y][cx - 1u] > nc) nc = fg[y][cx - 1u];
                    if (cx + 1u < A7M4_CLK_ICON_W && fg[y][cx + 1u] > nc) nc = fg[y][cx + 1u];
                    uint32_t nd = 0u;
                    if (y > 0u && cx > 0u && fg[y - 1u][cx - 1u] > nd) nd = fg[y - 1u][cx - 1u];
                    if (y > 0u && cx + 1u < A7M4_CLK_ICON_W && fg[y - 1u][cx + 1u] > nd) nd = fg[y - 1u][cx + 1u];
                    if (y + 1u < A7M4_CLK_ICON_H && cx > 0u && fg[y + 1u][cx - 1u] > nd) nd = fg[y + 1u][cx - 1u];
                    if (y + 1u < A7M4_CLK_ICON_H && cx + 1u < A7M4_CLK_ICON_W && fg[y + 1u][cx + 1u] > nd) nd = fg[y + 1u][cx + 1u];
                    uint32_t nd_scaled = (nd * 72u) / 100u;
                    uint32_t os = (nc >= nd_scaled) ? nc : nd_scaled;
                    if (os >= 115u) pair_idx[sub] = 4u;
                    else if (os >= 64u) pair_idx[sub] = 3u;
                    else if (os >= 30u) pair_idx[sub] = 2u;
                    else if (os >= 13u) pair_idx[sub] = 1u;
                    else pair_idx[sub] = 0u;
                }
            }
            out->pixels[pi++] = (uint8_t)((pair_idx[0] << 4) | pair_idx[1]);
        }
    }
}

static inline uint64_t clk_icon_cache_key(uint32_t crc, uint8_t is_synth) {
    return ((uint64_t)is_synth << 32) | (uint64_t)crc;
}

static inline void clk_set_select_row_icons_atomic(uint64_t row_obj[16],
                                                   uint32_t res_norm,
                                                   uint32_t res_sel) {
    _Static_assert(sizeof(uint64_t) == 8u, "64-bit atomic icon pair");
    /* row_obj[4] is byte offset +0x20 (r[8]=res_norm in low 32b, r[9]=res_sel in high 32b). */
    uint64_t pair = ((uint64_t)res_sel << 32) | (uint64_t)res_norm;
    __atomic_store_n(&row_obj[4], pair, __ATOMIC_RELEASE);
}

static inline void clk_publish_look_row_icons(uint32_t store_idx,
                                              uint32_t res_norm,
                                              uint32_t res_sel) {
    if (!g_host || store_idx >= A7M4_CLK_MAX_LOOKS) return;
    if (g_host->select_row_objs) {
        clk_set_select_row_icons_atomic(g_host->select_row_objs[1u + store_idx], res_norm, res_sel);
    }
    if (g_host->merged_cl_rows) {
        clk_set_select_row_icons_atomic(g_host->merged_cl_rows[A7M4_CLK_MERGED_CUSTOM_OFF + store_idx],
                                        res_norm, res_sel);
    }
}

static int clk_icon_neg_contains_locked(uint64_t key) {
    for (uint32_t i = 0u; i < g_icon_neg_count; ++i) {
        if (g_icon_neg_keys[i] == key) return 1;
    }
    return 0;
}

static void clk_icon_neg_add_locked(uint64_t key) {
    if (clk_icon_neg_contains_locked(key)) return;
    if (g_icon_neg_count < A7M4_CLK_MAX_LOOKS) {
        g_icon_neg_keys[g_icon_neg_count++] = key;
    }
}

static void clk_destroy_icon_slot_locked(clk_icon_slot_t *slot) {
    if (!slot || !g_host || !g_host->appfw_base) return;
    typedef void (*imgdata_dtor_fn)(void *);
    imgdata_dtor_fn img_dtor = (imgdata_dtor_fn)(g_host->appfw_base + CLK_IMGDATA_DTOR_VA);
    if (slot->has_norm) {
        img_dtor(slot->img_norm);
    }
    if (slot->has_sel) {
        img_dtor(slot->img_sel);
    }
    memset(slot, 0, sizeof(*slot));
}

static int clk_create_icon_from_pal_locked(void *img_buf,
                                           const a7m4_clk_icon_chunk_v1_t *chunk,
                                           const uint16_t pal16[16],
                                           uint32_t *out_res_id) {
    if (!g_host || !g_host->appfw_base || !img_buf || !chunk || !pal16 || !out_res_id) return -1;
    uintptr_t base = g_host->appfw_base;

    typedef void     (*img_ctor_fn)(void *);
    typedef void     (*img_dtor_fn)(void *);
    typedef void     (*param_ctor_fn)(void *, uint32_t, uint32_t, uint32_t);
    typedef uint32_t (*resmgr_create_fn)(const void *, void *);
    typedef void    *(*sys_get_fn)(void *);
    typedef void    *(*gfx_int_fn)(void *);
    typedef int      (*bmp_lock_fn)(void *, int, void **);
    typedef void     (*bmp_unlock_fn)(void *);
    typedef uint32_t (*get_resid_fn)(const void *);

    img_ctor_fn      img_ctor      = (img_ctor_fn)(base + CLK_IMGDATA_CTOR_VA);
    img_dtor_fn      img_dtor      = (img_dtor_fn)(base + CLK_IMGDATA_DTOR_VA);
    param_ctor_fn    param_ctor    = (param_ctor_fn)(base + CLK_CREATE_IMG_PARAM_VA);
    resmgr_create_fn resmgr_create = (resmgr_create_fn)(base + CLK_RESMGR_CREATE_IMG_VA);
    sys_get_fn       sys_get       = (sys_get_fn)(base + CLK_IMGDATA_SYS_GET_VA);
    gfx_int_fn       gfx_int       = (gfx_int_fn)(base + CLK_GFXIMG_GET_INT_VA);
    bmp_lock_fn      bmp_lock      = (bmp_lock_fn)(base + CLK_BMP_WRITE_LOCK_VA);
    bmp_unlock_fn    bmp_unlock    = (bmp_unlock_fn)(base + CLK_BMP_WRITE_UNLOCK_VA);
    get_resid_fn     get_resid     = (get_resid_fn)(base + CLK_IMGDATA_GET_RESID_VA);

    img_ctor(img_buf);

    uint64_t param[8]; /* CreateImageParam writes 36 B (+0x00..+0x23); 64 B leaves safe headroom */
    memset(param, 0, sizeof(param));
    param_ctor(param, A7M4_CLK_ICON_STRIDE, A7M4_CLK_ICON_H, 7u /* RGBA4444 */);

    void *bmp = NULL;
    int locked = 0;

    if ((resmgr_create(param, img_buf) & 0xFFu) == 0u) goto fail;
    void *gfx = sys_get(img_buf);
    if (!gfx) goto fail;
    bmp = gfx_int(gfx);
    if (!bmp) goto fail;

    void *pixels = NULL;
    int lrc = bmp_lock(bmp, -1, &pixels);
    if (lrc == 0) locked = 1;
    if (!locked || !pixels) goto fail;

    uint16_t *dst = (uint16_t *)pixels;
    memset(dst, 0, (size_t)A7M4_CLK_ICON_STRIDE * A7M4_CLK_ICON_H * sizeof(uint16_t));

    const uint8_t *src = chunk->pixels;
    size_t pi = 0u;
    for (uint32_t y = 0u; y < A7M4_CLK_ICON_H; ++y) {
        uint16_t *row_dst = dst + y * A7M4_CLK_ICON_STRIDE + A7M4_CLK_ICON_XOFF;
        for (uint32_t x = 0u; x < A7M4_CLK_ICON_W; x += 2u) {
            uint8_t b = src[pi++];
            row_dst[x]      = pal16[(b >> 4) & 0x0Fu]; /* high nibble = even x */
            row_dst[x + 1u] = pal16[b & 0x0Fu];        /* low nibble  = odd  x */
        }
    }

    bmp_unlock(bmp);
    locked = 0;

    uint32_t rid = get_resid(img_buf);
    if (rid == 0u || rid == 0xFFFFFFFFu) goto fail;

    *out_res_id = rid;
    return 0;

fail:
    if (locked && bmp) bmp_unlock(bmp);
    img_dtor(img_buf);
    *out_res_id = 0u;
    return -1;
}

static int clk_find_live_icon_slot_locked(const clk_icon_slot_t *slots,
                                          uint32_t icon_crc, uint8_t is_synth) {
    for (uint32_t s = 0u; s < A7M4_CLK_MAX_LOOKS; ++s) {
        if (slots[s].has_norm && slots[s].has_sel &&
            slots[s].is_synth == is_synth &&
            slots[s].icon_crc32 == icon_crc) {
            return (int)s;
        }
    }
    return -1;
}

/* Synchronize Screen 217 select_row_objs[1..47][8/9] with resident shell-owned icon_slots[].
 * Entries with a valid file CLKI chunk render their embedded icon (is_synth=0); legacy 2,560 B
 * entries (or corrupt CLKI) automatically synthesize a Sony stock-style box badge icon from
 * entry.name (is_synth=1), falling back to stock ST only if GRM createImage fails.
 * MUST ONLY be invoked on Sony's UI thread (ResourceManager / CacheManager is lock-free). */
static void clk_sync_select_icons_locked(void) {
    if (!g_host || !g_host->appfw_base || !g_host->select_row_objs || !g_host->icon_slots) return;
    if (g_cold_boot_init) return;

    clk_icon_slot_t *slots = g_host->icon_slots;
    uint32_t count = g_store_count;
    if (count > A7M4_CLK_MAX_LOOKS) count = A7M4_CLK_MAX_LOOKS;

    /* 1. Compute target (is_synth, key) for each store entry & mark matching live slots. */
    uint8_t  slot_keep[A7M4_CLK_MAX_LOOKS];
    int      row_slot[A7M4_CLK_MAX_LOOKS];
    uint32_t want_crcs[A7M4_CLK_MAX_LOOKS];
    uint8_t  want_synth[A7M4_CLK_MAX_LOOKS];
    char     want_badges[A7M4_CLK_MAX_LOOKS][4];
    memset(slot_keep, 0, sizeof(slot_keep));
    for (uint32_t i = 0u; i < count; ++i) {
        row_slot[i] = -1;
        want_badges[i][0] = '\0';
        if (g_store[i].has_icon) {
            want_synth[i] = 0u;
            want_crcs[i]  = g_store[i].icon_crc32;
        } else {
            clk_derive_badge_label(g_store[i].name, want_badges[i]);
            want_synth[i] = 1u;
            want_crcs[i]  = clk_crc32_update(0xA704C1C0u,
                                             (const uint8_t *)want_badges[i],
                                             strlen(want_badges[i]));
        }
        int s = clk_find_live_icon_slot_locked(slots, want_crcs[i], want_synth[i]);
        if (s >= 0) {
            slot_keep[s] = 1u;
            row_slot[i] = s;
        }
    }

    /* 2. Atomically publish matched live icons & reset unmapped/unused rows to stock ST
     *    BEFORE destroying any obsolete slot so Sony UI never dereferences a freed ResID. */
    for (uint32_t i = 0u; i < A7M4_CLK_MAX_LOOKS; ++i) {
        if (i < count && row_slot[i] >= 0) {
            const clk_icon_slot_t *sl = &slots[row_slot[i]];
            clk_publish_look_row_icons(i, sl->res_norm, sl->res_sel);
        } else {
            clk_publish_look_row_icons(i, A7M4_CLK_STOCK_ST_ICON_NORM, A7M4_CLK_STOCK_ST_ICON_SEL);
        }
    }

    /* 3. Destroy unreferenced slots in-place to reclaim GRM bitmap memory. */
    for (uint32_t s = 0u; s < A7M4_CLK_MAX_LOOKS; ++s) {
        if ((slots[s].has_norm || slots[s].has_sel) && !slot_keep[s]) {
            clk_destroy_icon_slot_locked(&slots[s]);
        }
    }

    /* 4. Lazily create missing icons in-place inside free resident slots. */
    for (uint32_t i = 0u; i < count; ++i) {
        if (row_slot[i] >= 0) continue;

        uint32_t want_crc = want_crcs[i];
        uint8_t  is_synth = want_synth[i];
        uint64_t neg_key  = clk_icon_cache_key(want_crc, is_synth);
        if (clk_icon_neg_contains_locked(neg_key)) continue;

        /* Reuse if an earlier entry in this same pass already created the identical icon/badge. */
        int dup_s = clk_find_live_icon_slot_locked(slots, want_crc, is_synth);
        if (dup_s >= 0) {
            clk_publish_look_row_icons(i, slots[dup_s].res_norm, slots[dup_s].res_sel);
            continue;
        }

        int free_s = -1;
        for (uint32_t s = 0u; s < A7M4_CLK_MAX_LOOKS; ++s) {
            if (!slots[s].has_norm && !slots[s].has_sel) {
                free_s = (int)s;
                break;
            }
        }
        if (free_s < 0) break;

        a7m4_clk_icon_chunk_v1_t local_chunk;
        const a7m4_clk_icon_chunk_v1_t *chunk = NULL;
        uint8_t raw[A7M4_CLK_FILE_MAX_SIZE];
        if (!is_synth) {
            char full[512];
            snprintf(full, sizeof(full), "%.127s/%.63s", g_host->store_dir, g_store[i].filename);
            size_t raw_len = 0u;
            uint32_t icrc = 0u;
            if (clk_read_clk_file(full, raw, &raw_len) != 0 ||
                raw_len != A7M4_CLK_FILE_WITH_ICON_SIZE ||
                clk_validate_icon_chunk(raw + A7M4_CLK_FILE_SIZE, A7M4_CLK_ICON_CHUNK_SIZE, &icrc) != 0 ||
                icrc != want_crc) {
                clk_icon_neg_add_locked(neg_key);
                continue;
            }
            chunk = (const a7m4_clk_icon_chunk_v1_t *)(raw + A7M4_CLK_FILE_SIZE);
        } else {
            clk_synth_sony_box_chunk_locked(want_badges[i], &local_chunk);
            chunk = &local_chunk;
        }

        uint16_t pal_norm[16];
        uint16_t pal_sel[16];
        memcpy(pal_norm, chunk->pal_norm, sizeof(pal_norm));
        memcpy(pal_sel, chunk->pal_sel, sizeof(pal_sel));

        clk_icon_slot_t *sl = &slots[free_s];
        memset(sl, 0, sizeof(*sl));

        uint32_t res_norm = 0u, res_sel = 0u;
        if (clk_create_icon_from_pal_locked(sl->img_norm, chunk, pal_norm, &res_norm) != 0) {
            memset(sl, 0, sizeof(*sl));
            clk_icon_neg_add_locked(neg_key);
            continue;
        }
        sl->has_norm = 1u;
        sl->res_norm = res_norm;

        if (clk_create_icon_from_pal_locked(sl->img_sel, chunk, pal_sel, &res_sel) != 0) {
            clk_destroy_icon_slot_locked(sl);
            clk_icon_neg_add_locked(neg_key);
            continue;
        }
        sl->has_sel = 1u;
        sl->res_sel = res_sel;
        sl->icon_crc32 = want_crc;
        sl->is_synth = is_synth;

        clk_publish_look_row_icons(i, res_norm, res_sel);
    }

    g_icons_dirty = 0;
}

static int clk_fsys_read_clk_locked(const char *fsys_path, uint32_t expected_size,
                                    uint8_t buf[A7M4_CLK_FILE_MAX_SIZE], size_t *out_len) {
    if (!g_fsys.fsys_ok || !fsys_path || !fsys_path[0]) return -1;
    if (expected_size != A7M4_CLK_FILE_SIZE && expected_size != A7M4_CLK_FILE_WITH_ICON_SIZE) {
        return -3;
    }
    uint64_t handle = 0u;
    if (g_fsys.open_fn(fsys_path, &handle, 1 /* O_RDONLY */) != 0 || handle == 0u) {
        return -1;
    }
    size_t got = 0u;
    while (got < (size_t)expected_size) {
        int32_t r = g_fsys.read_fn(handle, buf + got, (uint32_t)((size_t)expected_size - got));
        if (r <= 0) break;
        got += (size_t)r;
    }
    (void)g_fsys.close_fn(handle);
    if (got != (size_t)expected_size) return -2;
    if (out_len) *out_len = got;
    return 0;
}

static void clk_slot_append_unique_locked(clk_slot_scan_t *sc, const clk_entry_t *ent) {
    if (!sc || !ent) return;
    for (uint32_t j = 0u; j < sc->count; ++j) {
        if (sc->files[j].crc32 == ent->crc32) {
            /* Prefer icon-bearing .clk (3,872 B) over recipe-only .clk (2,560 B); tie-break deterministically. */
            if (!sc->files[j].has_icon && ent->has_icon) {
                sc->files[j] = *ent;
            } else if (sc->files[j].has_icon && ent->has_icon &&
                       sc->files[j].icon_crc32 != ent->icon_crc32 &&
                       strcmp(ent->filename, sc->files[j].filename) < 0) {
                sc->files[j] = *ent;
            }
            return;
        }
    }
    if (sc->count >= A7M4_CLK_MAX_LOOKS) return;
    sc->files[sc->count++] = *ent;
}

static void clk_scan_fsys_folder_locked(clk_slot_scan_t *sc, char drive, const char *rel_dir) {
    char pattern[160];
    snprintf(pattern, sizeof(pattern), "%c:/%s/*.*", drive, rel_dir);

    uint8_t *find_buf = (uint8_t *)calloc(1u, 0x1000u);
    if (!find_buf) return;

    int rc = g_fsys.find_first(pattern, 0x80u, find_buf);
    uint8_t raw[A7M4_CLK_FILE_MAX_SIZE];
    uint32_t guard = 0u;
    while (rc == 0 && sc->count < A7M4_CLK_MAX_LOOKS && guard++ < 512u) {
        const char *fname = *(const char *const *)(find_buf + 0x00u);
        uint64_t fsize    = *(const uint64_t *)(find_buf + 0x08u);
        uint8_t  fattr    = find_buf[0x26u];
        int valid_sz = (fsize == (uint64_t)A7M4_CLK_FILE_SIZE ||
                        fsize == (uint64_t)A7M4_CLK_FILE_WITH_ICON_SIZE);
        if ((fattr & 0x10u) == 0u && fname && valid_sz && clk_has_ext_ci(fname)) {
            char full[256];
            snprintf(full, sizeof(full), "%c:/%s/%.127s", drive, rel_dir, fname);
            size_t raw_len = 0u;
            if (clk_fsys_read_clk_locked(full, (uint32_t)fsize, raw, &raw_len) == 0) {
                clk_entry_t ent;
                if (clk_parse_and_validate_buf(raw, raw_len, fname, &ent) == 0) {
                    snprintf(ent.full_path, sizeof(ent.full_path), "%s", full);
                    ent.via_fsys = 1u;
                    clk_slot_append_unique_locked(sc, &ent);
                }
            }
        }
        rc = g_fsys.find_next(find_buf);
    }
    free(find_buf);
}

static void clk_read_slots_conf_locked(char out_roots[2][128]) {
    out_roots[0][0] = '\0';
    out_roots[1][0] = '\0';
    if (!g_host) return;
    if (g_host->slot_override[0][0] != '\0') {
        snprintf(out_roots[0], 128u, "%s", g_host->slot_override[0]);
    }
    if (g_host->slot_override[1][0] != '\0') {
        snprintf(out_roots[1], 128u, "%s", g_host->slot_override[1]);
    }
    char conf_path[256];
    snprintf(conf_path, sizeof(conf_path), "%.127s/slots.conf", g_host->store_dir);
    FILE *fp = fopen(conf_path, "r");
    if (!fp) return;
    char line[256];
    while (fgets(line, sizeof(line), fp)) {
        size_t len = strlen(line);
        while (len > 0u && (line[len - 1u] == '\n' || line[len - 1u] == '\r' || line[len - 1u] == ' ')) {
            line[--len] = '\0';
        }
        if (strncmp(line, "slot1=", 6u) == 0 && out_roots[0][0] == '\0') {
            snprintf(out_roots[0], 128u, "%.127s", line + 6u);
        } else if (strncmp(line, "slot2=", 6u) == 0 && out_roots[1][0] == '\0') {
            snprintf(out_roots[1], 128u, "%.127s", line + 6u);
        }
    }
    fclose(fp);
}

static void clk_scan_posix_folder_locked(clk_slot_scan_t *sc, const char *dir_path) {
    DIR *dp = opendir(dir_path);
    if (!dp) return;
    struct dirent *de;
    uint8_t raw[A7M4_CLK_FILE_MAX_SIZE];
    while ((de = readdir(dp)) != NULL) {
        if (!clk_has_ext_ci(de->d_name)) continue;
        if (sc->count >= A7M4_CLK_MAX_LOOKS) break;
        char full[512];
        snprintf(full, sizeof(full), "%.190s/%.63s", dir_path, de->d_name);
        size_t raw_len = 0u;
        if (clk_read_clk_file(full, raw, &raw_len) != 0) continue;
        clk_entry_t ent;
        if (clk_parse_and_validate_buf(raw, raw_len, de->d_name, &ent) != 0) continue;
        snprintf(ent.full_path, sizeof(ent.full_path), "%.255s", full);
        ent.via_fsys = 0u;
        clk_slot_append_unique_locked(sc, &ent);
    }
    closedir(dp);
}

static void clk_scan_slot_locked(uint32_t slot, int preserve_feedback) {
    slot &= 1u;
    clk_slot_scan_t *sc = &g_slot_scan[slot];
    char prev_status[48];
    snprintf(prev_status, sizeof(prev_status), "%s", sc->status);

    sc->count = 0u;
    sc->mounted = 0;

    char conf_roots[2][128];
    clk_read_slots_conf_locked(conf_roots);
    if (conf_roots[slot][0] != '\0') {
        if (clk_is_dir(conf_roots[slot])) {
            sc->mounted = 1;
            char dir1[256], dir2[256];
            snprintf(dir1, sizeof(dir1), "%.127s/%s", conf_roots[slot], A7M4_CLK_CARD_REL_DIR);
            snprintf(dir2, sizeof(dir2), "%.127s/SONY/PRO/CLK", conf_roots[slot]);
            clk_scan_posix_folder_locked(sc, dir1);
            clk_scan_posix_folder_locked(sc, dir2);
        }
    } else {
        clk_fsys_resolve_locked();
        if (g_fsys.fsys_ok) {
            uint32_t mask = g_fsys.get_drives();
            char drv = clk_fsys_resolve_slot_drive_locked(slot, mask);
            if (drv >= 'A' && drv <= 'Z') {
                sc->mounted = 1;
                clk_scan_fsys_folder_locked(sc, drv, A7M4_CLK_CARD_REL_DIR);
                clk_scan_fsys_folder_locked(sc, drv, "SONY/PRO/CLK");
            }
        }
    }

    if (sc->count > 1u) {
        qsort(sc->files, sc->count, sizeof(clk_entry_t), clk_entry_cmp);
    }

    if (!sc->mounted) {
        snprintf(sc->status, sizeof(sc->status), "%s", clk_tr("No Card", "未插卡", "未插卡"));
    } else if (sc->count == 0u) {
        snprintf(sc->status, sizeof(sc->status), "%s", clk_tr("No .clk", "无文件", "無檔案"));
    } else if (!preserve_feedback || prev_status[0] == '\0') {
        snprintf(sc->status, sizeof(sc->status), "%u .clk", sc->count);
    } else {
        snprintf(sc->status, sizeof(sc->status), "%s", prev_status);
    }
    clk_sync_menu_row_counts_locked();
}

/* Import one file into /cert/clk/ with full content dedup + same-recipe/same-name in-place update.
 * Returns: 2=updated existing entry, 1=newly imported, 0=skipped (identical recipe+icon), -1=error/full. */
static int clk_import_one_locked(const clk_entry_t *card_ent) {
    if (!g_host || !card_ent || card_ent->full_path[0] == '\0') return -1;
    int existing_crc_idx = clk_find_store_by_crc_locked(card_ent->crc32);
    if (existing_crc_idx >= 0 && clk_entry_content_eq(&g_store[existing_crc_idx], card_ent)) {
        return 0;
    }

    char safe_name[64];
    int target_idx = -1;
    if (existing_crc_idx >= 0) {
        /* Same recipe CRC with updated/added/removed icon: overwrite in-place even if renamed or store is full. */
        snprintf(safe_name, sizeof(safe_name), "%s", g_store[existing_crc_idx].filename);
        target_idx = existing_crc_idx;
    } else {
        clk_sanitize_filename(card_ent->filename, safe_name);
        target_idx = clk_find_store_by_filename_locked(safe_name);
        if (target_idx < 0 && g_store_count >= A7M4_CLK_MAX_LOOKS) return -1;
    }

    uint8_t raw[A7M4_CLK_FILE_MAX_SIZE];
    size_t raw_len = 0u;
    uint32_t exp_sz = (card_ent->file_size == A7M4_CLK_FILE_WITH_ICON_SIZE)
                          ? A7M4_CLK_FILE_WITH_ICON_SIZE
                          : A7M4_CLK_FILE_SIZE;
    int rd_rc = card_ent->via_fsys
                    ? clk_fsys_read_clk_locked(card_ent->full_path, exp_sz, raw, &raw_len)
                    : clk_read_clk_file(card_ent->full_path, raw, &raw_len);
    if (rd_rc != 0) return -1;
    clk_entry_t ent;
    if (clk_parse_and_validate_buf(raw, raw_len, safe_name, &ent) != 0) return -1;

    char dst_path[256];
    snprintf(dst_path, sizeof(dst_path), "%.127s/%.63s", g_host->store_dir, safe_name);
    if (clk_write_atomic(g_host->store_dir, ".import.tmp", dst_path, raw, raw_len) != 0) {
        return -1;
    }
    /* Update in-memory store table so batch imports avoid O(N^2) directory rescans. */
    if (target_idx >= 0) {
        g_store[target_idx] = ent;
        g_icons_dirty = 1;
        return 2;
    } else if (g_store_count < A7M4_CLK_MAX_LOOKS) {
        g_store[g_store_count++] = ent;
        g_icons_dirty = 1;
    }
    return 1;
}

static void clk_sync_from_slot_locked(uint32_t slot, uint32_t *out_imported, uint32_t *out_removed) {
    slot &= 1u;
    clk_slot_scan_t *sc = &g_slot_scan[slot];
    uint32_t imported = 0u, removed = 0u;
    if (!g_host || sc->count == 0u) {
        if (out_imported) *out_imported = 0u;
        if (out_removed) *out_removed = 0u;
        return;
    }

    uint32_t n = sc->count;
    if (n > A7M4_CLK_MAX_LOOKS) n = A7M4_CLK_MAX_LOOKS;

    /* Phase 1: buffer and verify every card file into RAM once (<= 47 * 3872 B = ~178 KB).
     * Eliminates Phase 1->3 card-removal TOCTOU; OOM or any I/O/CRC failure aborts with zero deletions. */
    uint8_t *staged = (uint8_t *)malloc((size_t)n * A7M4_CLK_FILE_MAX_SIZE);
    if (!staged) {
        if (out_imported) *out_imported = 0u;
        if (out_removed) *out_removed = 0u;
        return;
    }
    char safe_names[A7M4_CLK_MAX_LOOKS][64];
    clk_entry_t staged_entries[A7M4_CLK_MAX_LOOKS];
    for (uint32_t j = 0u; j < n; ++j) {
        uint8_t *dst_buf = staged + (size_t)j * A7M4_CLK_FILE_MAX_SIZE;
        size_t raw_len = 0u;
        uint32_t exp_sz = (sc->files[j].file_size == A7M4_CLK_FILE_WITH_ICON_SIZE)
                              ? A7M4_CLK_FILE_WITH_ICON_SIZE
                              : A7M4_CLK_FILE_SIZE;
        int rd_rc = sc->files[j].via_fsys
                        ? clk_fsys_read_clk_locked(sc->files[j].full_path, exp_sz, dst_buf, &raw_len)
                        : clk_read_clk_file(sc->files[j].full_path, dst_buf, &raw_len);
        if (rd_rc != 0 ||
            clk_parse_and_validate_buf(dst_buf, raw_len, sc->files[j].filename, &staged_entries[j]) != 0) {
            free(staged);
            if (out_imported) *out_imported = 0u;
            if (out_removed) *out_removed = 0u;
            return;
        }
        clk_sanitize_filename(sc->files[j].filename, safe_names[j]);
    }

    /* Phase 2: atomically write all new/updated files from RAM BEFORE unlinking any existing
     * internal look, so a mid-sync write failure never destroys existing internal looks. */
    for (uint32_t j = 0u; j < n; ++j) {
        int existing = clk_find_store_by_filename_locked(safe_names[j]);
        if (existing >= 0 && clk_entry_content_eq(&g_store[existing], &staged_entries[j])) {
            continue; /* Exact recipe + icon already present on internal storage */
        }
        char dst_path[256];
        snprintf(dst_path, sizeof(dst_path), "%.127s/%.63s", g_host->store_dir, safe_names[j]);
        if (clk_write_atomic(g_host->store_dir, ".sync.tmp", dst_path,
                             staged + (size_t)j * A7M4_CLK_FILE_MAX_SIZE,
                             staged_entries[j].file_size) != 0) {
            free(staged);
            clk_reload_internal_store_locked();
            clk_sync_select_icons_locked();
            clk_save_state_locked();
            if (out_imported) *out_imported = imported;
            if (out_removed) *out_removed = 0u;
            return;
        }
        ++imported;
    }
    free(staged);

    /* Phase 3: all card looks are safely persisted on internal storage; now remove stale looks
     * whose filenames are absent from the card. */
    for (uint32_t i = 0u; i < g_store_count; ++i) {
        int keep = 0;
        for (uint32_t j = 0u; j < n; ++j) {
            if (strcmp(g_store[i].filename, safe_names[j]) == 0) {
                keep = 1;
                break;
            }
        }
        if (!keep) {
            char rm_path[512];
            snprintf(rm_path, sizeof(rm_path), "%.127s/%.63s", g_host->store_dir, g_store[i].filename);
            if (unlink(rm_path) == 0) ++removed;
        }
    }

    if (imported > 0u || removed > 0u) {
        clk_reload_internal_store_locked();
        clk_sync_select_icons_locked();
    }
    if (removed > 0u) {
        clk_prune_slider_overrides_locked();
    }
    clk_save_state_locked();
    if (out_imported) *out_imported = imported;
    if (out_removed) *out_removed = removed;
}

/* ---------- Back-Screen Layout Injection (insert 1573 & 1574 directly after stock 486) ---------- */
static inline void clk_mark_ui_thread(void) {
    if (__atomic_load_n(&g_ui_tid_valid, __ATOMIC_ACQUIRE) == 0) {
        g_ui_tid = pthread_self();
        __atomic_store_n(&g_ui_tid_valid, 1, __ATOMIC_RELEASE);
    }
}

static inline int clk_is_ui_thread(void) {
    if (__atomic_load_n(&g_ui_tid_valid, __ATOMIC_ACQUIRE) == 0) return 0;
    return pthread_equal(pthread_self(), g_ui_tid) != 0 ? 1 : 0;
}

static void clk_on_layout(uint32_t *d) {
    clk_mark_ui_thread();
    if (!d || d[1] > 8u) return;
    uint32_t *target = NULL;
    uint32_t at = 0u;

    for (uint32_t t = 0u; t < d[1]; ++t) {
        uint32_t *tab = d + 2u + 1009u * t;
        if (tab[0] > 16u) return;
        for (uint32_t g = 0u; g < tab[0]; ++g) {
            uint32_t *group = tab + 1u + 63u * g;
            if (group[2] > 30u) return;
            for (uint32_t i = 0u; i < group[2]; ++i) {
                uint32_t id = group[3u + 2u * i];
                if (id == A7M4_CLK_UI_SELECT || id == A7M4_CLK_UI_MANAGE) return;
                if (id == A7M4_CLK_STOCK_CL_UI_ID) {
                    if (target) return;
                    target = group;
                    at = i + 1u;
                }
            }
        }
    }
    if (!target || target[2] + 2u > 30u) return;

    for (uint32_t i = target[2]; i > at; --i) {
        target[3u + 2u * (i + 1u)] = target[3u + 2u * (i - 1u)];
        target[4u + 2u * (i + 1u)] = target[4u + 2u * (i - 1u)];
    }
    target[3u + 2u * at]        = A7M4_CLK_UI_SELECT;
    target[3u + 2u * (at + 1u)] = A7M4_CLK_UI_MANAGE;
    target[2] += 2u;

    uint32_t page = 0u;
    for (uint32_t t = 0u; t < d[1]; ++t) {
        uint32_t *tab = d + 2u + 1009u * t;
        for (uint32_t g = 0u; g < tab[0]; ++g) {
            uint32_t *group = tab + 1u + 63u * g;
            for (uint32_t i = 0u; i < group[2]; ++i) {
                if (i % 7u == 0u) ++page;
                group[4u + 2u * i] = page;
            }
        }
    }
    d[0] = page;
}

/* ---------- Dynamic String Resolver [0x0200FF80..0x0200FFCF] ---------- */
static void clk_on_set_str(void *sprite, uint32_t str_id) {
    clk_mark_ui_thread();
    if (!g_host || !g_host->appfw_base) return;
    typedef void (*set_text_fn)(void *, const char *);
    typedef void (*set_id_fn)(void *, uint32_t);
    set_text_fn set_text = (set_text_fn)(g_host->appfw_base + 0x1714DA0U);
    set_id_fn   set_id   = (set_id_fn)(g_host->appfw_base + 0x1716EE0U);

    if (str_id < A7M4_CLK_STR_BASE || str_id >= A7M4_CLK_STR_BASE + A7M4_CLK_STR_COUNT) {
        set_id(sprite, str_id);
        return;
    }

    char dyn[64];
    const char *text = NULL;
    uint32_t off = str_id - A7M4_CLK_STR_BASE;

    pthread_mutex_lock(&g_mu);
    uint32_t cur_slot = g_host->active_import_slot & 1u;
    if (str_id == A7M4_CLK_STR_SELECT_NONE) {
        text = "-";
    } else if (off >= 1u && off <= A7M4_CLK_MAX_LOOKS) {
        uint32_t idx = off - 1u;
        if (idx < g_store_count) {
            snprintf(dyn, sizeof(dyn), "%s", g_store[idx].name);
            text = dyn;
        } else {
            text = "--";
        }
    } else if (str_id == A7M4_CLK_STR_TITLE_SELECT) {
        text = clk_tr("\xEE\x99\xA2" "Creative Look+", "\xEE\x99\xA2" "创意外观+", "\xEE\x99\xA2" "創意風格+");
    } else if (str_id == A7M4_CLK_STR_TITLE_MANAGE) {
        text = clk_tr("\xEE\x99\xA2" "Manage Look+", "\xEE\x99\xA2" "管理创意外观+", "\xEE\x99\xA2" "管理創意風格+");
    } else if (str_id == A7M4_CLK_STR_TITLE_MEDIA) {
        text = clk_tr("Select Media", "选择存储卡", "選擇記憶卡");
    } else if (str_id == A7M4_CLK_STR_TITLE_IMPORT) {
        text = clk_tr("Import Look+", "导入创意外观+", "匯入創意風格+");
    } else if (str_id == A7M4_CLK_STR_TITLE_DELETE) {
        text = clk_tr("Delete Look+", "删除创意外观+", "刪除創意風格+");
    } else if (str_id == A7M4_CLK_STR_SLOT1) {
        text = clk_tr("Slot 1", "插槽 1", "插槽 1");
    } else if (str_id == A7M4_CLK_STR_SLOT2) {
        text = clk_tr("Slot 2", "插槽 2", "插槽 2");
    } else if (str_id == A7M4_CLK_STR_IMPORT_S1_ST) {
        if (g_del_pending_mode == CLK_DEL_MODE_ALL_749) {
            text = clk_tr("Delete all Creative Look+?",
                          "删除所有创意外观+？",
                          "刪除所有創意風格+？");
        } else if (g_del_pending_mode == CLK_DEL_MODE_SYNC_749) {
            text = clk_tr("Overwrite internal looks with card?",
                          "以存储卡覆盖机身外观？",
                          "以記憶卡覆寫機身風格？");
        } else if (g_del_pending_mode != CLK_DEL_MODE_NONE) {
            text = clk_tr("Delete this Creative Look+?",
                          "删除此创意外观+？",
                          "刪除此創意風格+？");
        } else {
            snprintf(dyn, sizeof(dyn), "%s", g_slot_scan[0].status[0] ? g_slot_scan[0].status : "--");
            text = dyn;
        }
    } else if (str_id == A7M4_CLK_STR_IMPORT_S2_ST) {
        if (g_del_pending_mode == CLK_DEL_MODE_ALL_749) {
            snprintf(dyn, sizeof(dyn), clk_tr("%u looks", "共 %u 个", "共 %u 個"), g_del_pending_count);
            text = dyn;
        } else if (g_del_pending_mode == CLK_DEL_MODE_SYNC_749) {
            snprintf(dyn, sizeof(dyn),
                     clk_tr("Slot %u: %u looks", "插槽 %u: 共 %u 个", "插槽 %u: 共 %u 個"),
                     (uint32_t)(g_del_pending_idx + 1), g_del_pending_count);
            text = dyn;
        } else if (g_del_pending_mode != CLK_DEL_MODE_NONE) {
            snprintf(dyn, sizeof(dyn), "%s%s",
                     clk_tr("File: ", "文件: ", "檔案: "), g_del_pending_name);
            text = dyn;
        } else {
            snprintf(dyn, sizeof(dyn), "%s", g_slot_scan[1].status[0] ? g_slot_scan[1].status : "--");
            text = dyn;
        }
    } else if (str_id == A7M4_CLK_STR_DELETE_STATUS) {
        snprintf(dyn, sizeof(dyn), "%u/%u", g_store_count, A7M4_CLK_MAX_LOOKS);
        text = dyn;
    } else if (str_id == A7M4_CLK_STR_IMPORT_ALL) {
        snprintf(dyn, sizeof(dyn), "%s (%u)",
                 clk_tr("Import All", "全部导入", "全部匯入"), g_slot_scan[cur_slot].count);
        text = dyn;
    } else if (str_id == A7M4_CLK_STR_IMPORT_SYNC) {
        text = clk_tr("Sync from Card", "以卡同步覆盖", "以卡同步覆寫");
    } else if (str_id == A7M4_CLK_STR_DELETE_ALL) {
        text = (g_store_count > 0u)
                   ? clk_tr("Delete All", "删除所有", "刪除所有")
                   : clk_tr("No Looks Imported", "无已导入外观", "無已匯入風格");
    } else if (str_id >= A7M4_CLK_STR_CARD_FILE_BASE &&
               str_id < A7M4_CLK_STR_CARD_FILE_BASE + A7M4_CLK_MAX_CARD_UI_FILES) {
        uint32_t cidx = str_id - A7M4_CLK_STR_CARD_FILE_BASE;
        const clk_slot_scan_t *sc = &g_slot_scan[cur_slot];
        if (cidx < sc->count) {
            int store_idx = clk_find_store_by_crc_locked(sc->files[cidx].crc32);
            int exists = (store_idx >= 0 && clk_entry_content_eq(&g_store[store_idx], &sc->files[cidx]));
            snprintf(dyn, sizeof(dyn), "%s%s", exists ? "* " : "", sc->files[cidx].name);
            text = dyn;
        } else {
            text = "--";
        }
    }
    pthread_mutex_unlock(&g_mu);

    if (text) {
        set_text(sprite, text);
    } else {
        set_id(sprite, str_id);
    }
}

/* ---------- Stock Creative Look (498/486) Dual-Mode Quick-Access/Main1 Merge & IPC Hook ---------- */
static void clk_select_confirm(uint32_t item);

static inline void clk_capture_scr_mgr(void *ctrl) {
    if (!g_host || !ctrl) return;
    void *mgr = *(void *const *)((const unsigned char *)ctrl + A7M4_CLK_SCR_MGR_OFF);
    if (mgr) {
        __atomic_store_n(&g_host->scr_mgr_cached, mgr, __ATOMIC_RELEASE);
    }
}

static int clk_is_main1_tab_active(void) {
    if (!g_host || !g_host->appfw_base) return 0;
    uintptr_t base = g_host->appfw_base;
    uint32_t tab = *(const volatile uint32_t *)(base + A7M4_CLK_MENU_TAB_IDX_VA);
    if (tab >= 8u) return 0;
    uint32_t tab_type = *(const volatile uint32_t *)(base + A7M4_CLK_MENU_TAB_TYPES_VA + tab * 4u);
    return (tab_type == 1u) ? 1 : 0;
}

/* Returns 1 when 498/486 should stay stock-separated (regular main menu tabs or Screen 727),
 * and 0 when 498/486 should expose custom .clk mirror rows (Main1/Main2, Fn 12-tile/wheel/SubBelt,
 * portrait Fn, Custom Keys).
 *
 * NOTE: ScreenManager::vtable[6] (0x02246184 -> sub_1D1AC88) checks *(mgr + 496) == sid, which is
 * ONLY the previous/closed screen ID (e.g. 217 right after returning from Screen 217 to 726!).
 * Therefore we query the live top active screen via sub_1ED6CD8(mgr, 1) (0x01ED6CD8) first:
 *   - top == 727                                   -> 1 (nested submenu)
 *   - top == 726 (or inside scr7001_1003_on_enter) -> Main1 (tab_type==1) ? 0 : 1
 *   - top == 217 / 218 / 601                       -> latched g_scr217_from_reg_menu
 *   - all other screens (LiveView / Fn / etc.)     -> 0 (quick access merged)
 */
static uint32_t clk_get_top_screen_id(void *mgr) {
    if (!mgr || !g_host || !g_host->appfw_base) return 1231u;
    typedef uint32_t (*get_top_fn)(void *, uint32_t);
    get_top_fn get_top = (get_top_fn)(g_host->appfw_base + A7M4_CLK_GET_TOP_SCREEN_VA);
    return get_top(mgr, 1u);
}

static uint32_t clk_get_prev_screen_id(void *mgr) {
    if (!mgr) return 1231u;
    return *(const volatile uint32_t *)((const unsigned char *)mgr + A7M4_CLK_SCR_MGR_PREV_OFF);
}

static int clk_should_hide_merged_in_stock_cl(void) {
    if (!g_host || !g_host->appfw_base) return 0;
    if (__atomic_load_n(&g_in_scr726_enter, __ATOMIC_ACQUIRE) != 0) {
        return clk_is_main1_tab_active() ? 0 : 1;
    }
    if (__atomic_load_n(&g_in_scr217_enter, __ATOMIC_ACQUIRE) != 0) {
        return __atomic_load_n(&g_scr217_from_reg_menu, __ATOMIC_ACQUIRE) ? 1 : 0;
    }
    void *mgr = __atomic_load_n(&g_host->scr_mgr_cached, __ATOMIC_ACQUIRE);
    if (!mgr) return 0;
    uint32_t top = clk_get_top_screen_id(mgr);
    if (top == A7M4_CLK_SID_SUB_MENU) return 1;
    if (top == A7M4_CLK_SID_MAIN_MENU) {
        return clk_is_main1_tab_active() ? 0 : 1;
    }
    if (top == CLK_SCR217_SID || top == A7M4_CLK_SID_SLIDER || top == A7M4_CLK_SID_GUIDE) {
        return __atomic_load_n(&g_scr217_from_reg_menu, __ATOMIC_ACQUIRE) ? 1 : 0;
    }
    return 0;
}

/* Pure-memory visibility sync for custom mirror rows [18..64] inside g_merged_cl_rows.
 * Strictly leaves stock rows [0..11] (incl. FL2/FL3), [12..17] (Custom Look 1..6), and [65] (OFF) untouched. */
static void clk_sync_merged_rows_locked(int show_custom) {
    if (!g_host || !g_host->merged_cl_rows) return;
    int want_show = show_custom ? 1 : 0;
    uint32_t count = g_store_count;
    if (count > A7M4_CLK_MAX_LOOKS) count = A7M4_CLK_MAX_LOOKS;
    if (g_merged_last_show == want_show && g_merged_last_count == count) return;
    for (uint32_t k = 0u; k < A7M4_CLK_MAX_LOOKS; ++k) {
        uint16_t vis = (want_show && k < count) ? 1u : 0u;
        unsigned char *row = (unsigned char *)g_host->merged_cl_rows[A7M4_CLK_MERGED_CUSTOM_OFF + k];
        for (uint32_t off = 68u; off < 108u; off += 2u) {
            memcpy(row + off, &vis, sizeof(vis));
        }
    }
    g_merged_last_show  = want_show;
    g_merged_last_count = count;
}

/* stock_cl_avail may be invoked from non-UI threads (e.g. remote_presenter / PTP / Creators' App
 * via sub_1C1EC5C). NEVER call lock-free GRM createImage here, and strictly guard UI-only
 * pcm_get_top_screen_id / merged_cl_rows updates behind clk_is_ui_thread(). */
static uint32_t clk_stock_cl_avail(void) {
    if (clk_is_ui_thread()) {
        int hide = clk_should_hide_merged_in_stock_cl();
        pthread_mutex_lock(&g_mu);
        clk_sync_merged_rows_locked(!hide);
        pthread_mutex_unlock(&g_mu);
    }
    return (g_host && g_host->stock_cl_orig_avail) ? g_host->stock_cl_orig_avail() : 1u;
}

/* stock_cl_get may be invoked from non-UI threads (remote_presenter / PTP / Creators' App).
 * Non-UI threads MUST NOT touch lock-free pcm_get_top_screen_id(mgr, 1) or mutate merged_cl_rows,
 * and MUST receive the safe stock OFF value (16) rather than private 0x20+idx enums. */
static uint32_t clk_stock_cl_get(void) {
    int is_ui = clk_is_ui_thread();
    int hide = is_ui ? clk_should_hide_merged_in_stock_cl() : 1;
    uint32_t active_val = 0u;
    int is_custom = 0;

    pthread_mutex_lock(&g_mu);
    if (is_ui) {
        clk_sync_merged_rows_locked(!hide);
    }
    if (g_host && __atomic_load_n(&g_host->active_custom, __ATOMIC_ACQUIRE) != 0u) {
        is_custom = 1;
        if (hide || !g_host->merged_cl_rows) {
            active_val = CLK_STOCK_CL_OFF_VAL; /* Regular main menu / remote thread: displays "OFF" */
        } else {
            int idx = g_active_idx;
            if (idx < 0 || (uint32_t)idx >= g_store_count) {
                idx = clk_find_store_by_crc_locked(g_host->active_crc32);
            }
            active_val = (idx >= 0 && (uint32_t)idx < g_store_count)
                             ? (A7M4_CLK_CUSTOM_VAL_BASE + (uint32_t)idx)
                             : CLK_STOCK_CL_ST_VAL;
        }
    }
    pthread_mutex_unlock(&g_mu);

    if (is_custom) {
        return active_val;
    }
    uint32_t v = (g_host && g_host->stock_cl_orig_get) ? g_host->stock_cl_orig_get() : 0u;
    if (v == CLK_STOCK_CL_FL2_VAL && (!g_host || !clk_is_stock_fl2_enabled(g_host->appfw_base))) {
        return CLK_STOCK_CL_ST_VAL; /* Never display stale legacy FL2 when stock FL2 is disabled */
    }
    return v;
}

static void clk_stock_cl_set(uint32_t val) {
    if (val >= A7M4_CLK_CUSTOM_VAL_BASE) {
        return; /* Never write custom 0x20..0x4E enum into stock g_creative_style_plus / NVRAM */
    }
    if (g_host && g_host->stock_cl_orig_set) {
        g_host->stock_cl_orig_set(val);
    }
}

static void clk_stock_cl_confirm(uint32_t item) {
    /* Branch A: Custom .clk mirror rows (5850..5896) selected from Main1 / Fn / Custom Key. */
    if (item >= A7M4_CLK_ITEM_MERGED_BASE &&
        item < A7M4_CLK_ITEM_MERGED_BASE + A7M4_CLK_MAX_LOOKS) {
        uint32_t idx = item - A7M4_CLK_ITEM_MERGED_BASE;
        clk_select_confirm(A7M4_CLK_ITEM_SELECT_BASE + 1u + idx);
        return;
    }

    /* Branch B: Stock Creative Look rows (2124..2142, incl. future FL2/FL3). */
    /* Save active .clk user slider tweaks BEFORE clearing active_custom & restoring ST sliders. */
    clk_capture_active_sliders_unlocked(1);
    int was_custom = 0;
    pthread_mutex_lock(&g_mu);
    if (g_host && g_host->active_custom) {
        clk_clear_active_locked();
        clk_save_state_locked();
        clk_write_status_locked("exit_to_stock_cl");
        was_custom = 1;
    }
    pthread_mutex_unlock(&g_mu);

    if (was_custom) {
        /* Restore user's original ST (slot 0) 8 sliders before switching to the chosen stock look. */
        clk_restore_stock_ap_model_unlocked(0);
    }
    if (g_host && g_host->stock_cl_orig_confirm) {
        g_host->stock_cl_orig_confirm(item);
    }
    if (was_custom) {
        clk_kick_ui();
    }
}

/* Exit custom .clk cleanly when an external path (MR1/2/3 Recall, Settings Reset, PTP/Remote,
 * Fn shortcut) changes the active Creative Look. NEVER calls clk_restore_stock_ap_model_unlocked()
 * so the newly recalled/selected target look & sliders are preserved intact. */
static void clk_exit_on_external_change_unlocked(const char *op) {
    int8_t orig_defs[A7M4_CLK_SLIDER_COUNT];
    int exited = 0;
    __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
    pthread_mutex_lock(&g_mu);
    if (g_host && g_host->active_custom) {
        memcpy(orig_defs, g_saved_st_defaults_valid ? g_saved_st_defaults : k_clk_slider_def,
               sizeof(orig_defs));
        clk_clear_active_locked();
        g_saved_stock_valid = 0;
        g_saved_stock_look  = CLK_STOCK_CL_ST_VAL;
        memcpy(g_saved_st_sliders, k_clk_slider_def, sizeof(g_saved_st_sliders));
        clk_save_state_locked();
        clk_write_status_locked(op ? op : "exit_external");
        exited = 1;
    }
    pthread_mutex_unlock(&g_mu);
    if (exited) {
        clk_write_st_desc_defaults_unlocked(orig_defs, 0);
        __atomic_store_n(&g_desc_defaults_synced, 0, __ATOMIC_RELEASE);
        clk_kick_ui();
    }
}

/* Lock-free, I/O-free RELRO hook on off_54B43E0[6*1680+0] (0x054C7EE0 -> sub_287D1DC).
 * Runs inside sub_256D4EC(1680) (under Sony's model lock) on EVERY commit to PRMID 1680
 * (Menu, PTP, MR1/2/3 load_mr, SD card load_user, Settings Reset) — NEVER on Playback->Rec
 * or Still<->Movie/S&Q dial changes (PRMID 1680 is not in Still/Mv split table unk_89BCCE8).
 *
 * On 0x1B warm resume (power switch OFF->ON), scr0039_boot_controller::process_power_on()
 * (0x2141390) invokes boot_start_seq() -> load_setting() -> sub_256D4EC(1680) to reload NVRAM
 * while PRMID 873 (is_waiting_power_on_completed @ +0x7FE6158) == 1. Skip flagging external
 * writes whenever PRMID 873 != 0 so warm resume preserves the active .clk (while a dial change
 * to a non-ST MR during sleep is still caught by target_cl != ST in clk_on_seq_trans_run_impl). */
static uint64_t clk_on_cl_prop_commit_impl(uint64_t (*orig)(void)) {
    if (g_host &&
        !__atomic_load_n(&g_clk_self_writing, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_boot_sync_pending, __ATOMIC_ACQUIRE) &&
        __atomic_load_n(&g_host->active_custom, __ATOMIC_ACQUIRE) != 0u) {
        uintptr_t base = g_host->appfw_base;
        uint8_t wait_pon = base ? *(const volatile uint8_t *)(base + CLK_PRMID_873_WAIT_PON_VA) : 0u;
        if (wait_pon == 0u) {
            __atomic_store_n(&g_ext_cl_write_pending, 1, __ATOMIC_RELEASE);
        }
    }
    return orig ? orig() : 1u;
}

static uint64_t clk_on_cl_prop_commit(void) {
    return clk_on_cl_prop_commit_impl((uint64_t (*)(void))(uintptr_t)g_cl_prop_commit_orig);
}

static void clk_on_cl_send_ipc(void *msg, void (*orig)(void *)) {
    int was_boot_sync = __atomic_load_n(&g_boot_sync_pending, __ATOMIC_ACQUIRE);
    int ext_written = 0;
    if (was_boot_sync) {
        __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
    } else {
        ext_written = __atomic_exchange_n(&g_ext_cl_write_pending, 0, __ATOMIC_ACQ_REL);
    }
    if (g_host && g_host->appfw_base &&
        !__atomic_load_n(&g_clk_self_writing, __ATOMIC_ACQUIRE) &&
        __atomic_load_n(&g_host->active_custom, __ATOMIC_ACQUIRE) != 0u) {
        uintptr_t base = g_host->appfw_base;
        uint32_t cur_cl = *(const volatile uint32_t *)(base + CLK_STOCK_CL_GLOBAL_VA);
        int is_stale_fl2 = (cur_cl == CLK_STOCK_CL_FL2_VAL && !clk_is_stock_fl2_enabled(base));
        if (ext_written || (cur_cl != CLK_STOCK_CL_ST_VAL && !is_stale_fl2)) {
            clk_exit_on_external_change_unlocked("exit_ext_cl_ipc");
        }
    }
    if (orig) orig(msg);
    if (__atomic_load_n(&g_boot_sync_pending, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_cp_resync_pending, __ATOMIC_ACQUIRE)) {
        pthread_mutex_lock(&g_mu);
        clk_flush_deferred_cp_sync_locked("boot_cp_sync");
        pthread_mutex_unlock(&g_mu);
    }
    clk_heal_stale_fl2_if_needed_unlocked();
    clk_sync_active_desc_defaults_if_needed_unlocked();
}

static uint64_t clk_on_seq_trans_run_impl(void *self, uint64_t (*orig)(void *)) {
    /* Inspect target (system_mode, system_mode_option) before orig(self):
     *   mode 0 = PowerOff/Idle (scr0039_shutdown_controller -> sub_263B730(0,0))
     *   mode 1 = Boot interim  (boot_start_seq -> sub_263B730(1,0), pre-Bulk4063)
     *   mode 2 = Rec Still, mode 3 = Rec Movie/S&Q (submode 0 = normal shooting)
     *   mode 4..6 = Playback; submode != 0 = Format/USB/FaceReg/etc. */
    int is_power_or_boot_interim = 0;
    int is_rec_target = 1;
    if (self) {
        uint32_t target_mode    = *(const volatile uint32_t *)((const uint8_t *)self + CLK_SEQ_TRANS_MODE_OFF);
        uint32_t target_submode = *(const volatile uint32_t *)((const uint8_t *)self + CLK_SEQ_TRANS_SUBMODE_OFF);
        is_power_or_boot_interim = (target_submode == 0u && (target_mode == 0u || target_mode == 1u)) ? 1 : 0;
        is_rec_target            = (target_submode == 0u && (target_mode == 2u || target_mode == 3u)) ? 1 : 0;
    }

    int was_boot_sync = 0;
    if (!is_power_or_boot_interim) {
        was_boot_sync = __atomic_load_n(&g_boot_sync_pending, __ATOMIC_ACQUIRE);
        int ext_written = 0;
        if (was_boot_sync) {
            __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
        } else {
            ext_written = __atomic_exchange_n(&g_ext_cl_write_pending, 0, __ATOMIC_ACQ_REL);
        }
        if (g_host && g_host->appfw_base &&
            !__atomic_load_n(&g_clk_self_writing, __ATOMIC_ACQUIRE) &&
            __atomic_load_n(&g_host->active_custom, __ATOMIC_ACQUIRE) != 0u) {
            uintptr_t base = g_host->appfw_base;
            uint32_t target_cl = self
                                     ? *(const volatile uint32_t *)((const uint8_t *)self + CLK_SEQ_TRANS_CL_OFF)
                                     : *(const volatile uint32_t *)(base + CLK_STOCK_CL_GLOBAL_VA);
            int is_stale_fl2 = (target_cl == CLK_STOCK_CL_FL2_VAL && !clk_is_stock_fl2_enabled(base));
            int external_cl  = (target_cl != CLK_STOCK_CL_ST_VAL && !is_stale_fl2);
            if (ext_written || external_cl) {
                clk_exit_on_external_change_unlocked(ext_written ? "exit_mr_or_reset" : "exit_bulk_cl");
            }
        }
    }

    uint64_t ret = orig ? orig(self) : 0u;

    /* Re-sync active .clk recipe to CP strictly AFTER orig(self) (Bulk4063 WaitReply) and
     * strictly when entering shooting modes (Photo=2 / Movie=3, submode=0):
     *   - Cold boot (0x1C): guarantees CP Task 160 & Bulk4063 complete before 65x 'CLK1' UIPC.
     *   - Warm resume (0x1B DDR Self-Refresh): AP retains g_cp_pushed_active=1 in RAM while CP
     *     cold-restarts with *CLK_SHM_PTR=NULL; clearing AP cache restores .clk in Photo & Movie.
     *   - NEVER pushes during PowerOff (mode=0), Boot interim (mode=1), Playback, or Format/USB.
     *   - Runtime UIPC failure sets g_cp_resync_pending (NOT g_boot_sync_pending) so PRMID 1680
     *     MR/Reset external-exit detection stays armed. */
    if (is_rec_target) {
        pthread_mutex_lock(&g_mu);
        if (g_active_recipe_loaded && g_host && g_host->active_custom) {
            g_cp_pushed_active = 0u;
            g_cp_pushed_crc32  = 0u;
            clk_cp_push_recipe_locked(&g_active_recipe);
            if (g_cp_pushed_active) {
                __atomic_store_n(&g_boot_sync_pending, 0, __ATOMIC_RELEASE);
                __atomic_store_n(&g_cp_resync_pending, 0, __ATOMIC_RELEASE);
                if (was_boot_sync) {
                    __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
                }
                clk_write_status_locked(was_boot_sync ? "boot_bulk_cp_sync" : "bulk_cp_sync");
            } else if (!was_boot_sync) {
                __atomic_store_n(&g_cp_resync_pending, 1, __ATOMIC_RELEASE);
            }
        } else if (was_boot_sync) {
            __atomic_store_n(&g_boot_sync_pending, 0, __ATOMIC_RELEASE);
            __atomic_store_n(&g_cp_resync_pending, 0, __ATOMIC_RELEASE);
            __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
        }
        pthread_mutex_unlock(&g_mu);
    }

    if (!is_power_or_boot_interim) {
        clk_heal_stale_fl2_if_needed_unlocked();
        clk_sync_active_desc_defaults_if_needed_unlocked();
    }
    return ret;
}

static uint64_t clk_on_seq_trans_run(void *self) {
    return clk_on_seq_trans_run_impl(self, (uint64_t (*)(void *))(uintptr_t)g_seq_trans_run_orig);
}

/* ---------- Custom Creative Look (1596/1573, Screen 217) Callbacks ---------- */
static uint32_t clk_select_avail(void) {
    clk_mark_ui_thread();
    if (!__atomic_load_n(&g_boot_sync_pending, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_clk_self_writing, __ATOMIC_ACQUIRE) &&
        __atomic_exchange_n(&g_ext_cl_write_pending, 0, __ATOMIC_ACQ_REL) != 0) {
        clk_exit_on_external_change_unlocked("exit_ext_cl_menu");
    }
    pthread_mutex_lock(&g_mu);
    clk_flush_deferred_cp_sync_locked("menu_cp_sync");
    clk_sync_menu_row_counts_locked();
    if (g_icons_dirty) {
        clk_sync_select_icons_locked();
    }
    pthread_mutex_unlock(&g_mu);
    clk_sync_active_desc_defaults_if_needed_unlocked();
    return 1u;
}

static uint32_t clk_select_get(void) {
    pthread_mutex_lock(&g_mu);
    uint32_t val = 0u;
    if (g_host && g_host->active_custom && g_active_idx >= 0 && (uint32_t)g_active_idx < g_store_count) {
        val = A7M4_CLK_CUSTOM_VAL_BASE + (uint32_t)g_active_idx;
    }
    pthread_mutex_unlock(&g_mu);
    return val;
}

static void clk_select_stage(uint32_t val) {
    if (val < A7M4_CLK_CUSTOM_VAL_BASE) return;
    uint32_t idx = val - A7M4_CLK_CUSTOM_VAL_BASE;
    /* Persist live tweaks of previously active .clk before switching, and capture stock backup. */
    clk_capture_active_sliders_unlocked(1);
    clk_capture_stock_backup_if_needed_unlocked();
    a7m4_clk_recipe_v1_t snap;
    int loaded = 0;
    int apply_sliders = 0;
    pthread_mutex_lock(&g_mu);
    if (idx < g_store_count) {
        int same_active = (g_host && g_host->active_custom && g_active_idx == (int)idx && g_active_recipe_loaded);
        if (clk_load_active_recipe_locked((int)idx) == 0) {
            snap = g_active_recipe;
            loaded = 1;
            apply_sliders = !same_active;
            clk_write_status_locked("preview");
        }
    }
    pthread_mutex_unlock(&g_mu);
    if (loaded) {
        __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
        clk_sync_ap_model_unlocked(&snap, apply_sliders);
    }
}

static void clk_select_confirm(uint32_t item) {
    if (item <= A7M4_CLK_ITEM_SELECT_BASE) return;
    uint32_t idx = item - (A7M4_CLK_ITEM_SELECT_BASE + 1u);
    clk_capture_active_sliders_unlocked(1);
    clk_capture_stock_backup_if_needed_unlocked();
    a7m4_clk_recipe_v1_t snap;
    int changed = 0;
    int apply_sliders = 0;
    pthread_mutex_lock(&g_mu);
    if (idx < g_store_count) {
        int same_active = (g_host && g_host->active_custom && g_active_idx == (int)idx && g_active_recipe_loaded);
        if (clk_load_active_recipe_locked((int)idx) == 0) {
            snap = g_active_recipe;
            apply_sliders = !same_active;
            clk_save_state_locked();
            clk_write_status_locked("select");
            __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
            changed = 1;
        }
    }
    pthread_mutex_unlock(&g_mu);
    if (changed) {
        clk_sync_ap_model_unlocked(&snap, apply_sliders);
        clk_kick_ui();
    }
}

static uint32_t clk_select_restr(void) {
    if (g_host && g_host->appfw_base) {
        typedef uint32_t (*restr_fn)(void);
        restr_fn stock_restr = (restr_fn)(g_host->appfw_base + A7M4_CLK_STOCK_CL_RESTR_VA);
        if (stock_restr() != 0u) return 1u;
    }
    pthread_mutex_lock(&g_mu);
    uint32_t empty = (g_store_count == 0u) ? 1u : 0u;
    pthread_mutex_unlock(&g_mu);
    return empty;
}

/* ---------- Scheme A: Manage -> Import Creative Look (1598/1575) -> Select Media (1602/1579) ---------- */
typedef struct {
    uint64_t lock_guard;
    void    *tx_ctx;
} clk_model_tx_t;

typedef struct {
    uint32_t  *val_p;
    uint32_t **shadow_pp;
    uint32_t   prop_id;
    uint8_t    dirty;
    uint8_t    shadow_synced;
    uint8_t    pad[2];
    void      *tx_ctx;
} clk_prop_handle_t;

static int clk_switch_727_submenu_target(uint32_t target_ui_id,
                                         uint32_t *old_p939_out, uint32_t *old_p946_out) {
    if (!g_host || !g_host->appfw_base) return 0;
    /* Mirrors ap_scr7001_1004_OnEnter (0x221DC4C, v5 == 1019 / 1499 / 1500):
     *   Update BOTH prop 946 (0x28F18F0/0x28F1904) AND prop 939 (0x28F17D8/0x28F17EC,
     *   active Screen 727 submenu ID read by scr7001_1004_controller/presenter) to 1579
     *   within a single model transaction (0x221C9C4 .. 0x221C9E8). */
    typedef uint32_t  *(*u32_ptr_fn)(void);
    typedef uint32_t **(*u32_ptr2_fn)(void);
    typedef void       (*tx_fn)(clk_model_tx_t *);
    typedef void      *(*prop_set_ptr_fn)(clk_prop_handle_t *, const uint32_t *);
    typedef void       (*prop_commit_fn)(clk_prop_handle_t *);

    u32_ptr_fn      get_p946_val    = (u32_ptr_fn)(g_host->appfw_base + 0x28F18F0U);
    u32_ptr2_fn     get_p946_shadow = (u32_ptr2_fn)(g_host->appfw_base + 0x28F1904U);
    u32_ptr_fn      get_p939_val    = (u32_ptr_fn)(g_host->appfw_base + 0x28F17D8U);
    u32_ptr2_fn     get_p939_shadow = (u32_ptr2_fn)(g_host->appfw_base + 0x28F17ECU);
    tx_fn           tx_begin        = (tx_fn)(g_host->appfw_base + 0x221C9C4U);
    prop_set_ptr_fn p946_set        = (prop_set_ptr_fn)(g_host->appfw_base + 0x221DAD8U);
    prop_commit_fn  p946_commit     = (prop_commit_fn)(g_host->appfw_base + 0x221CD00U);
    prop_set_ptr_fn p939_set        = (prop_set_ptr_fn)(g_host->appfw_base + 0x221DBCCU);
    prop_commit_fn  p939_commit     = (prop_commit_fn)(g_host->appfw_base + 0x221CD34U);
    tx_fn           tx_end          = (tx_fn)(g_host->appfw_base + 0x221C9E8U);

    int switched = 0;
    clk_model_tx_t tx = { 0u, NULL };
    tx_begin(&tx);
    uint32_t *p946 = get_p946_val();
    uint32_t *p939 = get_p939_val();
    if (old_p939_out) *old_p939_out = p939 ? *p939 : 0u;
    if (old_p946_out) *old_p946_out = p946 ? *p946 : 0u;
    if (p946 && *p946 == A7M4_CLK_UI_IMPORT_ENTRY) {
        uint32_t new_val = target_ui_id;
        clk_prop_handle_t h946 = {
            .val_p         = p946,
            .shadow_pp     = get_p946_shadow(),
            .prop_id       = 946u,
            .dirty         = 0u,
            .shadow_synced = 0u,
            .pad           = { 0u, 0u },
            .tx_ctx        = tx.tx_ctx,
        };
        (void)p946_set(&h946, &new_val);
        p946_commit(&h946);

        if (p939) {
            clk_prop_handle_t h939 = {
                .val_p         = p939,
                .shadow_pp     = get_p939_shadow(),
                .prop_id       = 939u,
                .dirty         = 0u,
                .shadow_synced = 0u,
                .pad           = { 0u, 0u },
                .tx_ctx        = tx.tx_ctx,
            };
            (void)p939_set(&h939, &new_val);
            p939_commit(&h939);
        }
        switched = 1;
    }
    tx_end(&tx);
    return switched;
}

static uint32_t clk_import_entry_screen(void) {
    int switched = clk_switch_727_submenu_target(A7M4_CLK_UI_MEDIA_SUB, NULL, NULL);
    if (switched) {
        pthread_mutex_lock(&g_mu);
        /* Scan both slots on-demand when entering Select Media so Slot 1 & Slot 2 display live status */
        clk_scan_slot_locked(0u, 0);
        clk_scan_slot_locked(1u, 0);
        clk_write_status_locked("enter_select_media");
        pthread_mutex_unlock(&g_mu);
    }
    return 727u;
}

static uint32_t clk_import_entry_restr(void) {
    return 0u;
}

/* ---------- Select Media -> Slot 1 (1599/1576) & Slot 2 (1601/1578) Screen 749 ---------- */
static uint32_t clk_import_slot_avail(uint32_t slot) {
    (void)slot;
    return 1u;
}

static uint32_t clk_import_slot_get(uint32_t slot) {
    (void)slot;
    return 0u; /* Hidden row[0] displays slot status in Select Media right column */
}

static void clk_clear_del_pending_locked(void);

static uint32_t clk_import_slot_screen(uint32_t slot) {
    slot &= 1u;
    pthread_mutex_lock(&g_mu);
    clk_clear_del_pending_locked();
    if (g_host) g_host->active_import_slot = slot;
    clk_scan_slot_locked(slot, 0);
    clk_write_status_locked(slot == 0u ? "open_slot1" : "open_slot2");
    pthread_mutex_unlock(&g_mu);
    return 749u;
}

static void clk_import_slot_confirm(uint32_t slot, uint32_t item) {
    slot &= 1u;
    uint32_t base = (slot == 0u) ? A7M4_CLK_ITEM_IMPORT_S1_BASE : A7M4_CLK_ITEM_IMPORT_S2_BASE;

    int was_active = 0;
    int now_active = 0;
    pthread_mutex_lock(&g_mu);
    was_active = (g_host && g_host->active_custom) ? 1 : 0;
    if (g_host) g_host->active_import_slot = slot;
    clk_slot_scan_t *sc = &g_slot_scan[slot];

    if (item == base + 1u) {
        uint32_t added = 0u, skipped = 0u, failed = 0u;
        for (uint32_t i = 0u; i < sc->count; ++i) {
            int rc = clk_import_one_locked(&sc->files[i]);
            if (rc > 0) {
                ++added;
            } else if (rc == 0) {
                ++skipped;
            } else {
                ++failed;
            }
        }
        if (added > 0u) {
            clk_reload_internal_store_locked();
            clk_sync_select_icons_locked();
        }
        clk_save_state_locked();
        if (failed > 0u) {
            snprintf(sc->status, sizeof(sc->status), "+%u (%u) !%u", added, skipped, failed);
        } else {
            snprintf(sc->status, sizeof(sc->status), "+%u (%u)", added, skipped);
        }
        clk_write_status_locked("import_all");
    } else if (item == base + 2u) {
        uint32_t added = 0u, removed = 0u;
        clk_sync_from_slot_locked(slot, &added, &removed);
        snprintf(sc->status, sizeof(sc->status), "+%u -%u", added, removed);
        clk_write_status_locked("sync_card");
    } else if (item >= base + 3u && item < base + 3u + A7M4_CLK_MAX_CARD_UI_FILES) {
        uint32_t cidx = item - (base + 3u);
        if (cidx < sc->count) {
            int rc = clk_import_one_locked(&sc->files[cidx]);
            if (rc > 0) {
                clk_reload_internal_store_locked();
                clk_sync_select_icons_locked();
                clk_save_state_locked();
                snprintf(sc->status, sizeof(sc->status), "%s",
                         (rc == 2) ? clk_tr("Updated", "已更新", "已更新")
                                   : clk_tr("Imported", "已导入", "已匯入"));
            } else if (rc == 0) {
                snprintf(sc->status, sizeof(sc->status), "%s", clk_tr("Exists", "已存在", "已存在"));
            } else {
                snprintf(sc->status, sizeof(sc->status), "%s", clk_tr("Full/Err", "已满/失败", "已滿/失敗"));
            }
            clk_write_status_locked("import_one");
        }
    }
    now_active = (g_host && g_host->active_custom) ? 1 : 0;
    pthread_mutex_unlock(&g_mu);
    if (was_active && !now_active) {
        clk_restore_stock_ap_model_unlocked(1);
    }
    clk_kick_ui();
}

static uint32_t clk_import_slot_restr(uint32_t slot) {
    slot &= 1u;
    pthread_mutex_lock(&g_mu);
    uint32_t blocked = (!g_slot_scan[slot].mounted || g_slot_scan[slot].count == 0u) ? 1u : 0u;
    pthread_mutex_unlock(&g_mu);
    return blocked;
}

/* ---------- Manage -> Delete Creative Look (1600/1577, Screen 749) ---------- */
static int clk_execute_delete_all_locked(const char *status_op) {
    if (!g_host || g_store_count == 0u) return 0;
    for (uint32_t i = 0u; i < g_store_count; ++i) {
        char full[512];
        snprintf(full, sizeof(full), "%.127s/%.63s", g_host->store_dir, g_store[i].filename);
        unlink(full);
    }
    clk_clear_active_locked();
    clk_reload_internal_store_locked();
    clk_sync_select_icons_locked();
    clk_prune_slider_overrides_locked();
    clk_save_state_locked();
    clk_write_status_locked(status_op ? status_op : "delete_all");
    return 1;
}

static uint32_t clk_delete_avail(void) {
    pthread_mutex_lock(&g_mu);
    clk_clear_del_pending_locked();
    clk_sync_menu_row_counts_locked();
    pthread_mutex_unlock(&g_mu);
    return 1u;
}

static uint32_t clk_delete_get(void) {
    return 0u;
}

static void clk_delete_confirm(uint32_t item) {
    int was_active = 0;
    int now_active = 0;
    pthread_mutex_lock(&g_mu);
    was_active = (g_host && g_host->active_custom) ? 1 : 0;
    if (item == A7M4_CLK_ITEM_DELETE_BASE + 1u) {
        (void)clk_execute_delete_all_locked("delete_all");
    } else if (item >= A7M4_CLK_ITEM_DELETE_BASE + 2u &&
               item < A7M4_CLK_ITEM_DELETE_BASE + 2u + A7M4_CLK_MAX_LOOKS) {
        uint32_t idx = item - (A7M4_CLK_ITEM_DELETE_BASE + 2u);
        if (idx < g_store_count) {
            char full[512];
            snprintf(full, sizeof(full), "%.127s/%.63s", g_host->store_dir, g_store[idx].filename);
            if (unlink(full) == 0) {
                if ((int)idx == g_active_idx) {
                    clk_clear_active_locked();
                }
                clk_reload_internal_store_locked();
                clk_sync_select_icons_locked();
                clk_prune_slider_overrides_locked();
                clk_save_state_locked();
                clk_write_status_locked("delete_one");
            }
        }
    }
    now_active = (g_host && g_host->active_custom) ? 1 : 0;
    pthread_mutex_unlock(&g_mu);
    if (was_active && !now_active) {
        clk_restore_stock_ap_model_unlocked(1);
    }
    clk_kick_ui();
}

static uint32_t clk_delete_restr(void) {
    pthread_mutex_lock(&g_mu);
    uint32_t empty = (g_store_count == 0u) ? 1u : 0u;
    pthread_mutex_unlock(&g_mu);
    return empty;
}

/* ---------- Screen 217 Trash/? Button + Native scr7246_0007 Delete Confirmation ---------- */
static int clk_patch_u64_relro(uintptr_t addr, uint64_t val, int restore_ro) {
    long ps = sysconf(_SC_PAGESIZE);
    uintptr_t page_sz = (ps > 0) ? (uintptr_t)ps : 4096u;
    uintptr_t page = addr & ~(page_sz - 1u);
    if (mprotect((void *)page, page_sz, PROT_READ | PROT_WRITE) != 0) {
        return -1;
    }
    __atomic_store_n((volatile uint64_t *)addr, val, __ATOMIC_SEQ_CST);
    if (restore_ro) {
        (void)mprotect((void *)page, page_sz, PROT_READ);
    }
    return 0;
}

static void clk_clear_del_pending_locked(void) {
    g_del_pending_mode = CLK_DEL_MODE_NONE;
    g_del_pending_idx = -1;
    g_del_pending_crc32 = 0u;
    g_del_pending_count = 0u;
    g_del_pending_name[0] = '\0';
}

static int clk_execute_delete_idx_locked(int idx, uint32_t expected_crc32, const char *status_op) {
    if (idx < 0 || (uint32_t)idx >= g_store_count) return 0;
    if (expected_crc32 != 0u && g_store[idx].crc32 != expected_crc32) {
        int found = clk_find_store_by_crc_locked(expected_crc32);
        if (found < 0) return 0;
        idx = found;
    }
    char full[512];
    snprintf(full, sizeof(full), "%.127s/%.63s", g_host->store_dir, g_store[idx].filename);
    if (unlink(full) != 0) return 0;
    if (idx == g_active_idx) {
        clk_clear_active_locked();
    }
    clk_reload_internal_store_locked();
    clk_sync_select_icons_locked();
    clk_prune_slider_overrides_locked();
    clk_save_state_locked();
    clk_write_status_locked(status_op ? status_op : "delete_from_217");
    return 1;
}

static void clk_set_scr0007_widget_str_id(uintptr_t base, void *view, uint32_t elem_off,
                                          uint32_t str_id) {
    typedef void *(*get_widget_fn)(void **);
    typedef void  (*reset_str_fn)(void *);
    if (!view) return;
    void *elem_tbl = *(void **)((uint8_t *)view + 0x30u);
    if (!elem_tbl) return;
    void *elem = (uint8_t *)elem_tbl + elem_off;
    get_widget_fn get_w = (get_widget_fn)(base + CLK_VIEW_GET_WIDGET_VA);
    reset_str_fn  rst_s = (reset_str_fn)(base + CLK_WIDGET_STR_RESET_VA);
    void *w = get_w(&elem);
    if (!w) return;
    /* w+0x30 is the UXC template ResID (verified at 0x018C5D90); setting it to our
     * hooked dynamic ResID with arg_count=0 replaces the stock "User%s LUT" template. */
    *(uint32_t *)((uint8_t *)w + 0x30u) = str_id;
    *(uint32_t *)((uint8_t *)w + 0x358u) = 0u;
    uint8_t *w58 = (uint8_t *)w + 0x58u;
    rst_s(w58);
    *(int32_t *)(w58 + 0x2E4u) = 0;
    *(uint8_t *)((uint8_t *)w + 0x54u) = 1u;
}

static void clk_on_scr0007_view_update_impl(void *view, void (*orig)(void *)) {
    clk_del_mode_t mode = CLK_DEL_MODE_NONE;
    pthread_mutex_lock(&g_mu);
    mode = g_del_pending_mode;
    pthread_mutex_unlock(&g_mu);
    /* Pre-swap w+0x30 BEFORE orig (0x01E8A120) commits Frame 1:
     * *(view+0x30) is already populated on entry, and stock 0x023B9704 only fills
     * %s args (w+0x58/w+0x358) without touching w+0x30, eliminating the 1-frame
     * flash of Sony's stock "User%s LUT" template. */
    if (mode != CLK_DEL_MODE_NONE && g_host && g_host->appfw_base) {
        clk_set_scr0007_widget_str_id(g_host->appfw_base, view, 0x20u, A7M4_CLK_STR_IMPORT_S1_ST);
        clk_set_scr0007_widget_str_id(g_host->appfw_base, view, 0x30u, A7M4_CLK_STR_IMPORT_S2_ST);
    }
    if (orig) {
        orig(view);
    }
    if (mode == CLK_DEL_MODE_NONE || !g_host || !g_host->appfw_base) return;
    /* Post-cleanup: clear any %s arg residue written by stock 0x023B9704. */
    clk_set_scr0007_widget_str_id(g_host->appfw_base, view, 0x20u, A7M4_CLK_STR_IMPORT_S1_ST);
    clk_set_scr0007_widget_str_id(g_host->appfw_base, view, 0x30u, A7M4_CLK_STR_IMPORT_S2_ST);
}

static void clk_on_scr0007_view_update(void *view) {
    clk_on_scr0007_view_update_impl(view, (void (*)(void *))(uintptr_t)g_scr0007_view_orig);
}

static uint32_t clk_on_scr0007_enter_impl(void *ctrl, void *evt, uint32_t (*orig)(void *, void *)) {
    typedef uint32_t (*focus_fn)(void *);
    typedef void     (*close_fn)(void *);

    pthread_mutex_lock(&g_mu);
    clk_del_mode_t mode = g_del_pending_mode;
    pthread_mutex_unlock(&g_mu);
    if (mode == CLK_DEL_MODE_NONE) {
        return orig ? orig(ctrl, evt) : 1u;
    }
    if (!g_host || !g_host->appfw_base) return 1u;
    uintptr_t base = g_host->appfw_base;
    focus_fn get_focus = (focus_fn)(base + CLK_GET_FOCUS_ID_VA);
    close_fn close_0007 = (close_fn)(base + CLK_SCR7246_0007_CLOSE_VA);
    uint32_t btn_id = get_focus((uint8_t *)ctrl + 0x1A0u);
    if (btn_id == 6u) { /* Cancel */
        pthread_mutex_lock(&g_mu);
        const char *st = (mode == CLK_DEL_MODE_ALL_749)  ? "delete_all_cancel"
                       : (mode == CLK_DEL_MODE_SYNC_749) ? "sync_card_cancel"
                       : (mode == CLK_DEL_MODE_ONE_749)  ? "delete_cancel_749"
                       : "delete_cancel_217";
        clk_clear_del_pending_locked();
        clk_write_status_locked(st);
        pthread_mutex_unlock(&g_mu);
        close_0007(ctrl);
        return 1u;
    }
    if (btn_id == 7u) { /* OK */
        int acted = 0;
        int close_parent_on_reenter = 0;
        int was_active = 0;
        int now_active = 0;
        pthread_mutex_lock(&g_mu);
        was_active = (g_host && g_host->active_custom) ? 1 : 0;
        mode = g_del_pending_mode;
        int idx = g_del_pending_idx;
        uint32_t crc = g_del_pending_crc32;
        clk_clear_del_pending_locked();
        if (mode == CLK_DEL_MODE_ALL_749) {
            acted = clk_execute_delete_all_locked("delete_all");
        } else if (mode == CLK_DEL_MODE_SYNC_749) {
            uint32_t slot = (uint32_t)(idx & 1);
            uint32_t added = 0u, removed = 0u;
            if (g_host) g_host->active_import_slot = slot;
            clk_sync_from_slot_locked(slot, &added, &removed);
            snprintf(g_slot_scan[slot].status, sizeof(g_slot_scan[slot].status),
                     "+%u -%u", added, removed);
            clk_write_status_locked("sync_card");
            acted = 1;
        } else if (mode == CLK_DEL_MODE_ONE_217) {
            acted = clk_execute_delete_idx_locked(idx, crc, "delete_from_217");
            /* Screen 217 and Screen 374 share Layer 0: opening 374 already deleted the old
             * Screen 217 controller. Never touch any saved parent_ctrl pointer; if the last
             * look was deleted, schedule auto-close on the freshly rebuilt controller in on_enter. */
            if (acted && g_store_count == 0u) {
                close_parent_on_reenter = 1;
            }
        } else if (mode == CLK_DEL_MODE_ONE_749) {
            acted = clk_execute_delete_idx_locked(idx, crc, "delete_from_749");
        }
        now_active = (g_host && g_host->active_custom) ? 1 : 0;
        pthread_mutex_unlock(&g_mu);
        if (was_active && !now_active) {
            clk_restore_stock_ap_model_unlocked(1);
        }
        if (close_parent_on_reenter) {
            __atomic_store_n(&g_close_scr217_pending, 1, __ATOMIC_RELEASE);
        }
        close_0007(ctrl);
        if (acted) {
            clk_kick_ui();
        }
        return 1u;
    }
    return 1u;
}

static uint32_t clk_on_scr0007_enter(void *ctrl, void *evt) {
    return clk_on_scr0007_enter_impl(ctrl, evt, (uint32_t (*)(void *, void *))(uintptr_t)g_scr0007_enter_orig);
}

static uint32_t clk_on_scr0007_back_impl(void *ctrl, void *evt, uint32_t (*orig)(void *, void *)) {
    pthread_mutex_lock(&g_mu);
    if (g_del_pending_mode != CLK_DEL_MODE_NONE) {
        const char *st = (g_del_pending_mode == CLK_DEL_MODE_ALL_749)  ? "delete_all_cancel"
                       : (g_del_pending_mode == CLK_DEL_MODE_SYNC_749) ? "sync_card_cancel"
                       : (g_del_pending_mode == CLK_DEL_MODE_ONE_749)  ? "delete_cancel_749"
                       : "delete_cancel_217";
        clk_clear_del_pending_locked();
        clk_write_status_locked(st);
    }
    pthread_mutex_unlock(&g_mu);
    return orig ? orig(ctrl, evt) : 1u;
}

static uint32_t clk_on_scr0007_back(void *ctrl, void *evt) {
    return clk_on_scr0007_back_impl(ctrl, evt, (uint32_t (*)(void *, void *))(uintptr_t)g_scr0007_back_orig);
}

static void clk_on_scr0007_dtor0_impl(void *ctrl, void (*orig)(void *)) {
    pthread_mutex_lock(&g_mu);
    clk_clear_del_pending_locked();
    pthread_mutex_unlock(&g_mu);
    if (orig) orig(ctrl);
}

static void clk_on_scr0007_dtor0(void *ctrl) {
    clk_on_scr0007_dtor0_impl(ctrl, (void (*)(void *))(uintptr_t)g_scr0007_dtor0_orig);
}

static void clk_on_scr0007_dtor1_impl(void *ctrl, void (*orig)(void *)) {
    pthread_mutex_lock(&g_mu);
    clk_clear_del_pending_locked();
    pthread_mutex_unlock(&g_mu);
    if (orig) orig(ctrl);
}

static void clk_on_scr0007_dtor1(void *ctrl) {
    clk_on_scr0007_dtor1_impl(ctrl, (void (*)(void *))(uintptr_t)g_scr0007_dtor1_orig);
}

static uint64_t clk_on_scr217_enter_impl(void *ctrl, void *arg,
                                         uint64_t (*orig)(void *, void *)) {
    clk_mark_ui_thread();
    clk_capture_scr_mgr(ctrl);
    void *mgr = g_host ? __atomic_load_n(&g_host->scr_mgr_cached, __ATOMIC_ACQUIRE) : NULL;
    if (mgr) {
        uint32_t prev = clk_get_prev_screen_id(mgr);
        if (prev != A7M4_CLK_SID_SLIDER && prev != A7M4_CLK_SID_GUIDE) {
            int from_reg = (prev == A7M4_CLK_SID_SUB_MENU) ||
                           (prev == A7M4_CLK_SID_MAIN_MENU && !clk_is_main1_tab_active());
            __atomic_store_n(&g_scr217_from_reg_menu, from_reg ? 1 : 0, __ATOMIC_RELEASE);
        }
    }
    int hide = __atomic_load_n(&g_scr217_from_reg_menu, __ATOMIC_ACQUIRE) ? 1 : 0;
    pthread_mutex_lock(&g_mu);
    if (g_icons_dirty) {
        clk_sync_select_icons_locked();
    }
    clk_sync_merged_rows_locked(!hide);
    pthread_mutex_unlock(&g_mu);

    __atomic_store_n(&g_in_scr217_enter, 1, __ATOMIC_RELEASE);
    uint64_t ret = orig ? orig(ctrl, arg) : 0u;
    __atomic_store_n(&g_in_scr217_enter, 0, __ATOMIC_RELEASE);
    pthread_mutex_lock(&g_mu);
    clk_clear_del_pending_locked();
    pthread_mutex_unlock(&g_mu);
    if (__atomic_exchange_n(&g_close_scr217_pending, 0, __ATOMIC_ACQ_REL) && ctrl) {
        /* sub_1F0581C resets *(mgr + 488) = 1231 right after close_screen_i returns, so calling
         * close_screen(217) inside on_enter would be wiped. Schedule set_close_timer (vtable +0x40,
         * 1 tick = 20 ms) on the live presenter_controller_manager *(ctrl + 0x180) instead. */
        void *mgr = *(void **)((uint8_t *)ctrl + 0x180u);
        if (mgr) {
            uintptr_t vtbl = *(const volatile uintptr_t *)mgr;
            if (vtbl) {
                typedef void (*set_close_timer_fn)(void *, const int32_t *, const uint32_t *);
                set_close_timer_fn set_timer =
                    *(const set_close_timer_fn *)(vtbl + 0x40u);
                if (set_timer) {
                    int32_t ticks = 1;
                    uint32_t sid = CLK_SCR217_SID;
                    set_timer(mgr, &ticks, &sid);
                }
            }
        }
    }
    return ret;
}

static uint64_t clk_on_scr217_enter(void *ctrl, void *arg) {
    return clk_on_scr217_enter_impl(ctrl, arg, (uint64_t (*)(void *, void *))(uintptr_t)g_scr217_enter_orig);
}

static uint64_t clk_on_scr726_enter_impl(void *ctrl, void *arg,
                                         uint64_t (*orig)(void *, void *)) {
    clk_mark_ui_thread();
    clk_capture_scr_mgr(ctrl);
    __atomic_store_n(&g_in_scr726_enter, 1, __ATOMIC_RELEASE);
    int pre_show = clk_is_main1_tab_active();
    pthread_mutex_lock(&g_mu);
    if (g_icons_dirty) {
        clk_sync_select_icons_locked();
    }
    clk_sync_merged_rows_locked(pre_show);
    pthread_mutex_unlock(&g_mu);

    uint64_t ret = orig ? orig(ctrl, arg) : 0u;
    __atomic_store_n(&g_in_scr726_enter, 0, __ATOMIC_RELEASE);

    int post_hide = clk_should_hide_merged_in_stock_cl();
    pthread_mutex_lock(&g_mu);
    clk_sync_merged_rows_locked(!post_hide);
    pthread_mutex_unlock(&g_mu);
    return ret;
}

static uint64_t clk_on_scr726_enter(void *ctrl, void *arg) {
    return clk_on_scr726_enter_impl(ctrl, arg, (uint64_t (*)(void *, void *))(uintptr_t)g_scr726_enter_orig);
}

static uint64_t clk_on_fn12_enter_impl(void *ctrl, void *arg,
                                       uint64_t (*orig)(void *, void *)) {
    clk_mark_ui_thread();
    clk_capture_scr_mgr(ctrl);
    pthread_mutex_lock(&g_mu);
    if (g_icons_dirty) {
        clk_sync_select_icons_locked();
    }
    clk_sync_merged_rows_locked(1);
    pthread_mutex_unlock(&g_mu);
    return orig ? orig(ctrl, arg) : 0u;
}

static uint64_t clk_on_fn12_enter(void *ctrl, void *arg) {
    return clk_on_fn12_enter_impl(ctrl, arg, (uint64_t (*)(void *, void *))(uintptr_t)g_fn12_enter_orig);
}

static uint64_t clk_on_fn_lv12_enter_impl(void *ctrl, void *arg,
                                          uint64_t (*orig)(void *, void *)) {
    clk_mark_ui_thread();
    clk_capture_scr_mgr(ctrl);
    pthread_mutex_lock(&g_mu);
    if (g_icons_dirty) {
        clk_sync_select_icons_locked();
    }
    clk_sync_merged_rows_locked(1);
    pthread_mutex_unlock(&g_mu);
    return orig ? orig(ctrl, arg) : 0u;
}

static uint64_t clk_on_fn_lv12_enter(void *ctrl, void *arg) {
    return clk_on_fn_lv12_enter_impl(ctrl, arg, (uint64_t (*)(void *, void *))(uintptr_t)g_fn_lv12_enter_orig);
}

static uint64_t clk_on_fn_belt_enter_impl(void *ctrl, void *arg,
                                          uint64_t (*orig)(void *, void *)) {
    clk_mark_ui_thread();
    clk_capture_scr_mgr(ctrl);
    pthread_mutex_lock(&g_mu);
    if (g_icons_dirty) {
        clk_sync_select_icons_locked();
    }
    clk_sync_merged_rows_locked(1);
    pthread_mutex_unlock(&g_mu);
    return orig ? orig(ctrl, arg) : 0u;
}

static uint64_t clk_on_fn_belt_enter(void *ctrl, void *arg) {
    return clk_on_fn_belt_enter_impl(ctrl, arg, (uint64_t (*)(void *, void *))(uintptr_t)g_fn_belt_enter_orig);
}

static uint64_t clk_on_fn_fv_belt_enter_impl(void *ctrl, void *arg,
                                             uint64_t (*orig)(void *, void *)) {
    clk_mark_ui_thread();
    clk_capture_scr_mgr(ctrl);
    pthread_mutex_lock(&g_mu);
    if (g_icons_dirty) {
        clk_sync_select_icons_locked();
    }
    clk_sync_merged_rows_locked(1);
    pthread_mutex_unlock(&g_mu);
    return orig ? orig(ctrl, arg) : 0u;
}

static uint64_t clk_on_fn_fv_belt_enter(void *ctrl, void *arg) {
    return clk_on_fn_fv_belt_enter_impl(ctrl, arg, (uint64_t (*)(void *, void *))(uintptr_t)g_fn_fv_belt_enter_orig);
}

static uint64_t clk_on_fn_port12_enter_impl(void *ctrl, void *arg,
                                            uint64_t (*orig)(void *, void *)) {
    clk_mark_ui_thread();
    clk_capture_scr_mgr(ctrl);
    pthread_mutex_lock(&g_mu);
    if (g_icons_dirty) {
        clk_sync_select_icons_locked();
    }
    clk_sync_merged_rows_locked(1);
    pthread_mutex_unlock(&g_mu);
    return orig ? orig(ctrl, arg) : 0u;
}

static uint64_t clk_on_fn_port12_enter(void *ctrl, void *arg) {
    return clk_on_fn_port12_enter_impl(ctrl, arg, (uint64_t (*)(void *, void *))(uintptr_t)g_fn_port12_enter_orig);
}

static uint64_t clk_on_fn_port_enter_impl(void *ctrl, void *arg,
                                          uint64_t (*orig)(void *, void *)) {
    clk_mark_ui_thread();
    clk_capture_scr_mgr(ctrl);
    pthread_mutex_lock(&g_mu);
    if (g_icons_dirty) {
        clk_sync_select_icons_locked();
    }
    clk_sync_merged_rows_locked(1);
    pthread_mutex_unlock(&g_mu);
    return orig ? orig(ctrl, arg) : 0u;
}

static uint64_t clk_on_fn_port_enter(void *ctrl, void *arg) {
    return clk_on_fn_port_enter_impl(ctrl, arg, (uint64_t (*)(void *, void *))(uintptr_t)g_fn_port_enter_orig);
}

/* RELRO vtable hook on view_creative_look::update (0x0584FF98 -> 0x018767A8).
 * Covers ALL non-menu screens that read g_creative_style_plus (0 = ST while a custom .clk is active)
 * via translator_creative_look::translate (0x02437468):
 *   - For Viewfinder info screen (scr7051_001 Photo / scr7051_003 Movie) -> style 0 (70x35 in 70x60 box)
 *   - Live View LCD & EVF HUD (scr0132_0001..3, scr0033_0002..4_evf, scr7199/7241_evf) -> style 1 (58x30)
 *   - Compact / portrait HUD -> style 2 (48x26)
 * Runs strictly on Sony's UI thread. Leaves hidden, OFF (PP/S-Log3), non-ST stock looks, and
 * Custom Look 1..6 untouched. */
static uint64_t clk_on_view_cl_update_impl(void *view, uint64_t (*orig)(void *)) {
    uint64_t ret = orig ? orig(view) : 0u;
    if (!view || !g_host || !g_host->appfw_base) return ret;

    const uint8_t *vb = (const uint8_t *)view;
    if (vb[516] == 0u) return ret; /* Widget hidden */
    clk_mark_ui_thread();

    int32_t look_idx = *(const int32_t *)(vb + 520u);
    int32_t sub_slot = *(const int32_t *)(vb + 524u);
    if (look_idx != 1 || sub_slot != 0) return ret; /* Only override base ST (1, slot 0) */
    if (__atomic_load_n(&g_host->active_custom, __ATOMIC_ACQUIRE) == 0u) return ret;

    uint32_t res_norm = 0u, res_sel = 0u;
    pthread_mutex_lock(&g_mu);
    if (g_host && __atomic_load_n(&g_host->active_custom, __ATOMIC_ACQUIRE) != 0u) {
        if (g_icons_dirty) {
            clk_sync_select_icons_locked();
        }
        int idx = g_active_idx;
        if (idx < 0 || (uint32_t)idx >= g_store_count) {
            idx = clk_find_store_by_crc_locked(g_host->active_crc32);
        }
        if (idx >= 0 && (uint32_t)idx < g_store_count && g_host->select_row_objs) {
            uint64_t pair = __atomic_load_n(&g_host->select_row_objs[1u + (uint32_t)idx][4], __ATOMIC_ACQUIRE);
            res_norm = (uint32_t)(pair & 0xFFFFFFFFu);
            res_sel  = (uint32_t)(pair >> 32);
        }
    }
    pthread_mutex_unlock(&g_mu);

    uint32_t custom_res = (vb[532] != 0u) ? res_sel : res_norm;
    if (custom_res == 0u || custom_res == 0xFFFFFFFFu ||
        custom_res == A7M4_CLK_STOCK_ST_ICON_NORM ||
        custom_res == A7M4_CLK_STOCK_ST_ICON_SEL) {
        return ret;
    }

    uint8_t *child = (uint8_t *)view + 544u;
    int32_t style  = *(const int32_t *)(vb + 528u);
    *(uint32_t *)(child + 532u) = custom_res; /* view + 1076: child view_icon ResID */
    child[856] = 1u; /* Defensive reset: guarantee non-9-patch sprite path inside view_icon::update */

    int32_t target_w = 0;
    int32_t target_h = 0;
    if (style == 1 || style == 2) {
        /* 58x30 (HUD) or 48x26 (compact HUD): smooth GPE downscale centered inside parent box */
        target_w = (style == 1) ? 58 : 48;
        target_h = (style == 1) ? 30 : 26;
        int32_t orig_w = *(const int32_t *)(vb + 504u);
        int32_t orig_h = *(const int32_t *)(vb + 508u);
        *(int32_t  *)(child + 496u) = (orig_w > target_w) ? ((orig_w - target_w) / 2) : 0;
        *(int32_t  *)(child + 500u) = (orig_h > target_h) ? ((orig_h - target_h) / 2) : 0;
        *(int32_t  *)(child + 504u) = target_w;
        *(int32_t  *)(child + 508u) = target_h;
        *(uint16_t *)(child + 524u) = 0u;
        *(uint16_t *)(child + 526u) = 0u;
        *(uint8_t  *)(child + 562u) = 1u; /* stretch_to_widget = 1 */
        *(uint8_t  *)(child + 563u) = 0u; /* aspect_preserve = 0 */
    } else {
        /* style == 0 (70x35 tile, e.g. For Viewfinder 70x60 box): 1:1 blit with horizontal center
         * (33972262 -> view_icon::adjustLocalPosAndImageOffset crops xoff=(80-70)/2=5 cleanly). */
        *(uint16_t *)(child + 524u) = 0u;
        *(uint16_t *)(child + 526u) = 0u;
        *(uint32_t *)(child + 544u) = 33972262u; /* Horizontal center align */
        *(uint8_t  *)(child + 562u) = 0u;
    }

    typedef uint64_t (*view_img_update_fn)(void *);
    view_img_update_fn img_update = (view_img_update_fn)(g_host->appfw_base + CLK_VIEW_IMAGE_UPDATE_VA);
    (void)img_update(child);

    if (style == 1 || style == 2) {
        /* Exclude the 5 px left/right stride padding from downscale so 70x35 -> 58x30 / 48x26
         * preserves near-1:1 aspect ratio without horizontal squeeze. */
        typedef void (*sprite_set_off_fn)(void *, uint16_t, float, float);
        typedef void (*sprite_set_sz_fn)(void *, uint16_t, float, float, float, float, uint8_t);
        sprite_set_off_fn set_off = (sprite_set_off_fn)(g_host->appfw_base + CLK_SPRITE_SET_IMG_OFF_VA);
        sprite_set_sz_fn  set_sz  = (sprite_set_sz_fn)(g_host->appfw_base + CLK_SPRITE_SET_RECT_SZ_VA);
        void *sprite = child + 584u;
        set_off(sprite, 0u, (float)A7M4_CLK_ICON_XOFF, 0.0f);
        set_sz(sprite, 0u, (float)target_w, (float)target_h,
               (float)A7M4_CLK_ICON_W, (float)A7M4_CLK_ICON_H, 0u);
    }
    return ret;
}

static uint64_t clk_on_view_cl_update(void *view) {
    return clk_on_view_cl_update_impl(view, (uint64_t (*)(void *))(uintptr_t)g_view_cl_update_orig);
}

/* RELRO vtable hook on view_fn_menu_item::update (0x05850FF0 -> 0x0187B95C).
 * Stock sub_187B238 draws child[0] (view_icon at *(view + 11792), rect 70x60) with LEFT align
 * (33972261), which samples [0..69] of our 80x35 16-px-aligned dynamic GRM bitmap (containing
 * 5 px left transparent stride padding) and shifts custom .clk icons +5 px right on Fn 12-tile
 * screens (scr0135_0102 For-Viewfinder DISP/Fn, scr0135_0001/0002 LiveView Fn, scr7273_0001).
 * For live custom .clk ResIDs only, crop XOFF (5.0f) so Fn matches DISP and stock 70x35 icons. */
static uint64_t clk_on_view_fn_item_update_impl(void *view, uint64_t (*orig)(void *)) {
    uint64_t ret = orig ? orig(view) : 0u;
    if (!view || !g_host || !g_host->appfw_base || !g_host->icon_slots) return ret;

    const uint8_t *vb = (const uint8_t *)view;
    if (vb[516] == 0u) return ret; /* Widget hidden */
    if (*(const int32_t *)(vb + 520u) != 6) return ret; /* Direct-ResID mode (6) only */

    uint32_t res_id = *(const uint32_t *)(vb + 524u);
    if (res_id == 0u || res_id == 0xFFFFFFFFu ||
        res_id == A7M4_CLK_STOCK_ST_ICON_NORM ||
        res_id == A7M4_CLK_STOCK_ST_ICON_SEL) {
        return ret;
    }

    int is_custom = 0;
    pthread_mutex_lock(&g_mu);
    const clk_icon_slot_t *slots = g_host ? g_host->icon_slots : NULL;
    if (slots) {
        for (uint32_t s = 0u; s < A7M4_CLK_MAX_LOOKS; ++s) {
            if ((slots[s].has_norm && slots[s].res_norm == res_id) ||
                (slots[s].has_sel  && slots[s].res_sel  == res_id)) {
                is_custom = 1;
                break;
            }
        }
    }
    pthread_mutex_unlock(&g_mu);
    if (!is_custom) return ret;

    uint8_t *child0 = *(uint8_t *const *)(vb + 11792u);
    if (!child0 || *(const uint32_t *)(child0 + 532u) != res_id) return ret;

    *(uint32_t *)(child0 + 544u) = 33972262u; /* Horizontal center align */
    typedef void (*sprite_set_off_fn)(void *, uint16_t, float, float);
    sprite_set_off_fn set_off = (sprite_set_off_fn)(g_host->appfw_base + CLK_SPRITE_SET_IMG_OFF_VA);
    set_off(child0 + 584u, 0u, (float)A7M4_CLK_ICON_XOFF, 0.0f);
    return ret;
}

static uint64_t clk_on_view_fn_item_update(void *view) {
    return clk_on_view_fn_item_update_impl(view, (uint64_t (*)(void *))(uintptr_t)g_view_fn_item_orig);
}

static uint32_t clk_on_scr217_trash_impl(void *ctrl, void *evt, uint32_t (*orig)(void *, void *)) {
    typedef void     (*lock_fn)(void *);
    typedef uint32_t *(*u32_ptr_fn)(void);
    typedef void     (*close_fn)(void *);
    typedef void     (*open_scr_fn)(void *, const uint32_t *, const uint32_t *, const uint32_t *);

    if (!g_host || !g_host->appfw_base) return 1u;
    uintptr_t base = g_host->appfw_base;
    lock_fn    do_lock   = (lock_fn)(base + CLK_MODEL_LOCK_VA);
    lock_fn    do_unlock = (lock_fn)(base + CLK_MODEL_UNLOCK_VA);
    u32_ptr_fn get_p951  = (u32_ptr_fn)(base + CLK_PROP951_GET_VA);

    uint8_t lk[16];
    memset(lk, 0, sizeof(lk));
    do_lock(lk);
    uint32_t *p951 = get_p951();
    uint32_t item_id = p951 ? *p951 : 0u;
    do_unlock(lk);

    /* Merged 486 custom mirror rows (5850..5896): Option A — consume Trash/C4 cleanly to
     * prevent accidental deletion while shooting and avoid stock 0xFFFFFFFF Guide black screen. */
    if (item_id >= A7M4_CLK_ITEM_MERGED_BASE &&
        item_id < A7M4_CLK_ITEM_MERGED_BASE + A7M4_CLK_MAX_LOOKS) {
        return 1u;
    }

    /* Stock Creative Look (486) rows: delegate unchanged to Sony In-Camera Guide */
    if (item_id < A7M4_CLK_ITEM_SELECT_BASE ||
        item_id > A7M4_CLK_ITEM_SELECT_BASE + A7M4_CLK_MAX_LOOKS) {
        return orig ? orig(ctrl, evt) : 1u;
    }
    if (item_id == A7M4_CLK_ITEM_SELECT_BASE) {
        return 1u; /* Placeholder "-" row: consume key, no black screen */
    }

    uint32_t idx = item_id - (A7M4_CLK_ITEM_SELECT_BASE + 1u);
    int use_confirm = (g_host->relro_hooks_installed || g_scr0007_enter_hooked) ? 1 : 0;
    int valid = 0;
    int deleted = 0;
    int was_active = 0;
    int now_active = 0;
    pthread_mutex_lock(&g_mu);
    was_active = (g_host && g_host->active_custom) ? 1 : 0;
    if (idx < g_store_count) {
        valid = 1;
        if (use_confirm) {
            clk_clear_del_pending_locked();
            g_del_pending_mode = CLK_DEL_MODE_ONE_217;
            g_del_pending_idx = (int)idx;
            g_del_pending_crc32 = g_store[idx].crc32;
            g_del_pending_count = 1u;
            snprintf(g_del_pending_name, sizeof(g_del_pending_name), "%s", g_store[idx].name);
            clk_write_status_locked("delete_confirm_217");
        } else {
            deleted = clk_execute_delete_idx_locked((int)idx, g_store[idx].crc32, "delete_from_217");
        }
    }
    now_active = (g_host && g_host->active_custom) ? 1 : 0;
    pthread_mutex_unlock(&g_mu);

    if (was_active && !now_active) {
        clk_restore_stock_ap_model_unlocked(1);
    }

    if (valid && use_confirm) {
        uint32_t sid  = CLK_SCR7246_0007_SID;
        uint32_t none = CLK_SCR_NONE_SID;
        open_scr_fn open_scr = (open_scr_fn)(base + CLK_SCR_OPEN_HELPER_VA);
        open_scr(ctrl, &sid, &none, &none);
    } else if (deleted) {
        clk_kick_ui();
        close_fn close_scr = (close_fn)(base + CLK_SCR217_CLOSE_VA);
        close_scr(ctrl);
    }
    return 1u;
}

static uint32_t clk_on_scr217_trash(void *ctrl, void *evt) {
    return clk_on_scr217_trash_impl(ctrl, evt, (uint32_t (*)(void *, void *))(uintptr_t)g_scr217_trash_orig);
}

static uint32_t clk_handle_scr749_confirm_impl(void *ctrl, void *evt, uint32_t (*orig_fn)(void *, void *)) {
    typedef void     (*lock_fn)(void *);
    typedef uint32_t *(*u32_ptr_fn)(void);
    typedef void     (*open_scr_fn)(void *, const uint32_t *, const uint32_t *, const uint32_t *);

    if (!g_host || !g_host->appfw_base || (!g_host->relro_hooks_installed && !g_scr0007_enter_hooked)) {
        return orig_fn ? orig_fn(ctrl, evt) : 1u;
    }
    uintptr_t base = g_host->appfw_base;
    lock_fn    do_lock   = (lock_fn)(base + CLK_MODEL_LOCK_VA);
    lock_fn    do_unlock = (lock_fn)(base + CLK_MODEL_UNLOCK_VA);
    u32_ptr_fn get_p946  = (u32_ptr_fn)(base + CLK_PROP946_GET_VA);
    u32_ptr_fn get_p951  = (u32_ptr_fn)(base + CLK_PROP951_GET_VA);

    uint8_t lk[16];
    memset(lk, 0, sizeof(lk));
    do_lock(lk);
    uint32_t *p946 = get_p946();
    uint32_t *p951 = get_p951();
    uint32_t menu_id = p946 ? *p946 : 0u;
    uint32_t item_id = p951 ? *p951 : 0u;
    do_unlock(lk);

    /* Intercept destructive Screen 749 actions: Delete Look+ (1577) & Sync from Card (1576/1578) */
    int open_confirm = 0;
    if (menu_id == A7M4_CLK_UI_IMPORT_S1 || menu_id == A7M4_CLK_UI_IMPORT_S2) {
        uint32_t slot = (menu_id == A7M4_CLK_UI_IMPORT_S2) ? 1u : 0u;
        uint32_t sync_item = (slot == 0u)
                                 ? (A7M4_CLK_ITEM_IMPORT_S1_BASE + 2u)
                                 : (A7M4_CLK_ITEM_IMPORT_S2_BASE + 2u);
        if (item_id != sync_item) {
            return orig_fn ? orig_fn(ctrl, evt) : 1u;
        }
        pthread_mutex_lock(&g_mu);
        if (g_slot_scan[slot].count > 0u) {
            clk_clear_del_pending_locked();
            g_del_pending_mode = CLK_DEL_MODE_SYNC_749;
            g_del_pending_idx = (int)slot;
            g_del_pending_crc32 = 0u;
            g_del_pending_count = g_slot_scan[slot].count;
            g_del_pending_name[0] = '\0';
            clk_write_status_locked("sync_card_confirm");
            open_confirm = 1;
        }
        pthread_mutex_unlock(&g_mu);
    } else if (menu_id == A7M4_CLK_UI_DELETE) {
        pthread_mutex_lock(&g_mu);
        if (item_id == A7M4_CLK_ITEM_DELETE_BASE + 1u) {
            if (g_store_count > 0u) {
                clk_clear_del_pending_locked();
                g_del_pending_mode = CLK_DEL_MODE_ALL_749;
                g_del_pending_idx = -1;
                g_del_pending_crc32 = 0u;
                g_del_pending_count = g_store_count;
                g_del_pending_name[0] = '\0';
                clk_write_status_locked("delete_all_confirm");
                open_confirm = 1;
            }
        } else if (item_id >= A7M4_CLK_ITEM_DELETE_BASE + 2u &&
                   item_id < A7M4_CLK_ITEM_DELETE_BASE + 2u + A7M4_CLK_MAX_LOOKS) {
            uint32_t idx = item_id - (A7M4_CLK_ITEM_DELETE_BASE + 2u);
            if (idx < g_store_count) {
                clk_clear_del_pending_locked();
                g_del_pending_mode = CLK_DEL_MODE_ONE_749;
                g_del_pending_idx = (int)idx;
                g_del_pending_crc32 = g_store[idx].crc32;
                g_del_pending_count = 1u;
                snprintf(g_del_pending_name, sizeof(g_del_pending_name), "%s", g_store[idx].name);
                clk_write_status_locked("delete_confirm_749");
                open_confirm = 1;
            }
        }
        pthread_mutex_unlock(&g_mu);
    } else {
        return orig_fn ? orig_fn(ctrl, evt) : 1u;
    }

    if (open_confirm) {
        uint32_t sid  = CLK_SCR7246_0007_SID;
        uint32_t none = CLK_SCR_NONE_SID;
        open_scr_fn open_scr = (open_scr_fn)(base + CLK_SCR_OPEN_HELPER_VA);
        open_scr(ctrl, &sid, &none, &none);
        return 1u;
    }
    return orig_fn ? orig_fn(ctrl, evt) : 1u;
}

static uint32_t clk_on_scr749_enter(void *ctrl, void *evt) {
    return clk_handle_scr749_confirm_impl(ctrl, evt, (uint32_t (*)(void *, void *))(uintptr_t)g_scr749_enter_orig);
}

static uint32_t clk_on_scr749_touch(void *ctrl, void *evt) {
    return clk_handle_scr749_confirm_impl(ctrl, evt, (uint32_t (*)(void *, void *))(uintptr_t)g_scr749_touch_orig);
}

static void clk_hook_one_relro_locked(uint32_t slot_off, uint32_t orig_off, void *hook_fn,
                                      uint64_t *orig_out, int *hooked_out) {
    *orig_out = 0u;
    *hooked_out = 0;
    if (!g_host || !g_host->appfw_base) return;
    uintptr_t slot_va = g_host->appfw_base + slot_off;
    uint64_t expected = (uint64_t)(g_host->appfw_base + orig_off);
    uint64_t cur = *(const volatile uint64_t *)slot_va;
    if (cur == expected) {
        /* Publish *orig_out BEFORE making the RELRO slot live so a concurrent caller never sees 0. */
        *orig_out = cur;
        __atomic_thread_fence(__ATOMIC_RELEASE);
        if (clk_patch_u64_relro(slot_va, (uint64_t)(uintptr_t)hook_fn,
                                g_host->bridge_attached ? 1 : 0) == 0) {
            *hooked_out = 1;
        } else {
            *orig_out = 0u;
        }
    }
}

static void clk_unhook_one_relro_locked(uint32_t slot_off, uint64_t *orig_io, int *hooked_io) {
    if (*hooked_io && g_host && g_host->appfw_base && *orig_io) {
        uintptr_t slot_va = g_host->appfw_base + slot_off;
        (void)clk_patch_u64_relro(slot_va, *orig_io, g_host->bridge_attached ? 1 : 0);
    }
    *hooked_io = 0;
    *orig_io = 0u;
}

static void clk_hook_scr217_trash_locked(void) {
    clk_clear_del_pending_locked();
    __atomic_store_n(&g_close_scr217_pending, 0, __ATOMIC_RELEASE);
    /* Monolithic libclk.so owns all 20 RELRO hooks directly (all-or-nothing atomic install). */
    typedef struct {
        uint32_t  slot_off;
        uint32_t  orig_off;
        void     *hook_fn;
        uint64_t *orig_out;
        int      *hooked_out;
    } clk_relro_desc_t;
    const clk_relro_desc_t descs[20] = {
        { CLK_SCR217_TRASH_SLOT_VA,     CLK_SCR217_TRASH_ORIG_VA,     (void *)clk_on_scr217_trash,       &g_scr217_trash_orig,    &g_scr217_trash_hooked    },
        { CLK_SCR217_ENTER_SLOT_VA,     CLK_SCR217_ENTER_ORIG_VA,     (void *)clk_on_scr217_enter,       &g_scr217_enter_orig,    &g_scr217_enter_hooked    },
        { CLK_SCR726_ENTER_SLOT_VA,     CLK_SCR726_ENTER_ORIG_VA,     (void *)clk_on_scr726_enter,       &g_scr726_enter_orig,    &g_scr726_enter_hooked    },
        { CLK_FN12_ENTER_SLOT_VA,       CLK_FN12_ENTER_ORIG_VA,       (void *)clk_on_fn12_enter,         &g_fn12_enter_orig,      &g_fn12_enter_hooked      },
        { CLK_FN_LV12_ENTER_SLOT_VA,    CLK_FN_LV12_ENTER_ORIG_VA,    (void *)clk_on_fn_lv12_enter,      &g_fn_lv12_enter_orig,   &g_fn_lv12_enter_hooked   },
        { CLK_FN_BELT_ENTER_SLOT_VA,    CLK_FN_BELT_ENTER_ORIG_VA,    (void *)clk_on_fn_belt_enter,      &g_fn_belt_enter_orig,   &g_fn_belt_enter_hooked   },
        { CLK_FN_FV_BELT_ENTER_SLOT,    CLK_FN_FV_BELT_ENTER_ORIG,    (void *)clk_on_fn_fv_belt_enter,   &g_fn_fv_belt_enter_orig,&g_fn_fv_belt_enter_hooked},
        { CLK_FN_PORT12_ENTER_SLOT_VA,  CLK_FN_PORT12_ENTER_ORIG_VA,  (void *)clk_on_fn_port12_enter,    &g_fn_port12_enter_orig, &g_fn_port12_enter_hooked },
        { CLK_FN_PORT_ENTER_SLOT_VA,    CLK_FN_PORT_ENTER_ORIG_VA,    (void *)clk_on_fn_port_enter,      &g_fn_port_enter_orig,   &g_fn_port_enter_hooked   },
        { CLK_VIEW_CL_UPDATE_SLOT_VA,   CLK_VIEW_CL_UPDATE_ORIG_VA,   (void *)clk_on_view_cl_update,     &g_view_cl_update_orig,  &g_view_cl_update_hooked  },
        { CLK_VIEW_FN_ITEM_SLOT_VA,     CLK_VIEW_FN_ITEM_ORIG_VA,     (void *)clk_on_view_fn_item_update,&g_view_fn_item_orig,    &g_view_fn_item_hooked    },
        { CLK_SCR749_ENTER_SLOT_VA,     CLK_SCR749_ENTER_ORIG_VA,     (void *)clk_on_scr749_enter,       &g_scr749_enter_orig,    &g_scr749_enter_hooked    },
        { CLK_SCR749_TOUCH_SLOT_VA,     CLK_SCR749_TOUCH_ORIG_VA,     (void *)clk_on_scr749_touch,       &g_scr749_touch_orig,    &g_scr749_touch_hooked    },
        { CLK_SCR7246_0007_ENTER_SLOT,  CLK_SCR7246_0007_ENTER_ORIG,  (void *)clk_on_scr0007_enter,      &g_scr0007_enter_orig,   &g_scr0007_enter_hooked   },
        { CLK_SCR7246_0007_BACK_SLOT,   CLK_SCR7246_0007_BACK_ORIG,   (void *)clk_on_scr0007_back,       &g_scr0007_back_orig,    &g_scr0007_back_hooked    },
        { CLK_SCR7246_0007_DTOR0_SLOT,  CLK_SCR7246_0007_DTOR0_ORIG,  (void *)clk_on_scr0007_dtor0,      &g_scr0007_dtor0_orig,   &g_scr0007_dtor0_hooked   },
        { CLK_SCR7246_0007_DTOR1_SLOT,  CLK_SCR7246_0007_DTOR1_ORIG,  (void *)clk_on_scr0007_dtor1,      &g_scr0007_dtor1_orig,   &g_scr0007_dtor1_hooked   },
        { CLK_SCR7246_0007_VIEW_SLOT,   CLK_SCR7246_0007_VIEW_ORIG,   (void *)clk_on_scr0007_view_update,&g_scr0007_view_orig,    &g_scr0007_view_hooked    },
        { CLK_SEQ_TRANS_RUN_SLOT_VA,    CLK_SEQ_TRANS_RUN_ORIG_VA,    (void *)clk_on_seq_trans_run,      &g_seq_trans_run_orig,   &g_seq_trans_run_hooked   },
        { CLK_PRMID1680_COMMIT_SLOT_VA, CLK_PRMID1680_COMMIT_ORIG_VA, (void *)clk_on_cl_prop_commit,     &g_cl_prop_commit_orig,  &g_cl_prop_commit_hooked  },
    };
    int installed = 0;
    for (int i = 0; i < 20; ++i) {
        clk_hook_one_relro_locked(descs[i].slot_off, descs[i].orig_off,
                                  descs[i].hook_fn, descs[i].orig_out, descs[i].hooked_out);
        if (!(*descs[i].hooked_out)) {
            /* All-or-nothing rollback on any slot mismatch or mprotect failure. */
            for (int j = installed - 1; j >= 0; --j) {
                clk_unhook_one_relro_locked(descs[j].slot_off, descs[j].orig_out, descs[j].hooked_out);
            }
            if (g_host) g_host->relro_hooks_installed = 0;
            return;
        }
        ++installed;
    }
    if (g_host) g_host->relro_hooks_installed = 1;
}

static void clk_unhook_scr217_trash_locked(void) {
    clk_clear_del_pending_locked();
    __atomic_store_n(&g_close_scr217_pending, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
    clk_unhook_one_relro_locked(CLK_PRMID1680_COMMIT_SLOT_VA, &g_cl_prop_commit_orig, &g_cl_prop_commit_hooked);
    clk_unhook_one_relro_locked(CLK_SEQ_TRANS_RUN_SLOT_VA, &g_seq_trans_run_orig, &g_seq_trans_run_hooked);
    clk_unhook_one_relro_locked(CLK_SCR7246_0007_VIEW_SLOT, &g_scr0007_view_orig, &g_scr0007_view_hooked);
    clk_unhook_one_relro_locked(CLK_SCR7246_0007_DTOR1_SLOT, &g_scr0007_dtor1_orig, &g_scr0007_dtor1_hooked);
    clk_unhook_one_relro_locked(CLK_SCR7246_0007_DTOR0_SLOT, &g_scr0007_dtor0_orig, &g_scr0007_dtor0_hooked);
    clk_unhook_one_relro_locked(CLK_SCR7246_0007_BACK_SLOT, &g_scr0007_back_orig, &g_scr0007_back_hooked);
    clk_unhook_one_relro_locked(CLK_SCR7246_0007_ENTER_SLOT, &g_scr0007_enter_orig, &g_scr0007_enter_hooked);
    clk_unhook_one_relro_locked(CLK_SCR749_TOUCH_SLOT_VA, &g_scr749_touch_orig, &g_scr749_touch_hooked);
    clk_unhook_one_relro_locked(CLK_SCR749_ENTER_SLOT_VA, &g_scr749_enter_orig, &g_scr749_enter_hooked);
    clk_unhook_one_relro_locked(CLK_VIEW_FN_ITEM_SLOT_VA, &g_view_fn_item_orig, &g_view_fn_item_hooked);
    clk_unhook_one_relro_locked(CLK_VIEW_CL_UPDATE_SLOT_VA, &g_view_cl_update_orig, &g_view_cl_update_hooked);
    clk_unhook_one_relro_locked(CLK_FN_PORT_ENTER_SLOT_VA, &g_fn_port_enter_orig, &g_fn_port_enter_hooked);
    clk_unhook_one_relro_locked(CLK_FN_PORT12_ENTER_SLOT_VA, &g_fn_port12_enter_orig, &g_fn_port12_enter_hooked);
    clk_unhook_one_relro_locked(CLK_FN_FV_BELT_ENTER_SLOT, &g_fn_fv_belt_enter_orig, &g_fn_fv_belt_enter_hooked);
    clk_unhook_one_relro_locked(CLK_FN_BELT_ENTER_SLOT_VA, &g_fn_belt_enter_orig, &g_fn_belt_enter_hooked);
    clk_unhook_one_relro_locked(CLK_FN_LV12_ENTER_SLOT_VA, &g_fn_lv12_enter_orig, &g_fn_lv12_enter_hooked);
    clk_unhook_one_relro_locked(CLK_FN12_ENTER_SLOT_VA, &g_fn12_enter_orig, &g_fn12_enter_hooked);
    clk_unhook_one_relro_locked(CLK_SCR726_ENTER_SLOT_VA, &g_scr726_enter_orig, &g_scr726_enter_hooked);
    clk_unhook_one_relro_locked(CLK_SCR217_ENTER_SLOT_VA, &g_scr217_enter_orig, &g_scr217_enter_hooked);
    clk_unhook_one_relro_locked(CLK_SCR217_TRASH_SLOT_VA, &g_scr217_trash_orig, &g_scr217_trash_hooked);
    if (g_host) g_host->relro_hooks_installed = 0;
}

static void clk_shutdown(void) {
    clk_capture_active_sliders_unlocked(1);
    int restore_defs = 0;
    int8_t orig_defs[A7M4_CLK_SLIDER_COUNT];
    pthread_mutex_lock(&g_mu);
    if (__atomic_load_n(&g_desc_defaults_synced, __ATOMIC_ACQUIRE) && g_saved_st_defaults_valid) {
        memcpy(orig_defs, g_saved_st_defaults, sizeof(orig_defs));
        restore_defs = 1;
    }
    clk_unhook_scr217_trash_locked();
    clk_write_status_locked("shutdown");
    clk_fsys_release_locked();
    pthread_mutex_unlock(&g_mu);
    if (restore_defs) {
        clk_write_st_desc_defaults_unlocked(orig_defs, 0);
        __atomic_store_n(&g_desc_defaults_synced, 0, __ATOMIC_RELEASE);
    }
}

static const clk_core_ops_t g_core_ops = {
    .abi_version         = CLK_PLUGIN_ABI_VERSION,
    .core_version        = CLK_CORE_VERSION,
    .on_layout           = clk_on_layout,
    .on_set_str          = clk_on_set_str,
    .on_cl_send_ipc      = clk_on_cl_send_ipc,
    .stock_cl_avail      = clk_stock_cl_avail,
    .stock_cl_get        = clk_stock_cl_get,
    .stock_cl_set        = clk_stock_cl_set,
    .stock_cl_confirm    = clk_stock_cl_confirm,
    .select_avail        = clk_select_avail,
    .select_get          = clk_select_get,
    .select_stage        = clk_select_stage,
    .select_confirm      = clk_select_confirm,
    .select_restr        = clk_select_restr,
    .import_entry_screen = clk_import_entry_screen,
    .import_entry_restr  = clk_import_entry_restr,
    .import_slot_avail   = clk_import_slot_avail,
    .import_slot_get     = clk_import_slot_get,
    .import_slot_screen  = clk_import_slot_screen,
    .import_slot_confirm = clk_import_slot_confirm,
    .import_slot_restr   = clk_import_slot_restr,
    .delete_avail        = clk_delete_avail,
    .delete_get          = clk_delete_get,
    .delete_confirm        = clk_delete_confirm,
    .delete_restr          = clk_delete_restr,
    .on_scr217_trash       = clk_on_scr217_trash_impl,
    .on_scr217_enter       = clk_on_scr217_enter_impl,
    .on_scr726_enter       = clk_on_scr726_enter_impl,
    .on_fn12_enter         = clk_on_fn12_enter_impl,
    .on_fn_belt_enter      = clk_on_fn_belt_enter_impl,
    .on_fn_port_enter      = clk_on_fn_port_enter_impl,
    .on_scr749_enter       = clk_handle_scr749_confirm_impl,
    .on_scr749_touch       = clk_handle_scr749_confirm_impl,
    .on_scr0007_enter      = clk_on_scr0007_enter_impl,
    .on_scr0007_back       = clk_on_scr0007_back_impl,
    .on_scr0007_dtor0      = clk_on_scr0007_dtor0_impl,
    .on_scr0007_dtor1      = clk_on_scr0007_dtor1_impl,
    .on_scr0007_view_update = clk_on_scr0007_view_update_impl,
    .on_seq_trans_run      = clk_on_seq_trans_run_impl,
    .on_cl_prop_commit     = clk_on_cl_prop_commit_impl,
    .shutdown              = clk_shutdown,
    .on_fn_lv12_enter      = clk_on_fn_lv12_enter_impl,
    .on_fn_fv_belt_enter   = clk_on_fn_fv_belt_enter_impl,
    .on_fn_port12_enter    = clk_on_fn_port12_enter_impl,
    .on_view_cl_update     = clk_on_view_cl_update_impl,
    .on_view_fn_item_update = clk_on_view_fn_item_update_impl,
};

/* ---------- Monolithic Sony 7-Map Registration & RawPluginBridge Attachment ---------- */
static uint64_t        g_select_page_obj[24];
static uint64_t        g_select_row_objs[CLK_SELECT_ROWS_MAX][16];
static uint64_t        g_manage_sub_obj[32];
static uint64_t        g_import_entry_obj[24];
static uint64_t        g_media_sub_obj[32];
static uint64_t        g_import_s1_page_obj[24];
static uint64_t        g_import_s1_row_objs[CLK_IMPORT_ROWS_MAX][16];
static uint64_t        g_import_s2_page_obj[24];
static uint64_t        g_import_s2_row_objs[CLK_IMPORT_ROWS_MAX][16];
static uint64_t        g_delete_page_obj[24];
static uint64_t        g_delete_row_objs[CLK_DELETE_ROWS_MAX][16];
static uint64_t        g_stock_cl_page_copy[24];
static uint64_t        g_merged_cl_rows[A7M4_CLK_MERGED_ROWS_MAX][16];
static clk_icon_slot_t g_icon_slots[A7M4_CLK_MAX_LOOKS];

static clk_host_ctx_t g_mono_host = {
    .abi_version       = CLK_PLUGIN_ABI_VERSION,
    .reload_gen        = 1u,
    .appfw_base        = 0u,
    .bridge_attached   = 0,
    .relro_hooks_installed = 0,
    .dev_mode          = 0,
    .select_page_obj   = g_select_page_obj,
    .select_row_objs   = g_select_row_objs,
    .manage_sub_obj    = g_manage_sub_obj,
    .import_entry_obj  = g_import_entry_obj,
    .media_sub_obj     = g_media_sub_obj,
    .import_s1_page_obj = g_import_s1_page_obj,
    .import_s1_row_objs = g_import_s1_row_objs,
    .import_s2_page_obj = g_import_s2_page_obj,
    .import_s2_row_objs = g_import_s2_row_objs,
    .delete_page_obj   = g_delete_page_obj,
    .delete_row_objs   = g_delete_row_objs,
    .icon_slots        = g_icon_slots,
    .merged_cl_rows    = g_merged_cl_rows,
    .store_dir         = A7M4_CLK_STORE_DIR,
    .status_path       = A7M4_CLK_STATUS_PATH,
    .status_tmp        = A7M4_CLK_STATUS_TMP,
};

static int g_clk_plugin_started = 0;

static uint32_t clk_always_avail(void) { return 1u; }
static uint32_t clk_screen_749(void)   { return 749u; }
static void     clk_noop_stage(uint32_t v) { (void)v; }

static uint32_t clk_import_s1_avail(void)          { return clk_import_slot_avail(0u); }
static uint32_t clk_import_s1_get(void)            { return clk_import_slot_get(0u); }
static uint32_t clk_import_s1_screen(void)         { return clk_import_slot_screen(0u); }
static void     clk_import_s1_confirm(uint32_t it) { clk_import_slot_confirm(0u, it); }
static uint32_t clk_import_s1_restr(void)          { return clk_import_slot_restr(0u); }

static uint32_t clk_import_s2_avail(void)          { return clk_import_slot_avail(1u); }
static uint32_t clk_import_s2_get(void)            { return clk_import_slot_get(1u); }
static uint32_t clk_import_s2_screen(void)         { return clk_import_slot_screen(1u); }
static void     clk_import_s2_confirm(uint32_t it) { clk_import_slot_confirm(1u, it); }
static uint32_t clk_import_s2_restr(void)          { return clk_import_slot_restr(1u); }

static void clk_init_mgr_leaf_base(uint64_t dst[24], const uint64_t *page_tpl,
                                   const uint32_t *cl_tpl, uint32_t title_str_id,
                                   uint64_t (*rows_ptr)[16], uint32_t row_count,
                                   uint64_t avail_fn, uint64_t get_fn,
                                   uint64_t confirm_fn, uint64_t screen_fn,
                                   uint64_t restr_fn) {
    for (uint32_t i = 0u; i < 24u; ++i) dst[i] = page_tpl[i];
    uint32_t *p = (uint32_t *)dst;
    for (uint32_t i = 10u; i <= 20u; ++i) p[i] = cl_tpl[i];
    p[0]  = title_str_id;
    p[3]  = 0xFFFFFFFFu;
    p[6]  = 0x02FF0004u;
    p[7]  = 0x02FF0005u;
    p[8]  = 0x000004CFu;
    p[21] = row_count;
    p[24] = 0xFFFFFFFFu;
    p[25] = 0x3B98u;
    p[26] = 0x4E21u;
    p[46] = 0x00004E21u;
    p[47] = 0x00000CA4u;
    dst[11] = (uint64_t)(uintptr_t)rows_ptr;
    dst[14] = avail_fn;
    dst[15] = get_fn;
    dst[16] = rows_ptr ? (uint64_t)(uintptr_t)clk_noop_stage : 0ULL;
    dst[17] = confirm_fn;
    ((unsigned char *)p)[144] = 0u;
    dst[19] = screen_fn;
    dst[20] = 0ULL;
    dst[21] = restr_fn;
    dst[22] = 0ULL;
}

static void clk_init_import_slot_rows(uint64_t rows[CLK_IMPORT_ROWS_MAX][16],
                                      const uint64_t *row_tpl,
                                      uint32_t item_base, uint32_t status_str_id) {
    /* S6 fix: clear XAVC icons/PRMID + r[28]=0x00550029U on all 0x04007870-derived rows */
    a7iv_menu_init_row_clean(rows[0], row_tpl, item_base + 0u, status_str_id, 0u, 0u, CLK_RESTR_ENABLED, A7IV_ROW_CLEAR_ICONS_PRMID);
    a7iv_menu_init_row_clean(rows[1], row_tpl, item_base + 1u, A7M4_CLK_STR_IMPORT_ALL, 1u, 1u, CLK_RESTR_ENABLED, A7IV_ROW_CLEAR_ICONS_PRMID);
    a7iv_menu_init_row_clean(rows[2], row_tpl, item_base + 2u, A7M4_CLK_STR_IMPORT_SYNC, 2u, 1u, CLK_RESTR_ENABLED, A7IV_ROW_CLEAR_ICONS_PRMID);
    for (uint32_t k = 0u; k < A7M4_CLK_MAX_CARD_UI_FILES; ++k) {
        a7iv_menu_init_row_clean(rows[3u + k], row_tpl,
                                 item_base + 3u + k,
                                 A7M4_CLK_STR_CARD_FILE_BASE + k,
                                 3u + k, 1u, CLK_RESTR_ENABLED,
                                 A7IV_ROW_CLEAR_ICONS_PRMID);
    }
}

static void clk_init_sub727(uint64_t dst[32], const uint64_t *sub_tpl, uint32_t title_str_id,
                            uint32_t child0_rp, uint64_t *child0_obj,
                            uint32_t child1_rp, uint64_t *child1_obj) {
    for (uint32_t i = 0u; i < 32u; ++i) dst[i] = sub_tpl[i];
    uint32_t *s32 = (uint32_t *)dst;
    s32[0] = title_str_id;
    s32[1] = title_str_id;
    s32[2] = 0xFFFFFFFFu;
    s32[3] = 727u;
    dst[4] = (uint64_t)(uintptr_t)clk_always_avail;
    for (uint32_t off = 0x38u; off < 0x62u; off += 2u) {
        *(uint16_t *)((unsigned char *)dst + off) = 1u;
    }
    *(uint32_t *)((unsigned char *)dst + 0x64u) = 2u;
    dst[14] = (uint64_t)child0_rp;
    dst[15] = (uint64_t)(uintptr_t)child0_obj;
    dst[16] = (uint64_t)child1_rp;
    dst[17] = (uint64_t)(uintptr_t)child1_obj;
    dst[18] = 0ULL;
    dst[19] = 0ULL;
}

static void clk_wrap_stock_creative_look(uintptr_t base) {
    const uint64_t *stock_cl = (const uint64_t *)(base + A7M4_CLK_STOCK_CL_PAGE_VA);
    const uint64_t (*stock_rows)[16] = (const uint64_t (*)[16])(base + A7M4_CLK_STOCK_CL_ROWS_VA);
    for (uint32_t i = 0u; i < 24u; ++i) g_stock_cl_page_copy[i] = stock_cl[i];

    for (uint32_t r = 0u; r < A7M4_CLK_MERGED_STOCK_PREFIX; ++r) {
        memcpy(g_merged_cl_rows[r], stock_rows[r], sizeof(g_merged_cl_rows[r]));
    }
    for (uint32_t k = 0u; k < A7M4_CLK_MAX_LOOKS; ++k) {
        a7iv_menu_init_row_clean(g_merged_cl_rows[A7M4_CLK_MERGED_CUSTOM_OFF + k],
                                 stock_rows[0],
                                 A7M4_CLK_ITEM_MERGED_BASE + k,
                                 A7M4_CLK_STR_LOOK_BASE + k,
                                 A7M4_CLK_CUSTOM_VAL_BASE + k,
                                 0u, CLK_RESTR_ENABLED, 0u);
    }
    memcpy(g_merged_cl_rows[A7M4_CLK_MERGED_OFF_IDX],
           stock_rows[A7M4_CLK_STOCK_CL_ROWS - 1u],
           sizeof(g_merged_cl_rows[0]));

    unsigned char *items_map = (unsigned char *)(base + A7IV_SONY_MAP_ITEMS_VA);
    for (uint32_t r = 0u; r < A7M4_CLK_MERGED_STOCK_PREFIX; ++r) {
        uint32_t item_id = 0u;
        memcpy(&item_id, g_merged_cl_rows[r], sizeof(item_id));
        (void)a7iv_rb_map_replace_ptr(items_map, item_id, (void *)g_merged_cl_rows[r]);
    }
    {
        uint32_t item_id = 0u;
        memcpy(&item_id, g_merged_cl_rows[A7M4_CLK_MERGED_OFF_IDX], sizeof(item_id));
        (void)a7iv_rb_map_replace_ptr(items_map, item_id, (void *)g_merged_cl_rows[A7M4_CLK_MERGED_OFF_IDX]);
    }

    a7iv_menu_register_items_4maps(base, A7M4_CLK_STOCK_CL_UI_ID,
                                   &g_merged_cl_rows[A7M4_CLK_MERGED_CUSTOM_OFF],
                                   A7M4_CLK_MAX_LOOKS);

    g_mono_host.stock_cl_orig_avail   = (uint32_t (*)(void))(uintptr_t)stock_cl[14];
    g_mono_host.stock_cl_orig_get     = (uint32_t (*)(void))(uintptr_t)stock_cl[15];
    g_mono_host.stock_cl_orig_set     = (void (*)(uint32_t))(uintptr_t)stock_cl[16];
    g_mono_host.stock_cl_orig_confirm = (void (*)(uint32_t))(uintptr_t)stock_cl[17];

    ((uint32_t *)g_stock_cl_page_copy)[21] = A7M4_CLK_MERGED_ROWS_MAX;
    g_stock_cl_page_copy[11]     = (uint64_t)(uintptr_t)g_merged_cl_rows;
    g_stock_cl_page_copy[14]     = (uint64_t)(uintptr_t)clk_stock_cl_avail;
    g_stock_cl_page_copy[15]     = (uint64_t)(uintptr_t)clk_stock_cl_get;
    g_stock_cl_page_copy[16]     = (uint64_t)(uintptr_t)clk_stock_cl_set;
    g_stock_cl_page_copy[17]     = (uint64_t)(uintptr_t)clk_stock_cl_confirm;

    (void)a7iv_rb_map_replace_ptr((unsigned char *)(base + A7IV_SONY_MAP_PAGES_VA),
                                  A7M4_CLK_STOCK_CL_RAW_PAGE,
                                  (void *)g_stock_cl_page_copy);
}

static void clk_attach_appfw_bridge(uintptr_t base) {
    const uint64_t *page_tpl    = (const uint64_t *)(base + A7IV_SONY_PAGE_TPL_VA);
    const uint64_t *row_tpl     = (const uint64_t *)(base + A7IV_SONY_ROW_TPL_XAVC_VA);
    const uint64_t *cl_page_tpl = (const uint64_t *)(base + A7M4_CLK_STOCK_CL_PAGE_VA);
    const uint32_t *cl_tpl32    = (const uint32_t *)cl_page_tpl;
    const uint64_t *cl_row_tpl  = (const uint64_t *)(base + A7IV_SONY_ROW_TPL_CL_ST_VA);
    const uint64_t *sub_tpl     = (const uint64_t *)(base + 0x05928A50U);

    /* 1. Custom Creative Look (1596/1573, Screen 217) */
    for (uint32_t i = 0u; i < 24u; ++i) g_select_page_obj[i] = cl_page_tpl[i];
    a7iv_menu_init_row_clean(g_select_row_objs[0], cl_row_tpl,
                             A7M4_CLK_ITEM_SELECT_BASE, A7M4_CLK_STR_SELECT_NONE,
                             0u, 0u, CLK_RESTR_ENABLED, 0u);
    for (uint32_t k = 1u; k < CLK_SELECT_ROWS_MAX; ++k) {
        a7iv_menu_init_row_clean(g_select_row_objs[k], cl_row_tpl,
                                 A7M4_CLK_ITEM_SELECT_BASE + k,
                                 A7M4_CLK_STR_LOOK_BASE + (k - 1u),
                                 A7M4_CLK_CUSTOM_VAL_BASE + (k - 1u),
                                 1u, CLK_RESTR_ENABLED, 0u);
    }
    uint32_t *sp = (uint32_t *)g_select_page_obj;
    sp[0]  = A7M4_CLK_STR_TITLE_SELECT;
    sp[3]  = 0xFFFFFFFFu;
    sp[8]  = 217u;
    sp[9]  = 217u;
    sp[21] = 1u;
    g_select_page_obj[11] = (uint64_t)(uintptr_t)g_select_row_objs;
    g_select_page_obj[14] = (uint64_t)(uintptr_t)clk_select_avail;
    g_select_page_obj[15] = (uint64_t)(uintptr_t)clk_select_get;
    g_select_page_obj[16] = (uint64_t)(uintptr_t)clk_select_stage;
    g_select_page_obj[17] = (uint64_t)(uintptr_t)clk_select_confirm;
    g_select_page_obj[19] = 0ULL;
    g_select_page_obj[20] = 0ULL;
    g_select_page_obj[21] = (uint64_t)(uintptr_t)clk_select_restr;
    g_select_page_obj[22] = 0ULL;
    (void)a7iv_menu_register_leaf_7maps(base, A7M4_CLK_PAGE_SELECT, A7M4_CLK_UI_SELECT,
                                        g_select_page_obj, g_select_row_objs, CLK_SELECT_ROWS_MAX);

    /* 2. Scheme A Manage Creative Look leaves */
    clk_init_mgr_leaf_base(g_import_entry_obj, page_tpl, cl_tpl32, A7M4_CLK_STR_TITLE_IMPORT,
                           NULL, 0u,
                           (uint64_t)(uintptr_t)clk_always_avail,
                           0ULL, 0ULL,
                           (uint64_t)(uintptr_t)clk_import_entry_screen,
                           (uint64_t)(uintptr_t)clk_import_entry_restr);
    (void)a7iv_menu_register_leaf_7maps(base, A7M4_CLK_PAGE_IMPORT_ENTRY, A7M4_CLK_UI_IMPORT_ENTRY,
                                        g_import_entry_obj, NULL, 0u);

    clk_init_import_slot_rows(g_import_s1_row_objs, row_tpl,
                              A7M4_CLK_ITEM_IMPORT_S1_BASE, A7M4_CLK_STR_IMPORT_S1_ST);
    clk_init_mgr_leaf_base(g_import_s1_page_obj, page_tpl, cl_tpl32, A7M4_CLK_STR_SLOT1,
                           g_import_s1_row_objs, 1u,
                           (uint64_t)(uintptr_t)clk_import_s1_avail,
                           (uint64_t)(uintptr_t)clk_import_s1_get,
                           (uint64_t)(uintptr_t)clk_import_s1_confirm,
                           (uint64_t)(uintptr_t)clk_import_s1_screen,
                           (uint64_t)(uintptr_t)clk_import_s1_restr);
    (void)a7iv_menu_register_leaf_7maps(base, A7M4_CLK_PAGE_IMPORT_S1, A7M4_CLK_UI_IMPORT_S1,
                                        g_import_s1_page_obj, g_import_s1_row_objs, CLK_IMPORT_ROWS_MAX);

    clk_init_import_slot_rows(g_import_s2_row_objs, row_tpl,
                              A7M4_CLK_ITEM_IMPORT_S2_BASE, A7M4_CLK_STR_IMPORT_S2_ST);
    clk_init_mgr_leaf_base(g_import_s2_page_obj, page_tpl, cl_tpl32, A7M4_CLK_STR_SLOT2,
                           g_import_s2_row_objs, 1u,
                           (uint64_t)(uintptr_t)clk_import_s2_avail,
                           (uint64_t)(uintptr_t)clk_import_s2_get,
                           (uint64_t)(uintptr_t)clk_import_s2_confirm,
                           (uint64_t)(uintptr_t)clk_import_s2_screen,
                           (uint64_t)(uintptr_t)clk_import_s2_restr);
    (void)a7iv_menu_register_leaf_7maps(base, A7M4_CLK_PAGE_IMPORT_S2, A7M4_CLK_UI_IMPORT_S2,
                                        g_import_s2_page_obj, g_import_s2_row_objs, CLK_IMPORT_ROWS_MAX);

    /* 2d. Delete Creative Look (1600/1577, Screen 749, S6 cleaned) */
    a7iv_menu_init_row_clean(g_delete_row_objs[0], row_tpl,
                             A7M4_CLK_ITEM_DELETE_BASE + 0u, A7M4_CLK_STR_DELETE_STATUS,
                             0u, 0u, CLK_RESTR_ENABLED, A7IV_ROW_CLEAR_ICONS_PRMID);
    a7iv_menu_init_row_clean(g_delete_row_objs[1], row_tpl,
                             A7M4_CLK_ITEM_DELETE_BASE + 1u, A7M4_CLK_STR_DELETE_ALL,
                             1u, 1u, CLK_RESTR_ENABLED, A7IV_ROW_CLEAR_ICONS_PRMID);
    for (uint32_t k = 0u; k < A7M4_CLK_MAX_LOOKS; ++k) {
        a7iv_menu_init_row_clean(g_delete_row_objs[2u + k], row_tpl,
                                 A7M4_CLK_ITEM_DELETE_BASE + 2u + k,
                                 A7M4_CLK_STR_LOOK_BASE + k,
                                 2u + k, 1u, CLK_RESTR_ENABLED,
                                 A7IV_ROW_CLEAR_ICONS_PRMID);
    }
    clk_init_mgr_leaf_base(g_delete_page_obj, page_tpl, cl_tpl32, A7M4_CLK_STR_TITLE_DELETE,
                           g_delete_row_objs, 2u,
                           (uint64_t)(uintptr_t)clk_delete_avail,
                           (uint64_t)(uintptr_t)clk_delete_get,
                           (uint64_t)(uintptr_t)clk_delete_confirm,
                           (uint64_t)(uintptr_t)clk_screen_749,
                           (uint64_t)(uintptr_t)clk_delete_restr);
    (void)a7iv_menu_register_leaf_7maps(base, A7M4_CLK_PAGE_DELETE, A7M4_CLK_UI_DELETE,
                                        g_delete_page_obj, g_delete_row_objs, CLK_DELETE_ROWS_MAX);

    /* 3. Two Screen 727 submenus */
    clk_init_sub727(g_manage_sub_obj, sub_tpl, A7M4_CLK_STR_TITLE_MANAGE,
                    A7M4_CLK_PAGE_IMPORT_ENTRY, g_import_entry_obj,
                    A7M4_CLK_PAGE_DELETE, g_delete_page_obj);
    clk_init_sub727(g_media_sub_obj, sub_tpl, A7M4_CLK_STR_TITLE_MEDIA,
                    A7M4_CLK_PAGE_IMPORT_S1, g_import_s1_page_obj,
                    A7M4_CLK_PAGE_IMPORT_S2, g_import_s2_page_obj);

    a7iv_sony_insert_fn insert_submenu = (a7iv_sony_insert_fn)(base + 0x1CD148CU);
    a7iv_sony_insert_fn insert_cat     = (a7iv_sony_insert_fn)(base + 0x1CD16E0U);
    a7iv_sony_insert_fn insert_grp     = (a7iv_sony_insert_fn)(base + 0x1CD1B88U);
    a7iv_sony_insert_fn insert_raw_ui  = (a7iv_sony_insert_fn)(base + A7IV_SONY_INSERT_RAW_UI_VA);
    a7iv_sony_insert_fn insert_ui_raw  = (a7iv_sony_insert_fn)(base + A7IV_SONY_INSERT_UI_RAW_VA);

    uint64_t sub_pairs[4] = {
        A7M4_CLK_PAGE_MANAGE,    (uint64_t)(uintptr_t)g_manage_sub_obj,
        A7M4_CLK_PAGE_MEDIA_SUB, (uint64_t)(uintptr_t)g_media_sub_obj,
    };
    uint32_t sub_fwd[4] = {
        A7M4_CLK_PAGE_MANAGE,    A7M4_CLK_UI_MANAGE,
        A7M4_CLK_PAGE_MEDIA_SUB, A7M4_CLK_UI_MEDIA_SUB,
    };
    uint32_t sub_rev[4] = {
        A7M4_CLK_UI_MANAGE,    A7M4_CLK_PAGE_MANAGE,
        A7M4_CLK_UI_MEDIA_SUB, A7M4_CLK_PAGE_MEDIA_SUB,
    };
    insert_submenu((void *)(base + 0x7614268U), sub_pairs, sub_pairs + 4);
    insert_raw_ui((void *)(base + A7IV_SONY_MAP_RAW_UI_VA), sub_fwd, sub_fwd + 4);
    insert_ui_raw((void *)(base + A7IV_SONY_MAP_UI_RAW_VA), sub_rev, sub_rev + 4);

    uint32_t cat_pairs[14] = {
        A7M4_CLK_PAGE_SELECT,       1045u,
        A7M4_CLK_PAGE_MANAGE,       1045u,
        A7M4_CLK_PAGE_IMPORT_ENTRY, 1045u,
        A7M4_CLK_PAGE_IMPORT_S1,    1045u,
        A7M4_CLK_PAGE_DELETE,       1045u,
        A7M4_CLK_PAGE_IMPORT_S2,    1045u,
        A7M4_CLK_PAGE_MEDIA_SUB,    1045u,
    };
    uint32_t grp_pairs[14] = {
        A7M4_CLK_PAGE_SELECT,       21u,
        A7M4_CLK_PAGE_MANAGE,       21u,
        A7M4_CLK_PAGE_IMPORT_ENTRY, 21u,
        A7M4_CLK_PAGE_IMPORT_S1,    21u,
        A7M4_CLK_PAGE_DELETE,       21u,
        A7M4_CLK_PAGE_IMPORT_S2,    21u,
        A7M4_CLK_PAGE_MEDIA_SUB,    21u,
    };
    insert_cat((void *)(base + 0x7614298U), cat_pairs, cat_pairs + 14);
    insert_grp((void *)(base + 0x76141D8U), grp_pairs, grp_pairs + 14);

    /* 4. Wrap stock Creative Look (498); RawPluginBridge CLK slots (+104..+120) are published
     *    by a7iv_plugin_init() AFTER g_host and active.state initialization completes. */
    clk_wrap_stock_creative_look(base);
    g_mono_host.bridge_attached = 1;
}

static const clk_core_ops_t *clk_core_init_internal(clk_host_ctx_t *host) {
    if (!host || host->abi_version != CLK_PLUGIN_ABI_VERSION) return NULL;
    a7m4_clk_recipe_v1_t snap;
    int has_active = 0;
    int is_cold_boot = (host->reload_gen <= 1u) ? 1 : 0;
    pthread_mutex_lock(&g_mu);
    g_host = host;
    g_cp_pushed_active = 0u;
    g_cp_pushed_crc32 = 0u;
    g_cp_tx_count = 0u;
    g_cp_last_err = 0;
    g_cold_boot_init = is_cold_boot;
    g_icons_dirty = 1;
    g_icon_neg_count = 0u;
    g_merged_last_show = -1;
    g_merged_last_count = 0xFFFFFFFFu;
    __atomic_store_n(&g_scr217_from_reg_menu, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_in_scr726_enter, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_in_scr217_enter, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_ui_tid_valid, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_boot_sync_pending, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_cp_resync_pending, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_ext_cl_write_pending, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_stale_fl2_healed, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_desc_defaults_synced, 0, __ATOMIC_RELEASE);
    g_saved_st_defaults_valid = 0;
    memcpy(g_saved_st_defaults, k_clk_slider_def, sizeof(g_saved_st_defaults));
    memset(g_slot_scan, 0, sizeof(g_slot_scan));
    clk_load_state_at_boot_locked();
    clk_hook_scr217_trash_locked();
    if (g_active_recipe_loaded) {
        snap = g_active_recipe;
        has_active = 1;
    }
    g_cold_boot_init = 0;
    clk_write_status_locked(is_cold_boot ? "cold_init" : "init");
    pthread_mutex_unlock(&g_mu);
    if (!is_cold_boot) {
        if (has_active) {
            clk_sync_ap_model_unlocked(&snap, 0);
        } else {
            clk_heal_stale_fl2_if_needed_unlocked();
        }
    }
    return &g_core_ops;
}

#ifdef CLK_PLUGIN_TEST
__attribute__((visibility("default")))
const clk_core_ops_t *clk_core_init(clk_host_ctx_t *host) {
    return clk_core_init_internal(host);
}
#endif

__attribute__((visibility("default")))
int a7iv_plugin_init(uintptr_t appfw_base, void *bridge_ptr) {
    if (g_clk_plugin_started) return 0;
    if (!appfw_base || !bridge_ptr) return -1;
    if (*(const volatile uint32_t *)(appfw_base + A7M4_AP_EXT_STATE_OFFSET) != 1u) return -1;
    g_clk_plugin_started = 1;

    a7m4_raw_plugin_bridge_t *bridge = (a7m4_raw_plugin_bridge_t *)bridge_ptr;
    g_mono_host.appfw_base = appfw_base;
    g_mono_host.reload_gen = 1u;
    g_mono_host.dev_mode   = (access(A7M4_CLK_PLUGIN_PATH_LOG, F_OK) == 0) ? 1 : 0;
    g_host = &g_mono_host;
    clk_attach_appfw_bridge(appfw_base);
    if (!clk_core_init_internal(&g_mono_host)) return -1;

    /* Publish bridge callbacks only after g_host, active.state, and 20 RELRO hooks are ready. */
    bridge->on_layout_clk  = clk_on_layout;
    bridge->on_set_str_clk = clk_on_set_str;
    bridge->on_cl_send_ipc = clk_on_cl_send_ipc;
    __sync_synchronize();
    return 0;
}
