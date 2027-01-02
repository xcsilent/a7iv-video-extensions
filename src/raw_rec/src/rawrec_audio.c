/*
 * ILCE-7M4 Synchronized Audio Capture Module (ADT OSAL 0x827F0741 + Hardware VFC Sync + BWF 4096 B WAV).
 * Internal module included by raw_rec_plugin.c.
 */
#ifndef A7M4_RAW_REC_AUDIO_H
#define A7M4_RAW_REC_AUDIO_H

#define WAV_HDR_ALIGNED_BYTES 4096U
#define ADT_DST_OSAL_ID       0x827F0741U /* AV-CAM.BIN ADT audio router (verified from libInfraStreamingUsb.so) */
#define DMM_MGR_OSAL_ID       0x0061003CU /* DMM unit manager (DmmFreeUnit 0x0023) */

#define AUDIO_RING_BYTES      (4U * 1024U * 1024U)                /* 4 MiB (~21.8 s in RAM, zero PG conflict) */
#define AUDIO_SPILL_THRESH    (3U * 1024U * 1024U + 512U * 1024U) /* 3.5 MiB (~19.1 s) -> lazy spill to SD */
#define AUDIO_PRESYNC_BYTES   (128U * 1024U)                      /* 128 KiB (~682 ms pre-sync staging buffer) */
#define AUDIO_FLUSH_CHUNK     (1024U * 1024U)                     /* 1 MiB 4 KiB-aligned spill chunk (~5.46 s) */

typedef struct {
    unsigned char *ring_mem;   /* 4 KiB-aligned, AUDIO_RING_BYTES */
    size_t ring_bytes;
    uint64_t write_pos;        /* total PCM bytes pushed by ADT thread (post-sync) */
    uint64_t read_pos;         /* total PCM bytes written to wav_fd by sd_writer_thread */

    int enabled;               /* 1 if audio capture enabled for this clip */
    uint64_t wav_fd;
    int wav_open;              /* 1 once lazily spilled to SD during a long clip (>19 s) */
    int wav_io_error;
    int wav_io_error_rc;
    uint64_t wav_pcm_written;
    uint64_t target_pcm_bytes; /* Exact video-duration-matched PCM byte clamp (0 = unclamped) */
    char wav_path[128];

    volatile int stop_audio;
    uint64_t first_video_ns;
    uint32_t first_video_vfc;
    int first_video_vfc_valid;
    uint32_t vfc_period_us;
    uint32_t vfc_num;
    uint32_t vfc_den;
    int video_started;

    uint32_t first_aud_vfc;
    uint32_t first_aud_sub;
    uint32_t vfc_discont;
    int sync_used_vfc;         /* 1 = hardware VFC+960kHz sync, 0 = CLOCK_MONOTONIC fallback */

    int adt_started;
    uint32_t packets;
    uint32_t drops;
    uint32_t free_errs;
    uint32_t mmap_errs;
    double av_sync_ms;         /* CLOCK_MONOTONIC delta (ms) */
    double vfc_sync_ms;        /* Hardware VFC+960kHz delta (ms) */
    int32_t sync_adjust_frames;
} audio_rec_ctx_t;

typedef struct {
    unsigned char *ring_mem;   /* 4 KiB-aligned, ring_bytes is a multiple of 4 MiB */
    size_t ring_bytes;
    uint64_t write_pos;        /* total bytes pushed by producer */
    uint64_t read_pos;         /* total bytes written to SD by consumer (4 MiB aligned until EOF) */
    int producer_done;
    int io_error;
    int io_error_rc;
    uint64_t fd;
    char file_path[128];

    uint64_t io_writes;
    double sum_sd_ms;
    double max_sd_ms;
    int qd2_used;

    audio_rec_ctx_t audio;

    pthread_mutex_t mu;
    pthread_cond_t has_chunk;
    pthread_cond_t has_space;
} rec_ctx_t;

/* Standard 4 KiB sector-aligned Broadcast Wave (BWF) RIFF/WAVE header:
 *   RIFF(12) + fmt(24) + bext(8+602=610) + JUNK(8+3434=3442) + data(8) = exact 4096 B.
 * Writes exact Time-of-Day TimeReference + clip_uid matching SRAW v3 for DaVinci & renamed-file sync! */
static void build_wav_header_4096(unsigned char hdr[WAV_HDR_ALIGNED_BYTES], uint32_t sample_rate,
                                  uint16_t channels, uint16_t bits, uint32_t pcm_bytes,
                                  uint64_t bext_time_ref, const char *clip_name,
                                  const char *datetime_str, uint64_t clip_uid) {
    uint16_t block_align = (uint16_t)(channels * (bits / 8U));
    uint32_t byte_rate = sample_rate * (uint32_t)block_align;
    /* Cap PCM payload so RIFF size (pcm_bytes + WAV_HDR_ALIGNED_BYTES - 8) never wraps uint32_t */
    const uint32_t max_pcm = 0xFFFFFFFFU - (WAV_HDR_ALIGNED_BYTES - 8U);
    if (pcm_bytes > max_pcm) pcm_bytes = max_pcm & ~3U;
    memset(hdr, 0, WAV_HDR_ALIGNED_BYTES);
    memcpy(hdr + 0, "RIFF", 4);
    put_u32_le(hdr + 4, pcm_bytes + (WAV_HDR_ALIGNED_BYTES - 8U));
    memcpy(hdr + 8, "WAVE", 4);
    memcpy(hdr + 12, "fmt ", 4);
    put_u32_le(hdr + 16, 16U);
    hdr[20] = 1U; hdr[21] = 0U; /* PCM */
    hdr[22] = (unsigned char)(channels & 0xFFU);
    hdr[23] = (unsigned char)(channels >> 8);
    put_u32_le(hdr + 24, sample_rate);
    put_u32_le(hdr + 28, byte_rate);
    hdr[32] = (unsigned char)(block_align & 0xFFU);
    hdr[33] = (unsigned char)(block_align >> 8);
    hdr[34] = (unsigned char)(bits & 0xFFU);
    hdr[35] = (unsigned char)(bits >> 8);

    /* EBU Tech 3285 Broadcast Wave Extension (bext, 602 B payload) at offset 36..645 */
    memcpy(hdr + 36, "bext", 4);
    put_u32_le(hdr + 40, 602U);
    unsigned char *bext = hdr + 44;
    if (clip_name && clip_name[0]) {
        snprintf((char *)(bext + 0), 256U, "Sony ILCE-7M4 RAW %.31s", clip_name);
        if (clip_uid != 0ULL) {
            snprintf((char *)(bext + 288), 32U, "%.13s_%016" PRIx64, clip_name, clip_uid);
        } else {
            snprintf((char *)(bext + 288), 32U, "%.31s", clip_name);
        }
    } else {
        memcpy(bext + 0, "Sony ILCE-7M4 RAW Synced Audio", 30);
        if (clip_uid != 0ULL) {
            snprintf((char *)(bext + 288), 32U, "SRAW_%016" PRIx64, clip_uid);
        }
    }
    memcpy(bext + 256, "Sony ILCE-7M4 RAW", 17);
    if (datetime_str && strlen(datetime_str) >= 19U) {
        memcpy(bext + 320, datetime_str, 10);      /* YYYY-MM-DD */
        memcpy(bext + 330, datetime_str + 11, 8);  /* HH:MM:SS */
    } else {
        memcpy(bext + 320, "2026-01-01", 10);
        memcpy(bext + 330, "00:00:00", 8);
    }
    put_u64_le(bext + 338, bext_time_ref); /* Exact 48 kHz samples from midnight matching DNG TimeCodes */
    bext[346] = 1U; bext[347] = 0U;        /* BWF Version 1 */

    /* JUNK alignment padding at offset 646..4087 (8 + 3434 = 3442 B) */
    memcpy(hdr + 646, "JUNK", 4);
    put_u32_le(hdr + 650, 3434U);
    memcpy(hdr + WAV_HDR_ALIGNED_BYTES - 8U, "data", 4);
    put_u32_le(hdr + WAV_HDR_ALIGNED_BYTES - 4U, pcm_bytes);
}

static int adt_send_msg(uint32_t src_mbx, uint32_t reply_mbx, unsigned char *adt_msg, uint16_t msg_len) {
    unsigned char df_msg[512];
    unsigned char df_sender[64];
    memset(df_msg, 0, sizeof(df_msg));
    memset(df_sender, 0, sizeof(df_sender));
    g_api.df_msg_ctor(df_msg);
    g_api.df_sender_ctor(df_sender);
    int rc = g_api.df_msg_set_data(df_msg, adt_msg, msg_len);
    if (rc == 0) {
        (void)g_api.df_msg_set_src(df_msg, src_mbx);
        (void)g_api.df_msg_set_reply(df_msg, reply_mbx);
        rc = g_api.df_sender_send_async(df_sender, ADT_DST_OSAL_ID, df_msg);
    }
    g_api.df_sender_dtor(df_sender);
    g_api.df_msg_dtor(df_msg);
    return rc;
}

static int adt_dmm_free_unit(uint32_t free_mbx, uint32_t unit_handle) {
    void *msg = NULL;
    int rc = g_api.osal_valloc(DMM_MGR_OSAL_ID, &msg, 40U, 1U);
    if (rc != 0 || !msg) return rc ? rc : -1;
    memset(msg, 0, 40U);
    ((unsigned char *)msg)[0] = 0x23U; /* DMM_FREE_UNIT */
    put_u32_le((unsigned char *)msg + 8U, unit_handle);
    (void)g_api.osal_set_src(msg, free_mbx);
    rc = g_api.osal_snd(DMM_MGR_OSAL_ID, msg);
    if (rc != 0) {
        (void)g_api.osal_free(DMM_MGR_OSAL_ID, msg);
        return rc;
    }
    uint64_t deadline = now_ns() + 500000000ULL;
    while (now_ns() < deadline) {
        void *rsp = NULL;
        if (g_api.osal_rcv_tmo(free_mbx, &rsp, 0) == 0 && rsp) {
            (void)g_api.osal_free(free_mbx, rsp);
            return 0;
        }
        struct timespec slp = { 0, 1000000L }; /* 1 ms */
        nanosleep(&slp, NULL);
    }
    return -2;
}

static const unsigned char *adt_unwrap_payload(const void *raw_msg) {
    const unsigned char *m = (const unsigned char *)raw_msg;
    uint32_t magic = get_u32_le(m + 4U);
    if (magic == 0xA0A0A0A0U) {
        uint32_t off = get_u32_le(m + 12U);
        if (off < 512U) return m + off;
    }
    return m;
}

static int adt_copy_phys_span(int mem_fd, size_t page, uint64_t phys, uint32_t len,
                              unsigned char *dst, uint32_t dst_cap, uint32_t *io_used) {
    if (!phys || !len || len > 1048576U || mem_fd < 0) return 0;
    if (phys < 0x01000000ULL || phys > 0x0600000000ULL) return -1;
    uint64_t off = phys & ~((uint64_t)page - 1ULL);
    size_t pad = (size_t)(phys - off);
    size_t mlen = (pad + (size_t)len + page - 1U) & ~(page - 1U);
    void *base = mmap(NULL, mlen, PROT_READ, MAP_SHARED, mem_fd, (off_t)off);
    if (base == MAP_FAILED) return -2;
    uint32_t avail = (*io_used < dst_cap) ? (dst_cap - *io_used) : 0U;
    if (len > avail) {
        munmap(base, mlen);
        return -3;
    }
    memcpy(dst + *io_used, (const unsigned char *)base + pad, len);
    *io_used += len;
    munmap(base, mlen);
    return 0;
}

/* Compute exact stereo-frame sync adjustment at 48 kHz:
 *   diff_ns = first_video_ns - first_audio_start_ns
 *   > 0: audio started earlier -> trim leading +N stereo frames (N*4 bytes)
 *   < 0: audio started later   -> prepend -N zero stereo frames ((-N)*4 bytes) */
static int32_t compute_av_sync_frames(uint64_t first_video_ns, uint64_t first_audio_start_ns) {
    int64_t diff_ns = (int64_t)first_video_ns - (int64_t)first_audio_start_ns;
    int64_t frames;
    if (diff_ns >= 0) {
        frames = (int64_t)(((uint64_t)diff_ns * 48000ULL + 500000000ULL) / 1000000000ULL);
    } else {
        frames = -(int64_t)(((uint64_t)(-diff_ns) * 48000ULL + 500000000ULL) / 1000000000ULL);
    }
    if (frames > 48000) frames = 48000;
    if (frames < -48000) frames = -48000;
    return (int32_t)frames;
}

static void audio_ring_push_locked(rec_ctx_t *ctx, const unsigned char *data, uint32_t len, int is_zero_pad) {
    if (!len || !ctx->audio.ring_mem || ctx->audio.wav_io_error) return;
    uint64_t used = ctx->audio.write_pos - ctx->audio.read_pos;
    if ((uint64_t)ctx->audio.ring_bytes - used < (uint64_t)len) {
        ctx->audio.drops++;
        return;
    }
    if (is_zero_pad) {
        ring_push_zeros(ctx->audio.ring_mem, ctx->audio.ring_bytes, ctx->audio.write_pos, (size_t)len);
    } else {
        ring_push_bytes(ctx->audio.ring_mem, ctx->audio.ring_bytes, ctx->audio.write_pos, data, (size_t)len);
    }
    ctx->audio.write_pos += (uint64_t)len;
    uint64_t a_avail = ctx->audio.write_pos - ctx->audio.read_pos;
    if ((ctx->audio.wav_open && a_avail >= (uint64_t)AUDIO_FLUSH_CHUNK) ||
        (!ctx->audio.wav_open && a_avail >= (uint64_t)AUDIO_SPILL_THRESH)) {
        pthread_cond_signal(&ctx->has_chunk);
    }
}

/* Flush pre-sync audio buffer once RAW frame 0 timestamp + hardware VFC are latched */
static void audio_apply_sync_and_flush(rec_ctx_t *ctx, unsigned char *presync_buf, uint32_t *presync_used,
                                       uint64_t t_audio_start_ns, uint32_t aud_vfc, uint32_t aud_sub_960k,
                                       int aud_vfc_valid, uint32_t *rem_trim_bytes, int *synced) {
    pthread_mutex_lock(&ctx->mu);
    int vstarted = ctx->audio.video_started;
    uint64_t fv_ns = ctx->audio.first_video_ns;
    uint32_t fv_vfc = ctx->audio.first_video_vfc;
    int fv_vfc_ok = ctx->audio.first_video_vfc_valid;
    uint32_t vnum = ctx->audio.vfc_num;
    uint32_t vden = ctx->audio.vfc_den;
    if (!vstarted) {
        pthread_mutex_unlock(&ctx->mu);
        return;
    }
    int32_t mono_frames = compute_av_sync_frames(fv_ns, t_audio_start_ns);
    ctx->audio.av_sync_ms = (double)((int64_t)fv_ns - (int64_t)t_audio_start_ns) * 1e-6;
    ctx->audio.first_aud_vfc = aud_vfc;
    ctx->audio.first_aud_sub = aud_sub_960k;

    int32_t delta_frames = mono_frames;
    ctx->audio.sync_used_vfc = 0;
    ctx->audio.vfc_sync_ms = 0.0;
    if (fv_vfc_ok && aud_vfc_valid && vnum > 0U && vden > 0U) {
        int32_t vfc_frames = compute_vfc_sync_frames(fv_vfc, aud_vfc, aud_sub_960k, vnum, vden);
        ctx->audio.vfc_sync_ms = (double)vfc_frames / 48.0;
        int32_t diff_vs_mono = vfc_frames - mono_frames;
        if (diff_vs_mono < 0) diff_vs_mono = -diff_vs_mono;
        /* Sanity guard: accept hardware VFC sync when within +/-200 ms of CLOCK_MONOTONIC */
        if (diff_vs_mono <= 9600) {
            delta_frames = vfc_frames;
            ctx->audio.sync_used_vfc = 1;
        }
    }
    ctx->audio.sync_adjust_frames = delta_frames;

    if (delta_frames > 0) {
        uint32_t trim = (uint32_t)delta_frames * 4U;
        if (trim >= *presync_used) {
            *rem_trim_bytes = trim - *presync_used;
            *presync_used = 0U;
        } else {
            uint32_t keep = *presync_used - trim;
            audio_ring_push_locked(ctx, presync_buf + trim, keep, 0);
            *presync_used = 0U;
            *rem_trim_bytes = 0U;
        }
    } else {
        if (delta_frames < 0) {
            uint32_t pad = (uint32_t)(-delta_frames) * 4U;
            audio_ring_push_locked(ctx, NULL, pad, 1);
        }
        if (*presync_used > 0U) {
            audio_ring_push_locked(ctx, presync_buf, *presync_used, 0);
            *presync_used = 0U;
        }
        *rem_trim_bytes = 0U;
    }
    *synced = 1;
    pthread_mutex_unlock(&ctx->mu);
}

/* Background ADT (0x827F0741) audio capture thread: zero Fsys calls (all disk I/O stays on sd_writer_thread). */
static void *adt_audio_rec_thread(void *arg) {
    rec_ctx_t *ctx = (rec_ctx_t *)arg;
    uint32_t recv_mbx = 0U, free_mbx = 0U;
    if (g_api.osal_dyn_alloc(42U, 0x2D9U, &recv_mbx) != 0 ||
        g_api.osal_dyn_alloc(42U, 0x2D9U, &free_mbx) != 0 ||
        recv_mbx == 0U || free_mbx == 0U) {
        if (recv_mbx) (void)g_api.osal_dyn_free(74U, 0U, (uintptr_t)recv_mbx);
        if (free_mbx) (void)g_api.osal_dyn_free(74U, 0U, (uintptr_t)free_mbx);
        return NULL;
    }

    int mem_fd = open("/dev/mem", O_RDONLY | O_SYNC);
    unsigned char *presync_buf = (unsigned char *)malloc(AUDIO_PRESYNC_BYTES);
    unsigned char *pkt_buf = (unsigned char *)malloc(16384U);
    if (mem_fd < 0 || !presync_buf || !pkt_buf) {
        if (mem_fd >= 0) close(mem_fd);
        if (presync_buf) free(presync_buf);
        if (pkt_buf) free(pkt_buf);
        (void)g_api.osal_dyn_free(74U, 0U, (uintptr_t)recv_mbx);
        (void)g_api.osal_dyn_free(74U, 0U, (uintptr_t)free_mbx);
        return NULL;
    }
    size_t page = (size_t)sysconf(_SC_PAGESIZE);

    /* Phase 1: SET_OUTPUT_FORMAT_PARAM (0x200c / 0x1000) -> dst_osal_id = recv_mbx, format = 0 */
    unsigned char msg[32];
    memset(msg, 0, sizeof(msg));
    msg[0] = 0x0CU; msg[1] = 0x20U;
    msg[2] = 0x00U; msg[3] = 0x10U;
    msg[4] = 0x14U; msg[5] = 0x00U;
    msg[6] = 0x01U; msg[7] = 0x00U;
    put_u32_le(msg + 8U, recv_mbx);
    put_u32_le(msg + 12U, 0U);
    msg[16] = 0x10U;
    int send_rc = adt_send_msg(recv_mbx, recv_mbx, msg, 20U);

    int setup_ack = 0;
    uint32_t setup_err = 0xFFFFFFFFU;
    uint64_t d_setup = now_ns() + 800000000ULL;
    while (send_rc == 0 && !setup_ack && !ctx->audio.stop_audio && now_ns() < d_setup) {
        void *raw = NULL;
        if (g_api.osal_rcv_tmo(recv_mbx, &raw, 0) == 0 && raw) {
            const unsigned char *p = adt_unwrap_payload(raw);
            uint16_t cmd = (uint16_t)p[2] | ((uint16_t)p[3] << 8);
            if (cmd == 0x2000U) {
                setup_ack = 1;
                setup_err = get_u32_le(p + 8U);
            } else if (cmd == 0x3000U) {
                (void)adt_dmm_free_unit(free_mbx, get_u32_le(p + 12U));
            }
            (void)g_api.osal_free(recv_mbx, raw);
        } else {
            struct timespec slp = { 0, 1000000L }; /* 1 ms */
            nanosleep(&slp, NULL);
        }
    }

    /* If aborted during Phase 1 before 0x2000 arrived, wait briefly so ADT doesn't reply to a freed mailbox */
    if (send_rc == 0 && !setup_ack && ctx->audio.stop_audio) {
        uint64_t d_abort = now_ns() + 60000000ULL; /* 60 ms */
        while (!setup_ack && now_ns() < d_abort) {
            void *raw = NULL;
            if (g_api.osal_rcv_tmo(recv_mbx, &raw, 0) == 0 && raw) {
                const unsigned char *p = adt_unwrap_payload(raw);
                uint16_t cmd = (uint16_t)p[2] | ((uint16_t)p[3] << 8);
                if (cmd == 0x2000U) setup_ack = 1;
                else if (cmd == 0x3000U) (void)adt_dmm_free_unit(free_mbx, get_u32_le(p + 12U));
                (void)g_api.osal_free(recv_mbx, raw);
            } else {
                struct timespec slp = { 0, 1000000L };
                nanosleep(&slp, NULL);
            }
        }
    }

    if (setup_ack && setup_err == 0U && !ctx->audio.stop_audio) {
        /* Phase 2: UVC_STREAMING_MODE (0x200c / 0x1001, enable=1) */
        memset(msg, 0, sizeof(msg));
        msg[0] = 0x0CU; msg[1] = 0x20U;
        msg[2] = 0x01U; msg[3] = 0x10U;
        msg[4] = 0x10U; msg[5] = 0x00U;
        msg[6] = 0x01U; msg[7] = 0x00U;
        msg[8] = 1U;
        if (adt_send_msg(recv_mbx, recv_mbx, msg, 16U) == 0) {
            ctx->audio.adt_started = 1;
            int start_ack_seen = 0;
            int synced = 0;
            uint32_t presync_used = 0U;
            uint32_t rem_trim_bytes = 0U;
            uint64_t t_audio_start_ns = 0ULL;
            uint32_t first_aud_vfc = 0U, first_aud_sub = 0U;
            int first_aud_vfc_valid = 0;
            uint32_t prev_pkt_vfc = 0U;
            int have_prev_vfc = 0;

            while (!ctx->audio.stop_audio) {
                void *raw = NULL;
                uint64_t t_rcv0 = now_ns();
                /* Blocking 10 ms mailbox receive eliminates 500 Hz nanosleep polling; keep 2 ms
                 * spin-guard fallback if OSAL returns immediately on an error. */
                if (g_api.osal_rcv_tmo(recv_mbx, &raw, 10) == 0 && raw) {
                    const unsigned char *p = adt_unwrap_payload(raw);
                    uint16_t cmd = (uint16_t)p[2] | ((uint16_t)p[3] << 8);
                    if (cmd == 0x2001U) {
                        start_ack_seen = 1;
                    } else if (cmd == 0x3000U) {
                        uint64_t t_pkt = now_ns();
                        uint32_t uhandle = get_u32_le(p + 12U);
                        uint64_t phys1 = get_u64_le(p + 32U);
                        uint32_t sz1   = get_u32_le(p + 40U);
                        uint64_t phys2 = get_u64_le(p + 48U);
                        uint32_t sz2   = get_u32_le(p + 56U);
                        uint32_t cre_vfc = get_u32_le(p + 64U) & 0xFFFFFFU;
                        uint32_t cre_sub = get_u32_le(p + 68U);
                        uint32_t pkt_len = 0U;
                        if (sz1 > 0U && adt_copy_phys_span(mem_fd, page, phys1, sz1, pkt_buf, 16384U, &pkt_len) != 0) {
                            ctx->audio.mmap_errs++;
                            if (sz1 <= 16384U - pkt_len) {
                                memset(pkt_buf + pkt_len, 0, sz1);
                                pkt_len += sz1;
                            }
                        }
                        if (sz2 > 0U && adt_copy_phys_span(mem_fd, page, phys2, sz2, pkt_buf, 16384U, &pkt_len) != 0) {
                            ctx->audio.mmap_errs++;
                            if (sz2 <= 16384U - pkt_len) {
                                memset(pkt_buf + pkt_len, 0, sz2);
                                pkt_len += sz2;
                            }
                        }
                        pkt_len &= ~3U; /* Preserve 16-bit stereo 4-byte frame alignment */
                        /* ALWAYS return DMM unit to AV-CAM immediately */
                        if (adt_dmm_free_unit(free_mbx, uhandle) != 0) {
                            ctx->audio.free_errs++;
                        }
                        ctx->audio.packets++;

                        /* Monitor hardware VFC continuity across 32 ms packets */
                        if (have_prev_vfc) {
                            int32_t dv = vfc24_signed_diff(cre_vfc, prev_pkt_vfc);
                            if (dv < 0 || dv > 8) ctx->audio.vfc_discont++;
                        }
                        prev_pkt_vfc = cre_vfc;
                        have_prev_vfc = 1;

                        if (pkt_len > 0U) {
                            if (!synced) {
                                if (t_audio_start_ns == 0ULL) {
                                    uint64_t pkt_dur_ns = ((uint64_t)pkt_len * 1000000000ULL) / (48000ULL * 4ULL);
                                    t_audio_start_ns = (t_pkt > pkt_dur_ns) ? (t_pkt - pkt_dur_ns) : t_pkt;
                                    first_aud_vfc = cre_vfc;
                                    first_aud_sub = cre_sub;
                                    first_aud_vfc_valid = 1;
                                }
                                if (presync_used + pkt_len > AUDIO_PRESYNC_BYTES) {
                                    uint32_t drop = (presync_used + pkt_len) - AUDIO_PRESYNC_BYTES;
                                    drop = (drop + 3U) & ~3U;
                                    if (drop >= presync_used) {
                                        drop = presync_used;
                                        presync_used = 0U;
                                    } else {
                                        memmove(presync_buf, presync_buf + drop, presync_used - drop);
                                        presync_used -= drop;
                                    }
                                    t_audio_start_ns += ((uint64_t)drop * 1000000000ULL) / (48000ULL * 4ULL);
                                    if (first_aud_vfc_valid && drop > 0U) {
                                        pthread_mutex_lock(&ctx->mu);
                                        uint32_t vnum = ctx->audio.vfc_num;
                                        uint32_t vden = ctx->audio.vfc_den;
                                        pthread_mutex_unlock(&ctx->mu);
                                        if (vnum > 0U && vden > 0U) {
                                            uint64_t ticks_per_vfc = (960000ULL * (uint64_t)vden) / (uint64_t)vnum;
                                            if (ticks_per_vfc > 0ULL) {
                                                uint64_t sub_tot = (uint64_t)first_aud_sub + (uint64_t)drop * 5ULL;
                                                first_aud_vfc = (first_aud_vfc + (uint32_t)(sub_tot / ticks_per_vfc)) & 0xFFFFFFU;
                                                first_aud_sub = (uint32_t)(sub_tot % ticks_per_vfc);
                                            }
                                        } else {
                                            /* Cannot advance VFC across dropped presync bytes -> invalidate stale VFC */
                                            first_aud_vfc_valid = 0;
                                        }
                                    }
                                }
                                if (presync_used + pkt_len <= AUDIO_PRESYNC_BYTES) {
                                    memcpy(presync_buf + presync_used, pkt_buf, pkt_len);
                                    presync_used += pkt_len;
                                }
                                audio_apply_sync_and_flush(ctx, presync_buf, &presync_used,
                                                           t_audio_start_ns, first_aud_vfc, first_aud_sub,
                                                           first_aud_vfc_valid, &rem_trim_bytes, &synced);
                            } else {
                                uint32_t off = 0U;
                                if (rem_trim_bytes > 0U) {
                                    if (rem_trim_bytes >= pkt_len) {
                                        rem_trim_bytes -= pkt_len;
                                        off = pkt_len;
                                    } else {
                                        off = rem_trim_bytes;
                                        rem_trim_bytes = 0U;
                                    }
                                }
                                if (off < pkt_len) {
                                    pthread_mutex_lock(&ctx->mu);
                                    audio_ring_push_locked(ctx, pkt_buf + off, pkt_len - off, 0);
                                    pthread_mutex_unlock(&ctx->mu);
                                }
                            }
                        }
                    }
                    (void)g_api.osal_free(recv_mbx, raw);
                } else {
                    if (!synced && presync_used > 0U) {
                        audio_apply_sync_and_flush(ctx, presync_buf, &presync_used,
                                                   t_audio_start_ns, first_aud_vfc, first_aud_sub,
                                                   first_aud_vfc_valid, &rem_trim_bytes, &synced);
                    }
                    if (now_ns() - t_rcv0 < 2000000ULL) {
                        struct timespec slp = { 0, 2000000L }; /* 2 ms fallback */
                        nanosleep(&slp, NULL);
                    }
                }
            }

            if (!synced && presync_used > 0U) {
                audio_apply_sync_and_flush(ctx, presync_buf, &presync_used,
                                           t_audio_start_ns, first_aud_vfc, first_aud_sub,
                                           first_aud_vfc_valid, &rem_trim_bytes, &synced);
            }

            /* Phase 3: Always disable ADT streaming and drain trailing 0x3000 DMM units! */
            memset(msg, 0, sizeof(msg));
            msg[0] = 0x0CU; msg[1] = 0x20U;
            msg[2] = 0x01U; msg[3] = 0x10U;
            msg[4] = 0x10U; msg[5] = 0x00U;
            msg[6] = 0x01U; msg[7] = 0x00U;
            msg[8] = 0U;
            (void)adt_send_msg(recv_mbx, recv_mbx, msg, 16U);

            /* If Phase 2's 0x2001 ACK hasn't arrived yet, require TWO 0x2001 ACKs so a stale
             * start ACK never terminates Phase 3 before ADT stops sending 0x3000 DMM units! */
            int need_acks = start_ack_seen ? 1 : 2;
            int got_acks = 0;
            uint64_t d_stop = now_ns() + 800000000ULL;
            while (got_acks < need_acks && now_ns() < d_stop) {
                void *raw = NULL;
                uint64_t t_rcv0 = now_ns();
                if (g_api.osal_rcv_tmo(recv_mbx, &raw, 10) == 0 && raw) {
                    const unsigned char *p = adt_unwrap_payload(raw);
                    uint16_t cmd = (uint16_t)p[2] | ((uint16_t)p[3] << 8);
                    if (cmd == 0x2001U) {
                        ++got_acks;
                    } else if (cmd == 0x3000U) {
                        if (adt_dmm_free_unit(free_mbx, get_u32_le(p + 12U)) != 0) {
                            ctx->audio.free_errs++;
                        }
                    }
                    (void)g_api.osal_free(recv_mbx, raw);
                } else if (now_ns() - t_rcv0 < 2000000ULL) {
                    struct timespec slp = { 0, 2000000L };
                    nanosleep(&slp, NULL);
                }
            }
        }
    }

    for (int d = 0; d < 64; ++d) {
        void *raw = NULL;
        if (g_api.osal_rcv_tmo(recv_mbx, &raw, 0) != 0 || !raw) break;
        const unsigned char *p = adt_unwrap_payload(raw);
        uint16_t cmd = (uint16_t)p[2] | ((uint16_t)p[3] << 8);
        if (cmd == 0x3000U) (void)adt_dmm_free_unit(free_mbx, get_u32_le(p + 12U));
        (void)g_api.osal_free(recv_mbx, raw);
    }
    for (int d = 0; d < 64; ++d) {
        void *raw = NULL;
        if (g_api.osal_rcv_tmo(free_mbx, &raw, 0) != 0 || !raw) break;
        (void)g_api.osal_free(free_mbx, raw);
    }
    (void)g_api.osal_dyn_free(74U, 0U, (uintptr_t)recv_mbx);
    (void)g_api.osal_dyn_free(74U, 0U, (uintptr_t)free_mbx);
    close(mem_fd);
    free(presync_buf);
    free(pkt_buf);
    return NULL;
}

static int ensure_wav_opened_for_spill(rec_ctx_t *ctx) {
    if (ctx->audio.wav_open) return 1;
    if (!ctx->audio.enabled || ctx->audio.wav_io_error) return 0;
    if (!g_api.seek_fn) {
        /* Mark wav_io_error so sd_writer_thread never busy-spins on audio_ready */
        pthread_mutex_lock(&ctx->mu);
        ctx->audio.wav_io_error = 1;
        ctx->audio.wav_io_error_rc = -ENOSYS;
        pthread_mutex_unlock(&ctx->mu);
        return 0;
    }
    (void)g_api.remove_fn(ctx->audio.wav_path);
    uint64_t wfd = 0ULL;
    if (g_api.open_fn(ctx->audio.wav_path, &wfd, 6) != 0) {
        pthread_mutex_lock(&ctx->mu);
        ctx->audio.wav_io_error = 1;
        ctx->audio.wav_io_error_rc = -10;
        pthread_mutex_unlock(&ctx->mu);
        return 0;
    }
    unsigned char *hdr4k = (unsigned char *)alloc_aligned_4k(WAV_HDR_ALIGNED_BYTES);
    if (!hdr4k) {
        (void)g_api.close_fn(wfd);
        (void)g_api.remove_fn(ctx->audio.wav_path);
        pthread_mutex_lock(&ctx->mu);
        ctx->audio.wav_io_error = 1;
        ctx->audio.wav_io_error_rc = -11;
        pthread_mutex_unlock(&ctx->mu);
        return 0;
    }
    build_wav_header_4096(hdr4k, 48000U, 2U, 16U, 0U, 0ULL, NULL, NULL, 0ULL);
    int hwr = g_api.write_fn(wfd, hdr4k, WAV_HDR_ALIGNED_BYTES);
    free(hdr4k);
    if (hwr != (int)WAV_HDR_ALIGNED_BYTES) {
        (void)g_api.close_fn(wfd);
        (void)g_api.remove_fn(ctx->audio.wav_path);
        pthread_mutex_lock(&ctx->mu);
        ctx->audio.wav_io_error = 1;
        ctx->audio.wav_io_error_rc = hwr;
        pthread_mutex_unlock(&ctx->mu);
        return 0;
    }
    pthread_mutex_lock(&ctx->mu);
    ctx->audio.wav_fd = wfd;
    ctx->audio.wav_open = 1;
    pthread_mutex_unlock(&ctx->mu);
    return 1;
}

static int flush_audio_span(rec_ctx_t *ctx, size_t off, uint32_t len) {
    if (!ctx->audio.wav_open || ctx->audio.wav_io_error || len == 0U) return 0;
    int wr = g_api.write_fn(ctx->audio.wav_fd, ctx->audio.ring_mem + off, len);
    if (wr != (int)len) {
        pthread_mutex_lock(&ctx->mu);
        ctx->audio.wav_io_error = 1;
        ctx->audio.wav_io_error_rc = wr;
        pthread_mutex_unlock(&ctx->mu);
        return -1;
    }
    pthread_mutex_lock(&ctx->mu);
    ctx->audio.read_pos += (uint64_t)wr;
    ctx->audio.wav_pcm_written += (uint64_t)wr;
    pthread_mutex_unlock(&ctx->mu);
    return 0;
}

static void drain_audio_ring_chunks(rec_ctx_t *ctx, int flush_all) {
    for (;;) {
        pthread_mutex_lock(&ctx->mu);
        int enabled = (ctx->audio.enabled && !ctx->audio.wav_io_error && ctx->audio.ring_mem != NULL);
        int is_open = ctx->audio.wav_open;
        uint64_t avail = enabled ? (ctx->audio.write_pos - ctx->audio.read_pos) : 0ULL;
        uint64_t rpos = ctx->audio.read_pos;
        uint64_t tgt = ctx->audio.target_pcm_bytes;
        uint64_t written = ctx->audio.wav_pcm_written;
        pthread_mutex_unlock(&ctx->mu);

        if (!enabled) break;
        if (!is_open) {
            /* Keep short clips (<~19 s) 100% in RAM until Fsys_PGExit so SD sees pure single-file .SRAW! */
            if (flush_all || avail < (uint64_t)AUDIO_SPILL_THRESH) break;
            if (!ensure_wav_opened_for_spill(ctx)) break;
            is_open = 1;
        }
        if (flush_all && tgt > 0ULL) {
            if (written >= tgt) break;
            uint64_t need = tgt - written;
            if (avail > need) avail = need;
        }
        if (avail == 0ULL) break;
        if (!flush_all && avail < (uint64_t)AUDIO_FLUSH_CHUNK) break;

        size_t off = (size_t)(rpos % (uint64_t)ctx->audio.ring_bytes);
        size_t first = ctx->audio.ring_bytes - off;
        uint64_t want = flush_all ? avail : (uint64_t)AUDIO_FLUSH_CHUNK;
        uint32_t n = (want <= (uint64_t)first) ? (uint32_t)want : (uint32_t)first;
        if (flush_audio_span(ctx, off, n) != 0) break;
        if (!flush_all) break;
    }
    /* If spilled and slightly short of exact video-frame target (<= 250 ms), pad exact tail silence */
    if (flush_all && ctx->audio.wav_open && !ctx->audio.wav_io_error && ctx->audio.target_pcm_bytes > 0ULL &&
        ctx->audio.wav_pcm_written < ctx->audio.target_pcm_bytes) {
        uint64_t deficit = ctx->audio.target_pcm_bytes - ctx->audio.wav_pcm_written;
        if (deficit <= 48000ULL) {
            unsigned char *zbuf = (unsigned char *)calloc(1U, (size_t)deficit);
            if (zbuf) {
                int wr = g_api.write_fn(ctx->audio.wav_fd, zbuf, (uint32_t)deficit);
                free(zbuf);
                pthread_mutex_lock(&ctx->mu);
                if (wr == (int)deficit) {
                    ctx->audio.wav_pcm_written += deficit;
                } else {
                    ctx->audio.wav_io_error = 1;
                    ctx->audio.wav_io_error_rc = wr;
                }
                pthread_mutex_unlock(&ctx->mu);
            }
        }
    }
}

#endif /* A7M4_RAW_REC_AUDIO_H */
