/*
 * ILCE-7M4 RAW Video Recorder — appFw.so RawPluginBridge HUD, Menu Gating,
 * Setup > USB 4-Row SSD Controls, Strings, Layout & Key Hooks.
 * Internal module included by rawrec_core.c.
 */
#ifndef A7M4_RAW_REC_UI_H
#define A7M4_RAW_REC_UI_H

/* ---------- appFw.so RawPluginBridge UI, Menu & Key Callbacks ---------- */
#define RAW_MENU_ID    1568U
#define RAW_MENU_ITEM0 5600U
#define RAW_MENU_ROWS  RAWREC_MENU_ROWS
#define RAW_STR_BASE   0x0200FFE0U

typedef void (*ui_upd4_fn)(void *, void *, void *, void *);
typedef void (*ui_upd1_fn)(void *);
typedef a7m4_raw_plugin_bridge_t raw_plugin_bridge_t;

static int rawrec_has_ui_updater(void) {
    if (!g_appfw_base || !g_bridge_attached) return 0;
    const raw_plugin_bridge_t *bridge = (const raw_plugin_bridge_t *)(g_appfw_base + A7M4_AP_RAW_BRIDGE_OFFSET);
    return bridge->ui_updater != NULL ? 1 : 0;
}

static void rawrec_kick_ui(void) {
    if (!g_appfw_base || !g_bridge_attached) return;
    const raw_plugin_bridge_t *bridge = (const raw_plugin_bridge_t *)(g_appfw_base + A7M4_AP_RAW_BRIDGE_OFFSET);
    void *upd = bridge->ui_updater;
    if (!upd) return;
    typedef void (*ui_notify_fn)(void *);
    ui_notify_fn notify = (ui_notify_fn)(g_appfw_base + 0x1F02684U);
    notify(upd);
}

static void rawrec_on_rec_state(void *x0, void *x1, void *x2, void *x3, ui_upd4_fn orig) {
    if (!x3) {
        orig(x0, x1, x2, x3);
        return;
    }
    if (__atomic_load_n(&g_ui_rec_show, __ATOMIC_ACQUIRE)) {
        uint32_t tmp[84]; /* translator_movie_rec_stby_str reads up to a4[82] (+332 B) */
        memcpy(tmp, x3, sizeof(tmp));
        tmp[0x48U / 4U] = 1U;
        orig(x0, x1, x2, tmp);
        if (x1) {
            uint32_t *str_id_p = (uint32_t *)((unsigned char *)x1 + 0x30U);
            if (*str_id_p == 0x0200A001U) {
                *str_id_p = RAW_STR_BASE + 6U; /* "R&REC", keeping native red color 0x0207A004 */
            }
        }
        return;
    }
    orig(x0, x1, x2, x3);
    int mode = __atomic_load_n(&g_raw_mode, __ATOMIC_ACQUIRE);
#if RAWREC_ENABLE_RAW16
    if (x1 && (mode == 1 || mode == 2)) {
#else
    if (x1 && mode == 1) {
#endif
        uint32_t *str_id_p = (uint32_t *)((unsigned char *)x1 + 0x30U);
        if (*str_id_p == 0x0200A000U) {
            if (__atomic_load_n(&g_ui_ssd_missing, __ATOMIC_ACQUIRE)) {
                *str_id_p = RAW_STR_BASE + 7U; /* "NO SSD" */
            } else {
#if RAWREC_ENABLE_RAW16
                *str_id_p = (mode == 2) ? (RAW_STR_BASE + 5U) : (RAW_STR_BASE + 4U); /* "RAW1" / "RAW2" */
#else
                *str_id_p = RAW_STR_BASE + 4U; /* "RAW1" */
#endif
            }
        }
    }
}

static void rawrec_on_rec_dot(void *x0, void *x1, void *x2, void *x3, ui_upd4_fn orig) {
    if (!__atomic_load_n(&g_ui_rec_show, __ATOMIC_ACQUIRE) || !x3) {
        orig(x0, x1, x2, x3);
        return;
    }
    uint32_t tmp[68]; /* translator_movie_rec_dot_icon reads up to a4[66] (+268 B) */
    memcpy(tmp, x3, sizeof(tmp));
    tmp[0x48U / 4U] = 1U;
    orig(x0, x1, x2, tmp);
}

static void rawrec_on_rec_time(void *x0, void *x1, void *x2, void *x3, ui_upd4_fn orig) {
    int show = __atomic_load_n(&g_ui_rec_show, __ATOMIC_ACQUIRE);
    uint64_t s0 = __atomic_load_n(&g_ui_rec_start_ns, __ATOMIC_ACQUIRE);
    if (!show || !s0 || !x3) {
#if defined(RAWREC_CORE_BUILD) && defined(__linux__) && defined(SYS_gettid)
        if (__atomic_exchange_n(&g_ui_thread_pinned, 0, __ATOMIC_ACQ_REL) != 0) {
            __atomic_store_n(&g_ui_thread_tid, (pid_t)0, __ATOMIC_RELEASE);
            set_thread_cpu_mask(0U);
        }
#endif
        orig(x0, x1, x2, x3);
        return;
    }
#if defined(RAWREC_CORE_BUILD) && defined(__linux__) && defined(SYS_gettid)
    /* Pin Sony's UI updater thread to idle CPU0 for the duration of REC so it is never
     * scheduled onto CPU 1/2/3 behind our 5 SCHED_RR DMA/copy/UASP threads (restored on stop). */
    if (__atomic_exchange_n(&g_ui_thread_pinned, 1, __ATOMIC_ACQ_REL) == 0) {
        pid_t tid = (pid_t)syscall(SYS_gettid);
        if (tid > 0) {
            __atomic_store_n(&g_ui_thread_tid, tid, __ATOMIC_RELEASE);
            set_thread_cpu_mask(1U << 0);
            /* Close TOCTOU window: if REC stopped before set_thread_cpu_mask took effect, unpin immediately. */
            if (!__atomic_load_n(&g_ui_rec_show, __ATOMIC_ACQUIRE)) {
                __atomic_store_n(&g_ui_thread_tid, (pid_t)0, __ATOMIC_RELEASE);
                __atomic_store_n(&g_ui_thread_pinned, 0, __ATOMIC_RELEASE);
                set_thread_cpu_mask(0U);
            }
        }
    }
#endif
    uint32_t tmp[40];
    memcpy(tmp, x3, sizeof(tmp));
    uint64_t now = now_ns();
    uint32_t sec = (now >= s0) ? (uint32_t)((now - s0) / 1000000000ULL)
                               : __atomic_load_n(&g_ui_rec_sec, __ATOMIC_RELAXED);
#if defined(RAWREC_CORE_BUILD)
    __atomic_store_n(&g_ui_drawn_sec, sec, __ATOMIC_RELEASE);
#endif
    tmp[0x60U / 4U] = sec;
    uint8_t *b = (uint8_t *)tmp;
    b[0x80U] = (uint8_t)((sec / 3600U) % 100U);
    b[0x81U] = (uint8_t)((sec / 60U) % 60U);
    b[0x82U] = (uint8_t)(sec % 60U);
    b[0x84U] = 1U;
    orig(x0, x1, x2, tmp);
}

static void rawrec_on_rec_frame_lcd(void *presenter, ui_upd1_fn orig) {
    orig(presenter);
    if (!g_ui_rec_show || !presenter) return;
    const unsigned char *p = (const unsigned char *)presenter;
    if (*(const uint32_t *)(p + 0x3F9E8U) != 0U) return;
    if (*(const uint32_t *)(p + 0x42308U) != 0U) return;
    unsigned char *slots = *(unsigned char *const *)(p + 0x270U);
    if (!slots) return;
    unsigned char *slot7 = slots + 0x70U;
    if (*(const uint32_t *)slot7 != 0x85U) return;
    unsigned char *param = *(unsigned char *const *)(slot7 + 8U);
    if (!param) return;
    param[0x2CU] = 1U;
    param[0x30U] = (uint8_t)(g_ui_frame_dim & 1U);
}

static void rawrec_on_rec_frame_evf(void *presenter, ui_upd1_fn orig) {
    orig(presenter);
    if (!g_ui_rec_show || !presenter) return;
    const unsigned char *p = (const unsigned char *)presenter;
    if (*(const uint32_t *)(p + 0x41DB0U) != 0U) return;
    if (*(const uint32_t *)(p + 0x3ABF0U) != 0U) return;
    unsigned char *slots = *(unsigned char *const *)(p + 0x1E0U);
    if (!slots) return;
    unsigned char *slot6 = slots + 0x60U;
    if (*(const uint32_t *)slot6 != 0x85U) return;
    unsigned char *param = *(unsigned char *const *)(slot6 + 8U);
    if (!param) return;
    param[0x2CU] = 1U;
    param[0x30U] = (uint8_t)((g_ui_frame_dim & 1U) ? 0U : 1U);
}

static uint32_t resolve_effective_mode_key(double fps, uint32_t cached_mode_key) {
    if (g_appfw_base) {
        uint32_t ext_sel = read_active_ext_sel();
        if (ext_sel == 2U) {
            uint32_t s35_og = *(const volatile uint32_t *)(g_appfw_base + 0x8F60004U);
            return (s35_og == 1U) ? 0x0823U : 0x5002U;
        }
        if (ext_sel == 1U || ext_sel == 3U) return 0x5002U;
        if (ext_sel == 4U || ext_sel == 5U) return 0x0882U;
        if (ext_sel == 6U) return 0x0822U;
        if (ext_sel == 7U) return 0x5220U;
        uint32_t fmt = *(const volatile uint32_t *)(g_appfw_base + 0x7FEAED0U);
        if (fmt == 8U || fmt == 10U) return 0x0B20U;
        if (fmt == 6U || fmt == 7U || fmt == 9U) {
            if (cached_mode_key == 0x0820U || cached_mode_key == 0x0880U ||
                cached_mode_key == 0x08C0U || cached_mode_key == 0x0821U) {
                return cached_mode_key;
            }
            return (fps >= 49.0) ? 0x0821U : 0x0820U;
        }
    }
    return cached_mode_key;
}

static void update_menu_row_gates(void) {
    pthread_mutex_lock(&g_menu_mu);
    uint32_t cmk = g_cached_mode_key;
    uint32_t ccb = g_cached_cap_bytes;
    double fps = compute_strict_target_fps();
    uint32_t eff_mode = resolve_effective_mode_key(fps, cmk);
    uint32_t w = 0U, h = 0U, aw = 0U, ah = 0U;
    int geom_ok = resolve_mode_geom(eff_mode, &w, &h, &aw, &ah);

    uint32_t raw6_bytes  = geom_ok ? ((w * h + 63U) & ~63U) : 0U;
    uint32_t raw16_bytes = geom_ok ? ((w * h * 2U + 63U) & ~63U) : 0U;
    double need6_mbs  = geom_ok ? ((double)(raw6_bytes  + SRAW_FRAME_HDR_BYTES) * fps / 1e6) : 0.0;
    double need16_mbs = geom_ok ? ((double)(raw16_bytes + SRAW_FRAME_HDR_BYTES) * fps / 1e6) : 0.0;
    uint32_t cap_limit = (ccb > 0U && eff_mode == cmk && ccb < MAX_FRAME_BYTES) ? ccb : MAX_FRAME_BYTES;

    int r6_ok = 0, r16_ok = 0;
#if !RAWREC_ENABLE_INTERNAL_MEDIA
    int ssd_en = __atomic_load_n(&g_ssd_ui_enabled, __ATOMIC_ACQUIRE);
#else
    const int ssd_en = 1;
#endif
    if (geom_ok && ssd_en && !is_ext_mode_raw_blocked(read_active_ext_sel())) {
        store_compute_menu_gates(need6_mbs, need16_mbs, raw6_bytes, raw16_bytes, cap_limit, &r6_ok, &r16_ok);
    }
#if !RAWREC_ENABLE_RAW16
    r16_ok = 0;
#endif

    g_cached_target_fps  = fps;
    g_cached_need6_mbs   = need6_mbs;
    g_cached_need16_mbs  = need16_mbs;
    __atomic_store_n(&g_raw6_ok, r6_ok, __ATOMIC_RELEASE);
    __atomic_store_n(&g_raw16_ok, r16_ok, __ATOMIC_RELEASE);

    if (g_row_objs_ptr) {
        *(uint16_t *)((unsigned char *)g_row_objs_ptr[0] + 116U) = RAW_RESTR_ENABLED;
        *(uint16_t *)((unsigned char *)g_row_objs_ptr[1] + 116U) = r6_ok  ? RAW_RESTR_ENABLED : RAW_RESTR_DISABLED;
#if RAWREC_ENABLE_RAW16
        *(uint16_t *)((unsigned char *)g_row_objs_ptr[2] + 116U) = r16_ok ? RAW_RESTR_ENABLED : RAW_RESTR_DISABLED;
#endif
    }

    int kick_ui = 0;
    if (!__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE)) {
        int prev_mode = __atomic_load_n(&g_raw_mode, __ATOMIC_ACQUIRE);
        int next_mode = prev_mode;
        if (next_mode == 2 && !r16_ok) next_mode = r6_ok ? 1 : 0;
        if (next_mode == 1 && !r6_ok)  next_mode = 0;
        if (next_mode != prev_mode) {
            __atomic_store_n(&g_raw_mode, next_mode, __ATOMIC_RELEASE);
            kick_ui = 1;
        }
    }
    pthread_mutex_unlock(&g_menu_mu);
    if (kick_ui) rawrec_kick_ui();
}

static int is_movie_menu_mode(void) {
    if (!g_appfw_base) return 0;
    uint32_t sw_movie   = *(const volatile uint32_t *)(g_appfw_base + 0x8002328U);
    uint32_t direct_rec = *(const volatile uint32_t *)(g_appfw_base + 0x7FE28D8U);
    uint32_t exp_mode   = *(const volatile uint32_t *)(g_appfw_base + 0x8002E68U);
    int movie_exp = (exp_mode <= 15U) && (((0x83E0U >> exp_mode) & 1U) != 0U);
    return (sw_movie != 0U) && (direct_rec != 0U) && movie_exp;
}

static int is_movie_liveview(void) {
    if (!g_appfw_base) return 0;
    uint32_t sys_mode = *(const volatile uint32_t *)(g_appfw_base + 0x7FDB4B8U);
    return (sys_mode == 3U) && is_movie_menu_mode();
}

/* ---------- RAW Rec Menu Callbacks ---------- */
static uint32_t raw_menu_available(void) {
    update_menu_row_gates();
    return 1U;
}

static uint32_t raw_menu_get(void) {
    update_menu_row_gates();
    return (uint32_t)g_raw_mode;
}

static void raw_menu_stage(uint32_t v) { (void)v; }
static uint32_t raw_menu_screen_749(void) { return 749U; }

static uint32_t raw_menu_restr(void) {
#if !RAWREC_ENABLE_INTERNAL_MEDIA
    raw_ssd_ui_snap_t snap;
    store_get_ssd_ui_snap(&snap);
    if (!snap.enabled) return 1U;
#endif
    if (g_appfw_base) {
        typedef uint32_t (*restr_fn)(void);
        restr_fn native_restr = (restr_fn)(g_appfw_base + 0x1C83604U);
        if (native_restr()) return 1U;
    }
    return 0U;
}

static void raw_menu_confirm(uint32_t item) {
    if (item < RAW_MENU_ITEM0 || item >= RAW_MENU_ITEM0 + RAW_MENU_ROWS) return;
    update_menu_row_gates();
    int next_mode = (int)(item - RAW_MENU_ITEM0);
    pthread_mutex_lock(&g_menu_mu);
    if ((next_mode == 1 && !__atomic_load_n(&g_raw6_ok, __ATOMIC_ACQUIRE))
#if RAWREC_ENABLE_RAW16
        || (next_mode == 2 && !__atomic_load_n(&g_raw16_ok, __ATOMIC_ACQUIRE))
#endif
       ) {
        pthread_mutex_unlock(&g_menu_mu);
        return;
    }
    __atomic_store_n(&g_raw_mode, next_mode, __ATOMIC_RELEASE);
    pthread_mutex_unlock(&g_menu_mu);
    if (__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&g_stop_req, 1, __ATOMIC_RELEASE);
    }
    pthread_mutex_lock(&g_ctl_mu);
    rawrec_watcher_wake_locked();
    pthread_mutex_unlock(&g_ctl_mu);
    rawrec_kick_ui();
}

/* ---------- Setup > USB 4-Row SSD Menu Callbacks (100% Lock-Free on UI Thread) ---------- */
static uint32_t ssd_en_menu_get(void) {
    raw_ssd_ui_snap_t snap;
    store_get_ssd_ui_snap(&snap);
    return snap.enabled ? 1U : 0U;
}

static void ssd_en_menu_confirm(uint32_t item) {
    if (item == RAWREC_SSD_ITEM_EN_ON) {
        (void)store_request_ssd_enabled(1);
    } else if (item == RAWREC_SSD_ITEM_EN_OFF) {
        (void)store_request_ssd_enabled(0);
    }
}

static uint32_t ssd_en_menu_restr(void) {
    if (__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_storage_busy, __ATOMIC_ACQUIRE)) {
        return 1U;
    }
    return 0U;
}

static uint32_t ssd_ro_menu_restr(void) {
    raw_ssd_ui_snap_t snap;
    store_get_ssd_ui_snap(&snap);
    return snap.enabled ? 0U : 1U;
}

static uint32_t ssd_bench_menu_restr(void) {
    if (__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_storage_busy, __ATOMIC_ACQUIRE)) {
        return 1U;
    }
    raw_ssd_ui_snap_t snap;
    store_get_ssd_ui_snap(&snap);
    if (!snap.enabled || snap.bench_pending || snap.state != SSD_ST_READY || !snap.ready || !snap.can_write) {
        return 1U;
    }
    return 0U;
}

static void ssd_bench_menu_confirm(uint32_t item) {
    if (item != RAWREC_SSD_ITEM_BENCH_GO) return;
    if (ssd_bench_menu_restr() != 0U) return;
    int queued = 0;
    pthread_mutex_lock(&g_ctl_mu);
    if (!__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_storage_busy, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
#if !RAWREC_ENABLE_INTERNAL_MEDIA
        __atomic_store_n(&g_ssd_ui_bench_pending, 1, __ATOMIC_RELEASE);
#endif
        __atomic_store_n(&g_bench_req, 1, __ATOMIC_RELEASE);
        rawrec_watcher_wake_locked();
        queued = 1;
    }
    pthread_mutex_unlock(&g_ctl_mu);
    if (queued) rawrec_kick_ui();
}

/* ---------- Plugin String Renderer (0x0200FFD0..0x0200FFEF) ---------- */
static void rawrec_format_ssd_str(uint32_t idx, int is_sc, int is_tc, char *dyn_buf, size_t dyn_sz, const char **out_s) {
    raw_ssd_ui_snap_t snap;
    store_get_ssd_ui_snap(&snap);
    switch (idx) {
        case 0U: *out_s = is_sc ? "SSD\xe7\xa1\xac\xe7\x9b\x98\xe5\xa4\x96\xe5\xbd\x95"
                        : is_tc ? "SSD\xe7\xa1\xac\xe7\xa2\x9f\xe5\xa4\x96\xe9\x8c\x84"
                                : "SSD External Rec"; break;
        case 1U: *out_s = is_sc ? "SSD\xe7\xa1\xac\xe7\x9b\x98\xe5\x90\x8d\xe7\xa7\xb0"
                        : is_tc ? "SSD\xe7\xa1\xac\xe7\xa2\x9f\xe5\x90\x8d\xe7\xa8\xb1"
                                : "SSD Name"; break;
        case 2U: *out_s = is_sc ? "USB\xe8\xbf\x9e\xe6\x8e\xa5\xe9\x80\x9f\xe7\x8e\x87"
                        : is_tc ? "USB\xe9\x80\xa3\xe7\xb7\x9a\xe9\x80\x9f\xe7\x8e\x87"
                                : "USB Link Speed"; break;
        case 3U: *out_s = is_sc ? "SSD\xe6\xb5\x8b\xe9\x80\x9f"
                        : is_tc ? "SSD\xe6\xb8\xac\xe9\x80\x9f"
                                : "SSD Speed Test"; break;
        case 4U: *out_s = is_sc ? "\xe5\x85\xb3" : is_tc ? "\xe9\x97\x9c" : "Off"; break;
        case 5U: *out_s = is_sc ? "\xe5\xbc\x80" : is_tc ? "\xe9\x96\x8b" : "On"; break;
        case 6U: /* SSD Name dynamic right-column */
            if (!snap.enabled) {
                *out_s = "-";
            } else if ((snap.state == SSD_ST_READY || snap.state == SSD_ST_BENCHING) && snap.ready) {
                snprintf(dyn_buf, dyn_sz, "%s", snap.display_name[0] ? snap.display_name : "USB-C SSD");
                *out_s = dyn_buf;
            } else if (snap.state == SSD_ST_LINKING) {
                *out_s = is_sc ? "\xe8\xbf\x9e\xe6\x8e\xa5\xe4\xb8\xad"
                       : is_tc ? "\xe9\x80\xa3\xe7\xb7\x9a\xe4\xb8\xad" : "Linking";
            } else if (snap.state == SSD_ST_ERROR) {
                *out_s = is_sc ? "\xe8\xaf\x86\xe5\x88\xab\xe5\xa4\xb1\xe8\xb4\xa5"
                       : is_tc ? "\xe8\xad\x98\xe5\x88\xa5\xe5\xa4\xb1\xe6\x95\x97" : "Detect Failed";
            } else {
                *out_s = is_sc ? "\xe6\x9c\xaa\xe8\xbf\x9e\xe6\x8e\xa5"
                       : is_tc ? "\xe6\x9c\xaa\xe9\x80\xa3\xe7\xb7\x9a" : "Not Connected";
            }
            break;
        case 7U: /* USB Link Speed dynamic right-column */
            if (!snap.enabled) {
                *out_s = "-";
            } else if ((snap.state == SSD_ST_READY || snap.state == SSD_ST_BENCHING) && snap.ready) {
                if (snap.usb_speed_mbps >= 10000)      *out_s = "10 Gbps";
                else if (snap.usb_speed_mbps >= 5000)  *out_s = "5 Gbps";
                else if (snap.usb_speed_mbps >= 480)   *out_s = "480 Mbps";
                else                                   *out_s = "--";
            } else if (snap.state == SSD_ST_LINKING) {
                *out_s = is_sc ? "\xe8\xbf\x9e\xe6\x8e\xa5\xe4\xb8\xad"
                       : is_tc ? "\xe9\x80\xa3\xe7\xb7\x9a\xe4\xb8\xad" : "Linking";
            } else if (snap.state == SSD_ST_ERROR) {
                *out_s = is_sc ? "\xe8\xaf\x86\xe5\x88\xab\xe5\xa4\xb1\xe8\xb4\xa5"
                       : is_tc ? "\xe8\xad\x98\xe5\x88\xa5\xe5\xa4\xb1\xe6\x95\x97" : "Detect Failed";
            } else {
                *out_s = is_sc ? "\xe6\x9c\xaa\xe8\xbf\x9e\xe6\x8e\xa5"
                       : is_tc ? "\xe6\x9c\xaa\xe9\x80\xa3\xe7\xb7\x9a" : "Not Connected";
            }
            break;
        case 8U: /* SSD Speed Test dynamic right-column status */
            if (!snap.enabled) {
                *out_s = "-";
            } else if (snap.state == SSD_ST_BENCHING || snap.bench_pending) {
                *out_s = is_sc ? "\xe6\xb5\x8b\xe9\x80\x9f\xe4\xb8\xad..."
                       : is_tc ? "\xe6\xb8\xac\xe9\x80\x9f\xe4\xb8\xad..." : "Testing...";
            } else if (snap.state == SSD_ST_LINKING) {
                *out_s = is_sc ? "\xe8\xbf\x9e\xe6\x8e\xa5\xe4\xb8\xad"
                       : is_tc ? "\xe9\x80\xa3\xe7\xb7\x9a\xe4\xb8\xad" : "Linking";
            } else if (snap.state == SSD_ST_ERROR) {
                *out_s = is_sc ? "\xe8\xaf\x86\xe5\x88\xab\xe5\xa4\xb1\xe8\xb4\xa5"
                       : is_tc ? "\xe8\xad\x98\xe5\x88\xa5\xe5\xa4\xb1\xe6\x95\x97" : "Detect Failed";
            } else if (snap.state != SSD_ST_READY || !snap.ready) {
                *out_s = is_sc ? "\xe6\x9c\xaa\xe8\xbf\x9e\xe6\x8e\xa5"
                       : is_tc ? "\xe6\x9c\xaa\xe9\x80\xa3\xe7\xb7\x9a" : "Not Connected";
            } else if (!snap.can_write) {
                *out_s = is_sc ? "\xe9\x9d\x9e""exFAT"
                       : is_tc ? "\xe9\x9d\x9e""exFAT" : "Non-exFAT";
            } else if (snap.bench_failed) {
                *out_s = is_sc ? "\xe6\xb5\x8b\xe9\x80\x9f\xe5\xa4\xb1\xe8\xb4\xa5"
                       : is_tc ? "\xe6\xb8\xac\xe9\x80\x9f\xe5\xa4\xb1\xe6\x95\x97" : "Test Failed";
            } else if (snap.speed_x100 > 0U) {
                uint32_t mbs_int = (snap.speed_x100 + 50U) / 100U;
                snprintf(dyn_buf, dyn_sz, "%u MB/s", mbs_int);
                *out_s = dyn_buf;
            } else {
                *out_s = is_sc ? "\xe6\x9c\xaa\xe6\xb5\x8b\xe9\x80\x9f"
                       : is_tc ? "\xe6\x9c\xaa\xe6\xb8\xac\xe9\x80\x9f" : "Not Tested";
            }
            break;
        case 9U: /* Screen 749 action row inside SSD Speed Test */
            *out_s = is_sc ? "\xe5\xbc\x80\xe5\xa7\x8b\xe6\xb5\x8b\xe9\x80\x9f"
                   : is_tc ? "\xe9\x96\x8b\xe5\xa7\x8b\xe6\xb8\xac\xe9\x80\x9f"
                           : "Start Speed Test";
            break;
        default:
            break;
    }
}

static void rawrec_on_set_str(void *sprite, uint32_t str_id) {
    typedef void (*set_text_fn)(void *, const char *);
    typedef void (*set_id_fn)(void *, uint32_t);
    set_text_fn set_text = (set_text_fn)(g_appfw_base + 0x1714DA0U);
    set_id_fn   set_id   = (set_id_fn)(g_appfw_base + 0x1716EE0U);
    uint32_t lang = *(const volatile uint32_t *)(g_appfw_base + 0x7FF05A0U);
    int is_sc = (lang == 25U);
    int is_tc = (lang == 24U);

    const char *s = NULL;
    char dyn_buf[48];
    if (str_id >= RAWREC_SSD_STR_BASE && str_id < RAW_STR_BASE) {
        rawrec_format_ssd_str(str_id - RAWREC_SSD_STR_BASE, is_sc, is_tc, dyn_buf, sizeof(dyn_buf), &s);
    } else if (str_id >= RAW_STR_BASE && str_id < RAW_STR_BASE + 16U) {
        switch (str_id - RAW_STR_BASE) {
            case 0U: s = is_sc ? "\xee\x99\xa0RAW \xe5\xbd\x95\xe5\x88\xb6"
                       : is_tc ? "\xee\x99\xa0RAW \xe9\x8c\x84\xe8\xa3\xbd"
                               : "\xee\x99\xa0RAW Rec"; break;
            case 1U: s = is_sc ? "\xe5\x85\xb3\xe9\x97\xad"
                       : is_tc ? "\xe9\x97\x9c\xe9\x96\x89"
                               : "Off"; break;
            case 2U: s = is_sc ? "\xe6\x97\xa0\xe6\x8d\x9f\xe5\x8e\x8b\xe7\xbc\xa9"
                       : is_tc ? "\xe7\x84\xa1\xe6\x90\x8d\xe5\xa3\x93\xe7\xb8\xae"
                               : "Lossless Comp"; break;
#if RAWREC_ENABLE_RAW16
            case 3U: s = is_sc ? "\xe6\x9c\xaa\xe5\x8e\x8b\xe7\xbc\xa9"
                       : is_tc ? "\xe6\x9c\xaa\xe5\xa3\x93\xe7\xb8\xae"
                               : "Uncompressed"; break;
#endif
            case 4U: s = "RAW1"; break;
#if RAWREC_ENABLE_RAW16
            case 5U: s = "RAW2"; break;
#endif
            case 6U: s = "R&REC"; break;
            case 7U: s = "NO SSD"; break;
            default: break;
        }
    }
    if (s) set_text(sprite, s);
    else   set_id(sprite, str_id);
}

/* ---------- Back-Screen Menu Layout Injection (Movie RAW Rec + All-Mode Setup > USB SSD) ---------- */
static void rawrec_on_layout(uint32_t *d) {
    if (!d || d[1] > 8U) return;
    int movie_mode = is_movie_menu_mode();
    int raw_exists = 0;
    int usb_exists = 0;
    uint32_t *raw_target = NULL;
    uint32_t raw_at = 0U;
    uint32_t *usb_target = NULL;

    for (uint32_t t = 0U; t < d[1]; ++t) {
        uint32_t *tab = d + 2U + 1009U * t;
        if (tab[0] > 16U) return;
        uint32_t tab_type = d[8074U + t];
        for (uint32_t g = 0U; g < tab[0]; ++g) {
            uint32_t *group = tab + 1U + 63U * g;
            if (group[2] > 30U) return;
            if (tab_type == 7U && group[1] == 0x3DU) {
                usb_target = group;
            }
            for (uint32_t i = 0U; i < group[2]; ++i) {
                uint32_t id = group[3U + 2U * i];
                if (id == RAW_MENU_ID) raw_exists = 1;
                if (id == RAWREC_SSD_UI_EN) usb_exists = 1;
                if (movie_mode && tab_type == 2U && group[1] == 0U && id == 1567U) {
                    raw_target = group;
                    raw_at = i + 1U;
                }
            }
        }
    }

    int modified = 0;
    if (movie_mode && !raw_exists && raw_target && raw_target[2] < 30U) {
        for (uint32_t i = raw_target[2]; i > raw_at; --i) {
            raw_target[3U + 2U * i] = raw_target[1U + 2U * i];
            raw_target[4U + 2U * i] = raw_target[2U + 2U * i];
        }
        raw_target[3U + 2U * raw_at] = RAW_MENU_ID;
        ++raw_target[2];
        modified = 1;
    }

#if !RAWREC_ENABLE_INTERNAL_MEDIA
    if (!usb_exists && usb_target && usb_target[2] + RAWREC_SSD_MENU_COUNT <= 30U) {
        static const uint32_t ssd_uis[RAWREC_SSD_MENU_COUNT] = {
            RAWREC_SSD_UI_EN,
            RAWREC_SSD_UI_NAME,
            RAWREC_SSD_UI_SPEED,
            RAWREC_SSD_UI_BENCH,
        };
        for (uint32_t k = 0U; k < RAWREC_SSD_MENU_COUNT; ++k) {
            uint32_t pos = usb_target[2];
            usb_target[3U + 2U * pos] = ssd_uis[k];
            ++usb_target[2];
        }
        modified = 1;
    }
#endif

    if (!modified) return;

    uint32_t page = 0U;
    for (uint32_t t = 0U; t < d[1]; ++t) {
        uint32_t *tab = d + 2U + 1009U * t;
        for (uint32_t g = 0U; g < tab[0]; ++g) {
            uint32_t *group = tab + 1U + 63U * g;
            for (uint32_t i = 0U; i < group[2]; ++i) {
                if (i % 7U == 0U) ++page;
                group[4U + 2U * i] = page;
            }
        }
    }
    d[0] = page;
}

static uint64_t rawrec_on_key_event(int handle, void *ev_ptr) {
    (void)handle;
    if (!ev_ptr) return 0ULL;
    const uint32_t *ev = (const uint32_t *)ev_ptr;
    uint32_t phy = ev[0];
    uint32_t w1  = ev[1];
    uint32_t st  = ev[2]; /* 1 = PRESS, 0 = RELEASE */

    uint32_t slot = g_key_hist_idx & 3U;
    g_key_hist_phy[slot] = phy;
    g_key_hist_w1[slot]  = w1;
    g_key_hist_st[slot]  = st;
    g_key_hist_idx = slot + 1U;
    g_key_calls = g_key_calls + 1U;

    /* Body Red MOVIE REC button (ILCE-7M4: phy = 0x01F0) */
    if (phy == 0x01F0U) {
        if (st == 1U) {
            if (__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE)) {
                __atomic_store_n(&g_stop_req, 1, __ATOMIC_RELEASE);
                g_swallow_movie_up = 1;
                return 1ULL;
            }
            if (!__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) &&
                !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) &&
                __atomic_load_n(&g_raw_mode, __ATOMIC_ACQUIRE) != 0 &&
                !is_ext_mode_raw_blocked(read_active_ext_sel()) &&
                is_movie_liveview()) {
                pthread_mutex_lock(&g_ctl_mu);
                if (!__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) &&
                    !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
                    __atomic_store_n(&g_btn_start_req, 1, __ATOMIC_RELEASE);
                    rawrec_watcher_wake_locked();
                }
                pthread_mutex_unlock(&g_ctl_mu);
                g_swallow_movie_up = 1;
                return 1ULL;
            }
            return 0ULL;
        }
        if (g_swallow_movie_up) {
            if (st == 0U) g_swallow_movie_up = 0;
            return 1ULL;
        }
        return 0ULL;
    }

    /* Safety auto-stop on MENU (0x01AB) or PLAYBACK (0x01F7) while recording or pending start. */
    if (phy == 0x01ABU) {
        if (st == 1U && (__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE) ||
                         __atomic_load_n(&g_btn_start_req, __ATOMIC_ACQUIRE))) {
            __atomic_store_n(&g_btn_start_req, 0, __ATOMIC_RELEASE);
            __atomic_store_n(&g_stop_req, 1, __ATOMIC_RELEASE);
            if (__atomic_load_n(&g_ui_rec_show, __ATOMIC_ACQUIRE)) {
                g_swallow_menu_up = 1;
                return 1ULL;
            }
            return 0ULL;
        }
        if (g_swallow_menu_up) {
            if (st == 0U) g_swallow_menu_up = 0;
            return 1ULL;
        }
    }
    if (phy == 0x01F7U) {
        if (st == 1U && (__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE) ||
                         __atomic_load_n(&g_btn_start_req, __ATOMIC_ACQUIRE))) {
            __atomic_store_n(&g_btn_start_req, 0, __ATOMIC_RELEASE);
            __atomic_store_n(&g_stop_req, 1, __ATOMIC_RELEASE);
            if (__atomic_load_n(&g_ui_rec_show, __ATOMIC_ACQUIRE)) {
                g_swallow_pb_up = 1;
                return 1ULL;
            }
            return 0ULL;
        }
        if (g_swallow_pb_up) {
            if (st == 0U) g_swallow_pb_up = 0;
            return 1ULL;
        }
    }
    return 0ULL;
}

#endif /* A7M4_RAW_REC_UI_H */
