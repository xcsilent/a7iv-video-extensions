/*
 * ILCE-7M4 RAW Video Recorder — UPM Sleep Inhibit, Sony Beep, API Resolution, LED Tally & System Helpers.
 * Internal module included by raw_rec_plugin.c.
 */
#ifndef A7M4_RAW_REC_SYS_H
#define A7M4_RAW_REC_SYS_H

/* Native Sony UPM sleep / power-save inhibition (verified in appFw.so + upm.ko):
 *   1. UPM_TSK_MSS (0x80924220, Power Save Start Time / Auto Power Off):
 *      Calls appFw.so ap_Upm_Detail_MssStop (0x3645FD0) / ap_Upm_Detail_MssStart (0x3645F20)
 *      with dedicated bit 15 in g_upm_mss_stop_mask (0x8EE0BE0), completely disjoint from
 *      Sony's bit 0 so appFw sequences can never clear our stopper mid-recording.
 *   2. UPM_TSK_POWER_SAVE_SET (0x80920572, APS / Auto Monitor Off / Display Dim / Imager Sleep):
 *      Sends async power_save_ng (0x920114) / power_save_ok (0x920117) with psave_id=2
 *      (PSAVE_ID_APS, auto-promoted to PSAVE_ID_APS(ILC) in upm.ko) and private qid 0x52415730.
 *   Note: Thermal shutdown (TA_ALERT_OFF) and low-battery cutoff remain untouched. */
#define APPFW_UPM_MSS_START_OFF 0x3645F20U
#define APPFW_UPM_MSS_STOP_OFF  0x3645FD0U
#define APPFW_UPM_MSS_QID_OFF   0x8EE0BD8U
#define APPFW_UPM_MSS_MASK_OFF  0x8EE0BE0U
#define RAWREC_UPM_MSS_BIT      15U
#define RAWREC_UPM_PSAVE_DST    0x80920572U
#define RAWREC_UPM_PSAVE_NG     0x00920114U
#define RAWREC_UPM_PSAVE_OK     0x00920117U
#define RAWREC_UPM_PSAVE_APS    2U
#define RAWREC_UPM_QID_TOKEN    0x52415730U /* "RAW0" */

typedef void (*appfw_upm_mss_fn)(const uint32_t *bit_idx, uint32_t *out_rc);

static int g_upm_mss_held = 0;
static int g_upm_aps_held = 0;
static int g_upm_rc_mss_stop  = -999;
static int g_upm_rc_aps_ng    = -999;
static int g_upm_rc_aps_ok    = -999;
static int g_upm_rc_mss_start = -999;

/* Native Sony MP4 recording start/stop beep (verified in appFw.so.i64):
 *   ap_AdfSys_StartSystemSound (0x359B41C) -> AV-CAM 0x92840747 MSGID_START_SYSTEM_SOUND_CMD
 *     req = { beep_id (5=BEEP_ID_REC_START, 6=BEEP_ID_REC_STOP), repeat=1, flags=0x0101 (sync) }
 *   Gates matching ap_SequenceStartMovieRecording_PlayBeep (0x355B1F4),
 *   ap_SequenceStopMovieRecording_PlayBeep (0x358435C) & ap_AdfSys_Detail_SetPath (0x35BC5DC):
 *     - g_setting_silent_mode (0x7FED5D0): 0 = Silent Mode ON (mute), 1 = Silent Mode OFF
 *     - g_setting_audio_signals (0x7FF1B80): 0 = ON_ALL, 3 = ONLY_SHUTTER (REC OK), 2/5 = OFF
 *     - g_setting_audio_signals_start_end (0x7FF1BC8): 5 = OFF (feature 0x445) */
#define APPFW_ADF_PLAY_BEEP_OFF 0x359B41CU
#define APPFW_AUDIO_SIGNALS_OFF 0x7FF1B80U
#define APPFW_AUDIO_SIG_SE_OFF  0x7FF1BC8U
#define APPFW_SILENT_MODE_OFF   0x7FED5D0U
#define BEEP_ID_REC_START       5U
#define BEEP_ID_REC_STOP        6U

typedef void (*appfw_adf_play_beep_fn)(const uint32_t req[3], uint32_t *rc_out);
static int g_last_beep_rc = -999;

static void storage_busy_enter(void) {
    pthread_mutex_lock(&g_ctl_mu);
    __atomic_store_n(&g_storage_busy, 1, __ATOMIC_RELEASE);
    pthread_mutex_unlock(&g_ctl_mu);
}

static void storage_busy_leave(void) {
    pthread_mutex_lock(&g_ctl_mu);
    __atomic_store_n(&g_storage_busy, 0, __ATOMIC_RELEASE);
    if (g_ctl_cv_init) pthread_cond_broadcast(&g_ctl_cv);
    pthread_mutex_unlock(&g_ctl_mu);
}

static void read_beep_gates(uint32_t *out_sig, uint32_t *out_sil, uint32_t *out_se) {
    uint32_t sig = g_appfw_base ? *(const volatile uint32_t *)(g_appfw_base + APPFW_AUDIO_SIGNALS_OFF) : 2U;
    uint32_t sil = g_appfw_base ? *(const volatile uint32_t *)(g_appfw_base + APPFW_SILENT_MODE_OFF)   : 0U;
    uint32_t se  = g_appfw_base ? *(const volatile uint32_t *)(g_appfw_base + APPFW_AUDIO_SIG_SE_OFF)  : 5U;
    if (out_sig) *out_sig = sig;
    if (out_sil) *out_sil = sil;
    if (out_se)  *out_se  = se;
}

static int play_rec_beep(int is_stop) {
    if (!g_appfw_base) return -4;
    uint32_t sig = 2U, sil = 0U, se = 5U;
    read_beep_gates(&sig, &sil, &se);
    /* ILCE-7M4 has feature 0x445 == 0 (no separate Audio Signals Start/End menu, so 0x7FF1BC8
     * stays at unused sentinel 5). Match ap_SequenceStartMovieRecording_PlayBeep (0x355B1F4)
     * and ap_AdfSys_Detail_SetPath (0x35BC5DC): gate strictly on Silent Mode & Audio Signals. */
    if (sil == 0U) { g_last_beep_rc = -1; return -1; } /* Silent Mode ON */
    if (sig != 0U && sig != 3U) { g_last_beep_rc = -2; return -2; } /* Audio Signals OFF */
    appfw_adf_play_beep_fn fn = (appfw_adf_play_beep_fn)(g_appfw_base + APPFW_ADF_PLAY_BEEP_OFF);
    uint32_t req[3] = { is_stop ? BEEP_ID_REC_STOP : BEEP_ID_REC_START, 1U, 0x00000101U };
    uint32_t rc = 0xFFFFFFFFU;
    fn(req, &rc);
    g_last_beep_rc = (int)rc;
    return (rc == 0U) ? 0 : (int)rc;
}

static int upm_send_aps_ng_ok(int is_ng) {
    if (!g_api.osal_valloc || !g_api.osal_snd || !g_api.osal_free) return -1;
    void *msg = NULL;
    int rc = g_api.osal_valloc(RAWREC_UPM_PSAVE_DST, &msg, 16U, 1U);
    if (rc != 0 || !msg) return (rc != 0) ? rc : -2;
    uint32_t *m = (uint32_t *)msg;
    m[0] = is_ng ? RAWREC_UPM_PSAVE_NG : RAWREC_UPM_PSAVE_OK;
    m[1] = RAWREC_UPM_PSAVE_APS;
    m[2] = RAWREC_UPM_QID_TOKEN;
    m[3] = 0U;
    rc = g_api.osal_snd(RAWREC_UPM_PSAVE_DST, msg);
    if (rc != 0) {
        (void)g_api.osal_free(RAWREC_UPM_PSAVE_DST, msg);
    }
    return rc;
}

static void upm_sleep_inhibit_begin(void) {
    g_upm_rc_mss_stop  = -999;
    g_upm_rc_aps_ng    = -999;
    g_upm_rc_aps_ok    = -999;
    g_upm_rc_mss_start = -999;

    if (!g_upm_mss_held && g_appfw_base != 0U) {
        uint32_t qid = *(const volatile uint32_t *)(g_appfw_base + APPFW_UPM_MSS_QID_OFF);
        if (qid != 0U) {
            appfw_upm_mss_fn mss_stop = (appfw_upm_mss_fn)(g_appfw_base + APPFW_UPM_MSS_STOP_OFF);
            uint32_t bit = RAWREC_UPM_MSS_BIT;
            uint32_t rc = 0xFFFFFFFFU;
            mss_stop(&bit, &rc);
            g_upm_rc_mss_stop = (int)rc;
            /* Bit 15 is unconditionally set in g_upm_mss_stop_mask by ap_Upm_Detail_MssStop. */
            g_upm_mss_held = 1;
        }
    }
    if (!g_upm_aps_held) {
        int rc = upm_send_aps_ng_ok(1);
        g_upm_rc_aps_ng = rc;
        if (rc == 0) g_upm_aps_held = 1;
    }
}

static void upm_sleep_inhibit_end(void) {
    if (g_upm_aps_held) {
        g_upm_rc_aps_ok = upm_send_aps_ng_ok(0);
        g_upm_aps_held = 0;
    }
    if (g_upm_mss_held && g_appfw_base != 0U) {
        appfw_upm_mss_fn mss_start = (appfw_upm_mss_fn)(g_appfw_base + APPFW_UPM_MSS_START_OFF);
        uint32_t bit = RAWREC_UPM_MSS_BIT;
        uint32_t rc = 0xFFFFFFFFU;
        mss_start(&bit, &rc);
        g_upm_rc_mss_start = (int)rc;
        g_upm_mss_held = 0;
    }
}

/* Native Sony UPM PCIe ch0 link speed control (verified in upm.ko @ 0x23630..0x23ab8):
 *   Queue 0x8092090C accepts 4-byte LE { uint32_t gen } (1=Gen1, 2=Gen2, 3=Gen3).
 *   Direct queue write bypasses k_upm_mp_pcie_set_link_speed's keep_gen3 suspend lock,
 *   so restore MUST guard g_power_off_active || g_core_shutdown || !is_movie_menu_mode().
 *   NEVER write ext_state.pcie_gen2 (+0x8F608D8); it is owned exclusively by ap_ext_menu.c. */
#define UPM_QID_PCIE_SPEED          0x8092090CU
#define APPFW_EXT_STATE_PCIE_GEN2   0x8F608D8U
#define PCIE_LINK_SPEED_PROC_PATH   "/proc/driver/pcie/0/link_speed"
#define PCIE_BOOST_POLL_TIMEOUT_MS  350
#define PCIE_BOOST_POLL_STEP_MS     10

static volatile int g_pcie_boost_held = 0;
static volatile int g_pcie_power_off_seen = 0; /* Latched on power-off; survives 6.0 s timeout reset */
static uint32_t     g_pcie_orig_gen   = 0U;
static uint32_t     g_pcie_orig_ext_gen2 = 0U;
static uint32_t     g_pcie_rec_gen    = 0U; /* pre_boost -> active_rec telemetry for write_status() */
static uint32_t     g_pcie_target_gen = 0U;
static const char  *g_pcie_proc_path_override = NULL; /* NULL on camera; set only in offline tests */

static uint32_t pcie_parse_single_gen_digit(const char *p) {
    while (*p == ' ' || *p == '\t') ++p;
    if (p[0] >= '1' && p[0] <= '3') {
        unsigned char nxt = (unsigned char)p[1];
        if ((nxt < '0' || nxt > '9') && nxt != '.') {
            return (uint32_t)(p[0] - '0');
        }
    }
    return 0U;
}

static uint32_t pcie_parse_link_speed_text(const char *buf) {
    if (!buf) return 0U;
    const char *p = buf;
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') ++p;
    if (*p == '\0') return 0U;

    /* Bare single digit ("1", "2\n", "3\r\n"); reject multi-digit or decimal strings like "2.5 GT/s". */
    if (p[0] >= '1' && p[0] <= '3') {
        unsigned char nxt = (unsigned char)p[1];
        if (nxt == '\0' || nxt == ' ' || nxt == '\t' || nxt == '\r' || nxt == '\n') {
            return (uint32_t)(p[0] - '0');
        }
    }

    /* Key-value format ("link_speed=3 link_width=4\n") */
    const char *ls = strstr(p, "link_speed=");
    if (ls) {
        return pcie_parse_single_gen_digit(ls + 11);
    }

    /* Case-insensitive "Gen<1..3>" token ("Gen2\n", "PCIe Gen 3") */
    for (const char *q = p; q[0] && q[1] && q[2]; ++q) {
        if ((q[0] == 'g' || q[0] == 'G') &&
            (q[1] == 'e' || q[1] == 'E') &&
            (q[2] == 'n' || q[2] == 'N')) {
            if (q > p) {
                unsigned char prev = (unsigned char)q[-1];
                if ((prev >= 'a' && prev <= 'z') || (prev >= 'A' && prev <= 'Z') ||
                    (prev >= '0' && prev <= '9')) {
                    continue;
                }
            }
            const char *v = q + 3;
            while (*v == ' ' || *v == '\t' || *v == '=' || *v == ':') ++v;
            uint32_t g = pcie_parse_single_gen_digit(v);
            if (g != 0U) return g;
        }
    }
    return 0U;
}

static uint32_t pcie_read_link_speed_gen(void) {
    const char *path = g_pcie_proc_path_override ? g_pcie_proc_path_override : PCIE_LINK_SPEED_PROC_PATH;
    int fd = open(path, O_RDONLY);
    if (fd < 0) return 0U;
    char buf[128];
    ssize_t n = read(fd, buf, sizeof(buf) - 1U);
    close(fd);
    if (n <= 0) return 0U;
    buf[n] = '\0';
    return pcie_parse_link_speed_text(buf);
}

static int upm_send_pcie_link_speed(uint32_t gen) {
    if (gen < 1U || gen > 3U) return -1;
    if (!g_api.osal_valloc || !g_api.osal_snd || !g_api.osal_free) return -2;
    void *msg = NULL;
    int rc = g_api.osal_valloc(UPM_QID_PCIE_SPEED, &msg, sizeof(uint32_t), 1U);
    if (rc != 0 || !msg) return (rc != 0) ? rc : -3;
    *(uint32_t *)msg = gen;
    rc = g_api.osal_snd(UPM_QID_PCIE_SPEED, msg);
    if (rc != 0) {
        (void)g_api.osal_free(UPM_QID_PCIE_SPEED, msg);
    }
    return rc;
}

static uint32_t pcie_choose_restore_gen(uint32_t orig_gen, uint32_t orig_ext_gen2,
                                        uint32_t live_pcie_gen2, uint32_t live_ext_sel) {
    /* Live arbitration avoids 3.2K 100p async-switch TOCTOU and mid-recording mode flip staleness,
     * while preserving native Sony Gen2 movie tiers (where ext_state.pcie_gen2 was never 1). */
    if (live_pcie_gen2 != 0U || live_ext_sel == 7U) return 2U;
    if (orig_gen == 2U && orig_ext_gen2 == 0U) return 2U;
    return 1U;
}

static void pcie_link_boost_begin(uint32_t target_gen) {
    g_pcie_orig_gen = 0U;
    g_pcie_orig_ext_gen2 = 0U;
    g_pcie_rec_gen = 0U;
    g_pcie_target_gen = 0U;
    if (target_gen < 1U || target_gen > 3U) return;
    if (__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
        return;
    }
    __atomic_store_n(&g_pcie_power_off_seen, 0, __ATOMIC_RELEASE);

    uint32_t cur = pcie_read_link_speed_gen();
    uint32_t cur_ext_gen2 = g_appfw_base
                                ? *(const volatile uint32_t *)(g_appfw_base + APPFW_EXT_STATE_PCIE_GEN2)
                                : 0U;
    g_pcie_orig_gen = cur;
    g_pcie_orig_ext_gen2 = cur_ext_gen2;
    g_pcie_rec_gen = cur;
    if (cur == target_gen) return;

    if (upm_send_pcie_link_speed(target_gen) != 0) return;

    g_pcie_target_gen = target_gen;
    __atomic_store_n(&g_pcie_boost_held, 1, __ATOMIC_RELEASE);

    int reached = 0;
    for (int elapsed = 0; elapsed < PCIE_BOOST_POLL_TIMEOUT_MS; elapsed += PCIE_BOOST_POLL_STEP_MS) {
        if (__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) ||
            __atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) ||
            __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
            break;
        }
        struct timespec slp = { 0, (long)PCIE_BOOST_POLL_STEP_MS * 1000000L };
        nanosleep(&slp, NULL);
        uint32_t now = pcie_read_link_speed_gen();
        if (now == target_gen) {
            g_pcie_rec_gen = now;
            reached = 1;
            break;
        }
    }
    if (!reached) {
        g_pcie_rec_gen = pcie_read_link_speed_gen();
        if (!__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) &&
            !__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) &&
            !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
            snprintf(g_last_warn, sizeof(g_last_warn), "pcie_boost_tmo_%u_to_%u", cur, g_pcie_rec_gen);
        }
    }
}

static void pcie_link_boost_end(void) {
    /* Atomically consume held state first so early guard exits never leak stale state. */
    int was_held = __atomic_exchange_n(&g_pcie_boost_held, 0, __ATOMIC_ACQ_REL);
    int pwr_seen = __atomic_exchange_n(&g_pcie_power_off_seen, 0, __ATOMIC_ACQ_REL);
    uint32_t orig = g_pcie_orig_gen;
    uint32_t orig_ext_gen2 = g_pcie_orig_ext_gen2;
    uint32_t rec_gen = g_pcie_rec_gen;
    uint32_t target_gen = g_pcie_target_gen;
    g_pcie_orig_gen = 0U;
    g_pcie_orig_ext_gen2 = 0U;
    g_pcie_rec_gen = 0U;
    g_pcie_target_gen = 0U;
    if (!was_held) return;

    if (pwr_seen ||
        __atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) ||
        !is_movie_menu_mode()) {
        return;
    }

    uint32_t live_pcie_gen2 = g_appfw_base
                                  ? *(const volatile uint32_t *)(g_appfw_base + APPFW_EXT_STATE_PCIE_GEN2)
                                  : 0U;
    uint32_t live_ext_sel = read_active_ext_sel();
    uint32_t restore_gen = pcie_choose_restore_gen(orig, orig_ext_gen2, live_pcie_gen2, live_ext_sel);
    /* Only skip sending if the boost target had already settled; otherwise enqueue restore
     * behind the in-flight boost message in UPM's FIFO queue so the final speed is restore_gen. */
    if (target_gen != 0U && rec_gen == target_gen && pcie_read_link_speed_gen() == restore_gen) {
        return;
    }
    (void)upm_send_pcie_link_speed(restore_gen);
}

/* ---------- Status, API Resolution & LED Tally ---------- */
static int valid_cp_ddr_span(uint64_t addr, uint32_t len) {
    if (len < 64U || len > MAX_FRAME_BYTES || (len & 63U) != 0U) return 0;
    if ((addr & 63ULL) != 0ULL) return 0;
    if (addr >= CP_DDR_BUS_MIN && addr <= CP_DDR_BUS_MAX - len) return 1;
    if (addr >= CP_DDR_LOCAL_MIN && addr <= CP_DDR_LOCAL_MAX - len) return 1;
    return 0;
}

static void write_status(const char *fmt, ...) {
    char buf[2048];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (n <= 0) return;
    if ((size_t)n >= sizeof(buf)) n = (int)(sizeof(buf) - 1U);
    int fd = open(STATUS_TMP, O_WRONLY | O_CREAT | O_TRUNC, 0666);
    if (fd < 0) return;
    ssize_t wr = write(fd, buf, (size_t)n);
    (void)wr;
    close(fd);
    rename(STATUS_TMP, STATUS_PATH);
}

static void store_resolve_apis(void);

static void resolve_apis(void) {
    store_resolve_apis();
    if (!g_api.sencore_ok) {
        if (!g_api.dl_sencore) {
            g_api.dl_sencore = dlopen("/usr/lib/libsencore.so", RTLD_LAZY | RTLD_NOLOAD);
            if (!g_api.dl_sencore) g_api.dl_sencore = dlopen("/usr/lib/libsencore.so", RTLD_LAZY | RTLD_LOCAL);
        }
        if (g_api.dl_sencore) {
            g_api.dmm_alloc    = (dmm_alloc_fn)dlsym(g_api.dl_sencore, "_Z9dmm_allocjPj");
            g_api.dmm_free     = (dmm_free_fn)dlsym(g_api.dl_sencore, "_Z8dmm_freej");
            g_api.dma_transfer = (sen_dma_transfer_fn)dlsym(g_api.dl_sencore, "sen_dma_transfer");
            if (g_api.dmm_alloc && g_api.dmm_free && g_api.dma_transfer) {
                g_api.sencore_ok = 1;
            }
        }
    }
    if (!g_api.led_ok) {
        g_api.indctr_get = (indctr_get_instance_fn)dlsym(RTLD_DEFAULT, "_ZN14CIFInfraIndctr11GetInstanceEv");
        g_api.indctr_set = (indctr_set_state_fn)dlsym(RTLD_DEFAULT, "_ZN14CIFInfraIndctr8SetStateEiRN11InfraIndctr6TStateE");
        g_api.indctr_rel = (indctr_release_instance_fn)dlsym(RTLD_DEFAULT, "_ZN14CIFInfraIndctr15ReleaseInstanceEv");
        if (g_api.indctr_get && g_api.indctr_set && g_api.indctr_rel) {
            g_api.led_ok = 1;
        }
    }
    /* Media-independent real camera RTC (mpr::time::GetLTM) for SMPTE TC & DateTimeOriginal */
    if (!g_api.get_ltm) {
        if (!g_api.dl_mpr) g_api.dl_mpr = dlopen("/usr/lib/libmpr.so", RTLD_LAZY | RTLD_NOLOAD);
        void *mh = g_api.dl_mpr ? g_api.dl_mpr : RTLD_DEFAULT;
        g_api.get_ltm = (mpr_get_ltm_fn)dlsym(mh, "_ZN3mpr4time6GetLTMEPN9DefStruct9LocalTimeE");
    }
    if (!g_api.audio_api_ok) {
        if (!g_api.dl_osal) g_api.dl_osal = dlopen("/usr/lib/libosal_uipc.so", RTLD_LAZY | RTLD_NOLOAD);
        if (!g_api.dl_df)   g_api.dl_df   = dlopen("/usr/lib/dataflowInfraFramework.so", RTLD_LAZY | RTLD_NOLOAD);
        void *oh = g_api.dl_osal ? g_api.dl_osal : RTLD_DEFAULT;
        void *dh = g_api.dl_df   ? g_api.dl_df   : RTLD_DEFAULT;
        void *dyn_sym = dlsym(oh, "osal_dynamic_id");
        g_api.osal_dyn_alloc       = (osal_dynamic_id_alloc_fn)dyn_sym;
        g_api.osal_dyn_free        = (osal_dynamic_id_free_fn)dyn_sym;
        g_api.osal_valloc          = (osal_valloc_msg_wait_fn)dlsym(oh, "osal_valloc_msg_wait");
        g_api.osal_set_src         = (osal_set_msg_src_fn)dlsym(oh, "osal_set_msg_src");
        g_api.osal_snd             = (osal_snd_msg_fn)dlsym(oh, "osal_snd_msg");
        g_api.osal_rcv_tmo         = (osal_rcv_msg_tmo_fn)dlsym(oh, "osal_rcv_msg_tmo");
        g_api.osal_free            = (osal_free_msg_fn)dlsym(oh, "osal_free_msg");
        g_api.df_msg_ctor          = (df_ctor_fn)dlsym(dh, "_ZN16DataflowInfraMsgC1Ev");
        g_api.df_msg_dtor          = (df_dtor_fn)dlsym(dh, "_ZN16DataflowInfraMsgD1Ev");
        g_api.df_msg_set_data      = (df_msg_set_data_fn)dlsym(dh, "_ZN16DataflowInfraMsg14SetDataflowMsgEPvt");
        g_api.df_msg_set_src       = (df_msg_set_u32_fn)dlsym(dh, "_ZN16DataflowInfraMsg8SetSrcIdEj");
        g_api.df_msg_set_reply     = (df_msg_set_u32_fn)dlsym(dh, "_ZN16DataflowInfraMsg10SetReplyIdEj");
        g_api.df_sender_ctor       = (df_ctor_fn)dlsym(dh, "_ZN19DataflowInfraSenderC1Ev");
        g_api.df_sender_dtor       = (df_dtor_fn)dlsym(dh, "_ZN19DataflowInfraSenderD1Ev");
        g_api.df_sender_send_async = (df_sender_send_async_fn)dlsym(dh, "_ZN19DataflowInfraSender9SendASyncEjP16DataflowInfraMsg");
        if (g_api.osal_dyn_alloc && g_api.osal_valloc && g_api.osal_set_src &&
            g_api.osal_snd && g_api.osal_rcv_tmo && g_api.osal_free &&
            g_api.df_msg_ctor && g_api.df_msg_dtor && g_api.df_msg_set_data &&
            g_api.df_msg_set_src && g_api.df_msg_set_reply &&
            g_api.df_sender_ctor && g_api.df_sender_dtor && g_api.df_sender_send_async) {
            g_api.audio_api_ok = 1;
        }
    }
}

static void led_set_tally(int on) {
    if (!g_api.led_ok) return;
    if (g_led_cur_on == on) return;
    void *inst = g_api.indctr_get();
    if (!inst) return;
    indctr_state_t st;
    memset(&st, 0, sizeof(st));
    st.on_off = on ? 1 : 0;
    st.pattern = -1;
    st.param = -1;
    memcpy(st.name, "NONE", 5);
    /* LED 119 = rear card-slot red LED_ACCESS_LED; LED 103 = LED_MOVIE_REC_LED_REAR (never touches AF lamp 106). */
    (void)g_api.indctr_set(inst, 119, &st);
    (void)g_api.indctr_set(inst, 103, &st);
    g_api.indctr_rel(inst);
    g_led_cur_on = on;
}

static void led_flash_error(int flashes) {
    if (!g_api.led_ok) return;
    struct timespec slp = { 0, 110000000L }; /* 110 ms */
    g_led_cur_on = -1;
    for (int i = 0; i < flashes; ++i) {
        led_set_tally(1);
        nanosleep(&slp, NULL);
        led_set_tally(0);
        nanosleep(&slp, NULL);
    }
}

/* Real-time Tally LED + SD card speed warning:
 *   - drops > 0       -> FAST BLINK (160 ms): card too slow, dropping frames!
 *   - ring_pct >= 75  -> SLOW BLINK (500 ms): card speed warning, buffer filling!
 *   - otherwise       -> SOLID ON: healthy zero-drop recording. */
static void led_tick_recording(uint64_t now, uint32_t ring_pct, uint64_t drops) {
    if (!g_api.led_ok) return;
    if (drops == 0ULL && ring_pct < 75U) {
        led_set_tally(1);
        return;
    }
    uint64_t period_ns = (drops > 0ULL) ? 160000000ULL : 500000000ULL;
    if (g_led_last_toggle_ns == 0ULL || (now - g_led_last_toggle_ns) >= period_ns) {
        int next_on = (g_led_cur_on == 1) ? 0 : 1;
        led_set_tally(next_on);
        g_led_last_toggle_ns = now;
    }
}

/* ---------- Path & Memory Helpers ---------- */
static int split_native_clip_path(const char *full_path, char expected_drive,
                                  char out_dir[96], char out_stem[56]) {
    if (!full_path || !full_path[0]) return 0;
    const char *slash = strrchr(full_path, '/');
    const char *bs = strrchr(full_path, '\\');
    const char *sep = (bs && (!slash || bs > slash)) ? bs : slash;
    if (!sep) return 0;
    if (expected_drive != 0) {
        if (sep <= full_path + 2 || full_path[0] != expected_drive || full_path[1] != ':') return 0;
    }

    size_t dlen = (size_t)(sep - full_path);
    if (dlen >= 96U) dlen = 95U;
    memcpy(out_dir, full_path, dlen);
    out_dir[dlen] = '\0';

    const char *base = sep + 1;
    size_t blen = strlen(base);
    if (blen == 0U) return 0;
    if (blen >= 56U) blen = 55U;
    memcpy(out_stem, base, blen);
    out_stem[blen] = '\0';
    char *dot = strrchr(out_stem, '.');
    if (dot) *dot = '\0';
    return out_stem[0] != '\0' ? 1 : 0;
}

static void derive_wav_path_from_sraw(const char *sraw_path, char out_wav[128]) {
    size_t len = strlen(sraw_path);
    if (len >= 120U) len = 119U;
    memcpy(out_wav, sraw_path, len);
    out_wav[len] = '\0';
    char *dot = strrchr(out_wav, '.');
    char *slash = strrchr(out_wav, '/');
    if (dot && (!slash || dot > slash)) {
        strcpy(dot, ".WAV");
    } else {
        snprintf(out_wav, 128U, "%.*s.WAV", (int)len, sraw_path);
    }
}

static uint32_t read_mem_available_mb(void) {
    int fd = open("/proc/meminfo", O_RDONLY);
    if (fd < 0) return 0U;
    char buf[1024];
    ssize_t n = read(fd, buf, sizeof(buf) - 1U);
    close(fd);
    if (n <= 0) return 0U;
    buf[n] = '\0';
    const char *p = strstr(buf, "MemAvailable:");
    if (!p) p = strstr(buf, "MemFree:");
    if (!p) return 0U;
    while (*p && (*p < '0' || *p > '9')) ++p;
    uint64_t kb = 0ULL;
    while (*p >= '0' && *p <= '9') {
        kb = kb * 10ULL + (uint64_t)(*p - '0');
        ++p;
    }
    return (uint32_t)(kb / 1024ULL);
}

static uint32_t choose_safe_ring_mb(uint32_t mem_avail_mb) {
    /* AP Linux has ~299 MiB total RAM (0 swap).
     *   - Internal SD/CFA backend: reserve >= 88 MiB for appFw.so + Sony Fsys page cache.
     *   - USB SSD O_DIRECT backend: Fsys is unused and O_DIRECT bypasses Linux page cache,
     *     so reserving 72 MiB safely allows a 52..64 MiB ring (~6+ frames of 3.5K OG) to absorb SSD GC spikes. */
#if RAWREC_ENABLE_INTERNAL_MEDIA
    const uint32_t reserve_mb  = 88U;
    const uint32_t max_ring_mb = 52U;
    const uint32_t align_mask  = 3U; /* Multiple of 4 MiB */
#else
    const uint32_t reserve_mb  = 64U;
    const uint32_t max_ring_mb = 64U;
    const uint32_t align_mask  = 7U; /* Multiple of 8 MiB (WRITER_MIN_IO_CHUNK) */
#endif
    const uint32_t min_ring_mb = 24U;
    if (mem_avail_mb == 0U) return 48U;
    if (mem_avail_mb <= reserve_mb + min_ring_mb) return min_ring_mb;
    uint32_t budget = mem_avail_mb - reserve_mb;
    if (budget > max_ring_mb) budget = max_ring_mb;
    budget &= ~align_mask;
    return (budget < min_ring_mb) ? min_ring_mb : budget;
}

static int split_tokens(char *buf, char *toks[], int max_toks) {
    int n = 0;
    char *p = buf;
    while (*p && n < max_toks) {
        while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') ++p;
        if (!*p) break;
        toks[n++] = p;
        while (*p && *p != ' ' && *p != '\t' && *p != '\r' && *p != '\n') ++p;
        if (*p) *p++ = '\0';
    }
    return n;
}

static uint64_t parse_u64(const char *s, int base) {
    if (!s) return 0ULL;
    if (base == 0) {
        if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
            base = 16;
            s += 2;
        } else {
            base = 10;
        }
    } else if (base == 16 && s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        s += 2;
    }
    uint64_t val = 0ULL;
    for (; *s; ++s) {
        unsigned int d;
        if (*s >= '0' && *s <= '9') d = (unsigned int)(*s - '0');
        else if (*s >= 'a' && *s <= 'f') d = 10U + (unsigned int)(*s - 'a');
        else if (*s >= 'A' && *s <= 'F') d = 10U + (unsigned int)(*s - 'A');
        else break;
        if (d >= (unsigned int)base) break;
        val = val * (uint64_t)base + (uint64_t)d;
    }
    return val;
}

#endif /* A7M4_RAW_REC_SYS_H */
