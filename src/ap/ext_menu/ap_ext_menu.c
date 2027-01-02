/* AP6.02 clean Zero-8K Extended Format + 3.5K OG/FHD + AV-CAM.BIN auto-patch.
 *
 * Architecture (zero retired-8K format=5 hooks, zero UXC edits, zero .rela.dyn):
 *   - Native format=6 (XAVC HS 4K) is the clean AP base for 4K Full & 3.5K OG.
 *   - Native format=8 (XAVC S HD, H.264) is the clean AP base for 3.5K HD so
 *     recording, MP4 muxing, Record Settings (50M 4:2:2 10b / 50M 4:2:0 8b /
 *     25M 4:2:0 8b), HUD HD icon, Log Shooting exclusions & in-camera playback
 *     all run 100% natively without AV-CAM.BIN or libmpr.so FHD patches.
 *   - Independent Extended Format menu (raw_page=1589, menu=1567) offers:
 *       row 0 (5593, hidden col19=0, text 0x0200871F -> native '>' arrow)
 *       row 1 (5594, visible): XAVC HS 4K Full -> format=6 + CP wire 0xA6 (3840x2160)
 *       row 2 (5595, visible): XAVC HS 3.5K OG -> format=6 + CP wire 0xA7 (3456x2304 OG)
 *       row 3 (5596, visible): XAVC S 3.5K HD  -> format=8 + CP wire 0xA8 (1920x1080)
 *   - Stock File Format (menu=34) keeps all 5 native rows untouched; on main
 *     menu it shows native '>' (0x0200871F) while an extended profile is active.
 *   - Selecting any stock File Format (0x1CD2F40) cleanly exits extended mode.
 *   - 3.5K OG syncs libmpr+0x45EE80 (guarded by GOT + ELF PH1.p_memsz + hook word)
 *     and idempotently applies the 16 AV-CAM.BIN patches via /dev/mem.
 */
#include <stdint.h>
#include "av_cam_35k_patches.h"
#include "wire_format_abi.h"
#ifdef RAW_PLUGIN
#include "raw_bridge_abi.h"
#endif
#ifdef EXT_MENU_ICONS
#include "ap_ext_icons.h"
#endif

#pragma GCC visibility push(hidden)
typedef uint32_t u32;
typedef uint64_t u64;
#define H __attribute__((visibility("hidden")))
#define INIT __attribute__((section(".text.ext_init"), noinline))
#define DISP __attribute__((section(".text.ext_display"), noinline))
#define CB   __attribute__((section(".text.ext_callbacks"), noinline))
#define WIRE __attribute__((section(".text.ext_wire"), noinline))
#define BB   __attribute__((section(".text.ext_bb"), noinline))
#define HUDA __attribute__((section(".text.ext_hud_a"), noinline))
#define M1A  __attribute__((section(".text.ext_m1_a"), noinline))
#define PROCAM __attribute__((section(".text.ext_procam"), noinline))
#define AUX  __attribute__((section(".text.ext_aux"), noinline))
#define NTSC __attribute__((section(".text.ext_ntsc"), noinline))
#define P48B __attribute__((section(".text.ext_48p_b"), noinline))
#define CONFIRM PROCAM

enum {
    RAW_PAGE  = 1589,
    MENU      = 1567,
    ITEM_OFF  = 5593,
    ITEM_FULL = 5594,
    ITEM_OG   = 5595,
    ITEM_FHD  = 5596,
    ITEM_58K_4K = 5597,
    ITEM_58K_HD = 5598,
    ITEM_S35_OG = 5599,
    ITEM_32K_100P = 5610, /* Avoid 5600..5608 owned by librawrec.so (RAW_MENU_ITEM0) */
    ROW_COUNT = 8,
    ARROW_ID  = 0x0200871FU,
};

static inline __attribute__((always_inline)) u32 ext_row_item(u32 n) {
    return (n == 7U) ? (u32)ITEM_32K_100P : ((u32)ITEM_OFF + n);
}

static inline __attribute__((always_inline)) u32 ext_item_row(u32 item) {
    if (item == (u32)ITEM_32K_100P) return 7U;
    return (item >= (u32)ITEM_OFF && item <= (u32)ITEM_S35_OG) ? (item - (u32)ITEM_OFF) : (u32)ROW_COUNT;
}

typedef struct {
    u32 ready;
    u32 s35_og_val; /* 3.5K OG APS-C S35 toggle: 0=Off(FF,UI=2), 1=On(0x0823,UI=0), 2=Auto(FF,UI=1) */
    u32 selected;
    u32 preference;
    u64 mpr_og_flag; /* Cached volatile u32* (mpr_base + 0x45EE80), 0 if unverified */
    u64 page[24];
    u64 rows[ROW_COUNT][16];
#ifdef EXT_MENU_ICONS
    u64 icon_img_data[7][4];     /* 7 persistent Menu libra::ImageData (16 B each, never destroyed) */
    u32 icon_ids[7];             /* Registered dynamic Menu ResIDs for rows[1..7][3] */
    u64 hud_icon_img_data[7][4]; /* 7 persistent LiveView/Info HUD libra::ImageData */
    u32 hud_icon_ids[7];         /* Registered dynamic HUD ResIDs for 0x18B470C */
    u64 m1_norm_img_data[7][4];  /* 7 persistent Main1 white libra::ImageData */
    u32 m1_norm_ids[7];          /* Registered dynamic Main1 white ResIDs for 0x18A5C74 / rows[1..7][8] */
    u64 m1_sel_img_data[7][4];   /* 7 persistent Main1 orange libra::ImageData */
    u32 m1_sel_ids[7];           /* Registered dynamic Main1 orange ResIDs for 0x18A5C74 / rows[1..7][9] */
    u32 icons_tried;             /* Single-attempt guard */
#endif
    u32 pcie_gen2;               /* Non-zero while AP-CP PCIe ch0 was boosted to Gen2 for 3.2K 100p */
    u32 interlock_dirty;         /* P1-10: set by ext_format_interlock, flushed outside model lock */
#ifdef EXT_MENU_ICONS
    u64 fps48_img_data[5][4];    /* 5 lazy 48p/47.95p libra::ImageData (r0, r1, r2, m1_norm, m1_sel) */
    u32 fps48_ids[5];            /* Registered dynamic ResIDs for 0x18B4D88 & Main1/Fn items 149/170 */
    u32 fps48_tried;             /* Single-attempt guard for 48p icons (zero cost unless NTSC 48p used) */
#endif
} State;

#ifdef EXT_MENU_ICONS
#define EXT_OFF_INTERLOCK_DIRTY_VAL 0x8DC
#define EXT_OFF_INTERLOCK_DIRTY_STR "0x8dc"
#else
#define EXT_OFF_INTERLOCK_DIRTY_VAL 0x4DC
#define EXT_OFF_INTERLOCK_DIRTY_STR "0x4dc"
#endif

_Static_assert(__builtin_offsetof(State, s35_og_val) == 4 &&
               __builtin_offsetof(State, selected) == 8 &&
               __builtin_offsetof(State, preference) == 12 &&
               __builtin_offsetof(State, rows) == 0xD8 &&
               __builtin_offsetof(State, interlock_dirty) == EXT_OFF_INTERLOCK_DIRTY_VAL &&
               sizeof(State) <= 0xF00,
               "State layout / BSS capacity (must stay below ext_raw_bridge @ +0xF00)");

extern State ext_state H; /* 0x8F60000 */
#ifdef RAW_PLUGIN
typedef a7m4_raw_plugin_bridge_t RawPluginBridge;
extern RawPluginBridge ext_raw_bridge H;       /* 0x8F60F00 */
#endif
extern const u64 ext_page_template[24] H, ext_row_template[48] H;
extern unsigned char ext_pages[], ext_items[], ext_parents[], ext_raw_ui[],
    ext_ui_raw[], ext_indices[], ext_inverse[] H;
extern unsigned char ext_layout0[], ext_layout1[], ext_layout2[], ext_layout3[] H;
extern unsigned char ext_image_base[] H;
extern u32 ext_format_value H;     /* 0x7FEAED0 */
extern void ext_native_fps_str_copy(void *dst, const char *src) H; /* 0x1856CFC */
extern const volatile u32 ext_hs_rate_value H, ext_s4k_rate_value H,
    ext_hd_rate_value H, ext_si4k_rate_value H;
extern const volatile u32 ext_s35_shooting_value H; /* 0x7FEC918: 0=ON, 1=AUTO, 2=OFF */
extern u32 ext_exposure_mode H;      /* 0x8002E68 */
extern u32 ext_direct_rec H;         /* 0x7FE28D8: 0=Direct Rec ON (from Photo), 1=OFF */
extern u32 ext_still_movie_switch H; /* 0x8002328: 0=Still dial, 1=Movie/S&Q dial */
extern u32 ext_video_standard H;     /* 0x8003548 */
extern u32 ext_lang_value H;       /* 0x7FF05A0 */
extern const volatile u32 ext_menu_tab_idx H;   /* 0x7FE6258 (sub_28F0EC8) */
extern const u32 ext_menu_tab_types[8] H;       /* 0x7E59878 (layout1 + 8074*4: 1=Main, 2=Shooting) */
extern u64 ext_mpr_got_slot H;     /* 0x5A58C30 (SetMovieRecParam GOT) */
extern unsigned char ext_service[] H; /* 0x7FC7C20 */

extern u64  ext_factory_init(void) H;
extern u64  ext_factory_display(void *, u32, u32 *) H;
extern void ext_insert_page(void *, const void *, const void *) H;
extern void ext_insert_item(void *, const void *, const void *) H;
extern void ext_insert_parent(void *, const void *, const void *) H;
extern void ext_insert_raw_ui(void *, const void *, const void *) H;
extern void ext_insert_ui_raw(void *, const void *, const void *) H;
extern void ext_insert_index(void *, const void *, const void *) H;
extern void ext_insert_inverse(void *, const void *, const void *) H;
extern u32  ext_native_format(void) H;        /* 0x1C34968 */
extern u32  ext_native_hs4k_rate(void) H;     /* 0x1C360E0 */
extern u32  ext_native_shd_rate(void) H;      /* 0x1C361D0 */
extern u32  ext_native_list_items(u32, u32 *, u32) H; /* 0x1C157A4 */
extern u32  ext_native_list_items_util(void *, u32, u32 *, u32) H; /* 0x1C0E52C */
extern u32  ext_native_list_count(u32) H;     /* 0x1C159E4 */
extern u32  ext_native_selected_item(u32) H;  /* 0x1C153F8 */
extern u32  ext_native_item_index_util(void *, u32) H; /* 0x1C09974 */
extern u32  ext_native_item_index(u32) H;     /* 0x1C14F8C */
extern u32  ext_native_item_at_index(u32, u32) H; /* 0x1C15704 */
extern const float *ext_wgt_local_pos(void *) H; /* 0x1715190 */
extern float ext_wgt_width(void *) H;         /* 0x1717EC0 */
extern void ext_main1_swipe(void *, u32, u32 *) H; /* 0x18A5A88 */
extern void ext_str_init(void *) H;           /* 0x18C3B34 */
extern void ext_str_draw(void *) H;           /* 0x18C4788 */
extern u32  ext_native_page_restr(void) H;    /* 0x1C83604 */
extern u32  ext_native_item_restr(void) H;    /* 0x1C8378C (format=6) */
extern u32  ext_native_shd_item_restr(void) H;/* 0x1C8371C (format=8) */
extern void ext_request(void *, u32) H;       /* 0x26D43FC */
extern void ext_request_rate(void *, u32) H;  /* 0x264E0B4 */
extern void ext_stage_hd_rate(u32) H, ext_stage_hs_rate(u32) H;
extern void ext_enqueue_movie_format(const u32 *) H; /* 0x24EF9BC */
extern void ext_enqueue_apsc(const u32 *) H;         /* 0x24F1014 */
extern void ext_notify_prop(u32) H;                  /* 0x256C714 */
extern const u32 *ext_current_menu_id_ptr(void) H;   /* 0x28F18F0 */
extern int  ext_osal_valloc_msg_wait(u32, void **, u32, u32) H; /* 0x1718130 */
extern int  ext_osal_snd_msg(u32, void *) H;                    /* 0x17169C0 */
extern int  ext_osal_free_msg(u32, void *) H;                   /* 0x1718450 */
extern void *ext_dlopen(const char *, int) H;   /* 0x1716310 */
extern void *ext_dlsym(void *, const char *) H; /* 0x17166A0 */
#ifdef RAW_PLUGIN
extern void ext_load_raw_plugin(void) H;        /* .text.ext_raw_ui (loads liba7iv_loader.so -> a7iv_loader_init) */
extern void ext_plugin_on_layout(u32 *) H;      /* .text.ext_raw_ui (dispatches on_layout + on_layout_clk) */
#endif
extern int  ext_open(const char *, int, ...) H;
extern long ext_read(int, void *, u64) H, ext_write(int, const void *, u64) H;
extern int  ext_fsync(int) H, ext_close(int) H;
extern int  ext_rename(const char *, const char *) H;
#ifdef EXT_MENU_ICONS
extern void  ext_imgdata_ctor(void *) H;                        /* 0x01715380 */
extern void  ext_imgdata_dtor(void *) H;                        /* 0x01715bc0 */
extern void  ext_create_img_param_ctor(void *, u32, u32, u32) H;/* 0x017172b0 */
extern u32   ext_resmgr_create_image(const void *, void *) H;   /* 0x01715fd0 */
extern void *ext_imgdata_sys_get(void *) H;                     /* 0x01714dd0 */
extern void *ext_gfximg_get_internal(void *) H;                 /* 0x01715510 */
extern int   ext_bmp_write_lock(void *, int, void **) H;        /* 0x01717830 */
extern void  ext_bmp_write_unlock(void *) H;                    /* 0x01716d20 */
extern u32   ext_imgdata_get_res_id(const void *) H;            /* 0x01716900 */

WIRE static void ext_lzss_dec(const uint8_t *src, uint8_t *dst, u32 out_len) {
    u32 si = 0U, di = 0U;
    while (di < out_len) {
        u32 fl = src[si++];
        for (u32 bit = 0U; bit < 8U && di < out_len; ++bit) {
            if (fl & (1U << bit)) {
                u32 b0 = src[si++];
                u32 b1 = src[si++];
                u32 d = ((b0 >> 4) << 8) | b1;
                u32 l = (b0 & 0xFU) + 3U;
                if (d == 0U || d > di) {
                    while (di < out_len) dst[di++] = 0U;
                    return;
                }
                while (l-- && di < out_len) {
                    dst[di] = dst[di - d];
                    ++di;
                }
            } else {
                dst[di++] = src[si++];
            }
        }
    }
}

AUX u32 ext_active_movie(void);

INIT static void ext_blit_4bit_rect(uint16_t *dst, u32 stride, u32 x0, u32 y0,
                                    u32 w, u32 h, const uint8_t *packed, const uint16_t *pal) {
    u32 pi = 0U;
    for (u32 y = 0U; y < h; ++y) {
        uint16_t *row = dst + (y0 + y) * stride + x0;
        for (u32 x = 0U; x < w; x += 2U) {
            u32 byte = packed[pi++];
            row[x] = pal[byte >> 4];
            row[x + 1U] = pal[byte & 0xFU];
        }
    }
}

WIRE static uint16_t *ext_create_icon_bmp(void *img, u32 w, u32 h, void **out_bmp) {
    ext_imgdata_ctor(img);
    u64 param[8]; /* CreateImageParam is 36 B (+0x00..+0x23); 64 B leaves safe headroom */
    for (u32 i = 0U; i < 8U; ++i) ((volatile u64 *)param)[i] = 0ULL;
    ext_create_img_param_ctor(param, w, h, 7U);
    if (!(ext_resmgr_create_image(param, img) & 0xFFU)) goto fail;
    void *gfx = ext_imgdata_sys_get(img);
    if (!gfx) goto fail;
    void *bmp = ext_gfximg_get_internal(gfx);
    if (!bmp) goto fail;
    void *pixels = 0;
    int lrc = ext_bmp_write_lock(bmp, -1, &pixels);
    if (lrc != 0 || !pixels) {
        if (lrc == 0) ext_bmp_write_unlock(bmp);
        goto fail;
    }
    volatile uint16_t *vdst = (volatile uint16_t *)pixels;
    for (u32 i = 0U; i < w * h; ++i) vdst[i] = 0U;
    *out_bmp = bmp;
    return (uint16_t *)pixels;
fail:
    ext_imgdata_dtor(img);
    return 0;
}

BB static const uint8_t *ext_m1_bdg_src(u32 k) {
    switch (k) {
    case 0U: return ext_m1_bdg0_lzss;
    case 1U: return ext_m1_bdg1_lzss;
    case 2U: return ext_m1_bdg2_lzss;
    case 3U: return ext_m1_bdg3_lzss;
    case 4U: return ext_m1_bdg4_lzss;
    case 5U: return ext_m1_bdg5_lzss;
    default: return ext_m1_bdg6_lzss;
    }
}

CB static u32 ext_reg_m1_one(void *img, u32 hidx, u32 k, const uint16_t *pal, uint8_t *buf) {
    void *bmp = 0;
    uint16_t *dst = ext_create_icon_bmp(img, (u32)EXT_M1_ICON_W, (u32)EXT_M1_ICON_H, &bmp);
    if (!dst) return 0U;
    ext_lzss_dec(hidx ? ext_m1_hdr1_lzss : ext_m1_hdr0_lzss,
                 buf, (u32)(EXT_M1_HDR_W * EXT_M1_HDR_H / 2));
    ext_blit_4bit_rect(dst, (u32)EXT_M1_ICON_W, (u32)(EXT_M1_XOFF + EXT_M1_HDR_X), (u32)EXT_M1_HDR_Y,
                       (u32)EXT_M1_HDR_W, (u32)EXT_M1_HDR_H, buf, pal);
    ext_lzss_dec(ext_m1_bdg_src(k), buf, (u32)(EXT_M1_BDG_W * EXT_M1_BDG_H / 2));
    ext_blit_4bit_rect(dst, (u32)EXT_M1_ICON_W, (u32)(EXT_M1_XOFF + EXT_M1_BDG_X), (u32)EXT_M1_BDG_Y,
                       (u32)EXT_M1_BDG_W, (u32)EXT_M1_BDG_H, buf, pal);
    ext_bmp_write_unlock(bmp);
    u32 rid = ext_imgdata_get_res_id(img);
    if (rid && rid != 0xFFFFFFFFU) return rid;
    ext_imgdata_dtor(img);
    return 0U;
}

/* Lazily register all 28 custom icons (7 Menu 80x40 + 7 HUD 96x32 + 14 Main1 80x60)
 * via Sony's native ResourceManager::createImage.
 * Checks per-slot IDs before creating (zero GRM handle leak on retry), destroys any
 * failed ImageData slot, publishes IDs with release semantics, and marks settled
 * (0xFF) only when ALL 28 slots succeeded. */
AUX static void ext_ensure_menu_icons(void) {
    if (__atomic_load_n(&ext_state.ready, __ATOMIC_ACQUIRE) != 1U) return;
    u32 st = __atomic_load_n(&ext_state.icons_tried, __ATOMIC_ACQUIRE);
    if (st >= 4U) return;
    u32 prev, fail;
    __asm__ volatile(
        "1: ldaxr %w0, [%2]\n"
        "   cmp   %w0, %w3\n"
        "   b.ne  2f\n"
        "   stlxr %w1, %w4, [%2]\n"
        "   cbnz  %w1, 1b\n"
        "   b     3f\n"
        "2: clrex\n"
        "3:\n"
        : "=&r"(prev), "=&r"(fail)
        : "r"(&ext_state.icons_tried), "r"(st), "r"(0x80000000U)
        : "cc", "memory");
    if (prev != st) return;
    u32 all_ok = 1U;
    uint8_t buf[864]; /* max(76*21/2=798, 54*32/2=864, 60*24/2=720) */
    for (u32 k = 0U; k < (u32)EXT_ICON_COUNT; ++k) {
        u32 hidx = ext_icon_hdr_idx[k];
        if (!__atomic_load_n(&ext_state.icon_ids[k], __ATOMIC_RELAXED)) {
            void *bmp = 0;
            void *img = ext_state.icon_img_data[k];
            uint16_t *dst = ext_create_icon_bmp(img, (u32)EXT_ICON_STRIDE, (u32)EXT_ICON_H, &bmp);
            if (dst) {
                ext_lzss_dec(ext_icon_hdrs_lzss + ext_icon_hdr_off[hidx],
                             buf, (u32)(EXT_ICON_W * EXT_ICON_HDR_H / 2));
                ext_blit_4bit_rect(dst, (u32)EXT_ICON_STRIDE, (u32)EXT_ICON_XOFF, 0U,
                                   (u32)EXT_ICON_W, (u32)EXT_ICON_HDR_H, buf, ext_icon_pal16);
                ext_lzss_dec(ext_icon_bdgs_lzss + ext_icon_bdg_off[k],
                             buf, (u32)(EXT_ICON_W * EXT_ICON_BDG_H / 2));
                ext_blit_4bit_rect(dst, (u32)EXT_ICON_STRIDE, (u32)EXT_ICON_XOFF, (u32)EXT_ICON_HDR_H,
                                   (u32)EXT_ICON_W, (u32)EXT_ICON_BDG_H, buf, ext_icon_pal16);
                ext_bmp_write_unlock(bmp);
                u32 rid = ext_imgdata_get_res_id(img);
                if (rid && rid != 0xFFFFFFFFU) {
                    __atomic_store_n(&ext_state.icon_ids[k], rid, __ATOMIC_RELEASE);
                    __atomic_store_n(&((u32 *)ext_state.rows[k + 1U])[3], rid, __ATOMIC_RELEASE);
                } else {
                    ext_imgdata_dtor(img);
                    all_ok = 0U;
                }
            } else if (st == 0U && k == 0U) {
                __atomic_store_n(&ext_state.icons_tried, 1U, __ATOMIC_RELEASE);
                return;
            } else {
                all_ok = 0U;
            }
        }
        if (!__atomic_load_n(&ext_state.hud_icon_ids[k], __ATOMIC_RELAXED)) {
            void *bmp = 0;
            void *himg = ext_state.hud_icon_img_data[k];
            uint16_t *hdst = ext_create_icon_bmp(himg, (u32)EXT_HUD_ICON_W, (u32)EXT_HUD_ICON_H, &bmp);
            if (hdst) {
                ext_lzss_dec(ext_hud_hdrs_lzss + ext_hud_hdr_off[hidx],
                             buf, (u32)(EXT_HUD_HDR_W * EXT_HUD_ICON_H / 2));
                ext_blit_4bit_rect(hdst, (u32)EXT_HUD_ICON_W, 0U, 0U,
                                   (u32)EXT_HUD_HDR_W, (u32)EXT_HUD_ICON_H, buf, ext_icon_pal16);
                ext_lzss_dec(ext_hud_bdgs_lzss + ext_hud_bdg_off[k],
                             buf, (u32)(EXT_HUD_BDG_W * EXT_HUD_ICON_H / 2));
                ext_blit_4bit_rect(hdst, (u32)EXT_HUD_ICON_W, (u32)EXT_HUD_HDR_W, 0U,
                                   (u32)EXT_HUD_BDG_W, (u32)EXT_HUD_ICON_H, buf, ext_icon_pal16);
                ext_bmp_write_unlock(bmp);
                u32 hrid = ext_imgdata_get_res_id(himg);
                if (hrid && hrid != 0xFFFFFFFFU) {
                    __atomic_store_n(&ext_state.hud_icon_ids[k], hrid, __ATOMIC_RELEASE);
                } else {
                    ext_imgdata_dtor(himg);
                    all_ok = 0U;
                }
            } else {
                all_ok = 0U;
            }
        }
        if (!__atomic_load_n(&ext_state.m1_norm_ids[k], __ATOMIC_RELAXED)) {
            u32 m1n = ext_reg_m1_one(ext_state.m1_norm_img_data[k], hidx, k, ext_icon_pal16, buf);
            if (m1n) {
                __atomic_store_n(&ext_state.m1_norm_ids[k], m1n, __ATOMIC_RELEASE);
                __atomic_store_n(&((u32 *)ext_state.rows[k + 1U])[8], m1n, __ATOMIC_RELEASE);
            } else {
                all_ok = 0U;
            }
        }
        if (!__atomic_load_n(&ext_state.m1_sel_ids[k], __ATOMIC_RELAXED)) {
            u32 m1s = ext_reg_m1_one(ext_state.m1_sel_img_data[k], hidx, k, ext_icon_pal16_orange, buf);
            if (m1s) {
                __atomic_store_n(&ext_state.m1_sel_ids[k], m1s, __ATOMIC_RELEASE);
                __atomic_store_n(&((u32 *)ext_state.rows[k + 1U])[9], m1s, __ATOMIC_RELEASE);
            } else {
                all_ok = 0U;
            }
        }
    }
    __atomic_store_n(&ext_state.icons_tried, all_ok ? 0xFFU : (st + 1U), __ATOMIC_RELEASE);
}

CB u32 ext_hud_icon_resolve(u32 native_id) {
    /* Only replace actual 96x32 XAVC HS 4K (0x020024DB) / XAVC S HD (0x020024C4) slots;
     * leave 0xFFFFFFFF (LiveView top-bar text-only mode) and other icon sizes untouched. */
    if (native_id != 0x020024DBU && native_id != 0x020024C4U) return native_id;
    u32 sel = ext_active_movie();
    if (!sel || sel > (u32)EXT_ICON_COUNT) return native_id;
    ext_ensure_menu_icons();
    u32 rid = __atomic_load_n(&ext_state.hud_icon_ids[sel - 1U], __ATOMIC_ACQUIRE);
    return rid ? rid : native_id;
}

CB u32 ext_main1_icon_resolve(u32 native_id) {
    const u32 *tbl;
    if (native_id == 0x02003A78U || native_id == 0x02003A7FU) {
        tbl = ext_state.m1_norm_ids;
    } else if (native_id == 0x02003A79U || native_id == 0x02003A80U) {
        tbl = ext_state.m1_sel_ids;
    } else if (native_id == 0x020024D5U || native_id == 0x02002A75U) {
        tbl = ext_state.icon_ids;
    } else {
        return native_id;
    }
    u32 sel = ext_active_movie();
    if (!sel || sel > (u32)EXT_ICON_COUNT) return native_id;
    ext_ensure_menu_icons();
    u32 rid = __atomic_load_n(&tbl[sel - 1U], __ATOMIC_ACQUIRE);
    return rid ? rid : native_id;
}

/* Lazily register the 5 dynamic 48p / 47.95p OSD & Main1 icons ONLY when NTSC 48p is active.
 * Zero GRM handles consumed in PAL or stock modes. */
AUX static void ext_ensure_fps48_icons(void) {
    if (__atomic_load_n(&ext_state.ready, __ATOMIC_ACQUIRE) != 1U) return;
    u32 st = __atomic_load_n(&ext_state.fps48_tried, __ATOMIC_ACQUIRE);
    if (st >= 4U) return;
    u32 prev, fail;
    __asm__ volatile(
        "1: ldaxr %w0, [%2]\n"
        "   cmp   %w0, %w3\n"
        "   b.ne  2f\n"
        "   stlxr %w1, %w4, [%2]\n"
        "   cbnz  %w1, 1b\n"
        "   b     3f\n"
        "2: clrex\n"
        "3:\n"
        : "=&r"(prev), "=&r"(fail)
        : "r"(&ext_state.fps48_tried), "r"(st), "r"(0x80000000U)
        : "cc", "memory");
    if (prev != st) return;
    __attribute__((section(".ext_48p_b_rodata")))
    static const uint8_t dims[5][6] = {
        {EXT_FPS48_R0_W, EXT_FPS48_R0_H, EXT_FPS48_R0_X, EXT_FPS48_R0_Y, EXT_FPS48_R0_CW, EXT_FPS48_R0_CH},
        {EXT_FPS48_R1_W, EXT_FPS48_R1_H, EXT_FPS48_R1_X, EXT_FPS48_R1_Y, EXT_FPS48_R1_CW, EXT_FPS48_R1_CH},
        {EXT_FPS48_R2_W, EXT_FPS48_R2_H, EXT_FPS48_R2_X, EXT_FPS48_R2_Y, EXT_FPS48_R2_CW, EXT_FPS48_R2_CH},
        {EXT_M1_ICON_W,  EXT_M1_ICON_H,  EXT_M1_XOFF + EXT_FPS48_M1_X, EXT_FPS48_M1_Y, EXT_FPS48_M1_CW, EXT_FPS48_M1_CH},
        {EXT_M1_ICON_W,  EXT_M1_ICON_H,  EXT_M1_XOFF + EXT_FPS48_M1_X, EXT_FPS48_M1_Y, EXT_FPS48_M1_CW, EXT_FPS48_M1_CH},
    };
    uint8_t buf[896];
    u32 all_ok = 1U;
    for (u32 k = 0U; k < 5U; ++k) {
        if (!__atomic_load_n(&ext_state.fps48_ids[k], __ATOMIC_RELAXED)) {
            void *bmp = 0;
            void *img = ext_state.fps48_img_data[k];
            const uint8_t *d = dims[k];
            const uint8_t *lz = (k == 0U) ? ext_fps48_r0_lzss
                              : (k == 1U) ? ext_fps48_r1_lzss
                              : (k == 2U) ? ext_fps48_r2_lzss : ext_fps48_m1_lzss;
            uint16_t *dst = ext_create_icon_bmp(img, d[0], d[1], &bmp);
            if (dst) {
                ext_lzss_dec(lz, buf, ((u32)d[4] * (u32)d[5]) >> 1);
                ext_blit_4bit_rect(dst, d[0], d[2], d[3], d[4], d[5], buf,
                                   k == 4U ? ext_icon_pal16_orange : ext_icon_pal16);
                ext_bmp_write_unlock(bmp);
                u32 rid = ext_imgdata_get_res_id(img);
                if (rid && rid != 0xFFFFFFFFU) {
                    __atomic_store_n(&ext_state.fps48_ids[k], rid, __ATOMIC_RELEASE);
                } else {
                    ext_imgdata_dtor(img);
                    all_ok = 0U;
                }
            } else {
                all_ok = 0U;
            }
        }
    }
    __atomic_store_n(&ext_state.fps48_tried, all_ok ? 0xFFU : (st + 1U), __ATOMIC_RELEASE);
}

/* 0x18B4D88 (view_movie_rec_frame_rate_draw): replace 60p/59.94p OSD bitmap ResIDs
 * (r0 40x32 0x0200293E, r1 76x32 0x020045E6, r2 30x22 0x02003520) with dynamic 48p / 47.95p. */
P48B u32 ext_hud_fps_icon_resolve(u32 native_id) {
    u32 slot;
    if (native_id == 0x0200293EU) slot = 0U;
    else if (native_id == 0x020045E6U) slot = 1U;
    else if (native_id == 0x02003520U) slot = 2U;
    else return native_id;
    u32 sel = ext_active_movie();
    if (sel < 4U || sel > 6U || (ext_video_standard & 1U)) return native_id;
    ext_ensure_fps48_icons();
    u32 rid = __atomic_load_n(&ext_state.fps48_ids[slot], __ATOMIC_ACQUIRE);
    return rid ? rid : native_id;
}
#endif

/* 0x18B4F4C/FF8/50BC/5160/51AC (view_movie_rec_frame_rate_draw text HUD):
 * replace "60"->"48", "59"->"47", "94"->"95" while NTSC 47.952p (sel==4..6) is active. */
NTSC void ext_hud_fps_text_hook(void *dst, const char *src) {
    if (src && src[0] && src[1] && !src[2]) {
        u32 sel = ext_active_movie();
        if (sel >= 4U && sel <= 6U && !(ext_video_standard & 1U)) {
            if (src[0] == '6' && src[1] == '0') src = "48";
            else if (src[0] == '5' && src[1] == '9') src = "47";
            else if (src[0] == '9' && src[1] == '4') src = "95";
        }
    }
    ext_native_fps_str_copy(dst, src);
}

/* ---------- Direct AArch64 syscalls for /dev/mem AV-CAM.BIN patching ---------- */
PROCAM static long sys6(long nr, long a0, long a1, long a2, long a3, long a4, long a5) {
    register long x8 __asm__("x8") = nr;
    register long x0 __asm__("x0") = a0;
    register long x1 __asm__("x1") = a1;
    register long x2 __asm__("x2") = a2;
    register long x3 __asm__("x3") = a3;
    register long x4 __asm__("x4") = a4;
    register long x5 __asm__("x5") = a5;
    __asm__ volatile("svc #0"
                     : "+r"(x0)
                     : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5)
                     : "memory", "cc");
    return x0;
}

PROCAM static void flush_icache_range(const unsigned char *start, u32 len) {
    uintptr_t p = (uintptr_t)start & ~(uintptr_t)63U;
    uintptr_t end = ((uintptr_t)start + len + 63U) & ~(uintptr_t)63U;
    for (uintptr_t a = p; a < end; a += 64U)
        __asm__ volatile("dc cvac, %0" :: "r"(a) : "memory");
    __asm__ volatile("dsb ish" ::: "memory");
    for (uintptr_t a = p; a < end; a += 64U)
        __asm__ volatile("ic ivau, %0" :: "r"(a) : "memory");
    __asm__ volatile("dsb ish\nisb" ::: "memory");
}

/* Idempotently apply the isolated 3.5K/4K OG + 3.2K 100p + 3:2 Proxy encoder+playback patches to AV-CAM.BIN
 * in reserved DRAM (phys 0x401000000). Fast-exits in ~5 us when already patched. */
PROCAM u32 ext_ensure_av_cam_35k(void) {
    static const char dev_mem[] = "/dev/mem";
    long fd = sys6(56, -100, (long)dev_mem, 2 /* O_RDWR */, 0, 0, 0);
    if (fd < 0) return 0;

    /* Fast path: check the decoder preset hook installed last. */
    long chk = sys6(222 /* mmap */, 0, 0x1000, 3 /* PROT_R|W */, 1 /* MAP_SHARED */, fd, AV_CAM_35K_SENTINEL_PAGE);
    if (chk < 0 && chk > -4096) {
        sys6(57, fd, 0, 0, 0, 0, 0);
        return 0;
    }
    const volatile u32 *sent = (const volatile u32 *)((const unsigned char *)chk + AV_CAM_35K_SENTINEL_OFF);
    int already = (*sent == AV_CAM_35K_SENTINEL_WORD);
    sys6(215 /* munmap */, chk, 0x1000, 0, 0, 0, 0);
    if (already) {
        sys6(57, fd, 0, 0, 0, 0, 0);
        return 1;
    }

    /* Full 12 MB mapping covering 0x000000..0xBBFFFF (all 18 patches <= 0xBACEC6) */
    const u64 map_len = 0xBC0000ULL;
    long m = sys6(222, 0, (long)map_len, 3, 1, fd, 0x401000000LL);
    if (m < 0 && m > -4096) {
        sys6(57, fd, 0, 0, 0, 0, 0);
        return 0;
    }
    unsigned char *base = (unsigned char *)m;
    u32 ok = 1;
    /* Verify ORIL header magic (+8="ORIL", +12=5) */
    if (*(const u32 *)(base + 8) != 0x4C49524FU || *(const u32 *)(base + 12) != 5U)
        ok = 0;

    /* Pass 1: every patch must match either official old bytes (FNV-1a) or already-applied new bytes */
    for (u32 i = 0; ok && i < AV_CAM_35K_PATCH_COUNT; ++i) {
        u32 off = av_cam_35k_patches[i].off;
        u32 len = av_cam_35k_patches[i].len;
        u32 doff = av_cam_35k_patches[i].data_off;
        if (off + len > map_len) { ok = 0; break; }
        u32 h = 0x811C9DC5U;
        int m_new = 1;
        for (u32 j = 0; j < len; ++j) {
            unsigned char cur = base[off + j];
            h = (h ^ (u32)cur) * 0x01000193U;
            if (cur != av_cam_35k_new[doff + j]) m_new = 0;
        }
        if (h != av_cam_35k_patches[i].old_fnv && !m_new) ok = 0;
    }

    /* Pass 2: write new bytes and flush D/I cache */
    if (ok) {
        for (u32 i = 0; i < AV_CAM_35K_PATCH_COUNT; ++i) {
            u32 off = av_cam_35k_patches[i].off;
            u32 len = av_cam_35k_patches[i].len;
            u32 doff = av_cam_35k_patches[i].data_off;
            for (u32 j = 0; j < len; ++j)
                base[off + j] = av_cam_35k_new[doff + j];
            flush_icache_range(base + off, len);
        }
    }

    sys6(215, m, (long)map_len, 0, 0, 0, 0);
    sys6(57, fd, 0, 0, 0, 0, 0);
    return ok;
}

/* Map menu=1567 -> 34 inside dlg_etc051 (0x1B37494) & dlg_set088 (0x1B510C0)
 * so dismissing any popup dialog on screen 749 returns cleanly instead of aborting. */
CB const u32 *ext_dlg_menu_id_ptr(void) {
    static const u32 file_format_menu = 34U;
    const u32 *p = ext_current_menu_id_ptr();
    return (*p == MENU) ? &file_format_menu : p;
}

/* ---------- libmpr.so +0x45EE80 (og_flag) & +0x45EE88 (ntsc_fps_flag) guarded sync ----------
 * packed: low byte = og_flag (0=off, 1=3.5K OG, 2=4K OG, 3=3.2K 100p),
 *         high byte (>>8) = ntsc_fps_flag (0=off, 1=47.952p, 2=95.904p). */
DISP u32 ext_sync_libmpr_og(u32 packed) {
    u64 flag_va = ext_state.mpr_og_flag;
    if (!flag_va) {
        u64 p = ext_mpr_got_slot;
        u64 app_base = (u64)ext_image_base;
        if (!p || p == app_base + 0x8F61ED8ULL || p == app_base + 0x1714D60ULL) {
            static const char sym[] = "_ZN3mpr16SetMovieRecParamERKNS_13movieRecParamE";
            p = (u64)ext_dlsym((void *)0, sym);
        }
        if (p < 0xF2EA0ULL) return 0U;
        u64 mpr_base = p - 0xF2EA0ULL;
        /* Verify patched enc_h hook word at +0xD2B7C AND expanded PH1.p_memsz >= 0x164A48 (covers 0x45EE88) */
        if (*(const u32 *)(mpr_base + 0xD2B7CULL) != 0x94085CCFU) return 0U;
        if (*(const u32 *)(mpr_base + 0x78ULL) != 1U) return 0U;
        if ((*(const u32 *)(mpr_base + 0x7CULL) & 2U) == 0U) return 0U;
        if (*(const u64 *)(mpr_base + 0x88ULL) != 0x2FA448ULL) return 0U;
        if (*(const u64 *)(mpr_base + 0xA0ULL) < 0x164A48ULL) return 0U;
        flag_va = mpr_base + 0x45EE80ULL;
        ext_state.mpr_og_flag = flag_va;
    }
    *(volatile u32 *)flag_va = packed & 0xFFU;
    *(volatile u32 *)(flag_va + 8ULL) = (packed >> 8) & 0xFFU;
    return 1U;
}

static inline __attribute__((always_inline)) u32 ext_og_mpr_mode(u32 sel) {
    u32 og = sel == 2U ? 1U : (sel == 6U ? 2U : (sel == 7U ? 3U : 0U));
    u32 ntsc = (sel >= 4U && sel <= 6U && !(ext_video_standard & 1U)) ? 1U : 0U;
    return og | (ntsc << 8);
}

/* ---------- Active movie profile predicate (Movie dial, non-Direct-Rec) ---------- */
BB static u32 ext_is_movie_mode(void) {
    u32 exp = ext_exposure_mode;
    return ext_still_movie_switch != 0U && ext_direct_rec != 0U &&
           exp <= 15U && (((0x83E0U >> exp) & 1U) != 0U);
}

static inline __attribute__((always_inline)) u32 ext_base_format(u32 sel) {
    if (sel == 5U) return 8U; /* Native XAVC S HD: same backend pipeline as 3.5K HD. */
    return sel == 3U ? 8U : 6U;
}

INIT static __attribute__((noinline)) u32 ext_matches(u32 sel, u32 fmt) {
    if (sel == 7U)
        return (ext_video_standard & 1U) && fmt == 6U && ext_hs_rate_value == 1U;
    return sel >= 1U && sel <= 6U && fmt == ext_base_format(sel) &&
           ((sel == 3U || sel == 5U) ? ext_hd_rate_value : ext_hs_rate_value) == (ext_video_standard & 1U);
}

/* Called only at configuration boundaries. The per-frame hooks read selected. */
INIT static u32 ext_restore_profile(u32 fmt) {
    u32 sel = ext_state.preference;
    if (!ext_matches(sel, fmt)) sel = 0U;
    u32 og = ext_og_mpr_mode(sel);
    if (og && (!ext_ensure_av_cam_35k() || !ext_sync_libmpr_og(og)))
        sel = 0U;
    if ((!og || !sel) && ext_state.mpr_og_flag) ext_sync_libmpr_og(0U);
    ext_state.selected = sel;
    return sel;
}

AUX static u32 ext_selected_active(void) {
    u32 sel = ext_state.selected;
    return ext_matches(sel, ext_format_value) ? sel : 0U;
}

AUX u32 ext_active_movie(void) {
    return ext_is_movie_mode() ? ext_selected_active() : 0U;
}

/* Lazy restore for configuration-boundary wire hooks (0x4063/0x40A2, 0x4000, 0x40A3)
 * that may execute in Movie mode before SetMovieFormat/SetMovieRecParam runs. */
WIRE u32 ext_active_movie_or_restore(void) {
    if (!ext_is_movie_mode()) return 0U;
    if (!ext_state.selected && ext_state.preference && ext_state.ready != 2U)
        ext_restore_profile(ext_format_value);
    return ext_active_movie();
}

/* ---------- Persistence (/log/ext_fmt.bin) ---------- */
WIRE void ext_load_sidecar(void) {
    /* Safety guard: migrate any legacy v147 format=5 before sequence_boot::run_i */
    if (ext_format_value == 5U) {
        ext_format_value = 6U;
        if (!ext_state.preference) ext_state.preference = 1U;
    }
    int fd = ext_open("/log/ext_fmt.bin", 0);
    if (fd >= 0) {
        u32 buf[2] = {0, 0};
        long size = ext_read(fd, buf, 5);
        ext_close(fd);
        if (size == 4) {
            u32 sel = buf[0] & 0xFFU;
            u32 s35 = (buf[0] >> 8) & 0xFFU;
            u32 hi = buf[0] >> 16;
            u32 want_hi = (0xA7U << 8) | ((sel ^ s35 ^ 0x5AU) & 0xFFU);
            if (sel < ROW_COUNT && s35 <= 2U && (hi == 0U || hi == want_hi)) {
                ext_state.preference = sel;
                ext_state.s35_og_val = s35;
            }
        }
    }
    /* Pre-patch AV-CAM.BIN at boot so 3.5K OG playback works immediately after cold boot
     * in BOTH Movie and Photo dial modes (skipping only when ext_restore_profile below will patch it). */
    u32 movie = ext_is_movie_mode();
    if (!movie || !ext_og_mpr_mode(ext_state.preference) || !ext_matches(ext_state.preference, ext_format_value))
        ext_ensure_av_cam_35k();
    ext_restore_profile(movie ? ext_format_value : 0U);
}

WIRE void ext_save_sidecar(u32 val) {
    u32 sel = val & 0xFFU;
    u32 s35 = ext_state.s35_og_val & 0xFFU;
    u32 packed = sel | (s35 << 8) | (((sel ^ s35 ^ 0x5AU) & 0xFFU) << 16) | (0xA7U << 24);
    int fd = ext_open("/log/ext_fmt.tmp", 0x241, 0600);
    if (fd < 0) return;
    int ok = ext_write(fd, &packed, 4) == 4;
    if (ok) ok = ext_fsync(fd) == 0;
    if (ext_close(fd)) ok = 0;
    if (ok && ext_rename("/log/ext_fmt.tmp", "/log/ext_fmt.bin") == 0) {
        int dfd = ext_open("/log", 0);
        if (dfd >= 0) {
            (void)ext_fsync(dfd);
            ext_close(dfd);
        }
    }
}

/* P1-10: flush deferred interlock clear outside Sony's model lock (inline ldaxr/stlxr, no libgcc). */
AUX static void ext_flush_interlock_dirty(void) {
    if (!__atomic_load_n(&ext_state.interlock_dirty, __ATOMIC_ACQUIRE)) return;
    u32 prev, fail;
    __asm__ volatile(
        "1: ldaxr %w0, [%2]\n"
        "   stlxr %w1, wzr, [%2]\n"
        "   cbnz  %w1, 1b\n"
        : "=&r"(prev), "=&r"(fail)
        : "r"(&ext_state.interlock_dirty)
        : "memory");
    if (prev != 0U && !ext_state.selected && !ext_state.preference) {
        if (ext_state.mpr_og_flag) ext_sync_libmpr_og(0U);
        ext_save_sidecar(0U);
    }
}

/* ---------- Menu callbacks ---------- */
INIT u32 ext_available(void) {
#ifdef EXT_MENU_ICONS
    ext_ensure_menu_icons();
#endif
    return 1U;
}
INIT u32 ext_always_blocked(void) { return 1U; }
WIRE u32 ext_not_restricted(void) { return 0U; }
INIT u32 ext_58k_hs_restr(void) {
    return !(ext_video_standard & 1U) || ext_native_item_restr();
}
INIT u32 ext_58k_hd_restr(void) {
    return !(ext_video_standard & 1U) || ext_native_shd_item_restr();
}
#define ext_read_rate(sel) (((sel) == 3U || (sel) == 5U) ? ext_native_shd_rate() : ext_native_hs4k_rate())
INIT u32 ext_screen_749(void) { return 749U; }
INIT void ext_stage(u32 value) { (void)value; }

CB u32 ext_get(void) {
    ext_flush_interlock_dirty();
    if (!ext_is_movie_mode()) return 0U;
    u32 fmt = ext_native_format();
    u32 sel = ext_state.selected;
    return ext_matches(sel, fmt) ? sel : 0U;
}

DISP static void ext_resync_cp(u32 force_format) {
    u32 msg[4] = {0x71U, 1U, 0U, 0U};
    ext_enqueue_apsc(msg);
    if (force_format) {
        msg[0] = 0xF3U;
        ext_enqueue_movie_format(msg);
    }
}

DISP static void ext_set_pcie_gen(u32 gen);

CONFIRM void ext_confirm(u32 item) {
    u32 n = ext_item_row(item);
    if (__atomic_load_n(&ext_state.ready, __ATOMIC_ACQUIRE) != 1U || !ext_is_movie_mode() || n == 0U || n >= ROW_COUNT) return;
    const u32 *row = (const u32 *)ext_state.rows[n];
    if (row[0] != item || row[1] != item || row[13] != n) return;
    if (n == 7U) {
        if (ext_58k_hs_restr()) return;
    } else if ((n == 3U || n == 5U) ? ext_native_shd_item_restr() : ext_native_item_restr()) return;

    u32 old_sel = ext_state.selected, old_pref = ext_state.preference;
    u32 old_fmt = ext_native_format();
    u32 old_rate = ext_read_rate(n);
    u32 target_fmt = ext_base_format(n);
    u32 og = ext_og_mpr_mode(n);
    u32 old_og = ext_og_mpr_mode(old_sel);
    if (og && (!ext_ensure_av_cam_35k() || !ext_sync_libmpr_og(old_og))) return;

    /* Direct-target transition: publish target profile n before ext_request so
     * native 0x26D43FC (which never short-circuits on old_fmt==target_fmt) emits
     * the target 0xA5..0xAC tag on its first 0x4000 / SetMovieRecParam pass
     * instead of flashing an untagged stock intermediate mode (e.g. S35 1.5x). */
    u32 sent_apsc = 0U, need_resync = 0U, changed_rate = 0U;
    void *object = ext_service;
    __atomic_store_n(&ext_state.ready, 2U, __ATOMIC_RELEASE);
    ext_state.selected = n;
    ext_state.preference = n;
    if (og != old_og && !ext_sync_libmpr_og(og)) goto rejected;

    u32 target_rate = ext_video_standard & 1U;
    for (u32 step = 0U; step < 2U; ++step) {
        if ((u32)(old_fmt == target_fmt) == step) {
            if (!old_sel && ext_read_rate(n) == target_rate) {
                ext_resync_cp(0U);
                sent_apsc = 1U;
            }
            ext_request(&object, target_fmt);
            if (ext_native_format() != target_fmt) goto rejected;
        } else if (ext_read_rate(n) != target_rate) {
            if (n == 3U || n == 5U) ext_stage_hd_rate(target_rate);
            else ext_stage_hs_rate(target_rate);
            ext_request_rate(&object, target_rate);
            if (ext_read_rate(n) != target_rate) goto rejected;
            changed_rate = 1U;
            need_resync = step;
        }
    }
    __atomic_store_n(&ext_state.ready, 1U, __ATOMIC_RELEASE);
    if ((!old_sel && !sent_apsc) || need_resync)
        ext_resync_cp(1U);
    __atomic_store_n(&ext_state.interlock_dirty, 0U, __ATOMIC_RELEASE);
    if (old_sel >= 4U || n >= 4U) {
        ext_notify_prop(1327U);
        ext_notify_prop(1335U);
    }
    ext_save_sidecar(n);
    return;

rejected:
    ext_state.selected = old_sel;
    ext_state.preference = old_pref;
    if (og != old_og) ext_sync_libmpr_og(old_og);
    if (changed_rate) {
        if (n == 3U || n == 5U) ext_stage_hd_rate(old_rate);
        else ext_stage_hs_rate(old_rate);
        ext_request_rate(&object, old_rate);
    }
    if (old_fmt != target_fmt && ext_native_format() == target_fmt)
        ext_request(&object, old_fmt);
    if (old_sel) ext_restore_profile(ext_native_format());
    if (old_sel == 7U && !ext_state.pcie_gen2) {
        ext_set_pcie_gen(2U);
        ext_state.pcie_gen2 = 1U;
    }
    __atomic_store_n(&ext_state.ready, 1U, __ATOMIC_RELEASE);
    if (old_sel || sent_apsc) ext_resync_cp(old_sel != 0U);
}

/* Pre-request 0x71 (SetAPSCMode) predicate for ext_file_format_confirm:
 * Live memdbg (20261228_152702) proved Sony's HAITA forces g_setting_super_35mm
 * (0x7FEC918) to 0 (ON) while fmt==6 50p/60p is active (even when user set AUTO),
 * and restores it to 1 (AUTO) / 2 (OFF) synchronously inside ext_request().
 * Therefore pre-0x71 MUST NOT check 0x7FEC918; emit it ONLY when exiting fmt==6
 * into stock 4K 50p/60p (fmt 6/7/9 with rate<=1) where 0x7FEC918 stays 0 so stock
 * HAITA does not emit 0x71 and CP needs 0x40A2=2 before 0x4000 (avoiding GetInfo:1891).
 * For user Super35==ON targeting HD / 4K 24p-30p, 0x7FEC918 remains 0 AFTER
 * ext_request() returns, handled cleanly by the post-request check below. */
INIT static u32 ext_need_pre_apsc(u32 old_fmt, u32 fmt) {
    if (old_fmt != 6U) return 0U;
    if (fmt == 6U) return ext_hs_rate_value <= 1U;
    if (fmt == 7U) return ext_s4k_rate_value <= 1U;
    if (fmt == 9U) return ext_si4k_rate_value <= 1U;
    return 0U;
}

/* Called when user confirms ANY stock File Format (0x1CD2F40 / 0x1B492C4 / 0x1B4BF28). */
INIT void ext_file_format_confirm(void *svc, u32 fmt) {
    u32 was_ext = ext_state.selected;
    u32 old_fmt = ext_native_format();
    if (ext_state.selected || ext_state.preference ||
        __atomic_load_n(&ext_state.interlock_dirty, __ATOMIC_ACQUIRE)) {
        ext_state.selected = 0U;
        ext_state.preference = 0U;
        __atomic_store_n(&ext_state.interlock_dirty, 0U, __ATOMIC_RELEASE);
        ext_sync_libmpr_og(0U);
        ext_save_sidecar(0U);
    }
    u32 movie = was_ext && ext_is_movie_mode();
    u32 pre_apsc = movie && ext_need_pre_apsc(old_fmt, fmt);
    if (pre_apsc)
        ext_resync_cp(0U);
    ext_request(svc, fmt);
    if (movie) {
        if (old_fmt == ext_native_format()) {
            if (!pre_apsc) {
                ext_resync_cp(1U);
            } else {
                u32 msg[4] = {0xF3U, 1U, 0U, 0U};
                ext_enqueue_movie_format(msg);
            }
        } else if (!pre_apsc && ext_s35_shooting_value == 0U) {
            ext_resync_cp(0U);
        }
    }
    if (was_ext >= 4U) {
        ext_notify_prop(1327U);
        ext_notify_prop(1335U);
    }
}

/* ---------- Screen 749 merged File Format list & Main1 tile display ---------- */
/* Only merge Extended Format into Screen 749 (menu 34) when opened from the Main
 * tab (主 -> 主1/主2, tab_type == 1), leaving 拍摄 -> 影像质量/记录 -> 文件格式
 * (tab_type == 2) and My Menu (tab_type == 0) strictly native. */
CB static u32 ext_is_main_tab_movie34(u32 menu) {
    u32 tab = ext_menu_tab_idx;
    return menu == 34U && ext_state.ready &&
           tab < 8U && ext_menu_tab_types[tab] == 1U &&
           ext_is_movie_mode();
}

CB u32 ext_list_items_merged(u32 menu, u32 *out, u32 max) {
#ifdef EXT_MENU_ICONS
    if (menu == 34U) ext_ensure_menu_icons();
#endif
    u32 n = ext_native_list_items(menu, out, max);
    if (out && ext_is_main_tab_movie34(menu)) {
        for (u32 k = 1U; k < ROW_COUNT && n < max; ++k)
            out[n++] = ext_row_item(k);
    }
    return n;
}

CB u32 ext_list_count_merged(u32 menu) {
    u32 n = ext_native_list_count(menu);
    if (ext_is_main_tab_movie34(menu))
        n += ROW_COUNT - 1U;
    return n;
}

CB u32 ext_list_selected_item(u32 menu) {
    if (ext_is_main_tab_movie34(menu)) {
        u32 sel = ext_selected_active();
        if (sel) return ext_row_item(sel);
    }
    return ext_native_selected_item(menu);
}

/* ---------- Screen 212 (scr7036_0009, Fn / Custom Key black-belt) merged File Format ---------- */
/* Strictly gated to menu=34 in Movie mode (non-Direct-Rec, ext_state.ready != 0). */
BB static u32 ext_is_bb_movie34(u32 menu) {
    if (menu != 34U || !ext_state.ready || !ext_is_movie_mode()) return 0U;
#ifdef EXT_MENU_ICONS
    ext_ensure_menu_icons();
#endif
    return 1U;
}

BB static u32 ext_bb_index_override(u32 item) {
    u32 row = ext_item_row(item);
    if (row >= 1U && row < ROW_COUNT &&
        ext_is_bb_movie34(*ext_current_menu_id_ptr()))
        return ext_native_list_count(34U) + (row - 1U);
    return ~0U;
}

CB u32 ext_bb_list_items(void *util, u32 menu, u32 *out, u32 max) {
    u32 n = ext_native_list_items_util(util, menu, out, max);
    if (out && ext_is_bb_movie34(menu)) {
        for (u32 k = 1U; k < ROW_COUNT && n < max; ++k)
            out[n++] = ext_row_item(k);
    }
    return n;
}

BB u32 ext_bb_item_index_util(void *util, u32 item) {
    u32 idx = ext_bb_index_override(item);
    return idx != ~0U ? idx : ext_native_item_index_util(util, item);
}

BB u32 ext_bb_item_index(u32 item) {
    u32 idx = ext_bb_index_override(item);
    return idx != ~0U ? idx : ext_native_item_index(item);
}

BB u32 ext_bb_selected_item(u32 menu) {
    if (ext_is_bb_movie34(menu)) {
        u32 sel = ext_selected_active();
        if (sel) return ext_row_item(sel);
    }
    return ext_native_selected_item(menu);
}

M1A u32 ext_bb_item_at_index(u32 menu, u32 idx) {
    if (ext_is_bb_movie34(menu)) {
        u32 n = ext_native_list_count(34U);
        if (idx >= n && idx - n < ROW_COUNT - 1U)
            return ext_row_item(1U + (idx - n));
    }
    return ext_native_item_at_index(menu, idx);
}

#ifndef EXT_MENU_ICONS
/* Borrow view_list_shooting_setting's timelapse-only view_string (a1+157800,
 * param=*(a1+1184)) to render active Extended Format on Main1 slot 13.
 * Strictly gated by ext_active_movie(): Photo, S&Q, Timelapse & Direct-Rec untouched. */
CB u32 ext_main1_draw_ext_tile(unsigned char *a1, const u32 *rect, u32 page, u32 slot) {
    u32 sel = ext_active_movie();
    if (!sel) return 0U;
    unsigned char *v5 = a1 + 157800U;
    unsigned char *param = *(unsigned char **)(a1 + 1184U);
    u32 box[4];
    if (a1[227160U]) {
        const float *pos = ext_wgt_local_pos(v5);
        box[0] = (u32)(int)pos[0];
        box[1] = *(const u32 *)(param + 28U);
        box[2] = (u32)(int)ext_wgt_width(v5);
        box[3] = *(const u32 *)(param + 36U);
        ext_main1_swipe(a1, slot & 0xFFU, box);
    } else {
        u32 idx = 20U * (page & 0xFFU) + (slot & 0xFFU);
        box[0] = rect[0]; box[1] = rect[1]; box[2] = rect[2]; box[3] = rect[3];
        param[44U] = 1U;
        *(u32 *)(param + 48U) = 0x0200FFF9U + sel;
        *(u64 *)(param + 56U) = 0ULL;
        *(u32 *)(param + 68U) = (*(const u32 *)(a1 + 520U) == 2U) ? 0x0207A00DU : 0x0207A01AU;
        *(u32 *)(param + 72U) = 0x0207A000U;
        *(u32 *)(param + 76U) = 0x02066026U;
        *(u32 *)(param + 80U) = 1U;
        *(u32 *)(param + 84U) = 0U;
        param[853U] = a1[568U + idx];
        *(u32 *)(param + 856U) = 1U;
        *(u32 *)(param + 860U) = 0U;
        *(u32 *)(param + 864U) = 0U;
    }
    *(u32 *)(param + 24U) = box[0];
    *(u32 *)(param + 28U) = box[1];
    *(u32 *)(param + 32U) = box[2];
    *(u32 *)(param + 36U) = box[3];
    ext_str_init(v5);
    ext_str_draw(v5);
    return 1U;
}
#endif

/* ---------- MPR / CP Wire helpers ---------- */
PROCAM void ext_prepare_format_input(u32 *req) {
    /* Preserve active 0xA5..0xAC tag across Movie->Still pre-0x3003 0x4000
     * (while selected is still non-zero before post-0x3012 SetMovieRecParam)
     * so CP stays in extended mode until 0x3003/0x3012 switches cleanly to Still LV. */
    u32 sel = ext_active_movie_or_restore();
    if (!sel && (ext_state.ready == 2U || !(sel = ext_selected_active())))
        return;
    req[1] = 4U;                                                   /* 4K size -> CP message[8]=3 */
    req[2] = 2U;                                                   /* HEVC/HS codec family */
    req[3] = (sel == 7U) ? 21U
           : ((sel >= 4U || (ext_video_standard & 1U)) ? 18U : 20U); /* PAL 100p / 50p(or NTSC 48p) / 60p */
    req[4] = 1U;
    req[5] = 0U;
    req[6] = 0x4C4C4655U;                                          /* "FULL" wire marker */
    req[7] = 0U;                                                   /* 10-bit DCE50% YC from CP */
}

/* Request AP<->CP PCIe ch0 link speed via native upm.ko worker queue
 * (k_upm_mp_pcie_set_link_speed @ 0x23630). See docs/reference/AP_ADDRESSES.md §3. */
enum { UPM_QID_PCIE_SPEED = 0x8092090CU };

DISP static void ext_set_pcie_gen(u32 gen) {
    void *msg = 0;
    if (ext_osal_valloc_msg_wait(UPM_QID_PCIE_SPEED, &msg, 4U, 1U) != 0 || !msg)
        return;
    *(u32 *)msg = gen;
    if (ext_osal_snd_msg(UPM_QID_PCIE_SPEED, msg) != 0)
        ext_osal_free_msg(UPM_QID_PCIE_SPEED, msg);
}

AUX void ext_before_set_movie_rec_param(unsigned char *rec_param) {
    ext_flush_interlock_dirty();
    u32 movie = ext_is_movie_mode();
    u32 old = ext_state.selected;
    u32 in_confirm = (ext_state.ready == 2U);
    u32 sel = in_confirm ? (movie ? ext_selected_active() : 0U)
                         : ext_restore_profile(movie ? ext_format_value : 0U);
    if (movie && sel == 7U && rec_param) {
        u32 comb = *(const u32 *)(rec_param + 0x178U);
        if (comb == 5U || comb == 7U) {
            *(u32 *)(rec_param + 0x180U) = 8U;                     /* 100.0000 fps */
            *(u32 *)(rec_param + 0x17CU) = (comb == 7U) ? 46U : 22U; /* 280M 4:2:2 / 200M 4:2:0 */
            if (rec_param[0x1A6U])
                *(u32 *)(rec_param + 0x1B0U) = 8U;                 /* Proxy 100p if enabled */
        }
        /* 3.2K 100p (716.8 MB/s) saturates PCIe Gen1 x4 (~770 MB/s ceiling);
         * boost ch0 to Gen2 (~1.54 GB/s) on 3.2K 100p SetMovieRecParam. */
        ext_set_pcie_gen(2U);
        ext_state.pcie_gen2 = 1U;
    } else if (movie && sel >= 4U && sel <= 6U && !(ext_video_standard & 1U) && rec_param) {
        /* NTSC 5.8K / 4K 3:2 47.952p: run libmpr on 50p shell (enum 5) with mpr_ntsc_fps_flag=1
         * converting all timescales/VUI/audio/NRT to exact 48000/1001. */
        *(u32 *)(rec_param + 0x180U) = 5U;
        if (rec_param[0x1A6U])
            *(u32 *)(rec_param + 0x1B0U) = 5U;
    }
    if (ext_state.pcie_gen2 && (!movie || sel != 7U)) {
        /* Live-verified (P1-13): Sony's UPM DFS shares one 4K-50p tier across
         * fmt=6 (HS 4K), fmt=7 (S 4K) & fmt=9 (S-I 4K), leaving PCIe stuck at Gen2
         * when leaving 3.2K 100p to any of them. Explicitly drop back to Gen1 for
         * fmt=6/7/9 in Movie mode; NEVER touch !movie (Photo mode is natively Gen3). */
        ext_state.pcie_gen2 = 0U;
        u32 fmt = ext_format_value;
        if (movie && (fmt == 6U || fmt == 7U || fmt == 9U))
            ext_set_pcie_gen(1U);
    }
    if (!in_confirm && old != sel && movie) ext_resync_cp(1U);
}

/* Apply APS-C S35 toggle for XAVC HS 3.5K OG (sel==2 -> 0x0823 S35 3:2 1.50x):
 * arg = 633(On->1), 634(Auto->2), 635(Off->0), or 1(custom-key toggle 1<->0). */
WIRE void ext_s35_apply(u32 arg) {
    u32 v = ext_state.s35_og_val;
    if (arg == 1U) v = (v == 1U) ? 0U : 1U;
    else if (arg - 633U <= 2U) v = (arg == 635U) ? 0U : (arg - 632U);
    else return;
    if (v != ext_state.s35_og_val) {
        ext_state.s35_og_val = v;
        ext_resync_cp(1U);
        ext_notify_prop(1450U);
        ext_save_sidecar(ext_state.preference);
    }
}

/* 3.2K 100p (sel==7, PAL) & NTSC 47.952p (sel==4..6) menu virtualization (zero UXC):
 *   sel==7: item 220 -> 280M 4:2:2, item 221 -> 200M 4:2:0, item 150 -> 100p
 *   sel==4..6 NTSC: item 149 (HS4K 60p) / item 170 (SHD 60p) -> 0x02010001 ("48p") + dynamic 48p icons */
HUDA u32 ext_k32_item_res(u32 item, u32 kind) {
    u32 sel = ext_active_movie();
    if (sel == 7U) {
        if (item == 220U)
            return kind == 0U ? 0x0200A4CFU : (kind == 1U ? 0x02003B2AU : 0x02003BDBU);
        if (item == 221U)
            return kind == 0U ? 0x0200A4C7U : (kind == 1U ? 0x02003AA6U : 0x02003AA7U);
        if (item == 150U)
            return kind == 0U ? 0x0200A1E6U : (kind == 1U ? 0x02003A6AU : 0x02003A6BU);
        return 0U;
    }
    if (sel >= 4U && sel <= 6U && !(ext_video_standard & 1U) &&
        (item == 149U || item == 170U)) {
        if (kind == 0U) return 0x02010001U;
#ifdef EXT_MENU_ICONS
        ext_ensure_fps48_icons();
        return __atomic_load_n(&ext_state.fps48_ids[kind == 1U ? 3U : 4U], __ATOMIC_ACQUIRE);
#endif
    }
    return 0U;
}

/* ---------- Assembly glue (ext_aux section) ---------- */
__asm__(".section .text.ext_aux,\"ax\"\n"
        /* 0x1C9F054: private restriction 4231..4234; P1-9 uses ext_active_movie()
         * so switch/DirectRec/format/PAL/rate checks match C hooks 100%. */
        ".global ext_restriction\n.hidden ext_restriction\next_restriction:\n"
        "uxth w0,w0\n"
#ifdef RAW_PLUGIN
        "mov w1,4231\nsub w1,w0,w1\ncbz w1,1f\n"
        "cmp w1,1\nb.eq 7f\n"
        "cmp w1,2\nb.eq 8f\n"
        "cmp w1,3\nb.eq 6f\n"
#else
        "mov w1,4232\ncmp w0,w1\nb.eq 7f\n"
        "add w1,w1,1\ncmp w0,w1\nb.eq 8f\n"
        "mov w1,4231\ncmp w0,w1\nb.eq 1f\n"
#endif
        "cmp w0,117\nb.eq .Lrestr_mov\n"
        "sub w1,w0,571\ncmp w1,2\nb.ls .Lrestr_mov\n"
        "sub w1,w0,131\ncmp w1,4\nb.hi 2f\n"
        ".Lrestr_mov:\n"
        "stp x0,x30,[sp,-16]!\n"
        "bl ext_active_movie\n"
        "mov w1,w0\n"
        "ldp x0,x30,[sp],16\n"
        "cbz w1,2f\n"
        "cmp w0,117\nb.eq 4f\n"
        "cmp w0,571\nb.hs .Lrestr_s35\n"
        "cmp w1,5\nb.eq 6f\n"
        "cmp w1,3\nb.ne 2f\n"
        "b 6f\n"
        "4: cmp w1,4\nb.eq 6f\n"
        "cmp w1,6\nb.eq 6f\n"
        "cmp w1,7\nb.eq 6f\n"
        "sub w1,w1,1\ncmp w1,1\nb.hi 2f\n"
        "6: adrp x0,ext_always_blocked\nadd x0,x0,:lo12:ext_always_blocked\nret\n"
        "7: adrp x0,ext_58k_hs_restr\nadd x0,x0,:lo12:ext_58k_hs_restr\nret\n"
        "8: adrp x0,ext_58k_hd_restr\nadd x0,x0,:lo12:ext_58k_hd_restr\nret\n"
        ".Lrestr_s35: cmp w1,2\nb.ne 2f\n"
        "adrp x0,ext_not_restricted\nadd x0,x0,:lo12:ext_not_restricted\nret\n"
        "2: b ext_native_restriction\n"
        "1: adrp x0,ext_native_item_restr\nadd x0,x0,:lo12:ext_native_item_restr\nret\n"

        /* 0x18C4C38: PIC menu title, Extended Format options & Main1 2-line tiles (clobbers only x1/x2).
         * Placed in .text.ext_ntsc (1,292 B dead slot) with 16-bit offset table for ample headroom.
         * Row 7 uses unified "XAVC HS 3.2K 1.1x" across PAL (100p) and NTSC (96p). */
        ".section .text.ext_ntsc,\"ax\"\n"
        ".global ext_set_string\n.hidden ext_set_string\next_set_string:\n"
        "mov w2,0xfff1\nmovk w2,0x0200,lsl 16\nsub w2,w1,w2\ncbz w2,1f\n"
        "cmp w2,7\nb.ls 2f\nsub w2,w2,9\ncmp w2,8\nb.hi 0f\nadd w2,w2,8\n"
        "2: adr x1,.Lstr_tbl\nldrh w2,[x1,w2,uxtw 1]\nadd x1,x1,x2\nb ext_native_set_text\n"
#ifdef RAW_PLUGIN
        "0: mov w2,0xff80\nmovk w2,0x0200,lsl 16\nsub w2,w1,w2\ncmp w2,111\nb.hi 7f\nb ext_raw_set_string\n7: b ext_native_set_id\n"
#else
        "0: b ext_native_set_id\n"
#endif
        "1: adrp x2,ext_lang_value\nldr w2,[x2,:lo12:ext_lang_value]\n"
        "cmp w2,25\nb.eq 5f\ncmp w2,24\nb.eq 6f\n"
        "adr x1,.Lext_title\nb ext_native_set_text\n"
        "5: adr x1,.Lext_title_sc\nb ext_native_set_text\n"
        "6: adr x1,.Lext_title_tc\nb ext_native_set_text\n"
        ".balign 2\n"
        ".Lstr_tbl: .hword 0,.Lext_full-.Lstr_tbl,.Lext_og-.Lstr_tbl,.Lext_fhd-.Lstr_tbl"
        ",.Lext_58k4k-.Lstr_tbl,.Lext_58khd-.Lstr_tbl,.Lext_s35og-.Lstr_tbl,.Lext_32k100-.Lstr_tbl"
        ",.Lm1_full-.Lstr_tbl,.Lm1_og-.Lstr_tbl,.Lm1_fhd-.Lstr_tbl"
        ",.Lm1_58k4k-.Lstr_tbl,.Lm1_58khd-.Lstr_tbl,.Lm1_s35og-.Lstr_tbl,.Lm1_32k100-.Lstr_tbl"
        ",.Lext_48p-.Lstr_tbl,.Lext_4795p-.Lstr_tbl\n"
        ".Lext_58k4k: .asciz \"XAVC HS 5.8K>4K 1.2x\"\n"
        ".Lext_58khd: .asciz \"XAVC S 5.8K>HD 1.2x\"\n"
        ".Lext_s35og: .asciz \"XAVC HS 4K 3:2 1.39x\"\n"
        ".Lext_32k100: .asciz \"XAVC HS 3.2K 1.1x\"\n"
        ".Lm1_58k4k: .asciz \"5.8K>4K\\n1.2x\"\n"
        ".Lm1_58khd: .asciz \"5.8K>HD\\n1.2x\"\n"
        ".Lm1_s35og: .asciz \"5K>4K\\nS35 3:2\"\n"
        ".Lm1_32k100: .asciz \"3.2K\\n1.1x\"\n"
        ".Lext_full: .asciz \"XAVC HS 3.5K>4K FF\"\n"
        ".Lext_og: .asciz \"XAVC HS 3.5K OG\"\n"
        ".Lext_fhd: .asciz \"XAVC S 3.5K>HD FF\"\n"
        ".Lm1_full: .asciz \"3.5K>4K\\nFF\"\n"
        ".Lm1_og: .asciz \"XAVC HS\\n3.5K OG\"\n"
        ".Lm1_fhd: .asciz \"3.5K>HD\\nFF\"\n"
        ".Lext_title: .byte 0xee,0x99,0xa0\n.asciz \"Extended Format\"\n"
        ".Lext_title_sc: .byte 0xee,0x99,0xa0\n.asciz \"扩展格式\"\n"
        ".Lext_title_tc: .byte 0xee,0x99,0xa0\n.asciz \"擴展格式\"\n"
        ".Lext_48p: .asciz \"48p\"\n"
        ".Lext_4795p: .asciz \"47.95p\"\n"
        ".balign 4\n"
        ".section .text.ext_aux,\"ax\"\n"

        /* 0x1C14748: main menu current-value getter; P1-9 calls ext_active_movie()
         * preserving x0/x1/x29/x30 so switch/DirectRec/format/PAL/rate match C hooks. */
        ".global ext_main_val_text\n.hidden ext_main_val_text\next_main_val_text:\n"
        "cmp w0,34\nb.ne 1f\n"
        "adrp x2,ext_state\nldr w2,[x2,:lo12:ext_state]\ncbz w2,1f\n"
        "stp x29,x30,[sp,-32]!\nstp x0,x1,[sp,16]\n"
        "bl ext_active_movie\nmov w2,w0\n"
        "ldp x0,x1,[sp,16]\nldp x29,x30,[sp],32\n"
        "cbz w2,1f\n"
        "mov w0,0x871f\nmovk w0,0x0200,lsl 16\nret\n"
        "1: stp x29,x30,[sp,-0x20]!\nb ext_native_main_val_continue\n"

        /* 0x1C15604 (ldr x0, [x20, #0x88] in menu_cancel_revert_item_impl):
         * On Fn SubBelt MENU-cancel for menu=34 (w21) while an Extended Format is active
         * in Movie mode, return x0=0 so 0x1C15608 skips sub_1CD2F18 -> ext_file_format_confirm
         * (menu_is_live_apply(34)==0, so wheel browsing never mutated native format). */
        ".global ext_bb_cancel_guard\n.hidden ext_bb_cancel_guard\next_bb_cancel_guard:\n"
        "cmp w21,34\nb.ne 1f\n"
        "adrp x0,ext_state\nldr w0,[x0,:lo12:ext_state]\ncbz w0,1f\n"
        "stp x29,x30,[sp,-16]!\nmov x29,sp\n"
        "bl ext_active_movie\n"
        "ldp x29,x30,[sp],16\n"
        "cbz w0,1f\n"
        "mov x0,xzr\nret\n"
        "1: ldr x0,[x20,0x88]\nret\n"

        /* 0x2649B78: model prop 1324 interlock when external path writes format != base_fmt(sel).
         * Skips clearing while ext_confirm is in-flight (ready==2). Sets interlock_dirty=1 (P1-10)
         * for lock-free sidecar/libmpr flush outside Sony's model lock. Clobbers only x1/x2/x3/x30. */
        ".global ext_format_interlock\n.hidden ext_format_interlock\next_format_interlock:\n"
        "str w20,[x0]\nldr w1,[x19,16]\ncmp w1,1324\nb.ne 1f\n"
        "adrp x2,ext_format_value\nadd x2,x2,:lo12:ext_format_value\n"
        "cmp x0,x2\nb.ne 1f\n"
        "adrp x3,ext_state\nadd x3,x3,:lo12:ext_state\n"
        "ldr w1,[x3]\ncmp w1,2\nb.eq 1f\n"
        "ldr w1,[x3,8]\ncbnz w1,2f\nldr w1,[x3,12]\ncbz w1,1f\n"
        "2: cmp w1,5\nb.eq 3f\ncmp w1,3\n3: mov w2,8\nmov w1,6\ncsel w1,w2,w1,eq\n"
        "cmp w20,w1\nb.eq 1f\n"
        "str xzr,[x3,8]\nmov w1,1\nstr w1,[x3," EXT_OFF_INTERLOCK_DIRTY_STR "]\n1: ret\n"

        /* 0x18B48AC: independent shooting HUD resolution label (P1-9 full Movie+rate+PAL gate).
         * Clobbers ONLY x3/x4 (preserves X2 across ADRP/ADD at 0x18B48A8..0x18B48B0 and all other regs). */
        ".section .text.ext_ntsc,\"ax\"\n"
        ".global ext_hud_text\n.hidden ext_hud_text\next_hud_text:\n"
        "mov x3,x21\n"
        "adrp x4,ext_still_movie_switch\nldr w4,[x4,:lo12:ext_still_movie_switch]\ncbz w4,9f\n"
        "adrp x4,ext_direct_rec\nldr w4,[x4,:lo12:ext_direct_rec]\ncbz w4,9f\n"
        "adrp x4,ext_exposure_mode\nldr w4,[x4,:lo12:ext_exposure_mode]\n"
        "cmp w4,15\nb.eq 5f\nsub w4,w4,5\ncmp w4,4\nb.hi 9f\n"
        "5: adrp x4,ext_state\nldr w4,[x4,:lo12:ext_state+8]\n"
        "sub w4,w4,1\ncmp w4,6\nb.hi 9f\n"
        "adrp x3,ext_video_standard\nldr w3,[x3,:lo12:ext_video_standard]\nand w3,w3,1\n"
        "cmp w4,6\nb.lo 6f\ncbz w3,3f\n"
        "6: cmp w4,2\nccmp w4,4,4,ne\nb.eq 7f\n"
        "adrp x4,ext_hs_rate_value\nldr w4,[x4,:lo12:ext_hs_rate_value]\nb 8f\n"
        "7: adrp x4,ext_hd_rate_value\nldr w4,[x4,:lo12:ext_hd_rate_value]\n"
        "8: cmp w3,w4\nb.ne 3f\n"
        "adrp x4,ext_state\nldr w4,[x4,:lo12:ext_state+8]\nsub w4,w4,1\ncmp w4,6\nb.hi 3f\n"
        "adr x3,.Lhud_tbl\nldrb w4,[x3,w4,uxtw]\n"
        "adrp x3,ext_format_value\nldr w3,[x3,:lo12:ext_format_value]\n"
        "tbnz w4,7,1f\ncmp w3,6\nb.eq 2f\nb 3f\n"
        "1: cmp w3,8\nb.ne 3f\n"
        "2: and w4,w4,0x7f\nadr x3,.Lhud_tbl\nadd x3,x3,w4,uxtw\n"
        "cmp w4,.Lhud_og-.Lhud_tbl\nb.ne .Lhud_chk_ntsc\n"
        "adrp x4,ext_state\nldr w4,[x4,:lo12:ext_state+4]\n"
        "cmp w4,1\nb.ne 9f\n"
        "adr x3,.Lhud_ogs35\nret\n"
        ".Lhud_chk_ntsc:\n"
        "adrp x4,ext_video_standard\nldr w4,[x4,:lo12:ext_video_standard]\ntbnz w4,0,9f\n"
        "adr x4,.Lhud_58uhd\ncmp x3,x4\nb.ne 4f\nadr x3,.Lhud_58uhd48\nret\n"
        "4: adr x4,.Lhud_58hd\ncmp x3,x4\nb.ne 10f\nadr x3,.Lhud_58hd48\nret\n"
        "10: adr x4,.Lhud_s35og\ncmp x3,x4\nb.ne 9f\nadr x3,.Lhud_s35og48\nret\n"
        "3: mov x3,x21\n9: ret\n"
        ".Lhud_tbl: .byte .Lhud_full-.Lhud_tbl,.Lhud_og-.Lhud_tbl,(.Lhud_fhd-.Lhud_tbl)|0x80"
        ",.Lhud_58uhd-.Lhud_tbl,(.Lhud_58hd-.Lhud_tbl)|0x80,.Lhud_s35og-.Lhud_tbl,.Lhud_32k100-.Lhud_tbl\n"
        ".Lhud_58hd: .asciz \"HD 5.8K\"\n"
        ".Lhud_58uhd: .asciz \"4K 5.8K\"\n"
        ".Lhud_58uhd48: .asciz \"5.8K 48p\"\n"
        ".Lhud_58hd48: .asciz \"HD 48p\"\n"
        ".Lhud_s35og: .asciz \"4K 3:2 S35\"\n"
        ".Lhud_s35og48: .asciz \"4K 3:2 48p\"\n"
        ".Lhud_32k100: .asciz \"3.2K 100p\"\n"
        ".Lhud_full: .asciz \"4K FULL\"\n"
        ".Lhud_og: .asciz \"3.5K OG\"\n"
        ".Lhud_ogs35: .asciz \"3.5K S35\"\n"
        ".Lhud_fhd: .asciz \"HD 3.5K\"\n"
        ".balign 4\n"
        ".section .text.ext_callbacks,\"ax\"\n"

        /* 0x317AAF8: cold-boot sidecar load + AV-CAM.BIN pre-patch. */
        ".section .text.ext_init,\"ax\"\n"
        ".global ext_boot_load\n.hidden ext_boot_load\next_boot_load:\n"
        "stp x29,x30,[sp,-16]!\nbl ext_load_sidecar\nmov x0,x19\n"
        "ldp x29,x30,[sp],16\nret\n"
        ".section .text.ext_callbacks,\"ax\"\n"

        /* 0x2221878: screen 749 presenter merged list + default focus = row 0 (widget 9). */
        ".global ext_list_populate\n.hidden ext_list_populate\next_list_populate:\n"
        "stp x29,x30,[sp,-16]!\nbl ext_list_items_merged\ncbz w0,8f\n"
        "ldr x1,[x19,0x30]\nldr w2,[x1,0x40]\ncmp w2,0x35\nb.ne 8f\n"
        "ldr x1,[x1,0x48]\nadd x1,x1,0xd,lsl 12\nmov w2,9\nstr w2,[x1,0xf38]\n"
        "8: ldp x29,x30,[sp],16\nret\n"

#ifdef EXT_MENU_ICONS
        ".section .text.ext_m1_b,\"ax\"\n"
        /* 0x18A5C74 (str w1, [x19, #0x3c] in Main1 icon tile draw): swap native File Format
         * 70x60 ResID (0x02003A78/79/7F/80) for dynamic custom Main1 white/orange ResID. */
        ".global ext_main1_icon_hook\n.hidden ext_main1_icon_hook\next_main1_icon_hook:\n"
        "stp x29,x30,[sp,-16]!\nmov x29,sp\n"
        "mov w0,w1\nbl ext_main1_icon_resolve\n"
        "str w0,[x19,0x3c]\n"
        "ldp x29,x30,[sp],16\nret\n"
#else
        ".section .text.ext_aux,\"ax\"\n"
        /* 0x18A5AFC: Main1/Main2 icon tile draw; intercept File Format (0x02003A78/3A7F)
         * when an Extended Format is active in Movie mode. */
        ".global ext_main1_icon_tile\n.hidden ext_main1_icon_tile\next_main1_icon_tile:\n"
        "and w4,w2,0xff\nmov w5,20\nand w6,w3,0xff\nmadd w4,w4,w5,w6\n"
        "add x5,x0,0x300\nldr w5,[x5,w4,uxtw 2]\n"
        "mov w6,0x3a78\nmovk w6,0x0200,lsl 16\ncmp w5,w6\nb.eq 1f\n"
        "mov w6,0x3a7f\nmovk w6,0x0200,lsl 16\ncmp w5,w6\nb.ne 2f\n"
        "1: stp x29,x30,[sp,-48]!\nstp x0,x1,[sp,16]\nstp x2,x3,[sp,32]\n"
        "bl ext_main1_draw_ext_tile\nmov w4,w0\n"
        "ldp x2,x3,[sp,32]\nldp x0,x1,[sp,16]\nldp x29,x30,[sp],48\n"
        "cbnz w4,3f\n"
        "2: stp x29,x30,[sp,-0x70]!\nb ext_native_main1_icon_continue\n"
        "3: ret\n"
#endif
        ".section .text.ext_display,\"ax\"\n"

        /* 0x222122C: screen 749 controller cursor sync & OK focused-item fallback. */
        ".global ext_ctrl_select\n.hidden ext_ctrl_select\next_ctrl_select:\n"
        "ldr x2,[x0,0x80]\ncbz x2,12f\nmov x3,x2\nldr w5,[x2,8]\n"
        "9: ldr w4,[x2,12]\ncmp w4,w1\nb.eq 11f\n"
        "ldr w4,[x2,8]\ncmp w4,w5\nb.hs 10f\nmov w5,w4\nmov x3,x2\n"
        "10: ldr x2,[x2]\ncbnz x2,9b\nmov x2,x3\n"
        "11: ldr w1,[x2,8]\nb ext_native_set_cursor\n"
        "12: ret\n"
#ifdef RAW_PLUGIN
        /* 0x183FEA4 (ap_App_InputInfraCallback): optional plugin key intercept.
         * If /log/librawrec.so registers on_key and returns non-zero, swallow key event. */
        ".global ext_key_hook\n.hidden ext_key_hook\next_key_hook:\n"
        "adrp x2,ext_raw_bridge\nldr x2,[x2,:lo12:ext_raw_bridge+8]\ncbz x2,1f\n"
        "stp x29,x30,[sp,-32]!\nstp x0,x1,[sp,16]\nblr x2\nmov w2,w0\n"
        "ldp x0,x1,[sp,16]\nldp x29,x30,[sp],32\ncbnz w2,2f\n"
        "1: stp x29,x30,[sp,-0x50]!\nb ext_native_key_continue\n"
        "2: ret\n"

        /* Dedicated --raw-plugin UI trampoline + boot loader slot (0x0272B608, 640 B zero-xref dead func).
         * Loads /log/liba7iv_loader.so if present (NEVER silently fall back to /usr/lib if /log exists
         * and fails to load), else falls back to /usr/lib/liba7iv_loader.so. Invokes a7iv_loader_init()
         * after liba7iv_loader.so's own dlopen() returns (zero .init_array nesting). */
        ".section .text.ext_raw_ui,\"ax\"\n"
        ".global ext_load_raw_plugin\n.hidden ext_load_raw_plugin\next_load_raw_plugin:\n"
        "stp x29,x30,[sp,-16]!\n"
        "adr x0,.Lloader_path_log\nmov w1,#0\nbl ext_open\n"
        "tbnz w0,#31,0f\n"
        "bl ext_close\n"
        "adr x0,.Lloader_path_log\nmov w1,#2\nbl ext_dlopen\ncbz x0,2f\nb 1f\n"
        "0: adr x0,.Lloader_path_usr\nmov w1,#2\nbl ext_dlopen\ncbz x0,2f\n"
        "1: adr x1,.Lloader_init_sym\nbl ext_dlsym\ncbz x0,2f\n"
        "mov x16,x0\n"
        "adrp x0,ext_image_base\nadd x0,x0,:lo12:ext_image_base\n"
        "adrp x1,ext_raw_bridge\nadd x1,x1,:lo12:ext_raw_bridge\n"
        "blr x16\n"
        "2: ldp x29,x30,[sp],16\nret\n"
        ".Lloader_path_log: .asciz \"/log/liba7iv_loader.so\"\n"
        ".Lloader_path_usr: .asciz \"/usr/lib/liba7iv_loader.so\"\n"
        ".Lloader_init_sym: .asciz \"a7iv_loader_init\"\n"
        ".balign 4\n"

        /* Custom Creative Look thin-base trampolines placed in .text.ext_procam (7,656 B dead slot). */
        ".section .text.ext_procam,\"ax\"\n"
        /* 0x18C4C38 plugin string tail-call for IDs [0x0200FF80..0x0200FFEF]:
         *   w2 = id - 0x0200FF80 in [0..111]; >= 80 -> RAW (+24), < 80 -> CLK (+112). */
        ".global ext_raw_set_string\n.hidden ext_raw_set_string\next_raw_set_string:\n"
        "cmp w2,80\nadrp x2,ext_raw_bridge\nb.hs 1f\n"
        "ldr x2,[x2,:lo12:ext_raw_bridge+112]\nb 2f\n"
        "1: ldr x2,[x2,:lo12:ext_raw_bridge+24]\n"
        "2: cbz x2,0f\nbr x2\n"
        "0: b ext_native_set_id\n"

        /* Dispatch both RAW (bridge+16) and CLK (bridge+104) back-screen layout hooks. */
        ".global ext_plugin_on_layout\n.hidden ext_plugin_on_layout\next_plugin_on_layout:\n"
        "stp x29,x30,[sp,-32]!\nstp x19,x20,[sp,16]\nmov x19,x0\n"
        "adrp x20,ext_raw_bridge\nadd x20,x20,:lo12:ext_raw_bridge\n"
        "ldr x1,[x20,16]\ncbz x1,1f\nmov x0,x19\nblr x1\n"
        "1: ldr x1,[x20,104]\ncbz x1,2f\nmov x0,x19\nblr x1\n"
        "2: ldp x19,x20,[sp,16]\nldp x29,x30,[sp],32\nret\n"

        /* 0x0351A738 (stock Creative Look CP IPC sender): notify plugin on bridge+120. */
        ".global ext_cl_send_ipc_hook\n.hidden ext_cl_send_ipc_hook\next_cl_send_ipc_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+120]\n"
        "cbz x16,1f\nadr x1,1f\nbr x16\n"
        "1: stp x29,x30,[sp,-0x60]!\nb ext_native_cl_send_ipc_continue\n"

        /* 0x0242F2D4 (sub_242F2D4 Fn 12-tile Subject Detection icon): pass orig in x4 -> bridge+128. */
        ".global ext_af_fn_icon_hook\n.hidden ext_af_fn_icon_hook\next_af_fn_icon_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+128]\n"
        "cbz x16,1f\nadr x4,1f\nbr x16\n"
        "1: mov w0,-1\nb ext_native_af_fn_icon_continue\n"

        /* 0x0242F454 (sub_242F454 LiveView/EVF/LCD OSD Subject Detection status icon): pass orig in x4 -> bridge+136. */
        ".global ext_af_osd_icon_hook\n.hidden ext_af_osd_icon_hook\next_af_osd_icon_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+136]\n"
        "cbz x16,1f\nadr x4,1f\nbr x16\n"
        "1: mov w0,-1\nb ext_native_af_osd_icon_continue\n"

        /* 0x02E2F0F8 (sub_2E2F0F8 Subject Detection Switch 526 checkbox read): pass orig in x1 -> bridge+144. */
        ".global ext_af_sw_get_hook\n.hidden ext_af_sw_get_hook\next_af_sw_get_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+144]\n"
        "cbz x16,1f\nadr x1,1f\nbr x16\n"
        "1: stp x29,x30,[sp,-0x30]!\nb ext_native_af_sw_get_continue\n"

        /* 0x02E35EE8 (sub_2E35EE8 Subject Detection Switch 526 checkbox save): pass orig in x2 -> bridge+152. */
        ".global ext_af_sw_set_hook\n.hidden ext_af_sw_set_hook\next_af_sw_set_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+152]\n"
        "cbz x16,1f\nadr x2,1f\nbr x16\n"
        "1: stp x29,x30,[sp,-0x90]!\nb ext_native_af_sw_set_continue\n"
        ".section .text.ext_raw_ui,\"ax\"\n"
        /* 0x01F02684 (ui_updater::notify): capture ui_updater* in x0 -> bridge+32 (clobbers x16 only). */
        ".global ext_ui_notify_hook\n.hidden ext_ui_notify_hook\next_ui_notify_hook:\n"
        "adrp x16,ext_raw_bridge\nstr x0,[x16,:lo12:ext_raw_bridge+32]\n"
        "stp x29,x30,[sp,-0x30]!\nb ext_native_ui_notify_continue\n"

        /* 0x0241CB24 (STBY/REC updater, 74 callers): pass orig continuation in x4. */
        ".global ext_rec_state_hook\n.hidden ext_rec_state_hook\next_rec_state_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+40]\n"
        "cbz x16,1f\nadr x4,1f\nbr x16\n"
        "1: mov w0,-1\nb ext_native_rec_state_continue\n"

        /* 0x0241CC30 (REC red dot updater, 50 callers): pass orig continuation in x4. */
        ".global ext_rec_dot_hook\n.hidden ext_rec_dot_hook\next_rec_dot_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+48]\n"
        "cbz x16,1f\nadr x4,1f\nbr x16\n"
        "1: mov w0,-1\nb ext_native_rec_dot_continue\n"

        /* 0x0241CCAC (0:00 timer updater, 8 callers): pass orig continuation in x4. */
        ".global ext_rec_time_hook\n.hidden ext_rec_time_hook\next_rec_time_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+56]\n"
        "cbz x16,1f\nadr x4,1f\nbr x16\n"
        "1: mov w0,-1\nb ext_native_rec_time_continue\n"

        /* 0x0218D740 (LCD view_rec_frame updater): pass orig continuation in x1. */
        ".global ext_rec_frame_lcd_hook\n.hidden ext_rec_frame_lcd_hook\next_rec_frame_lcd_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+64]\n"
        "cbz x16,1f\nadr x1,1f\nbr x16\n"
        "1: stp x29,x30,[sp,-0x30]!\nb ext_native_rec_frame_lcd_continue\n"

        /* 0x021981A8 (EVF view_rec_frame updater): pass orig continuation in x1. */
        ".global ext_rec_frame_evf_hook\n.hidden ext_rec_frame_evf_hook\next_rec_frame_evf_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+72]\n"
        "cbz x16,1f\nadr x1,1f\nbr x16\n"
        "1: stp x29,x30,[sp,-0x40]!\nb ext_native_rec_frame_evf_continue\n"

        /* 0x035AE7B4 (BL ap_Upm_Detail_PreSuspendNotify inside ap_Upm_PreSuspendNotify):
         * Synchronously notify plugin BEFORE UPM suspend / kernel Pm suspend so USB Host & SSD
         * detach cleanly (prevents xhci_resume crash/reboot on sleep wake-up & power off). */
        ".global ext_power_off_hook\n.hidden ext_power_off_hook\next_power_off_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+80]\n"
        "cbz x16,1f\n"
        "stp x29,x30,[sp,-32]!\nstp x0,x1,[sp,16]\n"
        "blr x16\n"
        "ldp x0,x1,[sp,16]\nldp x29,x30,[sp],32\n"
        "1: b ext_native_upm_pre_suspend\n"
#endif
        ".section .text.ext_callbacks,\"ax\"\n"

        /* ---------- Assembly glue (wire/S35/MPR section at PT_LOAD[0] tail) ---------- */
        ".section .text.ext_wire,\"ax\"\n"

        /* 0x359F2CC: single entry covering all 5 CP format_input callers. */
        ".global ext_format_input\n.hidden ext_format_input\next_format_input:\n"
        "stp x29,x30,[sp,-32]!\nstp x0,x1,[sp,16]\n"
        "bl ext_prepare_format_input\n"
        "ldp x0,x1,[sp,16]\nldp x29,x30,[sp],32\n"
        "stp x29,x30,[sp,-0x20]!\nb ext_native_format_wrapper_continue\n"

        /* 0x35F8DF8: write 0xA5..0xAE / 0xB0 into message[19] (FP+0x4B);
         * sel==2 (3.5K OG) emits 0xA5 (0x0823 S35 1.50x) when s35_og_val==1, else 0xA7 (0x5002 FF);
         * NTSC sel==4/5/6 emit 0xAD/0xAE/0xB0 (47.952p) instead of PAL 0xA9/0xAA/0xAB. */
        ".global ext_format_wire\n.hidden ext_format_wire\next_format_wire:\n"
        "ldr w8,[x19,4]\ncmp w8,4\nb.ne 1f\n"
        "ldr w8,[x19,0x18]\nmov w9,0x4655\nmovk w9,0x4c4c,lsl 16\ncmp w8,w9\nb.ne 1f\n"
        "adrp x8,ext_state\nadd x8,x8,:lo12:ext_state\nldp w9,w8,[x8,4]\n"
        "cmp w8,2\nb.ne 3f\ncmp w9,1\nb.ne 3f\nmov w8,0xa5\nb 2f\n"
        "3: sub w9,w8,1\ncmp w9,6\nb.hi 1f\n"
        "sub w9,w8,4\ncmp w9,2\nb.hi 4f\n"
        "adrp x9,ext_video_standard\nldr w9,[x9,:lo12:ext_video_standard]\ntbnz w9,0,4f\n"
        "cmp w8,6\nb.ne 5f\nmov w8,0xb0\nb 2f\n"
        "5: add w8,w8,0xa9\nb 2f\n"
        "4: add w8,w8,0xa5\n"
        "2: strb w8,[x29,0x4b]\n"
        "1: ldrh w0,[x29,0x3a]\nb ext_native_format_wire_continue\n"

        /* 40 B helper for ext_apsc_wire/ext_frame_size_wire: force FF during
         * cross-fmt ext_confirm in-flight (ready==2 & selected!=0 in Movie mode). */
        ".section .text.ext_m1_b,\"ax\"\n"
        ".global ext_apsc_active\n.hidden ext_apsc_active\next_apsc_active:\n"
        "adrp x1,ext_state\nadd x1,x1,:lo12:ext_state\n"
        "ldr w0,[x1]\ncmp w0,2\nb.eq 2f\nb ext_active_movie_or_restore\n"
        "2: ldr w0,[x1,8]\ncbz w0,1f\nb ext_is_movie_mode\n1: ret\n"
        ".section .text.ext_wire,\"ax\"\n"

        /* 0x35E5474: force Full Frame (w0=2) in APS-C wire while extended active
         * (including cross-fmt ext_confirm in-flight when ready==2 & selected!=0). */
        ".global ext_apsc_wire\n.hidden ext_apsc_wire\next_apsc_wire:\n"
        "stp x0,x1,[sp,-32]!\nstp x2,x30,[sp,16]\n"
        "bl ext_apsc_active\nmov w9,w0\n"
        "ldp x2,x30,[sp,16]\nldp x0,x1,[sp],32\n"
        "cbz w9,1f\nmov w0,2\n"
        "1: cmp w0,1\nb ext_native_apsc_wire_continue\n"

        /* 0x35F2DE0: force Full Frame (w0=0) in frame_size wire while extended active
         * (including cross-fmt ext_confirm in-flight when ready==2 & selected!=0). */
        ".global ext_frame_size_wire\n.hidden ext_frame_size_wire\next_frame_size_wire:\n"
        "ldr w0,[x0,8]\nstp x0,x1,[sp,-32]!\nstp x2,x30,[sp,16]\n"
        "bl ext_apsc_active\nmov w9,w0\n"
        "ldp x2,x30,[sp,16]\nldp x0,x1,[sp],32\n"
        "cbz w9,1f\nmov w0,0\n"
        "1: b ext_native_frame_size_wire_continue\n"

        /* 4 Super35 menu callbacks, custom-key toggle & OG proxy/AF-window hooks.
         * Value enum (page 0x5915F88): 0=On (sel==6 or sel==2&s35==1), 1=Auto (sel==2&s35==2), 2=Off. */
        ".section .text.ext_callbacks,\"ax\"\n"
        ".global ext_s35_value\n.hidden ext_s35_value\next_s35_value:\n"
        "str x30,[sp,-16]!\nbl ext_active_movie\nldr x30,[sp],16\n"
        "cbz w0,1f\ncmp w0,6\nb.eq 3f\ncmp w0,2\nb.ne 2f\n"
        "adrp x0,ext_state\nldr w0,[x0,:lo12:ext_state+4]\n"
        "subs w0,w0,1\nb.hs 4f\n"
        "2: mov w0,2\n4: ret\n"
        "3: mov w0,0\nret\n"
        "1: stp x29,x30,[sp,-0x30]!\nb ext_native_s35_value_continue\n"

        ".section .text.ext_wire,\"ax\"\n"
        ".global ext_s35_restr\n.hidden ext_s35_restr\next_s35_restr:\n"
        "str x30,[sp,-16]!\nbl ext_active_movie\nldr x30,[sp],16\n"
        "cbz w0,1f\ncmp w0,2\ncset w0,ne\nret\n"
        "1: stp x29,x30,[sp,-0x30]!\nb ext_native_s35_restr_continue\n"

        /* 0x1BA2D98 (master_input_eventgp_TOGGLE_screen_screengp_Enlarge_controller,
         * post-rec/lock guards): custom-key APS-C/S35 toggle for 3.5K OG (sel==2). */
        ".section .text.ext_bb,\"ax\"\n"
        ".global ext_s35_toggle\n.hidden ext_s35_toggle\next_s35_toggle:\n"
        "bl ext_active_movie\ncbz w0,1f\ncmp w0,2\nb.ne 2f\n"
        "mov w0,1\nbl ext_s35_apply\nb ext_native_s35_toggle_done\n"
        "1: mov x0,x19\nb ext_native_s35_toggle_continue\n"
        "2: b ext_native_s35_toggle_ret\n"

        ".section .text.ext_raw_ui,\"ax\"\n"
        ".global ext_s35_set\n.hidden ext_s35_set\next_s35_set:\n"
        "stp x0,x30,[sp,-16]!\nbl ext_active_movie\nmov w9,w0\nldp x0,x30,[sp],16\n"
        "cbnz w9,1f\nstp x29,x30,[sp,-0x70]!\nb ext_native_s35_set_continue\n1: ret\n"

        ".global ext_s35_action\n.hidden ext_s35_action\next_s35_action:\n"
        "stp x0,x30,[sp,-16]!\nbl ext_active_movie\nmov w9,w0\nldp x0,x30,[sp],16\n"
        "cbz w9,1f\ncmp w9,2\nb.ne 2f\nb ext_s35_apply\n"
        "1: stp x29,x30,[sp,-0x30]!\nb ext_native_s35_action_continue\n2: ret\n"

        /* 0x361E568 / 0x361E65C: before mpr::SetMovieRecParam(x0) */
        ".section .text.ext_wire,\"ax\"\n"
        ".global ext_set_movie_rec_param\n.hidden ext_set_movie_rec_param\next_set_movie_rec_param:\n"
        "stp x0,x30,[sp,-16]!\nbl ext_before_set_movie_rec_param\n"
        "ldp x0,x30,[sp],16\nb ext_native_set_movie_rec_param\n"

        /* 0x35BD1F8 (infra_vdt_set_output_pin_format_param): force rate=21 (100p) for PAL sel==7,
         * and rate=18 (50p shell for 47.952p) for NTSC sel==4..6 on pins 0x101 (Main) & 0x303 (Proxy). */
        ".section .text.ext_ntsc,\"ax\"\n"
        ".global ext_vdt_rate_hook\n.hidden ext_vdt_rate_hook\next_vdt_rate_hook:\n"
        "ldr w0,[x29,0x58]\n"
        "cmp w0,0x101\nb.eq 2f\n"
        "cmp w0,0x303\nb.ne 1f\n"
        "2: stp x1,x2,[sp,-32]!\nstp x3,x30,[sp,16]\n"
        "bl ext_active_movie_or_restore\nmov w9,w0\n"
        "ldp x3,x30,[sp,16]\nldp x1,x2,[sp],32\n"
        "cmp w9,7\nb.eq 3f\n"
        "sub w9,w9,4\ncmp w9,2\nb.hi 1f\n"
        "adrp x9,ext_video_standard\nldr w9,[x9,:lo12:ext_video_standard]\ntbnz w9,0,1f\n"
        "mov w0,18\nb ext_native_vdt_rate_continue\n"
        "3: mov w0,21\nb ext_native_vdt_rate_continue\n"
        "1: ldr w0,[x19,0xc]\nb ext_native_vdt_rate_continue\n"

        /* 0x2442310 (translator_movie_rec_frame_rate::translate, case 6 = XAVC HS 4K):
         * display 100p (rate=6 -> a2[13]=5) on LiveView HUD & Main1 tile when sel==7 (3.2K 100p). */
        ".global ext_hud_fps_hook\n.hidden ext_hud_fps_hook\next_hud_fps_hook:\n"
        "stp x1,x2,[sp,-32]!\nstp x3,x30,[sp,16]\n"
        "bl ext_active_movie\nmov w9,w0\n"
        "ldp x3,x30,[sp,16]\nldp x1,x2,[sp],32\n"
        "cmp w9,7\nb.ne 1f\n"
        "mov w0,6\nb ext_native_hud_fps_continue\n"
        "1: ldr w0,[x20,0xf8]\nb ext_native_hud_fps_continue\n"

        /* 0x1C0F12C (sub_1C0F12C, menu item visibility gate): hide redundant 50p bitrates
         * (items 222=100M 4:2:2, 223=75M 4:2:0, 224=45M 4:2:0) while 3.2K 100p (sel==7) is active. */
        ".section .text.ext_aux,\"ax\"\n"
        ".global ext_item_visible_hook\n.hidden ext_item_visible_hook\next_item_visible_hook:\n"
        "sub w3,w1,222\ncmp w3,2\nb.hi 1f\n"
        "stp x0,x1,[sp,-32]!\nstr x30,[sp,16]\n"
        "bl ext_active_movie\nldr x30,[sp,16]\n"
        "cmp w0,7\nb.eq 2f\n"
        "ldp x0,x1,[sp],32\n"
        "1: mov w3,0x15d8\nb ext_native_item_visible_continue\n"
        "2: add sp,sp,32\nmov w0,0\nret\n"

        ".section .text.ext_aux,\"ax\"\n"
        /* 0x1C10CD4 / 0x1C0DF90 (item text ResID) & 0x1C10A34 / 0x1C10B34 (Main1/Fn grid r8/r9 icon):
         * remap items 220/221/150 to native 280M 4:2:2 / 200M 4:2:0 / 100p when sel==7. */
        ".global ext_item_text_hook\n.hidden ext_item_text_hook\next_item_text_hook:\n"
        "mov w2,0\nadr x3,.Lnat_item_text\nb .Lk32_res_dispatch\n"
        ".global ext_item_text_raw_hook\n.hidden ext_item_text_raw_hook\next_item_text_raw_hook:\n"
        "mov w2,0\nadr x3,.Lnat_item_text_raw\nb .Lk32_res_dispatch\n"
        ".global ext_item_grid_r8_hook\n.hidden ext_item_grid_r8_hook\next_item_grid_r8_hook:\n"
        "mov w2,1\nadr x3,.Lnat_item_grid_r8\nb .Lk32_res_dispatch\n"
        ".global ext_item_grid_r9_hook\n.hidden ext_item_grid_r9_hook\next_item_grid_r9_hook:\n"
        "mov w2,2\nadr x3,.Lnat_item_grid_r9\n"
        ".Lk32_res_dispatch:\n"
        "sub w4,w1,220\ncmp w4,1\nb.ls .Lk32_res_hit\n"
        "sub w4,w1,149\ncmp w4,1\nb.ls .Lk32_res_hit\n"
        "cmp w1,170\nb.ne .Lk32_res_native\n"
        ".Lk32_res_hit:\n"
        "stp x0,x1,[sp,-32]!\nstp x3,x30,[sp,16]\n"
        "mov w0,w1\nmov w1,w2\nbl ext_k32_item_res\n"
        "ldp x3,x30,[sp,16]\ncbnz w0,.Lk32_res_ret\n"
        "ldp x0,x1,[sp],32\n"
        ".Lk32_res_native: br x3\n"
        ".Lk32_res_ret: add sp,sp,32\nret\n"
        ".Lnat_item_text: stp x29,x30,[sp,-0x50]!\nb ext_native_item_text_continue\n"
        ".Lnat_item_text_raw: mov w3,0x2b36\nb ext_native_item_text_raw_continue\n"
        ".Lnat_item_grid_r8: stp x29,x30,[sp,-0x50]!\nb ext_native_item_grid_r8_continue\n"
        ".Lnat_item_grid_r9: stp x29,x30,[sp,-0x50]!\nb ext_native_item_grid_r9_continue\n"

        /* 0x1C364C8 (sub_1C364A0 tail after model_lock release): normalize hidden 50p bitrates
         * (16->8 for 4:2:2; 21/26->12 for 4:2:0) while sel==7 so selected item stays on 220/221. */
        ".global ext_hs_rec_setting_get_tail\n.hidden ext_hs_rec_setting_get_tail\next_hs_rec_setting_get_tail:\n"
        "cmp w20,16\nccmp w20,21,4,ne\nccmp w20,26,4,ne\nb.ne 1f\n"
        "bl ext_active_movie\ncmp w0,7\nb.ne 1f\n"
        "cmp w20,16\nmov w0,8\nmov w1,12\ncsel w20,w0,w1,eq\n"
        "1: mov w0,w20\nb ext_native_hs_rec_setting_get_continue\n"

        /* 0x3619810 (convert2MovieMainParams unified epilogue): align remaining-time & rate-check
         * outputs: sel==7 -> *x21=8 (100p), *x20=46/22; NTSC sel==4..6 -> *x21==7(60p) -> 5(50p shell). */
        ".section .text.ext_wire,\"ax\"\n"
        ".global ext_convert_main_params_epilogue\n.hidden ext_convert_main_params_epilogue\next_convert_main_params_epilogue:\n"
        "bl ext_active_movie\ncmp w0,7\nb.eq 2f\n"
        "sub w0,w0,4\ncmp w0,2\nb.hi 1f\n"
        "adrp x1,ext_video_standard\nldr w1,[x1,:lo12:ext_video_standard]\ntbnz w1,0,1f\n"
        "cbz x21,1f\nldr w1,[x21]\ncmp w1,7\nb.ne 1f\nmov w1,5\nstr w1,[x21]\nb 1f\n"
        "2: cbz x19,1f\ncbz x20,1f\ncbz x21,1f\n"
        "ldr w1,[x21]\ncmp w1,5\nb.ne 1f\n"
        "ldr w0,[x19]\ncmp w0,5\nccmp w0,7,4,ne\nb.ne 1f\n"
        "mov w1,8\nstr w1,[x21]\n"
        "mov w2,46\nmov w3,22\ncmp w0,7\ncsel w2,w2,w3,eq\nstr w2,[x20]\n"
        "1: ldp x19,x20,[sp,0x10]\nb ext_native_convert_main_continue\n"
        ".section .text.ext_procam,\"ax\"\n"

        /* 0x35BD250: infra_vdt_set_output_pin_format_param case 3 (VDT_OUT_YC_PIN_PROXY = 0x303).
         * When 3.5K OG (sel==2) or S35 4K 3:2 (sel==6) is active:
         *   a1[4]==0 (HEVC Proxy): 1920x1080 -> 1728x1152 (3:2)
         *   a1[4]==1 (AVC Proxy):  1280x720  -> 1152x768  (3:2) */
        ".section .text.ext_raw_ui,\"ax\"\n"
        ".global ext_vdt_proxy_pin_fmt\n.hidden ext_vdt_proxy_pin_fmt\next_vdt_proxy_pin_fmt:\n"
        "bl ext_active_movie\n"
        "cmp w0,2\nccmp w0,6,#4,ne\n"
        "ldr w0,[x19,0x10]\n"
        "b.ne 2f\n"
        "cbnz w0,1f\n"
        "mov w0,1728\n"
        "strh w0,[x29,0x60]\n"
        "mov w0,1152\n"
        "b ext_native_vdt_proxy_store_h\n"
        "1: cmp w0,1\n"
        "b.ne 2f\n"
        "mov w0,1152\n"
        "strh w0,[x29,0x60]\n"
        "mov w0,768\n"
        "b ext_native_vdt_proxy_store_h\n"
        "2: b ext_native_vdt_proxy_continue\n"

        /* 0x18B7C08 (BL sub_183C8E0 in view_mp_af_window::send_to_mp_distributor):
         * During 3.5K OG (sel==2) or S35 4K 3:2 (sel==6), set s[+0x270] = 1 (CP sub_5A4152)
         * so CP cpActAfWindow::sub_128438 skips its strict 16:9 (0,38,640,404) +-5px assertion. */
        ".section .text.ext_wire,\"ax\"\n"
        ".global ext_af_window_send\n.hidden ext_af_window_send\next_af_window_send:\n"
        "stp x0,x1,[sp,-32]!\nstp x2,x30,[sp,16]\n"
        "bl ext_active_movie\nmov w9,w0\n"
        "ldp x2,x30,[sp,16]\nldp x0,x1,[sp],32\n"
        "cmp w9,2\nccmp w9,6,#4,ne\nb.ne 1f\n"
        "mov w9,1\nstr w9,[x2,0x270]\n"
        "1: b ext_native_mp_send\n"
#ifdef EXT_MENU_ICONS
        /* 0x18B470C (str w1, [x0, #0x3c] in LiveView HUD format icon draw):
         * swap native format HUD ResID for active Extended Format 96x32 dynamic icon. */
        ".global ext_hud_icon_hook\n.hidden ext_hud_icon_hook\next_hud_icon_hook:\n"
        "stp x29,x30,[sp,-32]!\nmov x29,sp\nstr x0,[sp,16]\n"
        "mov w0,w1\nbl ext_hud_icon_resolve\n"
        "ldr x1,[sp,16]\nstr w0,[x1,0x3c]\n"
        "ldp x29,x30,[sp],32\nret\n"

        /* 0x18B4D88 (str w1, [x0, #0x3c] in view_movie_rec_frame_rate_draw):
         * swap 60p/59.94p OSD bitmap ResIDs for dynamic 48p / 47.95p icons. */
        ".section .text.ext_48p_b,\"ax\"\n"
        ".global ext_hud_fps_icon_hook\n.hidden ext_hud_fps_icon_hook\next_hud_fps_icon_hook:\n"
        "stp x29,x30,[sp,-32]!\nmov x29,sp\nstr x0,[sp,16]\n"
        "mov w0,w1\nbl ext_hud_fps_icon_resolve\n"
        "ldr x1,[sp,16]\nstr w0,[x1,0x3c]\n"
        "ldp x29,x30,[sp],32\nret\n"
        ".section .text.ext_wire,\"ax\"\n"
#endif
        /* 0x227A368 (str w0, [x22, #0x30] in Main1 frame-rate text presenter):
         * swap 0x0200A8D6 (60p) -> 0x02010001 ("48p") & 0x0204E85B (59.94p) -> 0x02010002 ("47.95p")
         * while NTSC 47.952p (sel==4..6) is active. */
        ".section .text.ext_raw_ui,\"ax\"\n"
        ".global ext_m1_fps_text_hook\n.hidden ext_m1_fps_text_hook\next_m1_fps_text_hook:\n"
        "mov w1,0xa8d6\nmovk w1,0x0200,lsl 16\ncmp w0,w1\nb.eq 1f\n"
        "mov w1,0xe85b\nmovk w1,0x0204,lsl 16\ncmp w0,w1\nb.ne 9f\n"
        "1: stp x0,x30,[sp,-16]!\nbl ext_active_movie\nmov w1,w0\nldp x0,x30,[sp],16\n"
        "sub w1,w1,4\ncmp w1,2\nb.hi 9f\n"
        "adrp x1,ext_video_standard\nldr w1,[x1,:lo12:ext_video_standard]\ntbnz w1,0,9f\n"
        "mov w1,0xa8d6\nmovk w1,0x0200,lsl 16\ncmp w0,w1\n"
        "mov w0,1\nmov w1,2\ncsel w0,w0,w1,eq\nmovk w0,0x0201,lsl 16\n"
        "9: str w0,[x22,0x30]\nret\n"
        ".section .text.ext_wire,\"ax\"\n"
#ifdef RAW_PLUGIN
        /* 0x1C4C894 / 0x1C4C7B4 / 0x1C4C204: grey-out interlock on stock USB rows
         * (USB Connection Mode 1113, USB LUN Setting 1120, USB Power Supply 1121)
         * whenever ext_raw_bridge.usb_ssd_locked (+88) != 0. */
        ".global ext_usb_restr_1113\n.hidden ext_usb_restr_1113\next_usb_restr_1113:\n"
        "adrp x16,ext_raw_bridge\nldr w16,[x16,:lo12:ext_raw_bridge+88]\n"
        "cbnz w16,.Lusb_restr_locked\n"
        "stp x29,x30,[sp,-0x30]!\nb ext_native_usb_1113_continue\n"

        ".global ext_usb_restr_1120\n.hidden ext_usb_restr_1120\next_usb_restr_1120:\n"
        "adrp x16,ext_raw_bridge\nldr w16,[x16,:lo12:ext_raw_bridge+88]\n"
        "cbnz w16,.Lusb_restr_locked\n"
        "stp x29,x30,[sp,-0x30]!\nb ext_native_usb_1120_continue\n"

        ".global ext_usb_restr_1121\n.hidden ext_usb_restr_1121\next_usb_restr_1121:\n"
        "adrp x16,ext_raw_bridge\nldr w16,[x16,:lo12:ext_raw_bridge+88]\n"
        "cbnz w16,.Lusb_restr_locked\n"
        "stp x29,x30,[sp,-0x30]!\nb ext_native_usb_1121_continue\n"
        ".Lusb_restr_locked: mov w0,1\nret\n"

        /* 0x1C0EC78 (sub_1C0EBC4): silent non-clickable / custom leaf caution bypass.
         * x1 = clicked leaf pointer; if on_leaf_caution(x1) != 0, branch to epilogue 0x1C0EC2C. */
        ".global ext_leaf_caution_hook\n.hidden ext_leaf_caution_hook\next_leaf_caution_hook:\n"
        "adrp x16,ext_raw_bridge\nldr x16,[x16,:lo12:ext_raw_bridge+96]\n"
        "cbz x16,1f\n"
        "stp x1,x30,[sp,-16]!\nmov x0,x1\nblr x16\nldp x1,x30,[sp],16\n"
        "cbnz w0,2f\n"
        "1: ldr x0,[x1,0x80]\nb ext_native_leaf_caution_continue\n"
        "2: b ext_native_leaf_caution_epilogue\n"
#endif
        ".previous\n");

/* ---------- Boot-time 7-map registration ---------- */
INIT u64 ext_init(void) {
    u64 result = ext_factory_init();
    if (ext_state.ready) return result;
    volatile u64 page[2], rows[2 * ROW_COUNT];
    for (u32 i = 0; i < 24; ++i) ext_state.page[i] = ext_page_template[i];
    for (u32 n = 0; n < ROW_COUNT; ++n) {
        const u64 *tpl = (n == 3U || n == 5U) ? (ext_row_template + 32) : ext_row_template;
        for (u32 i = 0; i < 16; ++i) ext_state.rows[n][i] = tpl[i];
        u32 *r = (u32 *)ext_state.rows[n];
        u32 item = ext_row_item(n);
        r[0] = r[1] = item;
        r[2] = n ? (0x0200FFF1U + n) : ARROW_ID;
        r[13] = n;
        r[16] = 0x3B98U;
        for (u32 i = 68; i < 108; i += 2)
            *(uint16_t *)((unsigned char *)r + i) = n ? 1U : 0U;
        *(uint16_t *)((unsigned char *)r + 116) = (n == 3U || n == 5U) ? 106U : (n == 7U ? 4232U : 4231U);
        rows[2 * n] = item;
        rows[2 * n + 1] = (u64)r;
    }
    u32 *p = (u32 *)ext_state.page;
    p[0] = 0x0200FFF1U;
    p[6] = 0x02FF0004U; p[7] = 0x02FF0005U;
    p[21] = ROW_COUNT;
    ext_state.page[11] = (u64)ext_state.rows;
    ext_state.page[14] = (u64)ext_available;
    ext_state.page[15] = (u64)ext_get;
    ext_state.page[16] = (u64)ext_stage;
    ext_state.page[17] = (u64)ext_confirm;
    ((unsigned char *)p)[144] = 0;
    ext_state.page[19] = (u64)ext_screen_749;
    ext_state.page[20] = 0;
    ext_state.page[21] = (u64)ext_native_page_restr;
    ext_state.page[22] = 0;
    page[0] = RAW_PAGE; page[1] = (u64)ext_state.page;
    u32 parents[2 * ROW_COUNT], indices[2 * ROW_COUNT];
    for (u32 n = 0; n < ROW_COUNT; ++n) {
        u32 item = ext_row_item(n);
        parents[2*n] = indices[2*n] = indices[2*n+1] = item;
        parents[2*n+1] = MENU;
    }
    u32 forward[] = {RAW_PAGE, MENU}, reverse[] = {MENU, RAW_PAGE};
    ext_insert_page(ext_pages, (const void *)page, (const void *)(page + 2));
    ext_insert_item(ext_items, (const void *)rows, (const void *)(rows + 2 * ROW_COUNT));
    ext_insert_parent(ext_parents, parents, parents + 2 * ROW_COUNT);
    ext_insert_raw_ui(ext_raw_ui, forward, forward + 2);
    ext_insert_ui_raw(ext_ui_raw, reverse, reverse + 2);
    ext_insert_index(ext_indices, indices, indices + 2 * ROW_COUNT);
    ext_insert_inverse(ext_inverse, indices, indices + 2 * ROW_COUNT);
    __atomic_store_n(&ext_state.ready, 1U, __ATOMIC_RELEASE);
#ifdef RAW_PLUGIN
    ext_load_raw_plugin();
#endif
    return result;
}

/* ---------- 4-buffer back-screen layout publication ---------- */
DISP static void insert_layout(u32 *d) {
    if (d[1] > 8) return;
    u32 *target = 0, at = 0;
    for (u32 t = 0; t < d[1]; ++t) {
        u32 *tab = d + 2 + 1009 * t;
        if (tab[0] > 16) return;
        for (u32 g = 0; g < tab[0]; ++g) {
            u32 *group = tab + 1 + 63 * g;
            if (group[2] > 30) return;
            for (u32 i = 0; i < group[2]; ++i) {
                u32 id = group[3 + 2 * i];
                if (id == MENU) return;
                if (d[8074 + t] == 2 && group[1] == 0 && id == 34) {
                    if (target) return;
                    target = group; at = i + 1;
                }
            }
        }
    }
    if (!target || target[2] == 30) return;
    for (u32 i = target[2]; i > at; --i) {
        target[3 + 2 * i] = target[1 + 2 * i];
        target[4 + 2 * i] = target[2 + 2 * i];
    }
    target[3 + 2 * at] = MENU;
    ++target[2];
    u32 page = 0;
    for (u32 t = 0; t < d[1]; ++t) {
        u32 *tab = d + 2 + 1009 * t;
        for (u32 g = 0; g < tab[0]; ++g) {
            u32 *group = tab + 1 + 63 * g;
            for (u32 i = 0; i < group[2]; ++i) {
                if (i % 7 == 0) ++page;
                group[4 + 2 * i] = page;
            }
        }
    }
    d[0] = page;
}

DISP u64 ext_display(void *util, u32 type, u32 *out) {
    u64 result = ext_factory_display(util, type, out);
    if (!type && ext_state.ready &&
        ((void *)out == ext_layout0 || (void *)out == ext_layout1 ||
         (void *)out == ext_layout2 || (void *)out == ext_layout3)) {
#ifdef EXT_MENU_ICONS
        ext_ensure_menu_icons();
#endif
        if (ext_is_movie_mode()) insert_layout(out);
#ifdef RAW_PLUGIN
        ext_plugin_on_layout(out);
#endif
    }
    return result;
}
