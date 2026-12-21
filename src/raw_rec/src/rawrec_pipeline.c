/*
 * ILCE-7M4 RAW Video Recorder — Pipelined QD=2 Disk Writer, Multi-Slot DMM Copy Thread & UI/LED Ticker.
 * Internal module included by raw_rec_plugin.c.
 */
#ifndef A7M4_RAW_REC_PIPELINE_H
#define A7M4_RAW_REC_PIPELINE_H

/* ---------- Pipelined QD=2 O_DIRECT Disk Writer & Continuous RAW Recorder ---------- */
static int flush_direct_span(rec_ctx_t *ctx, size_t off, uint32_t len) {
    double w0 = now_sec();
    int wr = g_api.write_fn(ctx->fd, ctx->ring_mem + off, len);
    double w1 = now_sec();
    double wms = (w1 - w0) * 1000.0;
    if (wr != (int)len) {
        pthread_mutex_lock(&ctx->mu);
        ctx->io_error = 1;
        ctx->io_error_rc = wr;
        pthread_mutex_unlock(&ctx->mu);
        return -1;
    }
    pthread_mutex_lock(&ctx->mu);
    ctx->read_pos += (uint64_t)wr;
    ctx->io_writes++;
    ctx->sum_sd_ms += wms;
    if (len >= ALIGNED_IO_CHUNK) {
        double per_4m_ms = wms * ((double)ALIGNED_IO_CHUNK / (double)len);
        if (per_4m_ms > ctx->max_sd_ms) ctx->max_sd_ms = per_4m_ms;
    }
    pthread_mutex_unlock(&ctx->mu);
    return 0;
}

typedef struct {
    pthread_mutex_t mu;
    pthread_cond_t  cv_req;
    pthread_t       tid;
    rec_ctx_t      *ctx;
    int             started;
    int             has_job;
    int             stop;
    int             done; /* atomic release/acquire flag for lock-free wakeup check under ctx->mu */
    store_io_plan_t plan;
    const void     *buf;
    uint32_t        len;
    int             rc;
    double          ms;
} io_qd2_worker_t;

static void *io_qd2_worker_fn(void *arg) {
    io_qd2_worker_t *w = (io_qd2_worker_t *)arg;
    (void)set_thread_prio(3, -10);
    for (;;) {
        pthread_mutex_lock(&w->mu);
        while (!w->has_job && !w->stop) {
            pthread_cond_wait(&w->cv_req, &w->mu);
        }
        if (w->stop && !w->has_job) {
            pthread_mutex_unlock(&w->mu);
            break;
        }
        store_io_plan_t plan = w->plan;
        const void *buf = w->buf;
        w->has_job = 0;
        pthread_mutex_unlock(&w->mu);

        double w0 = now_sec();
        int rc = store_exec_direct_plan(&plan, buf);
        double w1 = now_sec();
        w->rc = rc;
        w->ms = (w1 - w0) * 1000.0;
        __atomic_store_n(&w->done, 1, __ATOMIC_RELEASE);

        pthread_mutex_lock(&w->ctx->mu);
        pthread_cond_signal(&w->ctx->has_chunk);
        pthread_mutex_unlock(&w->ctx->mu);
    }
    return NULL;
}

static void retire_qd2_worker(rec_ctx_t *ctx, io_qd2_worker_t w[2],
                              uint32_t *pending_head, uint32_t *pending_cnt) {
    uint32_t idx = *pending_head;
    io_qd2_worker_t *slot = &w[idx];
    while (!__atomic_load_n(&slot->done, __ATOMIC_ACQUIRE)) {
        pthread_mutex_lock(&ctx->mu);
        if (!__atomic_load_n(&slot->done, __ATOMIC_ACQUIRE)) {
            pthread_cond_wait(&ctx->has_chunk, &ctx->mu);
        }
        pthread_mutex_unlock(&ctx->mu);
    }
    int rc = slot->rc;
    uint32_t len = slot->len;
    double wms = slot->ms;
    __atomic_store_n(&slot->done, 0, __ATOMIC_RELAXED);

    pthread_mutex_lock(&ctx->mu);
    if (rc != 0) {
        ctx->io_error = 1;
        ctx->io_error_rc = rc;
    } else {
        ctx->read_pos += (uint64_t)len;
        ctx->io_writes++;
        ctx->sum_sd_ms += wms;
        if (len >= ALIGNED_IO_CHUNK) {
            double per_4m_ms = wms * ((double)ALIGNED_IO_CHUNK / (double)len);
            if (per_4m_ms > ctx->max_sd_ms) ctx->max_sd_ms = per_4m_ms;
        }
    }
    pthread_mutex_unlock(&ctx->mu);

    *pending_head ^= 1U;
    (*pending_cnt)--;
}

static void *sd_writer_thread(void *arg) {
    rec_ctx_t *ctx = (rec_ctx_t *)arg;
    (void)set_thread_prio(3, -10);
    set_thread_cpu_mask(1U << 2); /* CPU 2 co-located with xHCI IRQ 216 */

    io_qd2_worker_t w[2];
    memset(w, 0, sizeof(w));
    int qd2_ok = 0;
    if (store_async_write_supported()) {
        qd2_ok = 1;
        for (int i = 0; i < 2; ++i) {
            pthread_mutex_init(&w[i].mu, NULL);
            pthread_cond_init(&w[i].cv_req, NULL);
            w[i].ctx = ctx;
            if (pthread_create(&w[i].tid, NULL, io_qd2_worker_fn, &w[i]) == 0) {
                w[i].started = 1;
            } else {
                qd2_ok = 0;
            }
        }
        if (!qd2_ok) {
            for (int i = 0; i < 2; ++i) {
                if (w[i].started) {
                    pthread_mutex_lock(&w[i].mu);
                    w[i].stop = 1;
                    pthread_cond_signal(&w[i].cv_req);
                    pthread_mutex_unlock(&w[i].mu);
                    pthread_join(w[i].tid, NULL);
                    w[i].started = 0;
                }
                pthread_mutex_destroy(&w[i].mu);
                pthread_cond_destroy(&w[i].cv_req);
            }
        }
    }
    ctx->qd2_used = qd2_ok;

    uint64_t submit_pos = 0ULL;
    uint32_t pending_head = 0U;
    uint32_t pending_cnt = 0U;

    for (;;) {
        /* Retire any already-completed head worker first to advance ctx->read_pos promptly */
        while (pending_cnt > 0U && __atomic_load_n(&w[pending_head].done, __ATOMIC_ACQUIRE)) {
            retire_qd2_worker(ctx, w, &pending_head, &pending_cnt);
        }

        pthread_mutex_lock(&ctx->mu);
        for (;;) {
            if (ctx->io_error) break;
            if (pending_cnt > 0U && __atomic_load_n(&w[pending_head].done, __ATOMIC_ACQUIRE)) break;
            uint64_t avail_new = ctx->write_pos - submit_pos;
            int audio_ready = (ctx->audio.enabled && !ctx->audio.wav_io_error &&
                               ((ctx->audio.wav_open && (ctx->audio.write_pos - ctx->audio.read_pos) >= (uint64_t)AUDIO_FLUSH_CHUNK) ||
                                (!ctx->audio.wav_open && (ctx->audio.write_pos - ctx->audio.read_pos) >= (uint64_t)AUDIO_SPILL_THRESH)));
            if (pending_cnt < (qd2_ok ? 2U : 1U) && avail_new >= (uint64_t)WRITER_MIN_IO_CHUNK) break;
            if (audio_ready || ctx->producer_done) break;
            pthread_cond_wait(&ctx->has_chunk, &ctx->mu);
        }
        int io_err = ctx->io_error;
        uint64_t wpos_snap = ctx->write_pos;
        int done = ctx->producer_done;
        int audio_ready = (ctx->audio.enabled && !ctx->audio.wav_io_error &&
                           ((ctx->audio.wav_open && (ctx->audio.write_pos - ctx->audio.read_pos) >= (uint64_t)AUDIO_FLUSH_CHUNK) ||
                            (!ctx->audio.wav_open && (ctx->audio.write_pos - ctx->audio.read_pos) >= (uint64_t)AUDIO_SPILL_THRESH)));
        pthread_mutex_unlock(&ctx->mu);

        if (io_err) break;

        while (pending_cnt > 0U && __atomic_load_n(&w[pending_head].done, __ATOMIC_ACQUIRE)) {
            retire_qd2_worker(ctx, w, &pending_head, &pending_cnt);
        }
        if (ctx->io_error) break;

        uint64_t avail_new = wpos_snap - submit_pos;
        if (avail_new >= (uint64_t)WRITER_MIN_IO_CHUNK && pending_cnt < (qd2_ok ? 2U : 1U)) {
            size_t off = (size_t)(submit_pos % (uint64_t)ctx->ring_bytes);
            /* Dynamically coalesce contiguous 4 MiB multiples up to WRITER_MAX_IO_CHUNK (16 MiB on SSD) */
            uint64_t max_contig = (uint64_t)(ctx->ring_bytes - off);
            uint64_t want = avail_new;
            if (want > (uint64_t)WRITER_MAX_IO_CHUNK) want = (uint64_t)WRITER_MAX_IO_CHUNK;
            if (want > max_contig) want = max_contig;
            want &= ~((uint64_t)ALIGNED_IO_CHUNK - 1ULL);
            if (want < (uint64_t)ALIGNED_IO_CHUNK) want = (uint64_t)ALIGNED_IO_CHUNK;
            uint32_t chunk_len = (uint32_t)want;
            if (qd2_ok) {
                store_io_plan_t plan;
                if (store_plan_direct_write(ctx->fd, chunk_len, &plan) == 0) {
                    uint32_t s = (pending_head + pending_cnt) & 1U;
                    pthread_mutex_lock(&w[s].mu);
                    w[s].plan = plan;
                    w[s].buf  = ctx->ring_mem + off;
                    w[s].len  = chunk_len;
                    w[s].rc   = 0;
                    __atomic_store_n(&w[s].done, 0, __ATOMIC_RELAXED);
                    w[s].has_job = 1;
                    pthread_cond_signal(&w[s].cv_req);
                    pthread_mutex_unlock(&w[s].mu);
                    submit_pos += (uint64_t)chunk_len;
                    pending_cnt++;
                    if (audio_ready) {
                        while (pending_cnt > 0U) retire_qd2_worker(ctx, w, &pending_head, &pending_cnt);
                        if (ctx->io_error) break;
                        drain_audio_ring_chunks(ctx, 0);
                    }
                    continue;
                }
                /* Fallback on heavily fragmented run (>64 extents): drain in-flight then write sync */
                while (pending_cnt > 0U) retire_qd2_worker(ctx, w, &pending_head, &pending_cnt);
                if (ctx->io_error) break;
            }
            if (flush_direct_span(ctx, off, chunk_len) != 0) break;
            submit_pos += (uint64_t)chunk_len;
            drain_audio_ring_chunks(ctx, 0);
            continue;
        }

        if (audio_ready) {
            while (pending_cnt > 0U) retire_qd2_worker(ctx, w, &pending_head, &pending_cnt);
            if (ctx->io_error) break;
            drain_audio_ring_chunks(ctx, 0);
            continue;
        }

        if (done) {
            while (pending_cnt > 0U) retire_qd2_worker(ctx, w, &pending_head, &pending_cnt);
            if (ctx->io_error) break;
            pthread_mutex_lock(&ctx->mu);
            uint64_t rem = ctx->write_pos - ctx->read_pos;
            uint64_t rpos = ctx->read_pos;
            pthread_mutex_unlock(&ctx->mu);
            if (rem > 0ULL) {
                size_t off = (size_t)(rpos % (uint64_t)ctx->ring_bytes);
                size_t first = ctx->ring_bytes - off;
                uint32_t n1 = (rem <= (uint64_t)first) ? (uint32_t)rem : (uint32_t)first;
                if (flush_direct_span(ctx, off, n1) != 0) break;
                uint32_t n2 = (uint32_t)(rem - (uint64_t)n1);
                if (n2 > 0U) {
                    if (flush_direct_span(ctx, 0U, n2) != 0) break;
                }
            }
            drain_audio_ring_chunks(ctx, 1);
            break;
        }
    }

    while (pending_cnt > 0U) {
        retire_qd2_worker(ctx, w, &pending_head, &pending_cnt);
    }
    if (qd2_ok) {
        for (int i = 0; i < 2; ++i) {
            pthread_mutex_lock(&w[i].mu);
            w[i].stop = 1;
            pthread_cond_signal(&w[i].cv_req);
            pthread_mutex_unlock(&w[i].mu);
            pthread_join(w[i].tid, NULL);
            pthread_mutex_destroy(&w[i].mu);
            pthread_cond_destroy(&w[i].cv_req);
        }
    }
    return NULL;
}

/* ---------- Pipelined Multi-Slot DMM -> Ring Streaming Copy Thread ---------- */
#define DMM_MAX_SLOTS 3U

typedef struct {
    uint32_t       slot_idx;
    uint64_t       ts_ns;
    p1_meta_snap_t p1;
    uint32_t       lmb_seq;
    uint8_t        f_flags;
    uint8_t        gyro_slots;
    uint16_t       gyro_bytes;
    unsigned char  gyro_buf[P2_GYRO_INLINE_MAX];
} dmm_job_t;

typedef struct {
    pthread_mutex_t mu;
    pthread_cond_t  cv_job;
    pthread_cond_t  cv_slot_free;
    uint32_t        num_slots;
    int             slot_busy[DMM_MAX_SLOTS];
    dmm_job_t       jobs[DMM_MAX_SLOTS];
    uint32_t        q_head;
    uint32_t        q_tail;
    uint32_t        q_count;
    int             done;

    rec_ctx_t      *ctx;
    sraw_index_t   *sraw_idx;
    unsigned char  *va_cached_base;
    uint32_t        slot_stride;
    uint32_t        frame_bytes;
    uint64_t        first_frame_ns;

    /* Owned by dmm_copy_thread, read by handle_rec after pthread_join */
    uint64_t        frames_copied;
    uint64_t        ring_drops;
    uint64_t        first_rdrop_ns;
    double          sum_copy_ms;
    double          max_copy_ms;
} dmm_pipe_t;

/* Compute exact unpadded byte length of nslots packed gyro records and optionally restamp video_frame_idx. */
static uint32_t gyro_pack_walk(unsigned char *buf, uint32_t cap, uint8_t nslots, int restamp, uint32_t frame_idx) {
    uint32_t pos = 0U;
    for (uint8_t i = 0U; i < nslots; ++i) {
        if (pos + P2_GYRO_SLOT_HDR_BYTES > cap) break;
        uint32_t scnt = (uint32_t)buf[pos + 20U];
        uint32_t rec_len = P2_GYRO_SLOT_HDR_BYTES + scnt * 12U;
        if (pos + rec_len > cap) break;
        if (restamp) put_u32_le(buf + pos + 4U, frame_idx);
        pos += rec_len;
    }
    return pos;
}

static void *dmm_copy_thread(void *arg) {
    dmm_pipe_t *p = (dmm_pipe_t *)arg;
    rec_ctx_t *ctx = p->ctx;
    (void)set_thread_prio(2, -10);
    set_thread_cpu_mask((1U << 1) | (1U << 3)); /* Flexible CPU 1/3 pool, never touches CPU 0/2 */

    /* Preserve inline gyro blocks from any ring-dropped frame so IMU data & calib counts never drift */
    unsigned char carry_gyro_buf[P2_GYRO_INLINE_MAX];
    uint32_t      carry_gyro_raw = 0U;
    uint8_t       carry_gyro_slots = 0U;

    for (;;) {
        pthread_mutex_lock(&p->mu);
        while (p->q_count == 0U && !p->done) {
            pthread_cond_wait(&p->cv_job, &p->mu);
        }
        if (p->q_count == 0U && p->done) {
            pthread_mutex_unlock(&p->mu);
            break;
        }
        dmm_job_t job = p->jobs[p->q_head];
        p->q_head = (p->q_head + 1U) % DMM_MAX_SLOTS;
        p->q_count--;
        uint64_t f0_ns = p->first_frame_ns;
        pthread_mutex_unlock(&p->mu);

        /* Merge any carried gyro from previously dropped frame(s) with this frame's gyro */
        unsigned char merged_gyro[P2_GYRO_INLINE_MAX];
        uint32_t merged_raw = 0U;
        uint8_t  merged_slots = 0U;
        uint32_t job_raw = (job.gyro_bytes > 0U)
                               ? gyro_pack_walk(job.gyro_buf, job.gyro_bytes, job.gyro_slots, 0, 0U)
                               : 0U;
        if (carry_gyro_raw > 0U && carry_gyro_raw + job_raw <= (P2_GYRO_INLINE_MAX & ~7U)) {
            memcpy(merged_gyro, carry_gyro_buf, carry_gyro_raw);
            merged_raw = carry_gyro_raw;
            merged_slots = carry_gyro_slots;
            if (job_raw > 0U) {
                memcpy(merged_gyro + merged_raw, job.gyro_buf, job_raw);
                merged_raw += job_raw;
                merged_slots = (uint8_t)(merged_slots + job.gyro_slots);
            }
        } else if (job_raw > 0U) {
            memcpy(merged_gyro, job.gyro_buf, job_raw);
            merged_raw = job_raw;
            merged_slots = job.gyro_slots;
        } else if (carry_gyro_raw > 0U) {
            memcpy(merged_gyro, carry_gyro_buf, carry_gyro_raw);
            merged_raw = carry_gyro_raw;
            merged_slots = carry_gyro_slots;
        }
        uint16_t eff_gyro_bytes = 0U;
        if (merged_raw > 0U) {
            uint32_t padded = (merged_raw + 7U) & ~7U;
            if (padded > P2_GYRO_INLINE_MAX) padded = merged_raw;
            if (padded > merged_raw) memset(merged_gyro + merged_raw, 0, padded - merged_raw);
            eff_gyro_bytes = (uint16_t)padded;
        }
        uint8_t eff_flags = (uint8_t)((job.f_flags & (uint8_t)(~SRAW_FFLAG_GYRO_INLINE)) |
                                      ((eff_gyro_bytes > 0U) ? SRAW_FFLAG_GYRO_INLINE : 0U));

        uint64_t rec_bytes = (uint64_t)SRAW_FRAME_HDR_BYTES + (uint64_t)p->frame_bytes + (uint64_t)eff_gyro_bytes;
        pthread_mutex_lock(&ctx->mu);
        int io_err = ctx->io_error;
        uint64_t used = ctx->write_pos - ctx->read_pos;
        uint64_t wpos = ctx->write_pos;
        pthread_mutex_unlock(&ctx->mu);

        if (io_err || (uint64_t)ctx->ring_bytes - used < rec_bytes) {
            if (!io_err) {
                if (__atomic_load_n(&p->ring_drops, __ATOMIC_RELAXED) == 0ULL) p->first_rdrop_ns = now_ns();
                __atomic_fetch_add(&p->ring_drops, 1ULL, __ATOMIC_RELAXED);
                if (merged_raw > 0U) {
                    memcpy(carry_gyro_buf, merged_gyro, merged_raw);
                    carry_gyro_raw = merged_raw;
                    carry_gyro_slots = merged_slots;
                }
            }
            pthread_mutex_lock(&p->mu);
            p->slot_busy[job.slot_idx] = 0;
            pthread_cond_signal(&p->cv_slot_free);
            pthread_mutex_unlock(&p->mu);
            continue;
        }

        carry_gyro_raw = 0U;
        carry_gyro_slots = 0U;
        if (merged_raw > 0U) {
            /* Stamp actual committed FRM3 sequence index into every carried/inline gyro slot */
            (void)gyro_pack_walk(merged_gyro, merged_raw, merged_slots, 1, (uint32_t)p->frames_copied);
        }

        const unsigned char *src = p->va_cached_base + (size_t)job.slot_idx * (size_t)p->slot_stride;
        double c0 = now_sec();
        uint64_t pix_pos = wpos + (uint64_t)SRAW_FRAME_HDR_BYTES;
        ring_push_bytes_stream(ctx->ring_mem, ctx->ring_bytes, pix_pos, src, p->frame_bytes);
        uint64_t fh = ring_fnv1a_64(ctx->ring_mem, ctx->ring_bytes,
                                    pix_pos,
                                    p->frame_bytes < 4096U ? p->frame_bytes : 4096U);
        unsigned char mhdr[SRAW_FRAME_HDR_BYTES];
        pack_sraw_frame_hdr_v3_64(
            mhdr, (uint32_t)p->frames_copied, p->frame_bytes,
            eff_gyro_bytes, merged_slots, eff_flags,
            job.ts_ns - f0_ns, fh, &job.p1, job.lmb_seq);
        ring_push_bytes(ctx->ring_mem, ctx->ring_bytes, wpos, mhdr, SRAW_FRAME_HDR_BYTES);
        if (eff_gyro_bytes > 0U) {
            ring_push_bytes(ctx->ring_mem, ctx->ring_bytes,
                            pix_pos + (uint64_t)p->frame_bytes,
                            merged_gyro, (size_t)eff_gyro_bytes);
        }
        double c1 = now_sec();
        double cms = (c1 - c0) * 1000.0;
        p->sum_copy_ms += cms;
        if (cms > p->max_copy_ms) p->max_copy_ms = cms;

        sraw_index_push(p->sraw_idx, wpos, p->frame_bytes, eff_gyro_bytes, merged_slots, eff_flags);
        p->frames_copied++;

        pthread_mutex_lock(&ctx->mu);
        ctx->write_pos += rec_bytes;
        if (ctx->write_pos - ctx->read_pos >= (uint64_t)WRITER_MIN_IO_CHUNK) {
            pthread_cond_signal(&ctx->has_chunk);
        }
        pthread_mutex_unlock(&ctx->mu);

        pthread_mutex_lock(&p->mu);
        p->slot_busy[job.slot_idx] = 0;
        pthread_cond_signal(&p->cv_slot_free);
        pthread_mutex_unlock(&p->mu);
    }
    return NULL;
}

/* Dedicated non-RT UI & Tally LED ticker pinned to CPU 0 (same core as Sony UI thread).
 * Uses CLOCK_MONOTONIC absolute deadlines (start_ns + k * 250 ms + 2 ms) so the 0:00 HUD timer
 * advances smoothly on exact 1.000 s boundaries with zero 16.7 ms frame quantization and zero
 * ui_screen_updater_notify mutex contention on the SCHED_RR capture loop. */
typedef struct {
    pthread_mutex_t mu;
    pthread_cond_t  cv;
    int             stop;
    uint64_t        start_ns;
    volatile uint32_t ring_pct;
    volatile uint64_t drops;
} rec_ui_ticker_t;

static void *rec_ui_ticker_thread(void *arg) {
    rec_ui_ticker_t *tk = (rec_ui_ticker_t *)arg;
    set_thread_cpu_mask(1U << 0);
    (void)set_thread_prio(0, -5);

    uint32_t last_sec = 0U;
    uint32_t last_dim = 0U;
    uint64_t step = 1ULL;

    pthread_mutex_lock(&tk->mu);
    while (!tk->stop && !g_stop_req) {
        uint64_t target_ns = tk->start_ns + step * 250000000ULL + 2000000ULL;
        struct timespec dl;
        dl.tv_sec  = (time_t)(target_ns / 1000000000ULL);
        dl.tv_nsec = (long)(target_ns % 1000000000ULL);
        (void)pthread_cond_timedwait(&tk->cv, &tk->mu, &dl);
        if (tk->stop || g_stop_req) break;

        uint64_t now = now_ns();
        if (now >= tk->start_ns) {
            uint64_t el = now - tk->start_ns;
            uint64_t cur_step = el / 250000000ULL;
            step = cur_step + 1ULL;
            uint32_t cur_sec = (uint32_t)(el / 1000000000ULL);
            uint32_t rpct = tk->ring_pct;
            uint64_t drps = tk->drops;
            pthread_mutex_unlock(&tk->mu);

            led_tick_recording(now, rpct, drps);
            uint32_t want_dim = (drps > 0ULL || rpct >= 75U) ? (cur_sec & 1U) : 0U;
            if (cur_sec != last_sec || want_dim != last_dim) {
                g_ui_rec_sec = cur_sec;
                g_ui_frame_dim = want_dim;
                last_sec = cur_sec;
                last_dim = want_dim;
                rawrec_kick_ui();
            }

            pthread_mutex_lock(&tk->mu);
        } else {
            step++;
        }
    }
    pthread_mutex_unlock(&tk->mu);
    return NULL;
}

#endif /* A7M4_RAW_REC_PIPELINE_H */
