/*
 * ILCE-7M4 RAW Video Recorder — Continuous RAW Capture Session Engine (handle_rec).
 * Internal module included by raw_rec_plugin.c.
 */
#ifndef A7M4_RAW_REC_CAPTURE_H
#define A7M4_RAW_REC_CAPTURE_H

static int handle_rec(
    char drive,
    int is_sd,
    uint32_t card_slot_1based,
    uint64_t slot0,
    uint64_t slot1,
    uint32_t frame_bytes,
    uint32_t mode_key,
    uint32_t width,
    uint32_t height,
    uint32_t active_w,
    uint32_t active_h,
    const char *clip_path,
    uint32_t raw_fmt)
{
    resolve_apis();
    if (!g_api.open_fn || !g_api.write_fn || !g_api.close_fn || !g_api.sencore_ok) {
        write_status("state=ERROR error=api_missing store_ok=%d sencore_ok=%d\n",
                     (g_api.open_fn && g_api.write_fn && g_api.close_fn) ? 1 : 0, g_api.sencore_ok);
        return -1;
    }
    if (!valid_cp_ddr_span(slot0, frame_bytes)) {
        write_status("state=ERROR error=invalid_slot0 addr=0x%" PRIx64 " bytes=%u\n", slot0, frame_bytes);
        return -1;
    }
    int dual_slot = (slot1 != 0ULL && slot1 != slot0);
    if (dual_slot && !valid_cp_ddr_span(slot1, frame_bytes)) {
        write_status("state=ERROR error=invalid_slot1 addr=0x%" PRIx64 " bytes=%u\n", slot1, frame_bytes);
        return -1;
    }
    uint64_t slot_addr[2] = { slot0, dual_slot ? slot1 : slot0 };

    /* Within Sony's sole 20 MiB DMM unit (0x1d0), frames <= 10.48 MiB fit >= 2 full-frame slots;
     * larger frames (e.g. 4K60 0x0821 12.28 MiB, 5K OG 16.83 MiB) use 4-stripe pipelining so
     * PCIe DMA (~1.1 ms/stripe) and NEON copy (~2.3 ms/stripe) overlap with 4..6 stripe slots. */
    uint32_t dmm_stripes = 1U;
    uint32_t stripe_bytes = frame_bytes;
    uint32_t slot_stride = (frame_bytes + 4095U) & ~4095U;
    uint32_t dmm_slots = (slot_stride > 0U && slot_stride <= AP_DMM_UNIT_BYTES - 4096U)
                             ? ((AP_DMM_UNIT_BYTES - 4096U) / slot_stride)
                             : 0U;
    if (dmm_slots == 0U) {
        write_status("state=ERROR error=frame_exceeds_dmm20m frame_bytes=%u max=%u\n",
                     frame_bytes, AP_DMM_UNIT_BYTES - 4096U);
        return -1;
    }
    if (dmm_slots == 1U && frame_bytes >= 65536U) {
        dmm_stripes  = 4U;
        stripe_bytes = (((frame_bytes + dmm_stripes - 1U) / dmm_stripes) + 4095U) & ~4095U;
        slot_stride  = stripe_bytes;
        dmm_slots    = (AP_DMM_UNIT_BYTES - 4096U) / slot_stride;
        if (dmm_slots > DMM_MAX_SLOTS) dmm_slots = DMM_MAX_SLOTS;
    } else if (dmm_slots > 3U) {
        dmm_slots = 3U;
    }
    uint32_t alloc_bytes = dmm_slots * slot_stride + 4096U;
    uint32_t dmm_handle = 0U;
    uint64_t ap_phys = g_api.dmm_alloc(alloc_bytes, &dmm_handle);
    if (!ap_phys || ap_phys < AP_DMM_PHYS_MIN || ap_phys > AP_DMM_PHYS_MAX - alloc_bytes) {
        if (ap_phys && dmm_handle) g_api.dmm_free(dmm_handle);
        write_status("state=ERROR error=dmm_alloc_failed frame_bytes=%u slots=%u bytes=%u\n",
                     frame_bytes, dmm_slots, alloc_bytes);
        return -1;
    }
    uint64_t probe_phys = ap_phys + (uint64_t)dmm_slots * (uint64_t)slot_stride;

    int mem_cached_fd = open("/dev/mem", O_RDWR);
    int mem_sync_fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (mem_cached_fd < 0 || mem_sync_fd < 0) {
        if (mem_cached_fd >= 0) close(mem_cached_fd);
        if (mem_sync_fd >= 0) close(mem_sync_fd);
        g_api.dmm_free(dmm_handle);
        write_status("state=ERROR error=open_dev_mem errno=%d\n", errno);
        return -1;
    }

    size_t page = (size_t)sysconf(_SC_PAGESIZE);
    uint64_t map_off = ap_phys & ~((uint64_t)page - 1ULL);
    size_t pad = (size_t)(ap_phys - map_off);
    size_t map_len = (pad + alloc_bytes + page - 1U) & ~(page - 1U);

    void *cached_base = mmap(NULL, map_len, PROT_READ | PROT_WRITE, MAP_SHARED, mem_cached_fd, (off_t)map_off);
    void *sync_base   = mmap(NULL, map_len, PROT_READ | PROT_WRITE, MAP_SHARED, mem_sync_fd, (off_t)map_off);
    if (cached_base == MAP_FAILED || sync_base == MAP_FAILED) {
        if (cached_base != MAP_FAILED) munmap(cached_base, map_len);
        if (sync_base != MAP_FAILED) munmap(sync_base, map_len);
        close(mem_cached_fd);
        close(mem_sync_fd);
        g_api.dmm_free(dmm_handle);
        write_status("state=ERROR error=mmap_failed errno=%d\n", errno);
        return -1;
    }
    unsigned char *va_cached = (unsigned char *)cached_base + pad;
    unsigned char *va_probe  = (unsigned char *)sync_base + pad + (size_t)dmm_slots * (size_t)slot_stride;

    uint32_t mem_avail_mb = read_mem_available_mb();
    uint32_t ring_mb = choose_safe_ring_mb(mem_avail_mb);
    unsigned char *ring_mem = NULL;
    while (ring_mb >= 16U) {
        ring_mem = (unsigned char *)alloc_aligned_4k((size_t)ring_mb * 1024U * 1024U);
        if (ring_mem) break;
        ring_mb -= 8U;
    }
    if (!ring_mem) {
        munmap(cached_base, map_len);
        munmap(sync_base, map_len);
        close(mem_cached_fd);
        close(mem_sync_fd);
        g_api.dmm_free(dmm_handle);
        write_status("state=ERROR error=ring_malloc_failed mem_mb=%u\n", mem_avail_mb);
        return -1;
    }
    for (size_t pf = 0U; pf < (size_t)ring_mb * 1024U * 1024U; pf += 4096U) {
        ring_mem[pf] = 0U;
    }

    rec_ctx_t ctx;
    memset(&ctx, 0, sizeof(ctx));
    ctx.ring_mem = ring_mem;
    ctx.ring_bytes = (size_t)ring_mb * 1024U * 1024U;
    char clip_stem[56];
    char wav_basename[64];
    clip_stem[0] = '\0';
    wav_basename[0] = '\0';
    snprintf(ctx.file_path, sizeof(ctx.file_path), "%s", clip_path);
    char dir_only[96];
    if (split_native_clip_path(ctx.file_path, 0, dir_only, clip_stem)) {
        store_ensure_dir(dir_only);
    }
    if (!clip_stem[0]) strcpy(clip_stem, "C0001");
    snprintf(wav_basename, sizeof(wav_basename), "%.55s.WAV", clip_stem);
    derive_wav_path_from_sraw(ctx.file_path, ctx.audio.wav_path);
    if (g_api.remove_fn) (void)g_api.remove_fn(ctx.file_path);

    int enter_rc = -1, pg_rc = -1;
    store_enter_rec(drive, &enter_rc, &pg_rc);

    int open_rc = g_api.open_fn(ctx.file_path, &ctx.fd, 6);
    if (open_rc != 0) {
        store_exit_rec(drive, enter_rc, pg_rc);
        free(ring_mem);
        munmap(cached_base, map_len);
        munmap(sync_base, map_len);
        close(mem_cached_fd);
        close(mem_sync_fd);
        g_api.dmm_free(dmm_handle);
        write_status("state=ERROR error=store_open_failed rc=0x%08x path=%s\n",
                     (unsigned)open_rc, ctx.file_path);
        return -1;
    }

    /* Read CP hardware SysV VFC period (0x01220824) and ProispDelay (0x00F436F8) via 64 B probe DMA */
    uint32_t init_vfc_period_us = 0U, vfc_num = 0U, vfc_den = 1000U;
    uint16_t proisp_dly_vfc = 0U, proisp_dly_sub = 0U;
    if (g_api.dma_transfer(0, (uint64_t)CP_SYSV_VFC_BLOCK_VA, probe_phys, 64U) == 0) {
        init_vfc_period_us = get_u32_le(va_probe + 36U); /* 0x01220824 */
        (void)vfc_period_us_to_rational(init_vfc_period_us, &vfc_num, &vfc_den);
    }
    if (g_api.dma_transfer(0, (uint64_t)CP_PROISP_DLY_BLOCK_VA, probe_phys, 64U) == 0) {
        proisp_dly_vfc = (uint16_t)va_probe[56] | ((uint16_t)va_probe[57] << 8);
        proisp_dly_sub = (uint16_t)va_probe[58] | ((uint16_t)va_probe[59] << 8);
    }
    uint32_t fps_num = 25000U, fps_den = 1000U;
    compute_exact_video_fps_rational(compute_strict_target_fps(), init_vfc_period_us, &fps_num, &fps_den);
    ctx.audio.vfc_period_us = init_vfc_period_us;
    ctx.audio.vfc_num = vfc_num;
    ctx.audio.vfc_den = vfc_den;

    uint32_t start_tc_bcd = 0U;
    uint64_t bext_time_ref = 0ULL;
    char datetime_str[24];
    datetime_str[0] = '\0';
    compute_tod_smpte_tc(fps_num, fps_den, &start_tc_bcd, &bext_time_ref, datetime_str);

    if (g_api.audio_api_ok) {
        ctx.audio.ring_mem = (unsigned char *)alloc_aligned_4k(AUDIO_RING_BYTES);
        if (ctx.audio.ring_mem) {
            ctx.audio.ring_bytes = AUDIO_RING_BYTES;
            ctx.audio.enabled = 1;
        }
    }

    p1_meta_snap_t p1_clip_snap;
    sample_p1_meta_from_appfw(&p1_clip_snap, 1);

    p2_gyro_state_t p2_gyro;
    p2_gyro_init(&p2_gyro);
    (void)p2_gyro_probe_delay(&p2_gyro, probe_phys, va_probe, mode_key, fps_num, fps_den);
    uint32_t gyro_poll_div = p2_gyro_poll_interval_frames(fps_num, fps_den, p2_gyro.lmb_delay);
    sraw_index_t sraw_idx;
    sraw_index_init(&sraw_idx);
    uint64_t clip_uid = 0ULL;

    build_sraw_header_v3_4096(
        ctx.ring_mem, mode_key, width, height, active_w, active_h, frame_bytes,
        0ULL, raw_fmt, fps_num, fps_den, init_vfc_period_us,
        0U, 0U, 0, start_tc_bcd, bext_time_ref,
        ctx.audio.enabled, card_slot_1based, is_sd,
        clip_stem, ctx.audio.enabled ? wav_basename : "", datetime_str,
        &p1_clip_snap, 0ULL, 0ULL, NULL, 0U);
    {
        sraw_tlv_writer_t stlv_init;
        sraw_stlv_init(&stlv_init, ctx.ring_mem);
        (void)sraw_stlv_finalize(&stlv_init, SRAW_STLV_STATE_DIRTY, SRAW_STLV_SEQ_HW_VFC_SKIP);
    }
    ctx.write_pos = (uint64_t)SRAW_HDR_BYTES;

    pthread_mutex_init(&ctx.mu, NULL);
    pthread_cond_init(&ctx.has_chunk, NULL);
    {
        pthread_condattr_t sp_attr;
        pthread_condattr_init(&sp_attr);
        (void)pthread_condattr_setclock(&sp_attr, CLOCK_MONOTONIC);
        pthread_cond_init(&ctx.has_space, &sp_attr);
        pthread_condattr_destroy(&sp_attr);
    }

    pthread_t writer_tid;
    if (pthread_create(&writer_tid, NULL, sd_writer_thread, &ctx) != 0) {
        sraw_index_free(&sraw_idx);
        if (ctx.audio.ring_mem) free(ctx.audio.ring_mem);
        g_api.close_fn(ctx.fd);
        (void)g_api.remove_fn(ctx.file_path);
        store_exit_rec(drive, enter_rc, pg_rc);
        pthread_mutex_destroy(&ctx.mu);
        pthread_cond_destroy(&ctx.has_chunk);
        pthread_cond_destroy(&ctx.has_space);
        free(ring_mem);
        munmap(cached_base, map_len);
        munmap(sync_base, map_len);
        close(mem_cached_fd);
        close(mem_sync_fd);
        g_api.dmm_free(dmm_handle);
        write_status("state=ERROR error=pthread_create_failed\n");
        return -1;
    }

    dmm_pipe_t *pipe = (dmm_pipe_t *)calloc(1U, sizeof(*pipe));
    if (!pipe) {
        pthread_mutex_lock(&ctx.mu);
        ctx.producer_done = 1;
        pthread_cond_broadcast(&ctx.has_chunk);
        pthread_mutex_unlock(&ctx.mu);
        pthread_join(writer_tid, NULL);
        sraw_index_free(&sraw_idx);
        if (ctx.audio.ring_mem) free(ctx.audio.ring_mem);
        g_api.close_fn(ctx.fd);
        (void)g_api.remove_fn(ctx.file_path);
        store_exit_rec(drive, enter_rc, pg_rc);
        pthread_mutex_destroy(&ctx.mu);
        pthread_cond_destroy(&ctx.has_chunk);
        pthread_cond_destroy(&ctx.has_space);
        free(ring_mem);
        munmap(cached_base, map_len);
        munmap(sync_base, map_len);
        close(mem_cached_fd);
        close(mem_sync_fd);
        g_api.dmm_free(dmm_handle);
        write_status("state=ERROR error=pipe_malloc_failed\n");
        return -1;
    }
    pthread_mutex_init(&pipe->mu, NULL);
    pthread_cond_init(&pipe->cv_job, NULL);
    {
        pthread_condattr_t cattr;
        pthread_condattr_init(&cattr);
        pthread_condattr_setclock(&cattr, CLOCK_MONOTONIC);
        pthread_cond_init(&pipe->cv_slot_free, &cattr);
        pthread_condattr_destroy(&cattr);
    }
    pipe->num_slots      = dmm_slots;
    pipe->num_stripes    = dmm_stripes;
    pipe->ctx            = &ctx;
    pipe->sraw_idx       = &sraw_idx;
    pipe->va_cached_base = va_cached;
    pipe->slot_stride    = slot_stride;
    pipe->frame_bytes    = frame_bytes;

    pthread_t copy_tid;
    if (pthread_create(&copy_tid, NULL, dmm_copy_thread, pipe) != 0) {
        pthread_mutex_lock(&ctx.mu);
        ctx.producer_done = 1;
        pthread_cond_broadcast(&ctx.has_chunk);
        pthread_mutex_unlock(&ctx.mu);
        pthread_join(writer_tid, NULL);
        pthread_mutex_destroy(&pipe->mu);
        pthread_cond_destroy(&pipe->cv_job);
        pthread_cond_destroy(&pipe->cv_slot_free);
        free(pipe);
        sraw_index_free(&sraw_idx);
        if (ctx.audio.ring_mem) free(ctx.audio.ring_mem);
        g_api.close_fn(ctx.fd);
        (void)g_api.remove_fn(ctx.file_path);
        store_exit_rec(drive, enter_rc, pg_rc);
        pthread_mutex_destroy(&ctx.mu);
        pthread_cond_destroy(&ctx.has_chunk);
        pthread_cond_destroy(&ctx.has_space);
        free(ring_mem);
        munmap(cached_base, map_len);
        munmap(sync_base, map_len);
        close(mem_cached_fd);
        close(mem_sync_fd);
        g_api.dmm_free(dmm_handle);
        write_status("state=ERROR error=copy_pthread_create_failed\n");
        return -1;
    }

    int abort_early = (__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) ||
                       __atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) ||
                       __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE));

    /* Play native MP4 REC_START beep (honoring Silent Mode & Audio Signals) before audio capture starts;
     * when speaker actually plays the ~110 ms start tone, wait 130 ms so it never bleeds into .WAV 0.00 s. */
    if (!abort_early && play_rec_beep(0) == 0 && ctx.audio.enabled) {
        struct timespec bslp = { 0, 130000000L };
        nanosleep(&bslp, NULL);
    }

    pthread_t audio_tid;
    int audio_thread_started = 0;
    if (!abort_early && ctx.audio.enabled) {
        if (pthread_create(&audio_tid, NULL, adt_audio_rec_thread, &ctx) == 0) {
            audio_thread_started = 1;
        }
    }

    int pcidma_fd = -1;
    if (pcidma_addr_direct_ok(slot_addr[0]) && (!dual_slot || pcidma_addr_direct_ok(slot_addr[1]))) {
        pcidma_fd = open("/dev/pcidma", O_RDWR);
    }
    int pcidma_direct = (pcidma_fd >= 0) ? 1 : 0;
    int rt_ok = set_thread_prio(3, -10);
    set_thread_cpu_mask((1U << 1) | (1U << 3)); /* Flexible CPU 1/3 pool (PCIeDMAC IRQ 198 on CPU3) */
    char xhci_irq_cpu[16];
    strcpy(xhci_irq_cpu, "none");
    pid_t usbstor_pid = -1;
    int usbstor_rt = -1;
    pid_t xhci_irq_pid = -1;
#if !RAWREC_ENABLE_INTERNAL_MEDIA
    raw_store_status_t st_start;
    store_get_status(&st_start);
    set_irq_affinity_mask(216U, "4\n", xhci_irq_cpu, sizeof(xhci_irq_cpu)); /* Move xHCI IRQ 216 to CPU2 */
    /* Live A7M4 kernel runs forced threaded IRQs (irq/216-xhci-hc): co-locate on CPU2 preserving stock RT prio. */
    xhci_irq_pid = find_kthread_by_comm("irq/216-xhci-hc");
    set_pid_cpu_affinity(xhci_irq_pid, 1U << 2);
    if (!st_start.is_uasp) {
        /* BOT only: co-locate usb-storage kthread on CPU2 above capture/copy RT threads. */
        usbstor_pid = find_kthread_by_comm("usb-storage");
        usbstor_rt = tune_pid_sched(usbstor_pid, 1U << 2, 4);
    }
#endif

    uint64_t prev_head[2] = { 0ULL, 0ULL };
    for (int s = 0; s < 2; ++s) {
        if (fast_cp_ddr_read(pcidma_fd, slot_addr[s], probe_phys, PROBE_BYTES) == 0) {
            prev_head[s] = fnv1a_64(va_probe, PROBE_BYTES);
        }
    }

    uint64_t start_ns = now_ns();
    uint64_t start_rt_ns = 0ULL;
    uint32_t ring_peak_pct_x100 = 0U;
    uint64_t last_report_ns = start_ns;
    uint64_t last_trigger_ns = start_ns;
    uint64_t first_frame_ns = 0ULL, last_frame_ns = 0ULL;
    uint64_t bytes_at_10s = 0ULL, ns_at_10s = 0ULL;
    uint64_t frames_captured = 0ULL, dmm_drops = 0ULL, dma_errors = 0ULL;
    int stopped_for_slow_ssd = 0;
    uint64_t total_probes = 0ULL;
    uint64_t prev_trig_ns = 0ULL;
    uint64_t est_period_ns = 0ULL;
    uint32_t adaptive_warmup = 3U;
    double sum_dma_ms = 0.0, max_dma_ms = 0.0;
    int expected_slot = -1;
    int last_trigger_slot = -1;
    uint32_t next_dmm_slot = 0U;
    unsigned char drop_gyro_buf[P2_GYRO_INLINE_MAX];
    uint8_t drop_gyro_slots = 0U;
    uint16_t drop_gyro_bytes = 0U;
    struct timespec poll_slp = { 0, pcidma_direct ? 150000L : 400000L }; /* 0.15 ms direct / 0.4 ms fallback */

    g_led_cur_on = -1;
    g_led_last_toggle_ns = 0ULL;
    if (!__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
        led_set_tally(1);
        __atomic_store_n(&g_ui_rec_sec, 0U, __ATOMIC_RELAXED);
        __atomic_store_n(&g_ui_drawn_sec, 0xFFFFFFFFU, __ATOMIC_RELEASE);
        __atomic_store_n(&g_ui_thread_tid, (pid_t)0, __ATOMIC_RELEASE);
        __atomic_store_n(&g_ui_thread_pinned, 0, __ATOMIC_RELEASE);
        __atomic_store_n(&g_ui_frame_dim, 0U, __ATOMIC_RELAXED);
        __atomic_store_n(&g_ui_rec_start_ns, start_ns, __ATOMIC_RELEASE);
        __atomic_store_n(&g_ui_rec_show, 1, __ATOMIC_RELEASE);
        rawrec_kick_ui();
    }

    rec_ui_ticker_t ui_tk;
    memset(&ui_tk, 0, sizeof(ui_tk));
    pthread_mutex_init(&ui_tk.mu, NULL);
    pthread_condattr_t ui_cv_attr;
    pthread_condattr_init(&ui_cv_attr);
    (void)pthread_condattr_setclock(&ui_cv_attr, CLOCK_MONOTONIC);
    pthread_cond_init(&ui_tk.cv, &ui_cv_attr);
    pthread_condattr_destroy(&ui_cv_attr);
    ui_tk.start_ns = start_ns;
    pthread_t ui_tk_tid;
    int ui_tk_started = 0;
    if (__atomic_load_n(&g_ui_rec_show, __ATOMIC_ACQUIRE)) {
        ui_tk_started = (pthread_create(&ui_tk_tid, NULL, rec_ui_ticker_thread, &ui_tk) == 0) ? 1 : 0;
    }

    write_status("state=RECORDING file=%s drive=%c mrec=%d pg=%d raw_fmt=%u dmm_slots=%u dmm_stripes=%u pcidma_direct=%d qd2=%d ring_mb=%u io_chunk=%u frame_bytes=%u\n",
                 ctx.file_path, drive, enter_rc, pg_rc, raw_fmt ? raw_fmt : 6U, dmm_slots, dmm_stripes, pcidma_direct, ctx.qd2_used, ring_mb, WRITER_MIN_IO_CHUNK, frame_bytes);

    while (!__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) &&
           !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
        pthread_mutex_lock(&ctx.mu);
        int io_err = ctx.io_error;
        uint64_t used_now = ctx.write_pos - ctx.read_pos;
        uint64_t cur_written_bytes = ctx.read_pos;
        pthread_mutex_unlock(&ctx.mu);
        if (io_err) break;
        if (__atomic_load_n(&pipe->slow_stop_req, __ATOMIC_ACQUIRE)) {
            stopped_for_slow_ssd = 1;
            break;
        }

        uint64_t t_loop = now_ns();
        if (ns_at_10s == 0ULL && t_loop - start_ns >= 10000000000ULL) {
            ns_at_10s = t_loop;
            bytes_at_10s = cur_written_bytes;
        }
        uint32_t ring_pct = (uint32_t)((used_now * 100ULL) / (uint64_t)ctx.ring_bytes);
        uint32_t ring_pct_x100 = (uint32_t)((used_now * 10000ULL) / (uint64_t)ctx.ring_bytes);
        if (ring_pct_x100 > ring_peak_pct_x100) ring_peak_pct_x100 = ring_pct_x100;
        uint64_t total_drops_now = dmm_drops + __atomic_load_n(&pipe->ring_drops, __ATOMIC_RELAXED);
        __atomic_store_n(&ui_tk.ring_pct, ring_pct, __ATOMIC_RELAXED);
        __atomic_store_n(&ui_tk.drops, total_drops_now, __ATOMIC_RELAXED);

        int triggered_slot = -1;
        uint64_t poll_t = now_ns();
        if (!dual_slot) {
            ++total_probes;
            if (fast_cp_ddr_read(pcidma_fd, slot_addr[0], probe_phys, PROBE_BYTES) == 0) {
                uint64_t h = fnv1a_64(va_probe, PROBE_BYTES);
                if (h != prev_head[0]) {
                    prev_head[0] = h;
                    triggered_slot = 0;
                }
            }
        } else if (expected_slot >= 0 && (poll_t - last_trigger_ns) < 120000000ULL) {
            int s = expected_slot;
            ++total_probes;
            if (fast_cp_ddr_read(pcidma_fd, slot_addr[s], probe_phys, PROBE_BYTES) == 0) {
                uint64_t h = fnv1a_64(va_probe, PROBE_BYTES);
                if (h != prev_head[s]) {
                    prev_head[s] = h;
                    triggered_slot = s;
                }
            }
        } else {
            for (int s = 0; s < 2; ++s) {
                ++total_probes;
                if (fast_cp_ddr_read(pcidma_fd, slot_addr[s], probe_phys, PROBE_BYTES) != 0) continue;
                uint64_t h = fnv1a_64(va_probe, PROBE_BYTES);
                if (h != prev_head[s]) {
                    prev_head[s] = h;
                    triggered_slot = s;
                    break;
                }
            }
        }

        if (triggered_slot < 0) {
            nanosleep(&poll_slp, NULL);
            continue;
        }

        last_trigger_ns = poll_t;
        if (dual_slot) expected_slot = 1 - triggered_slot;

        int read_slot = dual_slot ? (1 - triggered_slot) : 0;
        /* Anti-tear / anti-inversion guard in dual_slot mode: probe read_slot (256 B, ~10 us)
         * before starting frame DMA; if both slots flipped, resync instead of tearing. */
        if (dual_slot && fast_cp_ddr_read(pcidma_fd, slot_addr[read_slot], probe_phys, PROBE_BYTES) == 0) {
            uint64_t h_other = fnv1a_64(va_probe, PROBE_BYTES);
            if (h_other != prev_head[read_slot]) {
                prev_head[read_slot] = h_other;
                expected_slot = -1;
                ++dmm_drops;
                adaptive_warmup = 3U;
                prev_trig_ns = 0ULL;
                if (frames_captured > 0ULL && gyro_poll_div == 1U &&
                    drop_gyro_bytes < (uint16_t)(sizeof(drop_gyro_buf) - 64U)) {
                    uint8_t ds = 0U;
                    uint16_t db = 0U;
                    uint32_t d_ts = (uint32_t)((poll_t - first_frame_ns) / 1000ULL);
                    (void)p2_gyro_poll_inline(&p2_gyro, probe_phys, va_probe, (uint32_t)frames_captured, d_ts,
                                              drop_gyro_buf + drop_gyro_bytes,
                                              (uint32_t)(sizeof(drop_gyro_buf) - drop_gyro_bytes), &ds, &db);
                    drop_gyro_slots = (uint8_t)(drop_gyro_slots + ds);
                    drop_gyro_bytes = (uint16_t)(drop_gyro_bytes + db);
                }
                continue;
            }
        }

        uint64_t ts = now_ns();
        double frame_dma_ms = 0.0;
        int final_slot = -1;
        uint32_t final_off = 0U;
        uint32_t final_len = 0U;
        int frame_aborted = 0;
        int frame_dma_err = 0;

        for (uint32_t s = 0U; s < dmm_stripes; ++s) {
            uint32_t s_off = s * stripe_bytes;
            uint32_t s_len = (s + 1U < dmm_stripes) ? stripe_bytes : (frame_bytes - s_off);
            int chosen_slot = -1;
            pthread_mutex_lock(&pipe->mu);
            struct timespec slot_dl;
            int have_dl = 0;
            for (;;) {
                if (pipe->q_count + 2U <= DMM_QUEUE_CAP) {
                    for (uint32_t k = 0U; k < dmm_slots; ++k) {
                        uint32_t cand = (next_dmm_slot + k) % dmm_slots;
                        if (!pipe->slot_busy[cand]) {
                            chosen_slot = (int)cand;
                            pipe->slot_busy[cand] = 1;
                            next_dmm_slot = (cand + 1U) % dmm_slots;
                            break;
                        }
                    }
                }
                if (chosen_slot >= 0 ||
                    __atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) ||
                    __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) ||
                    __atomic_load_n(&pipe->slow_stop_req, __ATOMIC_ACQUIRE)) break;
                if (!have_dl) {
                    clock_gettime(CLOCK_MONOTONIC, &slot_dl);
                    slot_dl.tv_nsec += 8000000L; /* 8 ms (> 4 ms copy ring_wait_for_space) */
                    if (slot_dl.tv_nsec >= 1000000000L) {
                        slot_dl.tv_sec += 1;
                        slot_dl.tv_nsec -= 1000000000L;
                    }
                    have_dl = 1;
                }
                if (pthread_cond_timedwait(&pipe->cv_slot_free, &pipe->mu, &slot_dl) == ETIMEDOUT) break;
            }
            pthread_mutex_unlock(&pipe->mu);

            if (chosen_slot < 0) {
                frame_aborted = 1;
                if (s > 0U) {
                    dmm_job_t ab;
                    memset(&ab, 0, sizeof(ab));
                    ab.slot_idx    = DMM_MAX_SLOTS;
                    ab.stripe_idx  = (uint8_t)s;
                    ab.num_stripes = (uint8_t)dmm_stripes;
                    ab.abort_frame = 1U;
                    pthread_mutex_lock(&pipe->mu);
                    if (pipe->q_count < DMM_QUEUE_CAP) {
                        pipe->jobs[pipe->q_tail] = ab;
                        pipe->q_tail = (pipe->q_tail + 1U) % DMM_QUEUE_CAP;
                        pipe->q_count++;
                        pthread_cond_signal(&pipe->cv_job);
                    }
                    pthread_mutex_unlock(&pipe->mu);
                }
                break;
            }

            uint64_t dst_phys = ap_phys + (uint64_t)(uint32_t)chosen_slot * (uint64_t)slot_stride;
            double d0 = now_sec();
            int rc = fast_cp_ddr_read(pcidma_fd, slot_addr[read_slot] + (uint64_t)s_off, dst_phys, s_len);
            double d1 = now_sec();
            if (rc != 0) {
                pthread_mutex_lock(&pipe->mu);
                pipe->slot_busy[chosen_slot] = 0;
                pthread_cond_signal(&pipe->cv_slot_free);
                if (s > 0U && pipe->q_count < DMM_QUEUE_CAP) {
                    dmm_job_t ab;
                    memset(&ab, 0, sizeof(ab));
                    ab.slot_idx    = DMM_MAX_SLOTS;
                    ab.stripe_idx  = (uint8_t)s;
                    ab.num_stripes = (uint8_t)dmm_stripes;
                    ab.abort_frame = 1U;
                    pipe->jobs[pipe->q_tail] = ab;
                    pipe->q_tail = (pipe->q_tail + 1U) % DMM_QUEUE_CAP;
                    pipe->q_count++;
                    pthread_cond_signal(&pipe->cv_job);
                }
                pthread_mutex_unlock(&pipe->mu);
                frame_dma_err = 1;
                break;
            }
            frame_dma_ms += (d1 - d0) * 1000.0;

            if (s + 1U < dmm_stripes) {
                /* Dispatch completed stripe immediately so copy thread overlaps remaining DMAs! */
                dmm_job_t sjob;
                memset(&sjob, 0, sizeof(sjob));
                sjob.slot_idx    = (uint32_t)chosen_slot;
                sjob.stripe_idx  = (uint8_t)s;
                sjob.num_stripes = (uint8_t)dmm_stripes;
                sjob.stripe_off  = s_off;
                sjob.stripe_len  = s_len;
                pthread_mutex_lock(&pipe->mu);
                if (pipe->q_count < DMM_QUEUE_CAP) {
                    pipe->jobs[pipe->q_tail] = sjob;
                    pipe->q_tail = (pipe->q_tail + 1U) % DMM_QUEUE_CAP;
                    pipe->q_count++;
                    pthread_cond_signal(&pipe->cv_job);
                } else {
                    pipe->slot_busy[chosen_slot] = 0;
                    frame_aborted = 1;
                }
                pthread_mutex_unlock(&pipe->mu);
                if (frame_aborted) break;
            } else {
                final_slot = chosen_slot;
                final_off  = s_off;
                final_len  = s_len;
            }
        }

        if (frame_dma_err) {
            ++dma_errors;
            continue;
        }
        if (frame_aborted || final_slot < 0) {
            if (__atomic_load_n(&pipe->slow_stop_req, __ATOMIC_ACQUIRE)) {
                stopped_for_slow_ssd = 1;
                break;
            }
            if (__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) ||
                __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
                break;
            }
            ++dmm_drops;
            adaptive_warmup = 3U;
            prev_trig_ns = 0ULL;
            if (frames_captured > 0ULL && gyro_poll_div == 1U &&
                drop_gyro_bytes < (uint16_t)(sizeof(drop_gyro_buf) - 64U)) {
                uint8_t ds = 0U;
                uint16_t db = 0U;
                uint32_t d_ts = (uint32_t)((poll_t - first_frame_ns) / 1000ULL);
                (void)p2_gyro_poll_inline(&p2_gyro, probe_phys, va_probe, (uint32_t)frames_captured, d_ts,
                                          drop_gyro_buf + drop_gyro_bytes,
                                          (uint32_t)(sizeof(drop_gyro_buf) - drop_gyro_bytes), &ds, &db);
                drop_gyro_slots = (uint8_t)(drop_gyro_slots + ds);
                drop_gyro_bytes = (uint16_t)(drop_gyro_bytes + db);
            }
            continue;
        }

        sum_dma_ms += frame_dma_ms;
        if (frame_dma_ms > max_dma_ms) max_dma_ms = frame_dma_ms;

        p1_meta_snap_t f_p1;
        sample_p1_meta_from_appfw(&f_p1, (frames_captured == 0ULL) ? 1 : 0);
        if (frames_captured == 0ULL) {
            first_frame_ns = ts;
            p1_clip_snap = f_p1;
            compute_tod_smpte_tc_ex(fps_num, fps_den, &start_tc_bcd, &bext_time_ref, datetime_str, &start_rt_ns);
            clip_uid = (((uint64_t)start_tc_bcd << 32) ^ (ts & 0xFFFFFFFFULL)) | 1ULL;
            uint32_t fv_vfc = 0U, fv_per = init_vfc_period_us;
            int fv_ok = 0;
            if (g_api.dma_transfer(0, (uint64_t)CP_SYSV_VFC_BLOCK_VA, probe_phys, 64U) == 0) {
                fv_vfc = get_u32_le(va_probe + 8U) & 0xFFFFFFU;
                uint32_t p_now = get_u32_le(va_probe + 36U);
                if (p_now >= 8000U && p_now <= 25000U) fv_per = p_now;
                fv_ok = 1;
            }
            uint32_t vn = vfc_num, vd = vfc_den;
            if (fv_ok && fv_per != init_vfc_period_us) {
                (void)vfc_period_us_to_rational(fv_per, &vn, &vd);
            }
            pthread_mutex_lock(&ctx.mu);
            ctx.audio.first_video_ns = ts;
            ctx.audio.first_video_vfc = fv_vfc;
            ctx.audio.first_video_vfc_valid = fv_ok;
            ctx.audio.vfc_period_us = fv_per;
            ctx.audio.vfc_num = vn;
            ctx.audio.vfc_den = vd;
            ctx.audio.video_started = 1;
            pthread_mutex_unlock(&ctx.mu);
        }
        last_frame_ns = ts;

        uint32_t frame_ts_us = (uint32_t)((ts - first_frame_ns) / 1000ULL);
        dmm_job_t job;
        memset(&job, 0, sizeof(job));
        job.slot_idx    = (uint32_t)final_slot;
        job.stripe_idx  = (uint8_t)(dmm_stripes - 1U);
        job.num_stripes = (uint8_t)dmm_stripes;
        job.stripe_off  = final_off;
        job.stripe_len  = final_len;
        job.frame_seq   = (uint32_t)(frames_captured + dmm_drops + dma_errors);
        job.ts_ns       = ts;
        job.p1          = f_p1;
        job.gyro_slots  = 0U;
        job.gyro_bytes  = 0U;
        if (drop_gyro_bytes > 0U) {
            memcpy(job.gyro_buf, drop_gyro_buf, drop_gyro_bytes);
            job.gyro_slots = drop_gyro_slots;
            job.gyro_bytes = drop_gyro_bytes;
            drop_gyro_slots = 0U;
            drop_gyro_bytes = 0U;
        }
        /* Poll CP LMB IMU at the delay-matched frame divider (1 at <=35p / D>=3, 2 at 50/60p,
         * 3 at 100/120p) so delta stays strictly <= max_backtrack with zero live-slot reads. */
        if (frames_captured == 0ULL || (frames_captured % (uint64_t)gyro_poll_div) == 0ULL) {
            uint8_t ns = 0U;
            uint16_t nb = 0U;
            job.lmb_seq = p2_gyro_poll_inline(&p2_gyro, probe_phys, va_probe,
                                              (uint32_t)frames_captured, frame_ts_us,
                                              job.gyro_buf + job.gyro_bytes,
                                              (uint32_t)(sizeof(job.gyro_buf) - job.gyro_bytes),
                                              &ns, &nb);
            job.gyro_slots = (uint8_t)(job.gyro_slots + ns);
            job.gyro_bytes = (uint16_t)(job.gyro_bytes + nb);
        } else {
            job.lmb_seq = p2_gyro.last_lmb_seq;
        }
        job.f_flags    = (uint8_t)(((last_trigger_slot == triggered_slot) ? SRAW_FFLAG_SAME_SLOT : 0U) |
                                   ((f_p1.flags & P1_FLAG_PRESENT) ? SRAW_FFLAG_P1_PRESENT : 0U) |
                                   ((job.gyro_bytes > 0U) ? SRAW_FFLAG_GYRO_INLINE : 0U) |
                                   ((read_slot & 1) ? SRAW_FFLAG_SLOT_ID_BIT : 0U));

        /* Hand off to async copy thread (~0.01 ms) and immediately return to VSYNC poll! */
        pthread_mutex_lock(&pipe->mu);
        if (frames_captured == 0ULL) pipe->first_frame_ns = first_frame_ns;
        if (pipe->q_count < DMM_QUEUE_CAP) {
            pipe->jobs[pipe->q_tail] = job;
            pipe->q_tail = (pipe->q_tail + 1U) % DMM_QUEUE_CAP;
            pipe->q_count++;
            pthread_cond_signal(&pipe->cv_job);
        } else {
            pipe->slot_busy[final_slot] = 0;
            pthread_cond_signal(&pipe->cv_slot_free);
        }
        pthread_mutex_unlock(&pipe->mu);

        last_trigger_slot = triggered_slot;
        ++frames_captured;

        /* Update conservative frame-period estimate for two-stage adaptive VSYNC sleep. */
        if (prev_trig_ns > 0ULL && poll_t > prev_trig_ns) {
            uint64_t dt = poll_t - prev_trig_ns;
            if (dt >= 8000000ULL && dt <= 50000000ULL) {
                if (est_period_ns == 0ULL || dt < est_period_ns) {
                    est_period_ns = dt;
                } else if (dt < (est_period_ns * 3ULL) / 2ULL) {
                    est_period_ns = (est_period_ns * 7ULL + dt) / 8ULL;
                }
            }
        }
        prev_trig_ns = poll_t;
        if (adaptive_warmup > 0U) {
            --adaptive_warmup;
        }

        if (ts - last_report_ns >= 2000000000ULL) {
            double el = (double)(ts - start_ns) * 1e-9;
            double mbs = el > 0.0 ? ((double)cur_written_bytes / (el * 1e6)) : 0.0;
            uint64_t drops_rep = dmm_drops + __atomic_load_n(&pipe->ring_drops, __ATOMIC_RELAXED);
            write_status(
                "state=RECORDING file=%s elapsed_s=%.1f frames_captured=%" PRIu64
                " ring_drops=%" PRIu64 " ring_used_mb=%.1f/%u sd_mbs=%.2f\n",
                ctx.file_path, el, frames_captured, drops_rep,
                (double)used_now / (1024.0 * 1024.0), ring_mb, mbs);
            last_report_ns = ts;
        }

        /* Stage-1 coarse sleep: sleep out up to 75% of estimated frame period (leaving >= 4 ms
         * guard window before next VSYNC) in <= 5 ms stop-responsive chunks, then resume fine
         * 150 us polling near VSYNC. Cuts idle PCIe probe rate 5-10x at 24p/30p with zero jitter. */
        if (adaptive_warmup == 0U && est_period_ns >= 8000000ULL) {
            uint64_t wake_off = (est_period_ns * 3ULL) / 4ULL;
            if (est_period_ns > 4000000ULL && wake_off > est_period_ns - 4000000ULL) {
                wake_off = est_period_ns - 4000000ULL;
            }
            uint64_t target_ns = poll_t + wake_off;
            while (!__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) &&
                   !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) &&
                   !__atomic_load_n(&pipe->slow_stop_req, __ATOMIC_ACQUIRE)) {
                uint64_t now_c = now_ns();
                if (now_c >= target_ns) break;
                uint64_t rem = target_ns - now_c;
                if (rem > 5000000ULL) rem = 5000000ULL;
                struct timespec cslp = { 0, (long)rem };
                nanosleep(&cslp, NULL);
            }
        }
    }

    if (ui_tk_started) {
        pthread_mutex_lock(&ui_tk.mu);
        ui_tk.stop = 1;
        pthread_cond_broadcast(&ui_tk.cv);
        pthread_mutex_unlock(&ui_tk.mu);
        pthread_join(ui_tk_tid, NULL);
    }
    pthread_mutex_destroy(&ui_tk.mu);
    pthread_cond_destroy(&ui_tk.cv);

    __atomic_store_n(&g_ui_rec_show, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_ui_rec_start_ns, 0ULL, __ATOMIC_RELEASE);
    __atomic_store_n(&g_ui_rec_sec, 0U, __ATOMIC_RELAXED);
    __atomic_store_n(&g_ui_drawn_sec, 0xFFFFFFFFU, __ATOMIC_RELEASE);
    __atomic_store_n(&g_ui_frame_dim, 0U, __ATOMIC_RELAXED);
    {
        pid_t ui_tid = __atomic_exchange_n(&g_ui_thread_tid, (pid_t)0, __ATOMIC_ACQ_REL);
        __atomic_store_n(&g_ui_thread_pinned, 0, __ATOMIC_RELEASE);
        if (ui_tid > 0) set_pid_cpu_affinity(ui_tid, 0U);
    }
    rawrec_kick_ui();

    uint64_t t_stop0 = now_ns();
    /* Final P2 gyro tail drain IMMEDIATELY after capture loop exits (BEFORE pthread_join(copy_tid),
     * stop beep, WAV or ring flush so slow-card copy_tid backpressure can never overrun LMB ring). */
    unsigned char tail_gyro_buf[P2_GYRO_INLINE_MAX];
    uint8_t tail_gyro_slots = 0U;
    uint16_t tail_gyro_bytes = 0U;
    if (drop_gyro_bytes > 0U) {
        memcpy(tail_gyro_buf, drop_gyro_buf, drop_gyro_bytes);
        tail_gyro_slots = drop_gyro_slots;
        tail_gyro_bytes = drop_gyro_bytes;
        drop_gyro_slots = 0U;
        drop_gyro_bytes = 0U;
    }
    if (frames_captured > 0ULL && tail_gyro_bytes < (uint16_t)(sizeof(tail_gyro_buf) - 64U)) {
        uint8_t ts_s = 0U;
        uint16_t ts_b = 0U;
        uint32_t tail_ts_us = (uint32_t)((now_ns() - first_frame_ns) / 1000ULL);
        (void)p2_gyro_poll_inline(&p2_gyro, probe_phys, va_probe, (uint32_t)frames_captured, tail_ts_us,
                                  tail_gyro_buf + tail_gyro_bytes,
                                  (uint32_t)(sizeof(tail_gyro_buf) - tail_gyro_bytes),
                                  &ts_s, &ts_b);
        tail_gyro_slots = (uint8_t)(tail_gyro_slots + ts_s);
        tail_gyro_bytes = (uint16_t)(tail_gyro_bytes + ts_b);
    }

    /* Drain all in-flight DMM slots through copy thread before stopping writer */
    pthread_mutex_lock(&pipe->mu);
    pipe->done = 1;
    pthread_cond_broadcast(&pipe->cv_job);
    pthread_mutex_unlock(&pipe->mu);
    pthread_join(copy_tid, NULL);
    uint64_t frames_copied = pipe->frames_copied;
    uint64_t pipe_ring_drops = pipe->ring_drops;
    uint64_t pipe_drops_in_clip = pipe->drops_before_last_commit;
    int      pipe_slow_stop = pipe->slow_stop_req;
    uint64_t first_rdrop_ns = pipe->first_rdrop_ns;
    uint64_t ring_drops = dmm_drops + pipe_ring_drops;
    uint64_t clip_drops = dmm_drops + pipe_drops_in_clip;
    double sum_copy_ms = pipe->sum_copy_ms;
    double max_copy_ms = pipe->max_copy_ms;
    pthread_mutex_destroy(&pipe->mu);
    pthread_cond_destroy(&pipe->cv_job);
    pthread_cond_destroy(&pipe->cv_slot_free);
    free(pipe);
    pipe = NULL;

    if (audio_thread_started) {
        ctx.audio.stop_audio = 1;
        pthread_join(audio_tid, NULL);
    }
    /* Play native MP4 REC_STOP beep AFTER audio capture stops so it never bleeds into the .WAV tail */
    if (!__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) &&
        frames_captured > 0ULL) {
        play_rec_beep(1);
    }
    uint64_t t_stop1 = now_ns();

    uint64_t target_pcm = compute_target_wav_pcm_bytes(frames_copied, fps_num, fps_den);
    pthread_mutex_lock(&ctx.mu);
    uint64_t actual_pcm = ctx.audio.write_pos;
    if (target_pcm > 0ULL && actual_pcm > 0ULL) {
        if (actual_pcm >= target_pcm || (target_pcm - actual_pcm) <= 48000ULL) {
            ctx.audio.target_pcm_bytes = target_pcm;
        }
    }
    ctx.producer_done = 1;
    pthread_cond_broadcast(&ctx.has_chunk);
    pthread_mutex_unlock(&ctx.mu);
    pthread_join(writer_tid, NULL);
    uint64_t t_stop2 = now_ns();

    uint64_t frames_written = (uint64_t)sraw_index_count_written(&sraw_idx, ctx.read_pos);
    /* If sraw_idx hit OOM mid-recording but zero I/O errors occurred, all copied frames reached disk */
    if (ctx.io_error == 0 && sraw_idx.oom && frames_copied > frames_written) {
        frames_written = frames_copied;
    }
    uint64_t exact_pcm = compute_target_wav_pcm_bytes(frames_written, fps_num, fps_den);
    if (ctx.io_error != 0) {
        /* Device failed or was hot-unplugged: stop all subsequent exFAT FAT/Bitmap/dir metadata commits. */
        store_mark_io_aborted();
    }
    store_exit_rec(drive, enter_rc, pg_rc);
    uint64_t t_stop3 = now_ns();

    /* Finalize .WAV outside VPG/MovieRec with exact matching BWF bext TimeReference
     * (WAV_MAX_PCM_BYTES = 0xFFFFF004U ensures RIFF size = pcm + 0xFF8 never wraps uint32_t). */
    const uint64_t wav_max_pcm = 0xFFFFF004ULL;
    int wav_ok = 0;
    int wav_spilled = ctx.audio.wav_open;
    if (ctx.audio.wav_open) {
        if (ctx.io_error == 0 && frames_written > 0ULL &&
            !ctx.audio.wav_io_error && ctx.audio.wav_pcm_written > 0ULL &&
            ctx.audio.wav_pcm_written <= wav_max_pcm && g_api.seek_fn) {
            /* P0-3: If spilled WAV overshot written video duration (e.g. video frame drops),
             * truncate WAV in-place before patching 4096 B header so A/V durations match exactly. */
            if (exact_pcm > 0ULL && ctx.audio.wav_pcm_written > exact_pcm) {
                if (store_truncate_file(ctx.audio.wav_fd, (uint64_t)WAV_HDR_ALIGNED_BYTES + exact_pcm) == 0) {
                    ctx.audio.wav_pcm_written = exact_pcm;
                    ctx.audio.target_pcm_bytes = exact_pcm;
                }
            }
            uint64_t seek_pos = 0ULL;
            int src = g_api.seek_fn(ctx.audio.wav_fd, 0LL, 0, &seek_pos);
            unsigned char *hdr4k = (unsigned char *)alloc_aligned_4k(WAV_HDR_ALIGNED_BYTES);
            int hwr = -1;
            if (src == 0 && hdr4k) {
                build_wav_header_4096(hdr4k, 48000U, 2U, 16U, (uint32_t)ctx.audio.wav_pcm_written,
                                      bext_time_ref, clip_stem, datetime_str, clip_uid);
                hwr = g_api.write_fn(ctx.audio.wav_fd, hdr4k, WAV_HDR_ALIGNED_BYTES);
            }
            if (hdr4k) free(hdr4k);
            int wcrc = g_api.close_fn(ctx.audio.wav_fd);
            if (src == 0 && hwr == (int)WAV_HDR_ALIGNED_BYTES && wcrc == 0) wav_ok = 1;
            else (void)g_api.remove_fn(ctx.audio.wav_path);
        } else {
            (void)g_api.close_fn(ctx.audio.wav_fd);
            (void)g_api.remove_fn(ctx.audio.wav_path);
        }
        ctx.audio.wav_open = 0;
    } else if (ctx.io_error == 0 && frames_written > 0ULL &&
               ctx.audio.enabled && !ctx.audio.wav_io_error &&
               ctx.audio.write_pos > ctx.audio.read_pos && ctx.audio.ring_mem) {
        uint64_t pcm_avail = ctx.audio.write_pos - ctx.audio.read_pos;
        if (exact_pcm > 0ULL && (pcm_avail >= exact_pcm || (exact_pcm - pcm_avail) <= 48000ULL)) {
            ctx.audio.target_pcm_bytes = exact_pcm;
        }
        uint64_t pcm_final = (ctx.audio.target_pcm_bytes > 0ULL) ? ctx.audio.target_pcm_bytes : pcm_avail;
        uint64_t pcm_copy  = (pcm_avail < pcm_final) ? pcm_avail : pcm_final;
        uint64_t pcm_pad   = (pcm_final > pcm_copy) ? (pcm_final - pcm_copy) : 0ULL;
        if (pcm_avail <= (uint64_t)ctx.audio.ring_bytes && pcm_final <= wav_max_pcm && pcm_pad <= 48000ULL) {
            (void)g_api.remove_fn(ctx.audio.wav_path);
            uint64_t wfd = 0ULL;
            if (g_api.open_fn(ctx.audio.wav_path, &wfd, 6) == 0) {
                unsigned char *hdr4k = (unsigned char *)alloc_aligned_4k(WAV_HDR_ALIGNED_BYTES);
                int werr = 0;
                if (!hdr4k) {
                    werr = 1;
                } else {
                    build_wav_header_4096(hdr4k, 48000U, 2U, 16U, (uint32_t)pcm_final,
                                          bext_time_ref, clip_stem, datetime_str, clip_uid);
                    if (g_api.write_fn(wfd, hdr4k, WAV_HDR_ALIGNED_BYTES) != (int)WAV_HDR_ALIGNED_BYTES) werr = 1;
                    free(hdr4k);
                }
                if (!werr) {
                    uint64_t rem = pcm_copy;
                    uint64_t pos = ctx.audio.read_pos;
                    while (rem > 0ULL) {
                        size_t off = (size_t)(pos % (uint64_t)ctx.audio.ring_bytes);
                        size_t first = ctx.audio.ring_bytes - off;
                        uint32_t n = (rem <= (uint64_t)first) ? (uint32_t)rem : (uint32_t)first;
                        if (n > 1048576U) n = 1048576U;
                        if (g_api.write_fn(wfd, ctx.audio.ring_mem + off, n) != (int)n) {
                            werr = 1;
                            break;
                        }
                        pos += (uint64_t)n;
                        rem -= (uint64_t)n;
                        ctx.audio.wav_pcm_written += (uint64_t)n;
                    }
                }
                if (!werr && pcm_pad > 0ULL) {
                    unsigned char *zbuf = (unsigned char *)calloc(1U, (size_t)pcm_pad);
                    if (!zbuf || g_api.write_fn(wfd, zbuf, (uint32_t)pcm_pad) != (int)pcm_pad) werr = 1;
                    else ctx.audio.wav_pcm_written += pcm_pad;
                    if (zbuf) free(zbuf);
                }
                int wcrc = g_api.close_fn(wfd);
                if (!werr && wcrc == 0) wav_ok = 1;
                else (void)g_api.remove_fn(ctx.audio.wav_path);
            }
        }
    }
    uint64_t t_stop4 = now_ns();

    /* Append EOF A7M4INDX (O(1) frame index + tail gyro), patch 4096 B SRAW v3 header & close .SRAW */
    int sraw_hdr_patched = 0;
    int indx_ok = 0;
    uint64_t index_offset = 0ULL;
    uint64_t eof_extra_bytes = 0ULL;
    if (ctx.io_error == 0 && frames_written > 0ULL && sraw_idx.entries && !sraw_idx.oom &&
        frames_written <= (uint64_t)sraw_idx.count) {
        uint32_t n_ent = (uint32_t)frames_written;
        unsigned char ihdr[SRAW_INDX_HDR_BYTES];
        sraw_index_build_hdr(ihdr, n_ent, sraw_idx.entries, tail_gyro_buf, (uint32_t)tail_gyro_bytes);
        int ierr = (g_api.write_fn(ctx.fd, ihdr, SRAW_INDX_HDR_BYTES) != (int)SRAW_INDX_HDR_BYTES);
        uint32_t rem = n_ent * SRAW_INDX_ENTRY_BYTES;
        uint32_t off = 0U;
        while (!ierr && rem > 0U) {
            uint32_t chunk = (rem > 1048576U) ? 1048576U : rem;
            if (g_api.write_fn(ctx.fd, sraw_idx.entries + off, chunk) != (int)chunk) {
                ierr = 1;
                break;
            }
            off += chunk;
            rem -= chunk;
        }
        if (!ierr && tail_gyro_bytes > 0U) {
            if (g_api.write_fn(ctx.fd, tail_gyro_buf, (uint32_t)tail_gyro_bytes) != (int)tail_gyro_bytes) {
                ierr = 1;
            }
        }
        if (!ierr) {
            index_offset = ctx.read_pos;
            eof_extra_bytes = (uint64_t)SRAW_INDX_HDR_BYTES +
                              (uint64_t)n_ent * (uint64_t)SRAW_INDX_ENTRY_BYTES +
                              (uint64_t)tail_gyro_bytes;
            indx_ok = 1;
        }
    }
    int gyro_ok = (p2_gyro.calib.slot_count > 0U) ? 1 : 0;
    uint32_t stlv_payload_bytes = 0U;
    if (ctx.io_error == 0 && frames_written > 0ULL && g_api.seek_fn) {
        uint64_t spos = 0ULL;
        if (g_api.seek_fn(ctx.fd, 0LL, 0, &spos) == 0) {
            unsigned char *shdr4k = (unsigned char *)alloc_aligned_4k(SRAW_HDR_BYTES);
            if (shdr4k) {
                uint8_t sflags = (uint8_t)((ctx.audio.first_video_vfc_valid ? 1U : 0U) |
                                           (ctx.audio.sync_used_vfc ? 2U : 0U) |
                                           (wav_ok ? 4U : 0U) |
                                           (gyro_ok ? 8U : 0U) |
                                           (indx_ok ? 16U : 0U));
                build_sraw_header_v3_4096(
                    shdr4k, mode_key, width, height, active_w, active_h, frame_bytes,
                    frames_written, raw_fmt, fps_num, fps_den, ctx.audio.vfc_period_us,
                    ctx.audio.first_video_vfc, sflags, ctx.audio.sync_adjust_frames,
                    start_tc_bcd, bext_time_ref,
                    wav_ok, card_slot_1based, is_sd,
                    clip_stem, wav_ok ? wav_basename : "", datetime_str,
                    &p1_clip_snap, index_offset, clip_uid, &p2_gyro.calib,
                    (uint32_t)((stopped_for_slow_ssd || pipe_slow_stop) ? clip_drops : ring_drops));

                /* Populate SRAW v3.1 STLV header (416..447) + sector 1+ TLVs (512..) */
                sraw_tlv_writer_t stlv_w;
                sraw_stlv_init(&stlv_w, shdr4k);
                {
                    unsigned char tcmx[12];
                    memset(tcmx, 0, sizeof(tcmx));
                    uint32_t raw_tb = (fps_den > 0U) ? ((fps_num + fps_den / 2U) / fps_den) : 25U;
                    uint32_t tb = (raw_tb >= 100U) ? (raw_tb / 2U) : raw_tb;
                    uint8_t df_flag = (tb > 30U) ? (((start_tc_bcd & 0x80U) != 0U) ? 1U : 0U)
                                                 : (((start_tc_bcd & 0x40U) != 0U) ? 1U : 0U);
                    tcmx[0] = 0U; /* AP_RTC_TOD */
                    tcmx[1] = 0U; /* TOD */
                    tcmx[2] = df_flag;
                    (void)sraw_tlv_append(&stlv_w, SRAW_TLV_TAG_TCMX, tcmx, (uint16_t)sizeof(tcmx), 0U);
                }
                {
                    unsigned char geom[28];
                    float gxyz[3] = { 0.0f, 0.0f, 0.0f };
                    uint16_t gsmp = p2_gyro_get_gated_gravity(&p2_gyro, gxyz);
                    sraw_pack_geom_tlv(geom, mode_key, fps_num, fps_den, width, height,
                                       active_w, active_h, gsmp, gxyz);
                    (void)sraw_tlv_append(&stlv_w, SRAW_TLV_TAG_GEOM, geom, (uint16_t)sizeof(geom), 0U);
                }
                {
                    unsigned char clka[40];
                    put_u64_le(clka + 0U,  start_rt_ns);
                    put_u64_le(clka + 8U,  first_frame_ns);
                    put_u64_le(clka + 16U, 0ULL);
                    put_u64_le(clka + 24U, last_frame_ns);
                    put_u64_le(clka + 32U, wav_ok ? (ctx.audio.wav_pcm_written / 4ULL) : 0ULL);
                    (void)sraw_tlv_append(&stlv_w, SRAW_TLV_TAG_CLKA, clka, (uint16_t)sizeof(clka),
                                          SRAW_TLV_FLAG_DROP_ON_TRIM);
                }
                {
                    unsigned char hlth[24];
                    memset(hlth, 0, sizeof(hlth));
                    uint32_t dmask = ((dmm_drops > 0ULL) ? 1U : 0U) |
                                     ((pipe_ring_drops > 0ULL) ? 2U : 0U) |
                                     (((stopped_for_slow_ssd || pipe_slow_stop) ? 4U : 0U)) |
                                     ((dma_errors > 0ULL) ? 8U : 0U);
                    uint32_t max_wr_us = (ctx.max_sd_ms > 0.0) ? (uint32_t)(ctx.max_sd_ms * 1000.0) : 0U;
                    uint32_t max_cp_us = (max_copy_ms > 0.0) ? (uint32_t)(max_copy_ms * 1000.0) : 0U;
                    uint32_t vfc_drops = (uint32_t)(dmm_drops + pipe_ring_drops + dma_errors);
                    put_u32_le(hlth + 0U,  dmask);
                    put_u32_le(hlth + 4U,  ring_peak_pct_x100);
                    put_u32_le(hlth + 8U,  max_wr_us);
                    put_u32_le(hlth + 12U, max_cp_us);
                    /* +16..19: soc_temp_c_x10 / sensor_temp_c_x10 (0 = unset) */
                    put_u32_le(hlth + 20U, vfc_drops);
                    (void)sraw_tlv_append(&stlv_w, SRAW_TLV_TAG_HLTH, hlth, (uint16_t)sizeof(hlth),
                                          SRAW_TLV_FLAG_DROP_ON_TRIM);
                }
                stlv_payload_bytes = sraw_stlv_finalize(&stlv_w, SRAW_STLV_STATE_SEALED, SRAW_STLV_SEQ_HW_VFC_SKIP);

                if (g_api.write_fn(ctx.fd, shdr4k, SRAW_HDR_BYTES) == (int)SRAW_HDR_BYTES) {
                    sraw_hdr_patched = 1;
                }
                free(shdr4k);
            }
        }
    }
    int close_rc = g_api.close_fn(ctx.fd);
    if (frames_written == 0ULL) {
        /* Never leave an unpatched 0-frame .SRAW file behind on aborted/failed recording */
        (void)g_api.remove_fn(ctx.file_path);
    }
    uint64_t t_stop5 = now_ns();

    double t_audio_ms    = (double)(t_stop1 - t_stop0) * 1e-6;
    double t_drain_ms    = (double)(t_stop2 - t_stop1) * 1e-6;
    double t_pg_ms       = (double)(t_stop3 - t_stop2) * 1e-6;
    double t_wav_fin_ms  = (double)(t_stop4 - t_stop3) * 1e-6;
    double t_sraw_cls_ms = (double)(t_stop5 - t_stop4) * 1e-6;
    double total_s = (double)(t_stop5 - start_ns) * 1e-9;
    double span_s = (frames_captured > 1ULL) ? (double)(last_frame_ns - first_frame_ns) * 1e-9 : 0.0;
    double fps = (span_s > 0.0) ? ((double)(frames_captured - 1ULL) / span_s) : 0.0;
    double avg_dma_ms = frames_captured > 0ULL ? (sum_dma_ms / (double)frames_captured) : 0.0;
    double avg_copy_ms = frames_copied > 0ULL ? (sum_copy_ms / (double)frames_copied) : 0.0;
    double avg_io_ms = (ctx.read_pos > 0ULL) ? (ctx.sum_sd_ms * ((double)ALIGNED_IO_CHUNK / (double)ctx.read_pos)) : 0.0;
    double sd_mbs = total_s > 0.0 ? ((double)ctx.read_pos / (total_s * 1e6)) : 0.0;
    double sd_mbs_10s = (ns_at_10s > start_ns) ? ((double)bytes_at_10s / ((double)(ns_at_10s - start_ns) * 1e-3)) : sd_mbs;
    double sd_mbs_tail = (ns_at_10s > start_ns && t_stop2 > ns_at_10s && ctx.read_pos >= bytes_at_10s)
                             ? ((double)(ctx.read_pos - bytes_at_10s) / ((double)(t_stop2 - ns_at_10s) * 1e-3))
                             : sd_mbs;
    double first_drop_s = (first_rdrop_ns > start_ns) ? ((double)(first_rdrop_ns - start_ns) * 1e-9) : -1.0;
    raw_store_status_t st_end;
    store_get_status(&st_end);

    int slow_stop = (stopped_for_slow_ssd || pipe_slow_stop) ? 1 : 0;
    int ok = (ctx.io_error == 0 && close_rc == 0 && frames_written > 0ULL);
    if (!ok) {
        snprintf(g_last_warn, sizeof(g_last_warn), "io_error_%d", ctx.io_error_rc);
        led_flash_error(3);
    } else if (slow_stop) {
        snprintf(g_last_warn, sizeof(g_last_warn), "sd_slow_stop_%" PRIu64, frames_written);
        led_flash_error(3);
    } else if (ring_drops > 0ULL) {
        snprintf(g_last_warn, sizeof(g_last_warn), "sd_slow_drops_%" PRIu64, ring_drops);
        led_set_tally(0);
    } else {
        snprintf(g_last_warn, sizeof(g_last_warn), "ok_%.1fMBs_wav%d", sd_mbs, wav_ok);
        led_set_tally(0);
    }

    /* Note: write_status() runs before pcie_link_boost_end(), so pcie_gen records pre_boost -> active_rec. */
    write_status(
        "state=%s op=rec sraw_v=3 stlv_bytes=%u fhdr=%u hdr_ok=%d indx_ok=%d uid=%016" PRIx64 " file=%s wav_file=%s wav_ok=%d wav_spill=%d wav_bytes=%" PRIu64
        " wav_target=%" PRIu64 " tc=%02x:%02x:%02x:%02x bext_ref=%" PRIu64 " audio_pkts=%u audio_drops=%u"
        " sync_src=%s vfc_sync_ms=%.2f mono_sync_ms=%.2f sync_frames=%d"
        " vfc_raw=0x%06x vfc_aud=0x%06x/%u vfc_per_us=%u proisp=%u/%u vfc_disc=%u"
        " audio_errs=%u/%u t_close_ms=%.1f/%.1f/%.1f/%.1f/%.1f"
        " p1_iso=%u p1_ss=%u/%u p1_f=%.2f p1_fl=%.1f p1_ev=%+.1f p1_wb=m%u/%uK"
        " gyro_ok=%d gyro_slots=%u gyro_samples=%u gyro_bytes=%" PRIu64 " gyro_hz=%u tail_slots=%u"
        " fps_rat=%u/%u ps_inhibit=%d/%d pcie_gen=%u->%u drive=%c mrec=%d pg=%d mode=0x%04x raw_fmt=%u geom=%ux%u frame_bytes=%u"
        " dmm_slots=%u dmm_stripes=%u pcidma_direct=%d rt_ok=%d usbstor=%d/%d uasp=%d qd=%u qd2=%d xhci_cpu=%s max_sec_kb=%u/%u ring_mb=%u io_chunk=%u elapsed_s=%.3f frames_captured=%" PRIu64
        " frames_written=%" PRIu64 " dmm_drops=%" PRIu64 " ring_drops=%" PRIu64 " slow_stop=%d dma_errors=%" PRIu64 " probes_pf=%.1f"
        " achieved_fps=%.3f avg_dma_ms=%.3f max_dma_ms=%.3f avg_copy_ms=%.3f max_copy_ms=%.3f"
        " io_writes=%" PRIu64 " avg_4m_ms=%.2f max_4m_ms=%.2f sd_mbs=%.2f sd_mbs_10s=%.2f sd_mbs_tail=%.2f first_drop_s=%.1f"
        " total_bytes=%" PRIu64 " io_error=%d io_error_rc=%d close_rc=0x%08x\n",
        ok ? "DONE" : "ERROR", stlv_payload_bytes, SRAW_FRAME_HDR_BYTES, sraw_hdr_patched, indx_ok, clip_uid,
        ctx.file_path, wav_ok ? ctx.audio.wav_path : "none", wav_ok, wav_spilled, ctx.audio.wav_pcm_written,
        ctx.audio.target_pcm_bytes,
        (start_tc_bcd >> 24) & 0xFFU, (start_tc_bcd >> 16) & 0xFFU, (start_tc_bcd >> 8) & 0xFFU, start_tc_bcd & 0xFFU,
        bext_time_ref, ctx.audio.packets, ctx.audio.drops,
        ctx.audio.sync_used_vfc ? "VFC" : "MONO", ctx.audio.vfc_sync_ms, ctx.audio.av_sync_ms, ctx.audio.sync_adjust_frames,
        ctx.audio.first_video_vfc, ctx.audio.first_aud_vfc, ctx.audio.first_aud_sub,
        ctx.audio.vfc_period_us, (unsigned)proisp_dly_vfc, (unsigned)proisp_dly_sub, ctx.audio.vfc_discont,
        ctx.audio.free_errs, ctx.audio.mmap_errs,
        t_audio_ms, t_drain_ms, t_pg_ms, t_wav_fin_ms, t_sraw_cls_ms,
        p1_clip_snap.iso, p1_clip_snap.shutter_num, p1_clip_snap.shutter_den,
        (double)p1_clip_snap.fnumber_x100 * 0.01, (double)p1_clip_snap.focal_mm_x10 * 0.1,
        (double)p1_clip_snap.ev_x100 * 0.01, (unsigned)p1_clip_snap.wb_mode, (unsigned)p1_clip_snap.wb_kelvin,
        gyro_ok, p2_gyro.calib.slot_count, p2_gyro.calib.total_samples, p2_gyro.total_bytes, p2_gyro.calib.hz_gyro,
        (unsigned)tail_gyro_slots,
        fps_num, fps_den, g_upm_rc_mss_stop, g_upm_rc_aps_ng, g_pcie_orig_gen, g_pcie_rec_gen, drive, enter_rc, pg_rc, mode_key, raw_fmt ? raw_fmt : 6U, width, height, frame_bytes,
        dmm_slots, dmm_stripes, pcidma_direct, rt_ok, (int)usbstor_pid, usbstor_rt, st_end.is_uasp, st_end.queue_depth, ctx.qd2_used, xhci_irq_cpu, st_end.max_sectors_kb, st_end.max_hw_sectors_kb, ring_mb, WRITER_MIN_IO_CHUNK, total_s, frames_captured, frames_written,
        dmm_drops, pipe_ring_drops, slow_stop, dma_errors,
        frames_captured > 0ULL ? ((double)total_probes / (double)frames_captured) : 0.0,
        fps, avg_dma_ms, max_dma_ms, avg_copy_ms, max_copy_ms,
        ctx.io_writes, avg_io_ms, ctx.max_sd_ms, sd_mbs, sd_mbs_10s, sd_mbs_tail, first_drop_s,
        ctx.read_pos + eof_extra_bytes, ctx.io_error, ctx.io_error_rc, (unsigned)close_rc);

#if !RAWREC_ENABLE_INTERNAL_MEDIA
    if (usbstor_pid > 0) (void)tune_pid_sched(usbstor_pid, 0U, 0); /* Restore usb-storage kthread */
    set_pid_cpu_affinity(xhci_irq_pid, 0U);                        /* Restore irq/216-xhci-hc affinity */
    set_irq_affinity_mask(216U, "1\n", NULL, 0U);                  /* Restore xHCI IRQ 216 to CPU0 */
#endif
    set_thread_cpu_mask(0U);
    (void)set_thread_prio(0, 0);
    if (pcidma_fd >= 0) close(pcidma_fd);
    sraw_index_free(&sraw_idx);
    pthread_mutex_destroy(&ctx.mu);
    pthread_cond_destroy(&ctx.has_chunk);
    pthread_cond_destroy(&ctx.has_space);
    if (ctx.audio.ring_mem) free(ctx.audio.ring_mem);
    free(ring_mem);
    munmap(cached_base, map_len);
    munmap(sync_base, map_len);
    close(mem_cached_fd);
    close(mem_sync_fd);
    g_api.dmm_free(dmm_handle);
    return ok ? 0 : -1;
}

#endif /* A7M4_RAW_REC_CAPTURE_H */
