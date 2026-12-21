#ifndef A7M4_RAW_REC_STORE_INTERNAL_H
#define A7M4_RAW_REC_STORE_INTERNAL_H

#if RAWREC_ENABLE_INTERNAL_MEDIA

/*
 * Optional Internal SD / CFexpress Type A Storage Backend (compiled ONLY when
 * RAWREC_ENABLE_INTERNAL_MEDIA=1 via build_memdbg.py --with-internal-media).
 *
 * Encapsulates ALL Sony libInfraFsys.so (PrFILE2), libmpr.so XavcsNamer,
 * physical Slot 1/2 drive routing, and 3.5s post-mount auto-benchmark logic
 * so default SSD builds remain 100% decoupled from internal camera card slots.
 */

#define CARD_SPEED_SAFETY_MARGIN 0.90
#define CARD_BENCH_MB            24

/* Per-slot cached card benchmark (0=Slot1/A:, 1=Slot2/B:) & clip sequence tracking */
static pthread_mutex_t g_int_mu            = PTHREAD_MUTEX_INITIALIZER;
static volatile int    g_int_bench_active  = 0;
static double   g_slot_measured_mbs[2] = { -1.0, -1.0 };
static int      g_slot_mounted[2]      = { 0, 0 };
static char     g_slot_drive[2]        = { 0, 0 };
static uint64_t g_slot_mount_ns[2]     = { 0ULL, 0ULL };
static int      g_slot_bench_fails[2]  = { 0, 0 };
static uint64_t g_slot_bench_retry_ns[2] = { 0ULL, 0ULL };
static uint32_t g_last_raw_num[2]      = { 0U, 0U };
static uint32_t g_cached_drives_mask   = 0U;
static char     g_cached_active_drv    = 0;
static int      g_cached_active_slot   = -1;

/* Internal media backend (opt-in via --with-internal-media) */

static void store_resolve_apis(void) {
    pthread_mutex_lock(&g_int_mu);
    if (!g_api.fsys_ok) {
        if (!g_api.dl_fsys) g_api.dl_fsys = dlopen("/usr/lib/libInfraFsys.so", RTLD_LAZY | RTLD_NOLOAD);
        void *h = g_api.dl_fsys ? g_api.dl_fsys : RTLD_DEFAULT;
        g_api.get_drives      = (fsys_get_mount_drives_fn)dlsym(h, "Fsys_GetMountDrives");
        g_api.mkdir_fn        = (fsys_mkdir_fn)dlsym(h, "Fsys_Mkdir");
        g_api.open_fn         = (fsys_open_fn)dlsym(h, "Fsys_Open");
        g_api.write_fn        = (fsys_write_fn)dlsym(h, "Fsys_Write");
        g_api.seek_fn         = (fsys_seek_fn)dlsym(h, "Fsys_Seek");
        g_api.close_fn        = (fsys_close_fn)dlsym(h, "Fsys_Close");
        g_api.remove_fn       = (fsys_remove_fn)dlsym(h, "Fsys_Remove");
        g_api.enter_movie_rec = (fsys_movie_rec_fn)dlsym(h, "Fsys_EnterMovieRec");
        g_api.exit_movie_rec  = (fsys_movie_rec_fn)dlsym(h, "Fsys_ExitMovieRec");
        g_api.pg_enter        = (fsys_movie_rec_fn)dlsym(h, "Fsys_PGEnter");
        g_api.pg_exit         = (fsys_movie_rec_fn)dlsym(h, "Fsys_PGExit");
        if (g_api.get_drives && g_api.mkdir_fn && g_api.open_fn &&
            g_api.write_fn && g_api.close_fn && g_api.remove_fn) {
            g_api.fsys_ok = 1;
        }
    }
    if (!g_api.get_movie_filename) {
        g_api.get_movie_filename = (mpr_get_movie_rec_filename_fn)dlsym(
            RTLD_DEFAULT,
            "_ZN3mpr19GetMovieRecFileNameERKNS_26getMovieRecFileNameInParamEPNS_27getMovieRecFileNameOutParamE");
    }
    if (!g_api.mpr_namer_ok) {
        if (!g_api.dl_mpr) g_api.dl_mpr = dlopen("/usr/lib/libmpr.so", RTLD_LAZY | RTLD_NOLOAD);
        void *mh = g_api.dl_mpr ? g_api.dl_mpr : RTLD_DEFAULT;
        g_api.get_movie_rec_param = (mpr_get_movie_rec_param_fn)dlsym(
            mh, "_ZN3mpr16GetMovieRecParamEPNS_13movieRecParamE");
        g_api.get_file_path_and_umid = (mpr_get_file_path_and_clip_umid_fn)dlsym(
            mh, "_ZN3mpr22GetFilePathAndClipUmidERNS_13movieRecParamEPjjhPNS_15RecSequenceInfoEbb");
        g_api.notify_filename_update = (mpr_notify_filename_update_fn)dlsym(
            mh, "_ZN3mpr28NotifyMovieRecFileNameUpdateEv");
        g_api.get_slot_id_from_drive = (mpr_get_slot_id_from_drive_fn)dlsym(
            mh, "_ZN3mpr8msidconv24GetSlotIDFromDriveLetterEc");
        g_api.mpr_msidconv = dlsym(mh, "_ZN3mpr10g_msidconvE");
        g_api.mpr_gp_param_board = dlsym(mh, "_ZN3mpr13gp_paramBoardE");
        if (g_api.get_movie_rec_param && g_api.get_file_path_and_umid &&
            g_api.get_slot_id_from_drive && g_api.mpr_msidconv) {
            g_api.mpr_namer_ok = 1;
        }
    }
    pthread_mutex_unlock(&g_int_mu);
}

static void store_load_host_state(const rawrec_host_ctx_t *host) {
    if (!host) return;
    pthread_mutex_lock(&g_int_mu);
    for (int s = 0; s < 2; ++s) {
        g_slot_measured_mbs[s] = host->slot_measured_mbs[s];
        g_slot_mounted[s]      = host->slot_mounted[s];
        g_slot_mount_ns[s]     = host->slot_mount_ns[s];
        g_last_raw_num[s]      = host->last_raw_num[s];
    }
    g_cached_drives_mask = host->cached_drives_mask;
    pthread_mutex_unlock(&g_int_mu);
}

static void store_save_host_state(rawrec_host_ctx_t *host) {
    if (!host) return;
    pthread_mutex_lock(&g_int_mu);
    for (int s = 0; s < 2; ++s) {
        host->slot_measured_mbs[s] = g_slot_measured_mbs[s];
        host->slot_mounted[s]      = g_slot_mounted[s];
        host->slot_mount_ns[s]     = g_slot_mount_ns[s];
        host->last_raw_num[s]      = g_last_raw_num[s];
    }
    host->cached_drives_mask = g_cached_drives_mask;
    pthread_mutex_unlock(&g_int_mu);
}

static void store_shutdown(void) {
    pthread_mutex_lock(&g_int_mu);
    if (g_api.dl_fsys) { dlclose(g_api.dl_fsys); g_api.dl_fsys = NULL; }
    pthread_mutex_unlock(&g_int_mu);
}

static int store_request_ssd_enabled(int on) {
    (void)on;
    return -ENOSYS;
}

static void store_get_ssd_ui_snap(raw_ssd_ui_snap_t *out) {
    if (out) memset(out, 0, sizeof(*out));
}

static uint64_t store_poll_interval_ns(void) {
    return 1000000000ULL;
}

static const char *ssd_state_name(int st) {
    (void)st;
    return "INTERNAL";
}

static void format_drives(uint32_t mask, char out[32]) {
    size_t pos = 0;
    for (int i = 0; i < 26 && pos < 28; ++i) {
        if (mask & (1U << i)) out[pos++] = (char)('A' + i);
    }
    if (pos == 0) {
        strcpy(out, "NONE");
    } else {
        out[pos] = '\0';
    }
}

static char pick_drive(const char *req, uint32_t mask) {
    if (req && strcmp(req, "auto") != 0) {
        char c = req[0];
        if (c >= 'a' && c <= 'z') c = (char)(c - 'a' + 'A');
        if (c >= 'A' && c <= 'Z' && (mask & (1U << (c - 'A')))) return c;
        return 0;
    }
    for (int i = 0; i < 26; ++i) {
        if (mask & (1U << i)) return (char)('A' + i);
    }
    return 0;
}

static void store_ensure_dir(const char *dir) {
    if (!g_api.fsys_ok || !dir || !dir[0]) return;
    char tmp[128];
    size_t len = strlen(dir);
    if (len >= sizeof(tmp)) len = sizeof(tmp) - 1U;
    memcpy(tmp, dir, len);
    tmp[len] = '\0';
    while (len > 3U && tmp[len - 1U] == '/') tmp[--len] = '\0';
    for (size_t i = 3U; i < len; ++i) {
        if (tmp[i] == '/') {
            tmp[i] = '\0';
            (void)g_api.mkdir_fn(tmp);
            tmp[i] = '/';
        }
    }
    if (len > 3U) (void)g_api.mkdir_fn(tmp);
}

/* Resolve Sony's exact native movie CLIP folder (verified from libmpr.so MakeM4RootSubFolder @ 0xB9108):
 *   - SD Card (media_type == 3 in *(mpr::gp_paramBoard) + 44*slot + 80): <drv>:/PRIVATE/M4ROOT/CLIP
 *   - CFexpress Type A (media_type != 3):                                <drv>:/M4ROOT/CLIP */
static void resolve_native_clip_dir(char drive, char out_dir[96], int *out_is_sd) {
    int is_sd = 1;
    if (g_api.get_slot_id_from_drive && g_api.mpr_msidconv && g_api.mpr_gp_param_board) {
        uint32_t mpr_slot = g_api.get_slot_id_from_drive(g_api.mpr_msidconv, (unsigned char)drive);
        uintptr_t pb = *(const volatile uintptr_t *)g_api.mpr_gp_param_board;
        if (mpr_slot <= 3U && pb != 0U) {
            uint32_t media_type = *(const volatile uint32_t *)(pb + 44U * mpr_slot + 80U);
            is_sd = (media_type == 3U) ? 1 : 0;
        }
    }
    if (out_is_sd) *out_is_sd = is_sd;
    if (is_sd) {
        snprintf(out_dir, 96U, "%c:/PRIVATE/M4ROOT/CLIP", drive);
    } else {
        snprintf(out_dir, 96U, "%c:/M4ROOT/CLIP", drive);
    }
}

/* Map physical Slot 1 (0) / Slot 2 (1) to live Fsys drive letter (A/B/C/D/...). */
static char resolve_slot_drive_letter(int phys_slot, uint32_t mask) {
    if (phys_slot < 0 || phys_slot > 1 || mask == 0U) return 0;
    if (g_appfw_base && g_api.mpr_msidconv) {
        uint32_t media_id = *(const volatile uint32_t *)(g_appfw_base + 0x7FDB188U + (phys_slot == 1 ? 0x70U : 0U));
        if (media_id != 0U && media_id != 0xFFFFFFFFU) {
            const unsigned char *tbl = (const unsigned char *)g_api.mpr_msidconv;
            for (uint32_t i = 0U; i < 4U; ++i) {
                uint32_t mid = *(const volatile uint32_t *)(tbl + i * 128U + 124U);
                unsigned char drv = tbl[i * 128U];
                if (mid == media_id && drv >= 'A' && drv <= 'Z') {
                    if (mask & (1U << (drv - 'A'))) return (char)drv;
                }
            }
        }
    }
    if (mask & (1U << phys_slot)) return (char)('A' + phys_slot);
    int seen = 0;
    for (int i = 0; i < 26; ++i) {
        if (mask & (1U << i)) {
            if (seen == phys_slot) return (char)('A' + i);
            ++seen;
        }
    }
    return 0;
}

/* Follow Sony's native Movie Recording Media slot (appFw + 0x7FECAE8):
 *   0 = Slot 1, 1 = Slot 2, 2 = Simultaneous (prefer Slot 1 if mounted else Slot 2). */
static char resolve_sony_movie_drive(uint32_t mask, int *out_slot) {
    if (out_slot) *out_slot = -1;
    if (mask == 0U) return 0;
    char d0 = resolve_slot_drive_letter(0, mask);
    char d1 = resolve_slot_drive_letter(1, mask);
    if (g_appfw_base) {
        uint32_t media_sel = *(const volatile uint32_t *)(g_appfw_base + 0x7FECAE8U);
        if (media_sel == 0U) {
            if (d0) { if (out_slot) *out_slot = 0; return d0; }
            return 0;
        }
        if (media_sel == 1U) {
            if (d1) { if (out_slot) *out_slot = 1; return d1; }
            return 0;
        }
    }
    if (d0) { if (out_slot) *out_slot = 0; return d0; }
    if (d1) { if (out_slot) *out_slot = 1; return d1; }
    return 0;
}

static void parse_clip_base_name(const char *raw_name, char prefix[40], uint32_t *out_num, int *out_digits) {
    strcpy(prefix, "C");
    *out_num = 1U;
    *out_digits = 4;
    if (!raw_name || !raw_name[0]) return;

    const char *base = strrchr(raw_name, '/');
    base = base ? (base + 1) : raw_name;
    const char *bs = strrchr(base, '\\');
    if (bs) base = bs + 1;

    char clean[64];
    size_t len = strlen(base);
    if (len >= sizeof(clean)) len = sizeof(clean) - 1U;
    memcpy(clean, base, len);
    clean[len] = '\0';
    char *dot = strrchr(clean, '.');
    if (dot) *dot = '\0';

    len = strlen(clean);
    if (len == 0U) return;
    size_t dstart = len;
    while (dstart > 0U && clean[dstart - 1U] >= '0' && clean[dstart - 1U] <= '9') --dstart;
    if (dstart == len) return;

    size_t pfx_len = dstart;
    if (pfx_len >= 39U) pfx_len = 39U;
    memcpy(prefix, clean, pfx_len);
    prefix[pfx_len] = '\0';
    int digits = (int)(len - dstart);
    if (digits < 1) digits = 4;
    if (digits > 6) digits = 6;
    *out_digits = digits;
    uint64_t val = parse_u64(clean + dstart, 10);
    *out_num = (val > 0ULL && val < 999999ULL) ? (uint32_t)val : 1U;
}

static int alloc_native_sony_clip_path(char drive, char out_dir[96], char out_stem[56]) {
    if (!g_api.mpr_namer_ok) return 0;
    uint32_t mpr_slot = g_api.get_slot_id_from_drive(g_api.mpr_msidconv, (unsigned char)drive);
    if (mpr_slot > 3U) return 0;

    unsigned char rec_param[0x200];
    memset(rec_param, 0, sizeof(rec_param));
    if (g_api.get_movie_rec_param(rec_param) != 0) return 0;

    unsigned char *seq_buf = (unsigned char *)calloc(1U, 0xA000U);
    if (!seq_buf) return 0;

    uint32_t slots_arr[1] = { mpr_slot };
    int rc = g_api.get_file_path_and_umid(rec_param, slots_arr, 1U, 0U, seq_buf, 0U, 0U);
    int ok = 0;
    if (rc == 0) {
        const char *full_path = (const char *)(seq_buf + 1686U * mpr_slot + 27434U);
        if (split_native_clip_path(full_path, drive, out_dir, out_stem)) {
            ok = 1;
        }
    }
    free(seq_buf);
    if (ok && g_api.notify_filename_update) {
        (void)g_api.notify_filename_update();
    }
    return ok;
}

static int raw_sraw_exists(const char *dir, const char *stem) {
    if (!g_api.fsys_ok || !dir || !dir[0] || !stem || !stem[0]) return 0;
    char cand[160];
    snprintf(cand, sizeof(cand), "%s/%s.SRAW", dir, stem);
    uint64_t fd = 0ULL;
    if (g_api.open_fn(cand, &fd, 1) == 0) {
        (void)g_api.close_fn(fd);
        return 1;
    }
    return 0;
}

static double bench_one_drive(char drive, int mb, unsigned char *buf,
                              double *out_max_ms, int *out_errs, int *out_enter_rc, int *out_pg_rc) {
    char clip_dir[96];
    resolve_native_clip_dir(drive, clip_dir, NULL);
    store_ensure_dir(clip_dir);
    char path[128];
    snprintf(path, sizeof(path), "%s/_BENCH.BIN", clip_dir);
    (void)g_api.remove_fn(path);

    int enter_rc = -1, pg_rc = -1;
    if (g_api.enter_movie_rec) enter_rc = g_api.enter_movie_rec(drive);
    if (g_api.pg_enter) pg_rc = g_api.pg_enter(drive);
    if (out_enter_rc) *out_enter_rc = enter_rc;
    if (out_pg_rc) *out_pg_rc = pg_rc;

    uint64_t fd = 0;
    int open_rc = g_api.open_fn(path, &fd, 6);
    if (open_rc != 0) {
        if (pg_rc == 0 && g_api.pg_exit) (void)g_api.pg_exit(drive);
        if (enter_rc == 0 && g_api.exit_movie_rec) (void)g_api.exit_movie_rec(drive);
        if (out_errs) *out_errs = 1;
        return 0.0;
    }

    uint32_t nchunks = (uint32_t)((mb + 3) / 4);
    if (nchunks < 1U) nchunks = 1U;
    uint64_t written_total = 0ULL;
    int errs = 0;
    double max_ms = 0.0;
    double sum_sec = 0.0;
    double max_sec = 0.0;

    if (nchunks >= 2U) {
        int wr0 = g_api.write_fn(fd, buf, ALIGNED_IO_CHUNK);
        if (wr0 != (int)ALIGNED_IO_CHUNK) ++errs;
    }

    for (uint32_t i = 0; errs == 0 && !g_power_off_active && !g_core_shutdown && i < nchunks; ++i) {
        double c0 = now_sec();
        int wr = g_api.write_fn(fd, buf, ALIGNED_IO_CHUNK);
        double c1 = now_sec();
        double csec = c1 - c0;
        if (csec < 0.0) csec = 0.0;
        double cms = csec * 1000.0;
        if (cms > max_ms) max_ms = cms;
        if (csec > max_sec) max_sec = csec;
        sum_sec += csec;
        if (wr != (int)ALIGNED_IO_CHUNK) {
            ++errs;
            break;
        }
        written_total += (uint64_t)wr;
    }
    if (g_power_off_active || g_core_shutdown) ++errs;
    int close_rc = g_api.close_fn(fd);
    if (pg_rc == 0 && g_api.pg_exit) (void)g_api.pg_exit(drive);
    if (enter_rc == 0 && g_api.exit_movie_rec) (void)g_api.exit_movie_rec(drive);
    (void)g_api.remove_fn(path);
    if (close_rc != 0) ++errs;

    if (out_max_ms) *out_max_ms = max_ms;
    if (out_errs) *out_errs = errs;
    double eff_sec = sum_sec;
    uint64_t eff_bytes = written_total;
    if (errs == 0 && nchunks >= 4U && written_total > (uint64_t)ALIGNED_IO_CHUNK && sum_sec > max_sec) {
        eff_sec = sum_sec - max_sec;
        eff_bytes = written_total - (uint64_t)ALIGNED_IO_CHUNK;
    }
    return (errs == 0 && eff_sec > 0.0) ? ((double)eff_bytes / (eff_sec * 1e6)) : 0.0;
}

static void store_handle_bench(const char *drive_req, int mb) {
    store_resolve_apis();
    if (!g_api.fsys_ok) {
        write_status("state=ERROR error=fsys_missing\n");
        return;
    }
    if (mb < 4) mb = 4;
    if (mb > 512) mb = 512;

    uint32_t mask = g_api.get_drives();
    char drives[32];
    format_drives(mask, drives);
    if (mask == 0U) {
        write_status("state=ERROR error=no_mounted_drive drives_mask=0x%08x\n", mask);
        return;
    }

    unsigned char *buf = (unsigned char *)alloc_aligned_4k(ALIGNED_IO_CHUNK);
    if (!buf) {
        write_status("state=ERROR error=aligned_malloc_failed\n");
        return;
    }
    for (uint32_t i = 0; i < ALIGNED_IO_CHUNK; ++i) {
        buf[i] = (unsigned char)((i * 37U + 13U) & 0xFFU);
    }

    int test_all = (!drive_req || strcmp(drive_req, "auto") == 0);
    char req_drv = 0;
    if (!test_all) {
        req_drv = pick_drive(drive_req, mask);
        if (!req_drv) {
            free(buf);
            write_status("state=ERROR error=drive_not_mounted req=%s drives=%s\n", drive_req, drives);
            return;
        }
    }

    char best_drive = 0;
    double best_mbs = -1.0;
    char detail[512];
    size_t dpos = 0;
    detail[0] = '\0';

    for (int i = 0; i < 26; ++i) {
        if (!(mask & (1U << i))) continue;
        char drv = (char)('A' + i);
        if (!test_all && drv != req_drv) continue;
        write_status("state=BENCHING drive=%c chunk_bytes=%u target_mb=%d\n", drv, ALIGNED_IO_CHUNK, mb);
        double max_ms = 0.0;
        int errs = 0, enter_rc = -1, pg_rc = -1;
        double mbs = bench_one_drive(drv, mb, buf, &max_ms, &errs, &enter_rc, &pg_rc);
        for (int s = 0; s < 2; ++s) {
            if (resolve_slot_drive_letter(s, mask) == drv) {
                g_slot_measured_mbs[s] = (errs == 0) ? mbs : 0.0;
                g_slot_drive[s] = drv;
            }
        }
        if (dpos < sizeof(detail) - 96U) {
            dpos += (size_t)snprintf(
                detail + dpos, sizeof(detail) - dpos,
                "%c_mbs=%.2f %c_max_ms=%.1f %c_errs=%d %c_mrec=%d %c_pg=%d ",
                drv, mbs, drv, max_ms, drv, errs, drv, enter_rc, drv, pg_rc);
        }
        if (errs == 0 && mbs > best_mbs) {
            best_mbs = mbs;
            best_drive = drv;
        }
    }
    free(buf);

    if (!best_drive) {
        write_status("state=ERROR op=bench %serror=all_drives_failed\n", detail);
        return;
    }
    write_status(
        "state=DONE op=bench chunk_bytes=%u target_mb=%d %sbest_drive=%c best_mbs=%.2f\n",
        ALIGNED_IO_CHUNK, mb, detail, best_drive, best_mbs);
}

static void store_poll_idle(void) {
    store_resolve_apis();
    if (!g_api.fsys_ok) return;
    uint32_t mask = g_api.get_drives();
    uint64_t t_now = now_ns();

    char bench_drv = 0;
    int bench_slot = -1;
    pthread_mutex_lock(&g_int_mu);
    g_cached_drives_mask = mask;
    for (int s = 0; s < 2; ++s) {
        char sdrv = resolve_slot_drive_letter(s, mask);
        int present = (sdrv != 0) ? 1 : 0;
        if (!present && g_slot_mounted[s]) {
            g_slot_measured_mbs[s] = -1.0;
            g_slot_mount_ns[s] = 0ULL;
            g_slot_drive[s] = 0;
            g_slot_bench_fails[s] = 0;
            g_slot_bench_retry_ns[s] = 0ULL;
            g_last_raw_num[s] = 0U;
        } else if (present && (!g_slot_mounted[s] || (g_slot_drive[s] != 0 && g_slot_drive[s] != sdrv))) {
            g_slot_measured_mbs[s] = -1.0;
            g_slot_mount_ns[s] = t_now;
            g_slot_drive[s] = sdrv;
            g_slot_bench_fails[s] = 0;
            g_slot_bench_retry_ns[s] = 0ULL;
        } else if (present && g_slot_drive[s] == 0) {
            g_slot_drive[s] = sdrv;
        }
        g_slot_mounted[s] = present;
    }

    int slot = -1;
    char drv = resolve_sony_movie_drive(mask, &slot);
    /* Wait 3.5 s after slot mount so Sony's boot/insert DB scan finishes before auto-bench */
    int settled = (slot >= 0 && slot < 2 && g_slot_mount_ns[slot] != 0ULL &&
                   (t_now - g_slot_mount_ns[slot]) >= 3500000000ULL);
    if (drv != 0 && slot >= 0 && slot < 2 && settled &&
        g_slot_measured_mbs[slot] < 0.0 &&
        (g_slot_bench_retry_ns[slot] == 0ULL || t_now >= g_slot_bench_retry_ns[slot]) &&
        !g_power_off_active && !g_core_shutdown) {
        bench_drv = drv;
        bench_slot = slot;
    }
    pthread_mutex_unlock(&g_int_mu);

    if (bench_drv != 0 && bench_slot >= 0) {
        unsigned char *buf = (unsigned char *)alloc_aligned_4k(ALIGNED_IO_CHUNK);
        if (buf) {
            for (uint32_t i = 0U; i < ALIGNED_IO_CHUNK; ++i) {
                buf[i] = (unsigned char)((i * 37U + 13U) & 0xFFU);
            }
            double max_ms = 0.0;
            int errs = 0, enter_rc = -1, pg_rc = -1;
            __atomic_store_n(&g_int_bench_active, 1, __ATOMIC_RELEASE);
            double mbs = bench_one_drive(bench_drv, CARD_BENCH_MB, buf, &max_ms, &errs, &enter_rc, &pg_rc);
            __atomic_store_n(&g_int_bench_active, 0, __ATOMIC_RELEASE);
            free(buf);
            pthread_mutex_lock(&g_int_mu);
            if (errs == 0) {
                g_slot_measured_mbs[bench_slot] = mbs;
                g_slot_bench_fails[bench_slot] = 0;
                g_slot_bench_retry_ns[bench_slot] = 0ULL;
            } else if (++g_slot_bench_fails[bench_slot] < 3) {
                /* Transient DB-scan busy error: retry after 5 s backoff instead of permanent lockout */
                g_slot_measured_mbs[bench_slot] = -1.0;
                g_slot_bench_retry_ns[bench_slot] = now_ns() + 5000000000ULL;
            } else {
                g_slot_measured_mbs[bench_slot] = 0.0;
            }
            pthread_mutex_unlock(&g_int_mu);
        }
    }
}

static void store_get_status(raw_store_status_t *out) {
    memset(out, 0, sizeof(*out));
    out->backend_is_ssd = 0;
    out->media_is_sd = -1;
    out->speed_mbs = -1.0;
    strcpy(out->media_label, "NONE");
    strcpy(out->dev_node, "none");
    strcpy(out->disk_node, "none");
    strcpy(out->fs_type, "PrFILE");
    strcpy(out->model, "internal_slot");
    strcpy(out->clip_dir, "none");
    strcpy(out->drives_str, "NONE");

    uint32_t mask = g_api.fsys_ok ? g_api.get_drives() : __atomic_load_n(&g_cached_drives_mask, __ATOMIC_RELAXED);
    pthread_mutex_lock(&g_int_mu);
    g_cached_drives_mask = mask;
    out->drives_mask = mask;
    format_drives(mask, out->drives_str);

    int slot = -1;
    char drv = resolve_sony_movie_drive(mask, &slot);
    g_cached_active_drv = drv;
    g_cached_active_slot = slot;
    double slot_mbs = (slot >= 0 && slot < 2) ? g_slot_measured_mbs[slot] : -1.0;
    pthread_mutex_unlock(&g_int_mu);

    if (drv != 0 && slot >= 0 && slot < 2) {
        out->ready = 1;
        out->can_write_files = g_api.fsys_ok ? 1 : 0;
        out->drive_letter = drv;
        out->slot_1based = slot + 1;
        out->speed_mbs = slot_mbs;
        int is_sd = -1;
        resolve_native_clip_dir(drv, out->clip_dir, &is_sd);
        out->media_is_sd = is_sd;
        snprintf(out->media_label, sizeof(out->media_label), "%s", (is_sd == 1) ? "SD" : ((is_sd == 0) ? "CFA" : "NONE"));
        snprintf(out->dev_node, sizeof(out->dev_node), "%c:", drv);
    }
}

static void store_compute_menu_gates(double need6_mbs, double need16_mbs,
                                     uint32_t raw6_bytes, uint32_t raw16_bytes, uint32_t cap_limit,
                                     int *out_r6_ok, int *out_r16_ok) {
    pthread_mutex_lock(&g_int_mu);
    int slot = -1;
    char drv = resolve_sony_movie_drive(g_cached_drives_mask, &slot);
    g_cached_active_drv = drv;
    g_cached_active_slot = slot;
    double usable_mbs = 0.0;
    if (drv != 0 && slot >= 0 && slot < 2 && g_slot_measured_mbs[slot] > 0.0) {
        usable_mbs = g_slot_measured_mbs[slot] * CARD_SPEED_SAFETY_MARGIN;
    }
    pthread_mutex_unlock(&g_int_mu);
    *out_r6_ok  = (drv != 0 && usable_mbs >= need6_mbs  && raw6_bytes  <= cap_limit) ? 1 : 0;
    *out_r16_ok = (drv != 0 && usable_mbs >= need16_mbs && raw16_bytes <= cap_limit) ? 1 : 0;
}

static int store_prepare_button_rec(char *out_drive, int *out_slot, char out_err[48]) {
    store_resolve_apis();
    if (!g_api.fsys_ok) {
        snprintf(out_err, 48U, "fsys_missing");
        return -1;
    }
    uint32_t mask = g_api.get_drives();
    pthread_mutex_lock(&g_int_mu);
    g_cached_drives_mask = mask;
    int slot = -1;
    char drv = resolve_sony_movie_drive(mask, &slot);
    pthread_mutex_unlock(&g_int_mu);
    if (!drv || slot < 0) {
        snprintf(out_err, 48U, "no_card");
        return -1;
    }
    *out_drive = drv;
    *out_slot = slot;
    return 0;
}

static void store_finish_button_rec(void) {
}

static void store_build_next_clip_path(char drive, int slot, char out_path[128], int *out_is_sd) {
    char fallback_dir[96];
    resolve_native_clip_dir(drive, fallback_dir, out_is_sd);

    if (g_api.mpr_namer_ok) {
        for (uint32_t tries = 0U; tries < 64U; ++tries) {
            char dir[96];
            char stem[56];
            dir[0] = '\0';
            stem[0] = '\0';
            if (!alloc_native_sony_clip_path(drive, dir, stem)) break;
            store_ensure_dir(dir);
            if (!raw_sraw_exists(dir, stem)) {
                char pfx[40];
                uint32_t n = 0U;
                int dig = 4;
                parse_clip_base_name(stem, pfx, &n, &dig);
                if (slot >= 0 && slot < 2 && n > 0U) g_last_raw_num[slot] = n;
                snprintf(out_path, 128U, "%.64s/%.48s.SRAW", dir, stem);
                return;
            }
        }
    }

    store_ensure_dir(fallback_dir);

    char sony_name[128];
    sony_name[0] = '\0';
    if (g_api.get_movie_filename && g_appfw_base && (slot == 0 || slot == 1)) {
        uint32_t media_id = *(const volatile uint32_t *)(g_appfw_base + 0x7FDB188U + (slot == 1 ? 0x70U : 0U));
        if (media_id != 0U && media_id != 0xFFFFFFFFU) {
            uint32_t in_param[6] = { 128U, 1U, media_id, 0xFFFFFFFFU, 0U, 0U };
            uint32_t out_buf[36];
            memset(out_buf, 0, sizeof(out_buf));
            out_buf[0] = 129U;
            if (g_api.get_movie_filename(in_param, out_buf) == 0) {
                const char *s = (const char *)&out_buf[1];
                if (s[0] != '\0') snprintf(sony_name, sizeof(sony_name), "%s", s);
            }
        }
    }

    char prefix[40];
    uint32_t num = 1U;
    int digits = 4;
    parse_clip_base_name(sony_name, prefix, &num, &digits);

    if (slot >= 0 && slot < 2 && g_last_raw_num[slot] >= num) {
        num = g_last_raw_num[slot] + 1U;
    }
    if (g_api.fsys_ok) {
        for (uint32_t tries = 0U; tries < 10000U; ++tries) {
            char stem[56];
            snprintf(stem, sizeof(stem), "%s%0*u", prefix, digits, num);
            if (!raw_sraw_exists(fallback_dir, stem)) break;
            ++num;
        }
    }

    if (slot >= 0 && slot < 2) g_last_raw_num[slot] = num;
    snprintf(out_path, 128U, "%.64s/%.32s%0*u.SRAW", fallback_dir, prefix, digits, num);
}

static void store_enter_rec(char drive, int *out_mrec, int *out_pg) {
    int mrec = -1, pg = -1;
    if (g_api.enter_movie_rec) mrec = g_api.enter_movie_rec(drive);
    if (g_api.pg_enter) pg = g_api.pg_enter(drive);
    if (out_mrec) *out_mrec = mrec;
    if (out_pg) *out_pg = pg;
}

static void store_exit_rec(char drive, int mrec, int pg) {
    if (pg == 0 && g_api.pg_exit) (void)g_api.pg_exit(drive);
    if (mrec == 0 && g_api.exit_movie_rec) (void)g_api.exit_movie_rec(drive);
}

typedef struct {
    uint32_t num_runs;
    uint32_t total_len;
} store_io_plan_t;

static int store_async_write_supported(void) {
    return 0;
}

static int store_plan_direct_write(uint64_t fd, uint32_t len, store_io_plan_t *plan) {
    (void)fd; (void)len; (void)plan;
    return -ENOSYS;
}

static int store_exec_direct_plan(const store_io_plan_t *plan, const void *buf) {
    (void)plan; (void)buf;
    return -ENOSYS;
}

static int store_truncate_file(uint64_t fd, uint64_t new_size) {
    (void)fd; (void)new_size;
    return -ENOSYS;
}

static void store_on_suspend(void) {
    /* Wait briefly for any in-flight PrFILE2 auto-bench write to finish before suspend */
    struct timespec slp = { 0, 20000000L }; /* 20 ms */
    for (int i = 0; i < 150 && __atomic_load_n(&g_int_bench_active, __ATOMIC_ACQUIRE); ++i) {
        nanosleep(&slp, NULL);
    }
}

#endif /* RAWREC_ENABLE_INTERNAL_MEDIA */
#endif /* A7M4_RAW_REC_STORE_INTERNAL_H */
