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

#pragma GCC visibility push(hidden)
typedef uint32_t u32;
typedef uint64_t u64;
#define H __attribute__((visibility("hidden")))
#define INIT __attribute__((section(".text.ext_init"), noinline))
#define DISP __attribute__((section(".text.ext_display"), noinline))
#define CB   __attribute__((section(".text.ext_callbacks"), noinline))
#define WIRE __attribute__((section(".text.ext_wire"), noinline))
#define BB   __attribute__((section(".text.ext_bb"), noinline))
#define CONFIRM INIT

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
    ROW_COUNT = 7,
    ARROW_ID  = 0x0200871FU,
};

typedef struct {
    u32 ready;
    u32 s35_og_val; /* 3.5K OG APS-C S35 toggle: 0=Off(FF,UI=2), 1=On(0x0823,UI=0), 2=Auto(FF,UI=1) */
    u32 selected;
    u32 preference;
    u64 mpr_og_flag; /* Cached volatile u32* (mpr_base + 0x45EE80), 0 if unverified */
    u64 page[24];
    u64 rows[ROW_COUNT][16];
} State;

_Static_assert(__builtin_offsetof(State, s35_og_val) == 4 &&
               __builtin_offsetof(State, selected) == 8 &&
               __builtin_offsetof(State, preference) == 12 &&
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
extern const volatile u32 ext_hs_rate_value H, ext_hd_rate_value H;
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
extern void *ext_dlopen(const char *, int) H;   /* 0x1716310 */
extern void *ext_dlsym(void *, const char *) H; /* 0x17166A0 */
#ifdef RAW_PLUGIN
extern void ext_load_raw_plugin(void) H;        /* .text.ext_raw_ui */
#endif
extern int  ext_open(const char *, int, ...) H;
extern long ext_read(int, void *, u64) H, ext_write(int, const void *, u64) H;
extern int  ext_fsync(int) H, ext_close(int) H;
extern int  ext_rename(const char *, const char *) H;

/* ---------- Direct AArch64 syscalls for /dev/mem AV-CAM.BIN patching ---------- */
WIRE static long sys6(long nr, long a0, long a1, long a2, long a3, long a4, long a5) {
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

WIRE static void flush_icache_range(const unsigned char *start, u32 len) {
    uintptr_t p = (uintptr_t)start & ~(uintptr_t)63U;
    uintptr_t end = ((uintptr_t)start + len + 63U) & ~(uintptr_t)63U;
    for (uintptr_t a = p; a < end; a += 64U)
        __asm__ volatile("dc cvac, %0" :: "r"(a) : "memory");
    __asm__ volatile("dsb ish" ::: "memory");
    for (uintptr_t a = p; a < end; a += 64U)
        __asm__ volatile("ic ivau, %0" :: "r"(a) : "memory");
    __asm__ volatile("dsb ish\nisb" ::: "memory");
}

/* Idempotently apply the isolated 3.5K OG + 3:2 Proxy encoder+playback patches to AV-CAM.BIN
 * in reserved DRAM (phys 0x401000000). Fast-exits in ~5 us when already patched. */
WIRE u32 ext_ensure_av_cam_35k(void) {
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

/* ---------- libmpr.so +0x45EE80 guarded synchronization ----------
 * mode: 0=off, 1=3.5K OG (3456x2304), 2=4K OG (3840x2560). */
DISP u32 ext_sync_libmpr_og(u32 mode) {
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
        /* Verify BOTH S35-4K-OG patched enc_h hook word at +0xD2B7C AND expanded PH1.p_memsz at +0xA0 */
        if (*(const u32 *)(mpr_base + 0xD2B7CULL) != 0x94085CC9U) return 0U;
        if (*(const u32 *)(mpr_base + 0x78ULL) != 1U) return 0U;
        if ((*(const u32 *)(mpr_base + 0x7CULL) & 2U) == 0U) return 0U;
        if (*(const u64 *)(mpr_base + 0x88ULL) != 0x2FA448ULL) return 0U;
        if (*(const u64 *)(mpr_base + 0xA0ULL) < 0x164A40ULL) return 0U;
        flag_va = mpr_base + 0x45EE80ULL;
        ext_state.mpr_og_flag = flag_va;
    }
    *(volatile u32 *)flag_va = mode;
    return 1U;
}

static inline __attribute__((always_inline)) u32 ext_og_mpr_mode(u32 sel) {
    return sel == 2U ? 1U : (sel == 6U ? 2U : 0U);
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
    if (sel >= 4U && sel <= 6U)
        return (ext_video_standard & 1U) && fmt == ext_base_format(sel) &&
               (sel == 5U ? ext_hd_rate_value : ext_hs_rate_value) == 1U;
    return sel >= 1U && sel <= 3U && fmt == ext_base_format(sel) &&
           (sel == 3U ? ext_hd_rate_value : ext_hs_rate_value) == (ext_video_standard & 1U);
}

/* Called only at configuration boundaries. The per-frame hooks read selected. */
INIT static u32 ext_restore_profile(u32 fmt) {
    u32 sel = ext_state.preference;
    if (!ext_matches(sel, fmt)) sel = 0U;
    u32 og = ext_og_mpr_mode(sel);
    if (og && (!ext_ensure_av_cam_35k() || !ext_sync_libmpr_og(og)))
        sel = 0U;
    if (!og && ext_state.mpr_og_flag) ext_sync_libmpr_og(0U);
    ext_state.selected = sel;
    return sel;
}

WIRE static u32 ext_selected_active(void) {
    u32 sel = ext_state.selected;
    return ext_matches(sel, ext_format_value) ? sel : 0U;
}

WIRE u32 ext_active_movie(void) {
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
INIT void ext_load_sidecar(void) {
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
            u32 s35 = buf[0] >> 8;
            if (sel < ROW_COUNT && s35 <= 2U) {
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

INIT void ext_save_sidecar(u32 val) {
    u32 packed = (val & 0xFFU) | ((ext_state.s35_og_val & 0xFFU) << 8);
    int fd = ext_open("/log/ext_fmt.tmp", 0x241, 0600);
    if (fd < 0) return;
    int ok = ext_write(fd, &packed, 4) == 4;
    if (ok) ok = ext_fsync(fd) == 0;
    if (ext_close(fd)) ok = 0;
    if (ok) ext_rename("/log/ext_fmt.tmp", "/log/ext_fmt.bin");
}

/* ---------- Menu callbacks ---------- */
INIT u32 ext_available(void) { return 1U; }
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

CONFIRM void ext_confirm(u32 item) {
    u32 n = item - ITEM_OFF;
    if (ext_state.ready != 1U || !ext_is_movie_mode() || n == 0U || n >= ROW_COUNT) return;
    const u32 *row = (const u32 *)ext_state.rows[n];
    if (row[0] != item || row[1] != item || row[13] != n) return;
    if (n >= 4U) {
        if (n == 5U ? ext_58k_hd_restr() : ext_58k_hs_restr()) return;
    } else
    if (n == 3U ? ext_native_shd_item_restr() : ext_native_item_restr()) return;

    u32 old_sel = ext_state.selected, old_pref = ext_state.preference;
    u32 old_fmt = ext_native_format();
    u32 target_fmt = ext_base_format(n);
    u32 og = ext_og_mpr_mode(n);
    if (og && (!ext_ensure_av_cam_35k() || !ext_sync_libmpr_og(ext_og_mpr_mode(old_sel)))) return;
    ext_state.ready = 2U;
    ext_state.selected = 0U;
    ext_sync_libmpr_og(0U);

    void *object = ext_service;
    ext_request(&object, target_fmt);
    if (ext_native_format() != target_fmt) goto rejected;
    /* Ensure 60p (NTSC=0) / 50p (PAL=1) for extended profiles */
    u32 target_rate = ext_video_standard & 1U;
    u32 old_rate = ext_read_rate(n);
    if (old_rate != target_rate) {
        if (n == 3U || n == 5U) ext_stage_hd_rate(target_rate);
        else ext_stage_hs_rate(target_rate);
        ext_request_rate(&object, target_rate);
    }
    u32 cur_rate = ext_read_rate(n);
    if (cur_rate != target_rate || (og && !ext_sync_libmpr_og(og))) goto rejected;
    ext_state.selected = ext_state.preference = n;
    ext_state.ready = 1U;
    ext_resync_cp(1U);
    ext_save_sidecar(n);
    return;

rejected:
    if (old_fmt != target_fmt && ext_native_format() == target_fmt)
        ext_request(&object, old_fmt);
    ext_state.preference = old_pref;
    if (old_sel) ext_restore_profile(ext_native_format());
    ext_state.ready = 1U;
    if (old_sel) ext_resync_cp(1U);
}

/* Called when user confirms ANY stock File Format (including XAVC HS 4K = 6 or XAVC S HD = 8). */
INIT void ext_file_format_confirm(void *svc, u32 fmt) {
    u32 was_ext = ext_state.selected;
    u32 old_fmt = ext_native_format();
    if (ext_state.selected || ext_state.preference) {
        ext_state.selected = 0U;
        ext_state.preference = 0U;
        ext_sync_libmpr_og(0U);
        ext_save_sidecar(0U);
    }
    ext_request(svc, fmt);
    if (was_ext && old_fmt == fmt && ext_is_movie_mode())
        ext_resync_cp(1U);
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
    u32 n = ext_native_list_items(menu, out, max);
    if (out && ext_is_main_tab_movie34(menu)) {
        for (u32 k = 1U; k < ROW_COUNT && n < max; ++k)
            out[n++] = ITEM_OFF + k;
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
        if (sel) return ITEM_OFF + sel;
    }
    return ext_native_selected_item(menu);
}

/* ---------- Screen 212 (scr7036_0009, Fn / Custom Key black-belt) merged File Format ---------- */
/* Strictly gated to menu=34 in Movie mode (non-Direct-Rec, ext_state.ready != 0). */
BB static u32 ext_is_bb_movie34(u32 menu) {
    return menu == 34U && ext_state.ready && ext_is_movie_mode();
}

BB static u32 ext_bb_index_override(u32 item) {
    if (item >= ITEM_FULL && item < ITEM_OFF + ROW_COUNT &&
        ext_is_bb_movie34(*ext_current_menu_id_ptr()))
        return ext_native_list_count(34U) + (item - ITEM_FULL);
    return ~0U;
}

BB u32 ext_bb_list_items(void *util, u32 menu, u32 *out, u32 max) {
    u32 n = ext_native_list_items_util(util, menu, out, max);
    if (out && ext_is_bb_movie34(menu)) {
        for (u32 k = 1U; k < ROW_COUNT && n < max; ++k)
            out[n++] = ITEM_OFF + k;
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
        if (sel) return ITEM_OFF + sel;
    }
    return ext_native_selected_item(menu);
}

BB u32 ext_bb_item_at_index(u32 menu, u32 idx) {
    if (ext_is_bb_movie34(menu)) {
        u32 n = ext_native_list_count(34U);
        if (idx >= n && idx - n < ROW_COUNT - 1U)
            return ITEM_FULL + (idx - n);
    }
    return ext_native_item_at_index(menu, idx);
}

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

/* ---------- MPR / CP Wire helpers ---------- */
WIRE void ext_prepare_format_input(u32 *req) {
    /* Preserve active 0xA6/A7/A8 tag across Movie->Still pre-0x3003 0x4000
     * (while selected is still non-zero before post-0x3012 SetMovieRecParam)
     * so CP stays in 0x5002 until 0x3003/0x3012 switches cleanly to Still LV. */
    if (!ext_active_movie_or_restore() &&
        (ext_state.ready == 2U || !ext_selected_active()))
        return;
    req[1] = 4U;                                    /* 4K size -> CP message[8]=3 */
    req[2] = 2U;                                    /* HEVC/HS codec family */
    req[3] = (ext_video_standard & 1U) ? 18U : 20U; /* 50p / 60p selector */
    req[4] = 1U;
    req[5] = 0U;
    req[6] = 0x4C4C4655U;                           /* "FULL" wire marker */
    req[7] = 0U;                                    /* 10-bit DCE50% YC from CP */
}

WIRE void ext_before_set_movie_rec_param(unsigned char *rec_param) {
    (void)rec_param;
    if (ext_state.ready == 2U) return;
    u32 movie = ext_is_movie_mode();
    u32 old = ext_state.selected;
    u32 sel = ext_restore_profile(movie ? ext_format_value : 0U);
    if (old != sel && movie) ext_resync_cp(1U);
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

/* ---------- Assembly glue (callbacks section) ---------- */
__asm__(".section .text.ext_callbacks,\"ax\"\n"
        /* 0x1C9F054: private restriction 4231 -> XAVC HS 4K item restriction;
         * block HS4K 24p (idx=117) while 4K Full/3.5K OG active in Movie mode;
         * block XAVC S HD non-60p/50p (idx=131..135: 30p/25p/24p/120p/100p)
         * while XAVC S 3.5K HD (selected==3) active in Movie mode. */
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
        ".Lrestr_mov: adrp x1,ext_exposure_mode\nldr w1,[x1,:lo12:ext_exposure_mode]\n"
        "cmp w1,15\nb.eq 5f\nsub w1,w1,5\ncmp w1,4\nb.hi 2f\n"
        "5: adrp x1,ext_state\nldr w1,[x1,:lo12:ext_state+8]\n"
        "cmp w0,117\nb.eq 4f\n"
        "cmp w0,571\nb.hs .Lrestr_s35\n"
        "cmp w1,5\nb.eq 6f\n"
        "cmp w1,3\nb.ne 2f\n"
        "b 6f\n"
        "4: cmp w1,4\nb.eq 6f\n"
        "cmp w1,6\nb.eq 6f\n"
        "sub w1,w1,1\ncmp w1,1\nb.hi 2f\n"
        "6: adrp x0,ext_always_blocked\nadd x0,x0,:lo12:ext_always_blocked\nret\n"
        "7: adrp x0,ext_58k_hs_restr\nadd x0,x0,:lo12:ext_58k_hs_restr\nret\n"
        "8: adrp x0,ext_58k_hd_restr\nadd x0,x0,:lo12:ext_58k_hd_restr\nret\n"
        ".Lrestr_s35: cmp w1,2\nb.ne 2f\n"
        "adrp x0,ext_not_restricted\nadd x0,x0,:lo12:ext_not_restricted\nret\n"
        "2: b ext_native_restriction\n"
        "1: adrp x0,ext_native_item_restr\nadd x0,x0,:lo12:ext_native_item_restr\nret\n"

        /* 0x18C4C38: PIC menu title, Extended Format options & Main1 2-line tiles (clobbers only x1/x2). */
        ".section .text.ext_callbacks,\"ax\"\n"
        ".global ext_set_string\n.hidden ext_set_string\next_set_string:\n"
        "mov w2,0xfff1\nmovk w2,0x0200,lsl 16\nsub w2,w1,w2\ncbz w2,1f\n"
        "cmp w2,6\nb.ls 3f\nsub w2,w2,9\ncmp w2,5\nb.hi 0f\nadd w2,w2,7\n"
        "3: adr x1,.Lstr_tbl\nldrb w2,[x1,x2]\nadd x1,x1,x2\nb ext_native_set_text\n"
#ifdef RAW_PLUGIN
        "0: mov w2,0xffd0\nmovk w2,0x0200,lsl 16\nsub w2,w1,w2\ncmp w2,31\nb.hi 7f\nb ext_raw_set_string\n7: b ext_native_set_id\n"
#else
        "0: b ext_native_set_id\n"
#endif
        "1: adrp x2,ext_lang_value\nldr w2,[x2,:lo12:ext_lang_value]\n"
        "cmp w2,25\nb.eq 5f\ncmp w2,24\nb.eq 6f\n"
        "adr x1,.Lext_title\nb ext_native_set_text\n"
        "5: adr x1,.Lext_title_sc\nb ext_native_set_text\n"
        "6: adr x1,.Lext_title_tc\nb ext_native_set_text\n"
        ".Lstr_tbl: .byte 0,.Lext_full-.Lstr_tbl,.Lext_og-.Lstr_tbl,.Lext_fhd-.Lstr_tbl"
        ",.Lext_58k4k-.Lstr_tbl,.Lext_58khd-.Lstr_tbl,.Lext_s35og-.Lstr_tbl"
        ",.Lm1_full-.Lstr_tbl,.Lm1_og-.Lstr_tbl,.Lm1_fhd-.Lstr_tbl"
        ",.Lm1_58k4k-.Lstr_tbl,.Lm1_58khd-.Lstr_tbl,.Lm1_s35og-.Lstr_tbl\n"
        ".Lext_58k4k: .asciz \"XAVC HS 5.8K>4K 1.2x\"\n"
        ".Lext_58khd: .asciz \"XAVC S 5.8K>HD 1.2x\"\n"
        ".Lext_s35og: .asciz \"XAVC HS 4K 3:2 S35\"\n"
        ".Lm1_58k4k: .asciz \"5.8K>4K\\n1.2x\"\n"
        ".Lm1_58khd: .asciz \"5.8K>HD\\n1.2x\"\n"
        ".Lm1_s35og: .asciz \"5K>4K\\nS35 3:2\"\n"
        ".Lext_full: .asciz \"XAVC HS 3.5K>4K FF\"\n"
        ".Lext_og: .asciz \"XAVC HS 3.5K OG\"\n"
        ".Lext_fhd: .asciz \"XAVC S 3.5K>HD FF\"\n"
        ".Lm1_full: .asciz \"3.5K>4K\\nFF\"\n"
        ".Lm1_og: .asciz \"XAVC HS\\n3.5K OG\"\n"
        ".Lm1_fhd: .asciz \"3.5K>HD\\nFF\"\n"
        ".Lext_title: .byte 0xee,0x99,0xa0\n.asciz \"Extended Format\"\n"
        ".Lext_title_sc: .byte 0xee,0x99,0xa0\n.asciz \"扩展格式\"\n"
        ".Lext_title_tc: .byte 0xee,0x99,0xa0\n.asciz \"擴展格式\"\n"
        ".balign 4\n"
        ".section .text.ext_callbacks,\"ax\"\n"

        /* 0x1C14748: main menu current-value getter; show native '>' (0x0200871F)
         * on stock File Format (menu 34) while an extended format is active in Movie mode. */
        ".global ext_main_val_text\n.hidden ext_main_val_text\next_main_val_text:\n"
        "cmp w0,34\nb.ne 1f\n"
        "adrp x2,ext_exposure_mode\nldr w2,[x2,:lo12:ext_exposure_mode]\n"
        "cmp w2,15\nb.eq 2f\nsub w2,w2,5\ncmp w2,4\nb.hi 1f\n"
        "2: adrp x2,ext_state\nldr w2,[x2,:lo12:ext_state+8]\ncbz w2,1f\n"
        "mov w0,0x871f\nmovk w0,0x0200,lsl 16\nret\n"
        "1: stp x29,x30,[sp,-0x20]!\nb ext_native_main_val_continue\n"

        /* 0x2649B78: model prop 1324 interlock when external path writes format != base_fmt(sel).
         * Preserves all regs except x1/x2/x3/x30. */
        ".global ext_format_interlock\n.hidden ext_format_interlock\next_format_interlock:\n"
        "str w20,[x0]\nldr w1,[x19,16]\ncmp w1,1324\nb.ne 1f\n"
        "adrp x2,ext_format_value\nadd x2,x2,:lo12:ext_format_value\n"
        "cmp x0,x2\nb.ne 1f\n"
        "adrp x3,ext_state\nadd x3,x3,:lo12:ext_state\n"
        "ldr w1,[x3,8]\ncbnz w1,2f\nldr w1,[x3,12]\ncbz w1,1f\n"
        "2: cmp w1,5\nb.eq 3f\ncmp w1,3\n3: mov w2,8\nmov w1,6\ncsel w1,w2,w1,eq\n"
        "cmp w20,w1\nb.eq 1f\n"
        "str xzr,[x3,8]\n1: ret\n"

        /* 0x18B48AC: independent shooting HUD resolution label (Movie mode only).
         * Placed in .text.ext_raw_ui (0x272B608) for headroom; clobbers only x3/x4. */
        ".section .text.ext_raw_ui,\"ax\"\n"
        ".global ext_hud_text\n.hidden ext_hud_text\next_hud_text:\n"
        "mov x3,x21\n"
        "adrp x4,ext_exposure_mode\nldr w4,[x4,:lo12:ext_exposure_mode]\n"
        "cmp w4,15\nb.eq 5f\nsub w4,w4,5\ncmp w4,4\nb.hi 9f\n"
        "5: adrp x4,ext_state\nldr w4,[x4,:lo12:ext_state+8]\n"
        "sub w4,w4,1\ncmp w4,5\nb.hi 9f\n"
        "adr x3,.Lhud_tbl\nldrb w4,[x3,w4,uxtw]\n"
        "adrp x3,ext_format_value\nldr w3,[x3,:lo12:ext_format_value]\n"
        "tbnz w4,7,1f\ncmp w3,6\nb.eq 2f\nb 3f\n"
        "1: cmp w3,8\nb.ne 3f\n"
        "2: and w4,w4,0x7f\nadr x3,.Lhud_tbl\nadd x3,x3,w4,uxtw\n"
        "cmp w4,.Lhud_og-.Lhud_tbl\nb.ne 9f\n"
        "adrp x4,ext_state\nldr w4,[x4,:lo12:ext_state+4]\n"
        "cmp w4,1\nb.ne 9f\n"
        "adr x3,.Lhud_ogs35\nret\n"
        "3: mov x3,x21\n9: ret\n"
        ".Lhud_tbl: .byte .Lhud_full-.Lhud_tbl,.Lhud_og-.Lhud_tbl,(.Lhud_fhd-.Lhud_tbl)|0x80"
        ",.Lhud_58uhd-.Lhud_tbl,(.Lhud_58hd-.Lhud_tbl)|0x80,.Lhud_s35og-.Lhud_tbl\n"
        ".Lhud_58hd: .asciz \"HD 5.8K\"\n"
        ".Lhud_58uhd: .asciz \"4K 5.8K\"\n"
        ".Lhud_s35og: .asciz \"4K 3:2 S35\"\n"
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

        /* 0x18A5AFC: Main1/Main2 icon tile draw; intercept File Format (0x02003A78/3A7F)
         * when an Extended Format is active in Movie mode. */
        ".section .text.ext_display,\"ax\"\n"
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

        /* 0x18C4C38 plugin string tail-call for IDs 0x0200FFD0..0x0200FFEF (20 B). */
        ".global ext_raw_set_string\n.hidden ext_raw_set_string\next_raw_set_string:\n"
        "adrp x2,ext_raw_bridge\nldr x2,[x2,:lo12:ext_raw_bridge+24]\ncbz x2,0f\nbr x2\n"
        "0: b ext_native_set_id\n"

        /* Dedicated --raw-plugin UI trampoline + boot loader slot (0x0272B608, 640 B zero-xref dead func).
         * Loads /log/librawrec.so first (SSH dev override), falling back to /usr/lib/librawrec.so
         * (same directory as /usr/lib/appFw.so in full SD firmware packages). */
        ".section .text.ext_raw_ui,\"ax\"\n"
        ".global ext_load_raw_plugin\n.hidden ext_load_raw_plugin\next_load_raw_plugin:\n"
        "stp x29,x30,[sp,-16]!\n"
        "adr x0,.Lraw_path_log\nmov w1,#1\nbl ext_dlopen\ncbnz x0,1f\n"
        "adr x0,.Lraw_path_usr\nmov w1,#1\nbl ext_dlopen\n"
        "1: ldp x29,x30,[sp],16\nret\n"
        ".Lraw_path_log: .asciz \"/log/librawrec.so\"\n"
        ".Lraw_path_usr: .asciz \"/usr/lib/librawrec.so\"\n"
        ".balign 4\n"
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

        /* 0x35F8DF8: write 0xA5..0xAB into message[19] (FP+0x4B);
         * sel==2 (3.5K OG) emits 0xA5 (0x0823 S35 1.50x) when s35_og_val==1, else 0xA7 (0x5002 FF). */
        ".global ext_format_wire\n.hidden ext_format_wire\next_format_wire:\n"
        "ldr w8,[x19,4]\ncmp w8,4\nb.ne 1f\n"
        "ldr w8,[x19,0x18]\nmov w9,0x4655\nmovk w9,0x4c4c,lsl 16\ncmp w8,w9\nb.ne 1f\n"
        "adrp x8,ext_state\nadd x8,x8,:lo12:ext_state\nldp w9,w8,[x8,4]\n"
        "cmp w8,2\nb.ne 3f\ncmp w9,1\nb.ne 3f\nmov w8,0xa5\nb 2f\n"
        "3: sub w9,w8,1\ncmp w9,5\nb.hi 1f\nadd w8,w8,0xa5\n"
        "2: strb w8,[x29,0x4b]\n"
        "1: ldrh w0,[x29,0x3a]\nb ext_native_format_wire_continue\n"

        /* 0x35E5474: force Full Frame (w0=2) in APS-C wire while extended active. */
        ".global ext_apsc_wire\n.hidden ext_apsc_wire\next_apsc_wire:\n"
        "stp x0,x1,[sp,-32]!\nstp x2,x30,[sp,16]\n"
        "bl ext_active_movie_or_restore\nmov w9,w0\n"
        "ldp x2,x30,[sp,16]\nldp x0,x1,[sp],32\n"
        "cbz w9,1f\nmov w0,2\n"
        "1: cmp w0,1\nb ext_native_apsc_wire_continue\n"

        /* 0x35F2DE0: force Full Frame (w0=0) in frame_size wire while extended active. */
        ".global ext_frame_size_wire\n.hidden ext_frame_size_wire\next_frame_size_wire:\n"
        "ldr w0,[x0,8]\nstp x0,x1,[sp,-32]!\nstp x2,x30,[sp,16]\n"
        "bl ext_active_movie_or_restore\nmov w9,w0\n"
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
        r[0] = r[1] = ITEM_OFF + n;
        r[2] = n ? (0x0200FFF1U + n) : ARROW_ID;
        r[13] = n;
        r[16] = 0x3B98U;
        for (u32 i = 68; i < 108; i += 2)
            *(uint16_t *)((unsigned char *)r + i) = n ? 1U : 0U;
        *(uint16_t *)((unsigned char *)r + 116) = (n == 3U) ? 106U : 4231U;
        if (n >= 4U) *(uint16_t *)((unsigned char *)r + 116) = (n == 5U) ? 4233U : 4232U;
        rows[2 * n] = ITEM_OFF + n;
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
        parents[2*n] = indices[2*n] = indices[2*n+1] = ITEM_OFF + n;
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
    ext_state.ready = 1U;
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
        if (ext_is_movie_mode()) insert_layout(out);
#ifdef RAW_PLUGIN
        if (ext_raw_bridge.on_layout) ext_raw_bridge.on_layout(out);
#endif
    }
    return result;
}
