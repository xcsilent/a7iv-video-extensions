/*
 * ILCE-7M4 RAW Video Recorder — CP RAM DMA Bounce, Mode Geometry, Ext-Format Rules & Button REC Orchestrator.
 * Internal module included by raw_rec_plugin.c.
 */
#ifndef A7M4_RAW_REC_CP_CTRL_H
#define A7M4_RAW_REC_CP_CTRL_H

/* ---------- In-Process CP RAM DMA & On-Camera Menu / MOVIE Button Control ---------- */
#define CP_RAM_MIN_VA       0x00108000U
#define CP_RAM_MAX_VA       0x10000000U
#define CP_TEXT_MIN_VA      0x00128000U
#define CP_TEXT_MAX_VA      0x00B11000U
#define CP_MODE_PLAN_VA     0x011D09E8U
#define CP_PLAN0_SHUT_VA    0x011D0774U
#define CP_RING_SLOTS_VA    0x011C8858U
#define CP_RING_SLOT_STRIDE 136U
#define CP_RING_SLOT_COUNT  6U
#define CP_RING_SLOTS_BYTES (CP_RING_SLOT_STRIDE * CP_RING_SLOT_COUNT)
#define CP_STANDBY_2V_VA    0x014F6FF8U
#define CP_RAW_FMT_CTL_VA   A7M4_CP_RAW_FMT_CTL_VA

typedef struct {
    uint32_t handle;
    uint64_t phys;
    int mem_fd;
    void *map_base;
    size_t map_len;
    unsigned char *va;
} cp_bounce_t;

static int cp_bounce_open(cp_bounce_t *b) {
    memset(b, 0, sizeof(*b));
    b->mem_fd = -1;
    resolve_apis();
    if (!g_api.sencore_ok) return -1;
    b->phys = g_api.dmm_alloc(4096U, &b->handle);
    if (!b->phys || b->phys < AP_DMM_PHYS_MIN || b->phys > AP_DMM_PHYS_MAX - 4096U) {
        if (b->phys && b->handle) g_api.dmm_free(b->handle);
        b->phys = 0ULL;
        return -1;
    }
    b->mem_fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (b->mem_fd < 0) {
        g_api.dmm_free(b->handle);
        b->phys = 0ULL;
        return -1;
    }
    size_t page = (size_t)sysconf(_SC_PAGESIZE);
    uint64_t off = b->phys & ~((uint64_t)page - 1ULL);
    size_t pad = (size_t)(b->phys - off);
    b->map_len = (pad + 4096U + page - 1U) & ~(page - 1U);
    b->map_base = mmap(NULL, b->map_len, PROT_READ | PROT_WRITE, MAP_SHARED, b->mem_fd, (off_t)off);
    if (b->map_base == MAP_FAILED) {
        close(b->mem_fd);
        b->mem_fd = -1;
        g_api.dmm_free(b->handle);
        b->phys = 0ULL;
        return -1;
    }
    b->va = (unsigned char *)b->map_base + pad;
    return 0;
}

static void cp_bounce_close(cp_bounce_t *b) {
    if (b->map_base && b->map_base != MAP_FAILED) munmap(b->map_base, b->map_len);
    if (b->mem_fd >= 0) close(b->mem_fd);
    if (b->phys && g_api.dmm_free) g_api.dmm_free(b->handle);
    memset(b, 0, sizeof(*b));
    b->mem_fd = -1;
}

static int cp_ram_read(cp_bounce_t *b, uint32_t addr, void *dst, uint32_t len) {
    if (!len || addr < CP_RAM_MIN_VA || addr >= CP_RAM_MAX_VA || len > CP_RAM_MAX_VA - addr) return -1;
    unsigned char *out = (unsigned char *)dst;
    uint32_t pos = 0U;
    while (pos < len) {
        uint32_t cur = addr + pos;
        uint32_t aligned = cur & ~63U;
        uint32_t lead = cur - aligned;
        uint32_t max_pay = 4096U - lead;
        uint32_t take = ((len - pos) < max_pay) ? (len - pos) : max_pay;
        uint32_t dma_len = (lead + take + 63U) & ~63U;
        memset(b->va, 0xEE, dma_len);
        if (g_api.dma_transfer(0, (uint64_t)aligned, b->phys, dma_len) != 0) return -1;
        memcpy(out + pos, b->va + lead, take);
        pos += take;
    }
    return 0;
}

static int cp_ram_write_byte_rmw(cp_bounce_t *b, uint32_t addr, uint8_t val) {
    if (addr < CP_RAM_MIN_VA || addr >= CP_RAM_MAX_VA) return -1;
    if (addr >= CP_TEXT_MIN_VA && addr < CP_TEXT_MAX_VA) return -1; /* Hard-forbid CP .text */
    uint32_t aligned = addr & ~63U;
    uint32_t lead = addr - aligned;
    memset(b->va, 0xEE, 64U);
    if (g_api.dma_transfer(0, (uint64_t)aligned, b->phys, 64U) != 0) return -1;
    b->va[lead] = val;
    __sync_synchronize();
    if (g_api.dma_transfer(1, b->phys, (uint64_t)aligned, 64U) != 0) return -1;
    return 0;
}

static int resolve_mode_geom(uint32_t mode_key, uint32_t *w, uint32_t *h, uint32_t *aw, uint32_t *ah) {
    /* RDC buffer (w, h) match CP Port-7 (+0x110) DMA stride/lines verified from
     * cp_LoadLayer1RawGeometry (0x6CFF0C) + cp_SplitEE_ConfigureSecondGroup (0x6CD684);
     * active (aw, ah) match the effective sensor crop inside the padded RDC canvas. */
    switch (mode_key) {
        case 0x0B20U:
        case 0x0BC0U:
        case 0x0AE0U:
            *w = 2368U; *h = 1322U; *aw = 2334U; *ah = 1314U;
            return 1;
        case 0x5220U:
            *w = 3264U; *h = 1824U; *aw = 3200U; *ah = 1792U;
            return 1;
        case 0x5002U:
            *w = 3520U; *h = 2344U; *aw = 3504U; *ah = 2336U;
            return 1;
        case 0x0821U:
            *w = 4736U; *h = 2644U; *aw = 4672U; *ah = 2628U;
            return 1;
        case 0x0823U:
            *w = 4736U; *h = 3130U; *aw = 4672U; *ah = 3114U;
            return 1;
        case 0x0822U:
            *w = 5056U; *h = 3366U; *aw = 5024U; *ah = 3350U;
            return 1;
        case 0x0882U:
            *w = 5824U; *h = 3256U; *aw = 5760U; *ah = 3240U;
            return 1;
        case 0x0820U:
        case 0x0880U:
        case 0x08C0U:
            *w = 7040U; *h = 3960U; *aw = 7008U; *ah = 3942U;
            return 1;
        default:
            /* Fail-closed: never guess geometry for an unknown sensor mode. */
            *w = 0U; *h = 0U; *aw = 0U; *ah = 0U;
            return 0;
    }
}

/* Mirror ap_ext_menu.c ext_matches(): ext_state.selected (+0x8F60008) is only cleared when
 * File Format changes, NOT when Frame Rate or NTSC/PAL changes, so validate all fields. */
static uint32_t read_active_ext_sel(void) {
    if (!g_appfw_base) return 0U;
    uint32_t sel     = *(const volatile uint32_t *)(g_appfw_base + 0x8F60008U);
    uint32_t fmt     = *(const volatile uint32_t *)(g_appfw_base + 0x7FEAED0U);
    uint32_t vid_std = *(const volatile uint32_t *)(g_appfw_base + 0x8003548U);
    uint32_t hs_rate = *(const volatile uint32_t *)(g_appfw_base + 0x7FEAF48U);
    uint32_t hd_rate = *(const volatile uint32_t *)(g_appfw_base + 0x7FEAF98U);
    if (sel >= 4U && sel <= 7U) {
        uint32_t base_fmt = (sel == 5U) ? 8U : 6U;
        uint32_t rate = (sel == 5U) ? hd_rate : hs_rate;
        return ((vid_std & 1U) && fmt == base_fmt && rate == 1U) ? sel : 0U;
    }
    if (sel >= 1U && sel <= 3U) {
        uint32_t base_fmt = (sel == 3U) ? 8U : 6U;
        uint32_t rate = (sel == 3U) ? hd_rate : hs_rate;
        return (fmt == base_fmt && rate == (vid_std & 1U)) ? sel : 0U;
    }
    return 0U;
}

/* 3.5K>4K FF (ext_sel=1) and 3.5K>HD FF (ext_sel=3) share the identical 0x5002
 * 3520x2336 sensor readout as 3.5K OG (ext_sel=2); disable RAW on those two
 * redundant profiles so 3.5K RAW is captured exclusively via 3.5K OG. */
static int is_ext_mode_raw_blocked(uint32_t ext_sel) {
    return (ext_sel == 1U || ext_sel == 3U) ? 1 : 0;
}

/* Strict target frame rate from Sony's native File Format / Frame Rate / Extended Format globals. */
static double compute_strict_target_fps(void) {
    if (!g_appfw_base) return 25.0;
    uint32_t ext_sel = read_active_ext_sel();
    uint32_t vid_std = *(const volatile uint32_t *)(g_appfw_base + 0x8003548U);
    if (ext_sel == 7U) return 100.0;
    if (ext_sel >= 4U && ext_sel <= 6U) return 50.0;
    if (ext_sel >= 1U && ext_sel <= 3U) return (vid_std & 1U) ? 50.0 : 60.0;

    uint32_t fmt = *(const volatile uint32_t *)(g_appfw_base + 0x7FEAED0U);
    static const double hs_fps[5]  = { 60.0, 50.0, 24.0, 120.0, 100.0 };
    static const double s_fps[7]   = { 60.0, 50.0, 30.0, 25.0, 24.0, 120.0, 100.0 };
    static const double si_fps[5]  = { 60.0, 50.0, 30.0, 25.0, 24.0 };
    if (fmt == 6U) {
        uint32_t r = *(const volatile uint32_t *)(g_appfw_base + 0x7FEAF48U);
        if (r < 5U) return hs_fps[r];
    } else if (fmt == 7U) {
        uint32_t r = *(const volatile uint32_t *)(g_appfw_base + 0x7FEAF70U);
        if (r < 7U) return s_fps[r];
    } else if (fmt == 8U) {
        uint32_t r = *(const volatile uint32_t *)(g_appfw_base + 0x7FEAF98U);
        if (r < 7U) return s_fps[r];
    } else if (fmt == 9U) {
        uint32_t r = *(const volatile uint32_t *)(g_appfw_base + 0x7FEAFC0U);
        if (r < 5U) return si_fps[r];
    } else if (fmt == 10U) {
        uint32_t r = *(const volatile uint32_t *)(g_appfw_base + 0x7FEAFE8U);
        if (r < 5U) return si_fps[r];
    }
    return (vid_std & 1U) ? 25.0 : 30.0;
}

static void update_menu_row_gates(void);

static void handle_button_rec(void) {
    if (__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) ||
        !is_movie_liveview()) {
        return;
    }
    int mode = __atomic_load_n(&g_raw_mode, __ATOMIC_ACQUIRE);
#if RAWREC_ENABLE_RAW16
    if (mode < 1 || mode > 2) return;
    int want_f16 = (mode == 2);
#else
    if (mode != 1) return;
    const int want_f16 = 0;
#endif
    if (is_ext_mode_raw_blocked(read_active_ext_sel())) {
        snprintf(g_last_warn, sizeof(g_last_warn), "ext_35k_use_og");
        write_status("state=ERROR op=btn_rec error=ext_35k_use_og raw_mode=%d\n", mode);
        led_flash_error(3);
        return;
    }

    resolve_apis();
    if (!g_api.sencore_ok) {
        snprintf(g_last_warn, sizeof(g_last_warn), "sencore_missing");
        led_flash_error(3);
        return;
    }

    char drv = 0;
    int slot = -1;
    char store_err[48];
    store_err[0] = '\0';
    if (store_prepare_button_rec(&drv, &slot, store_err) != 0) {
        snprintf(g_last_warn, sizeof(g_last_warn), "%s", store_err[0] ? store_err : "store_not_ready");
        write_status("state=ERROR op=btn_rec error=%s raw_mode=%d\n", g_last_warn, mode);
        led_flash_error(3);
        return;
    }

    cp_bounce_t b;
    if (cp_bounce_open(&b) != 0) {
        store_finish_button_rec();
        snprintf(g_last_warn, sizeof(g_last_warn), "cp_dma_open_fail");
        led_flash_error(3);
        return;
    }

    unsigned char plan_buf[16];
    unsigned char slots_buf[CP_RING_SLOTS_BYTES];
#if RAWREC_ENABLE_RAW16
    unsigned char ctl_buf[12];
#endif
    unsigned char shut_buf[4];
    unsigned char ff8_buf[1];

    if (cp_ram_read(&b, CP_MODE_PLAN_VA, plan_buf, sizeof(plan_buf)) != 0 ||
        cp_ram_read(&b, CP_RING_SLOTS_VA, slots_buf, sizeof(slots_buf)) != 0 ||
        cp_ram_read(&b, CP_PLAN0_SHUT_VA, shut_buf, sizeof(shut_buf)) != 0 ||
        cp_ram_read(&b, CP_STANDBY_2V_VA, ff8_buf, sizeof(ff8_buf)) != 0) {
        cp_bounce_close(&b);
        store_finish_button_rec();
        snprintf(g_last_warn, sizeof(g_last_warn), "cp_read_fail");
        led_flash_error(3);
        return;
    }

    uint32_t mode_key = get_u32_le(plan_buf);
    uint64_t slot0 = 0ULL, slot1 = 0ULL;
    uint32_t cap_bytes = 0U;
    int found = 0;
    for (uint32_t i = 0U; i < CP_RING_SLOT_COUNT; ++i) {
        const unsigned char *sp = slots_buf + (size_t)i * CP_RING_SLOT_STRIDE;
        if ((int32_t)get_u32_le(sp) == -1) continue;
        uint64_t addr = get_u64_le(sp + 0x10U);
        uint32_t cap  = get_u32_le(sp + 0x18U);
        if (found == 0) {
            slot0 = addr;
            cap_bytes = cap;
        } else if (found == 1) {
            slot1 = addr;
        }
        ++found;
    }
    if (found == 0 || !slot0) {
        cp_bounce_close(&b);
        store_finish_button_rec();
        snprintf(g_last_warn, sizeof(g_last_warn), "no_cp_slots");
        write_status("state=ERROR op=btn_rec error=no_cp_slots mode=0x%04x\n", mode_key);
        led_flash_error(3);
        return;
    }

    pthread_mutex_lock(&g_menu_mu);
    g_cached_mode_key = mode_key;
    g_cached_cap_bytes = cap_bytes;
    pthread_mutex_unlock(&g_menu_mu);
    update_menu_row_gates();

    uint32_t w = 0U, h = 0U, aw = 0U, ah = 0U;
    if (!resolve_mode_geom(mode_key, &w, &h, &aw, &ah)) {
        cp_bounce_close(&b);
        store_finish_button_rec();
        snprintf(g_last_warn, sizeof(g_last_warn), "unknown_mode_0x%04x", mode_key);
        write_status("state=ERROR op=btn_rec error=unknown_mode mode=0x%04x\n", mode_key);
        led_flash_error(3);
        return;
    }
    uint32_t active_fmt = want_f16 ? 16U : 6U;
    uint32_t bpp = want_f16 ? 2U : 1U;
    uint32_t raw6_bytes_live  = (w * h + 63U) & ~63U;
    uint32_t raw16_bytes_live = (w * h * 2U + 63U) & ~63U;
    double target_fps = compute_strict_target_fps();
    double live_need6  = (double)(raw6_bytes_live  + SRAW_FRAME_HDR_BYTES) * target_fps / 1e6;
    double live_need16 = (double)(raw16_bytes_live + SRAW_FRAME_HDR_BYTES) * target_fps / 1e6;
    uint32_t live_cap_lim = (cap_bytes > 0U && cap_bytes < MAX_FRAME_BYTES) ? cap_bytes : MAX_FRAME_BYTES;
    int live_r6_ok = 0, live_r16_ok = 0;
    store_compute_menu_gates(live_need6, live_need16, raw6_bytes_live, raw16_bytes_live, live_cap_lim,
                             &live_r6_ok, &live_r16_ok);
#if !RAWREC_ENABLE_RAW16
    live_r16_ok = 0;
#endif
    if ((want_f16 && !live_r16_ok) || (!want_f16 && !live_r6_ok)) {
        cp_bounce_close(&b);
        store_finish_button_rec();
        raw_store_status_t st_slow;
        store_get_status(&st_slow);
        snprintf(g_last_warn, sizeof(g_last_warn), "media_gate_blocked");
        write_status("state=ERROR op=btn_rec error=media_gate_blocked mode=0x%04x fps=%.0f speed_mbs=%.1f\n",
                     mode_key, target_fps, st_slow.speed_mbs);
        led_flash_error(3);
        return;
    }

    uint32_t fbytes = (w * h * bpp + 63U) & ~63U;
    if (cap_bytes > 0U && fbytes > cap_bytes) fbytes = cap_bytes & ~63U;
    if (fbytes > MAX_FRAME_BYTES) fbytes = MAX_FRAME_BYTES;

    if (fbytes < w * h * bpp) {
        cp_bounce_close(&b);
        store_finish_button_rec();
        snprintf(g_last_warn, sizeof(g_last_warn), "fmt%u_exceeds_cap_0x%04x", active_fmt, mode_key);
        write_status("state=ERROR op=btn_rec error=fmt_exceeds_cap fmt=%u mode=0x%04x need=%u cap=%u\n",
                     active_fmt, mode_key, w * h * bpp, cap_bytes);
        led_flash_error(3);
        return;
    }

    if (__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
        cp_bounce_close(&b);
        store_finish_button_rec();
        return;
    }

#if RAWREC_ENABLE_RAW16
    /* Switch CP to format 16 ONLY on record start; always restore format 6 on stop */
    int switched_f16 = 0;
    if (want_f16) {
        if (cp_ram_write_byte_rmw(&b, CP_RAW_FMT_CTL_VA, 16U) == 0) {
            switched_f16 = 1;
            struct timespec poll20 = { 0, 20000000L };
            int confirmed = 0;
            for (int tries = 0; tries < 15 && !g_stop_req && !g_power_off_active && !g_core_shutdown; ++tries) {
                nanosleep(&poll20, NULL);
                if (cp_ram_read(&b, CP_RAW_FMT_CTL_VA, ctl_buf, sizeof(ctl_buf)) == 0 &&
                    ctl_buf[3] > 0U && ctl_buf[1] == 16U) {
                    confirmed = 1;
                    break;
                }
            }
            if (!confirmed) {
                (void)cp_ram_write_byte_rmw(&b, CP_RAW_FMT_CTL_VA, 0U);
                cp_bounce_close(&b);
                store_finish_button_rec();
                snprintf(g_last_warn, sizeof(g_last_warn), "fmt16_switch_timeout");
                write_status("state=ERROR op=btn_rec error=fmt16_switch_timeout mode=0x%04x\n", mode_key);
                led_flash_error(3);
                return;
            }
        } else {
            cp_bounce_close(&b);
            store_finish_button_rec();
            snprintf(g_last_warn, sizeof(g_last_warn), "fmt16_write_fail");
            led_flash_error(3);
            return;
        }
    }
#else
    const int switched_f16 = 0;
#endif

    /* Strict target FPS: unlock standby 2V -> 1V automatically ONLY when Sony FPS >= 50p */
    int enabled_1v = 0;
    uint8_t orig_ff8 = ff8_buf[0];
    uint32_t plan0_shut = get_u32_le(shut_buf);
    if (!g_stop_req && !g_power_off_active && !g_core_shutdown &&
        target_fps >= 50.0 && (orig_ff8 & 1U) != 0U && plan0_shut >= 2U) {
        if (cp_ram_write_byte_rmw(&b, CP_STANDBY_2V_VA, (uint8_t)(orig_ff8 & ~1U)) == 0) {
            enabled_1v = 1;
            struct timespec settle = { 0, 80000000L }; /* 80 ms for next VSYNC */
            nanosleep(&settle, NULL);
        }
    }
    cp_bounce_close(&b);

    if (!__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
        char clip_path[128];
        int is_sd = -1;
        store_build_next_clip_path(drv, slot, clip_path, &is_sd);
        uint32_t slot_1based = (slot >= 0 && slot < 2) ? (uint32_t)(slot + 1) : 0U;
        upm_sleep_inhibit_begin();
        pcie_link_boost_begin(3U);
        if (!__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) &&
            !__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) &&
            !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
            (void)handle_rec(drv, is_sd, slot_1based, slot0, slot1, fbytes, mode_key, w, h, aw, ah, clip_path, active_fmt);
        }
        pcie_link_boost_end();
        upm_sleep_inhibit_end();
    }
    store_finish_button_rec();

    /* Unified cleanup: always restore stock format 6 and standby 2V (retry bounce open on transient DMM busy) */
    if (switched_f16 || enabled_1v) {
        int b_ok = -1;
        for (int tries = 0; tries < 3; ++tries) {
            if (cp_bounce_open(&b) == 0) { b_ok = 0; break; }
            struct timespec rslp = { 0, 50000000L }; /* 50 ms */
            nanosleep(&rslp, NULL);
        }
        if (b_ok == 0) {
#if RAWREC_ENABLE_RAW16
            if (switched_f16) (void)cp_ram_write_byte_rmw(&b, CP_RAW_FMT_CTL_VA, 0U);
#endif
            if (enabled_1v) {
                unsigned char cur_ff8_buf[4];
                uint8_t cur_ff8 = (cp_ram_read(&b, CP_STANDBY_2V_VA, cur_ff8_buf, sizeof(cur_ff8_buf)) == 0)
                                      ? cur_ff8_buf[0]
                                      : orig_ff8;
                (void)cp_ram_write_byte_rmw(&b, CP_STANDBY_2V_VA, (uint8_t)(cur_ff8 | 1U));
            }
            cp_bounce_close(&b);
        } else {
            write_status("state=WARN op=cleanup error=cp_bounce_open_failed f16=%d v1=%d\n",
                         switched_f16, enabled_1v);
        }
    }
}

#endif /* A7M4_RAW_REC_CP_CTRL_H */
