/*
 * ILCE-7M4 P2 2000 Hz Streaming Inline Gyroscope + Accelerometer Capture Module (CP LMB Ring).
 * Zero 4 MiB RAM buffer: drains finalized LMB slots directly into per-frame inline SRAW v3 chunks
 * (unlimited recording duration, power-loss safe, ~424 B/frame).
 * Internal module included by raw_rec_plugin.c (and host-side offline unit tests).
 */
#ifndef A7M4_RAW_REC_GYRO_H
#define A7M4_RAW_REC_GYRO_H

/* CP hardware SysV VFC, ProispDelay, and 2000 Hz LMB IMU ring fixed VAs
 * (verified in CPAPP-B.BIN.i64 0x616A10 / 0x172480 / 0x13F988 / 0x9B7386 / 0x9B86CA) */
#define CP_SYSV_VFC_BLOCK_VA    0x01220800U /* +0x08: live 24-bit SysV VFC (ch5), +0x24: exact period_us */
#define CP_PROISP_DLY_BLOCK_VA  0x00F436C0U /* +0x38: ProispDelay.Vfc (u16), +0x3A: ProispDelay.Sub960kHz (u16) */
#define CP_LMB_RING_CTL_AL_VA   0x0140D580U /* 64 B aligned; +0x28 = 0x0140D5A8 write idx (0..9) */
#define CP_LMB_DLY_CTL_AL_VA    0x014B06C0U /* 64 B aligned; +0x18 = 0x014B06D8 live LMB delay D (1..4) */
#define CP_LMB_RING_BASE_VA     0x01A6167CU /* 10 x 2084 B LMB IMU ring (bytes 0..831 hold hdr + 4x180B 2000Hz bursts) */
#define CP_LMB_SLOT_BYTES       2084U
#define CP_LMB_SLOT_COUNT       10U
#define CP_LMB_SLOT_READ_BYTES  832U        /* Covers 0..99 header + 100..819 (4x180B) IMU bursts */

#define P2_GYRO_SLOT_HDR_BYTES  28U
#define P2_GYRO_INLINE_MAX      8192U       /* Up to 8 back-to-back LMB slots (8 * 556 B = 4448 B) */

typedef struct {
    p2_gyro_calib_t calib;
    uint32_t last_lmb_seq;
    uint64_t total_bytes;
    int      have_seq;
    uint8_t  lmb_delay;  /* Sony CP LMB delay D (0x014B06D8): 2=50/60p, 3=S35<=30p, 4=2V<=30p */
    /* Opening ~100 ms gravity accumulator (200 samples @ 2000 Hz) for v3.1 GEOM TLV */
    uint32_t grav_n;
    double   grav_sum[3];
    double   grav_sum_sq[3];
} p2_gyro_state_t;

static void p2_gyro_init(p2_gyro_state_t *g) {
    memset(g, 0, sizeof(*g));
    g->calib.hz_gyro = 2000U;
    g->calib.scale_gyro = 65.5f;
    g->calib.scale_accel = 8192.0f;
    g->calib.dly_gyro_us = 1056;
    g->calib.ts_res_us = 1U;
    g->lmb_delay = 2U;
}

static void p2_gyro_set_delay(p2_gyro_state_t *g, uint32_t d) {
    if (!g) return;
    if (d < 1U) d = 1U;
    if (d > 4U) d = 4U;
    g->lmb_delay = (uint8_t)d;
}

/* Sony lmb_ring_get_delayed_slot(D) writes tc_collo_notify_lmb metadata into
 * (cur_idx + 9 - D) % 10. Reading 1 full slot behind that (lag = D + 2, clamped 3..6)
 * eliminates both same-slot race (D=2) and premature reads (D=3/4). */
static uint32_t p2_gyro_fin_lag(const p2_gyro_state_t *g) {
    uint32_t d = g ? (uint32_t)g->lmb_delay : 2U;
    uint32_t lag = d + 2U;
    if (lag < 3U) lag = 3U;
    if (lag > 6U) lag = 6U;
    return lag;
}

/* Max finalized slots readable in one catch-up burst while leaving 1 guard slot
 * ahead of live cur_idx so we NEVER read cur_idx or (cur_idx + 1) % 10. */
static uint32_t p2_gyro_max_backtrack(const p2_gyro_state_t *g) {
    uint32_t lag = p2_gyro_fin_lag(g);
    return (CP_LMB_SLOT_COUNT > lag + 1U) ? (CP_LMB_SLOT_COUNT - lag - 1U) : 1U;
}

/* Coordinate video-frame poll divider with LMB ring rate & max_backtrack:
 * - <=35p (or D>=3): 2 LMB slots/video frame, max_back=3..4 -> poll every 1 frame (delta=2).
 * - 50/60p (D=2):    1 LMB slot/video frame,  max_back=5    -> poll every 2 frames (delta=2).
 * - 100/120p:        0.5 LMB slot/video frame, max_back=5   -> poll every 3 frames (delta=1..2). */
static uint32_t p2_gyro_poll_interval_frames(uint32_t fps_num, uint32_t fps_den, uint8_t lmb_delay) {
    double fps = (fps_den > 0U) ? ((double)fps_num / (double)fps_den) : 25.0;
    if (fps <= 35.0 || lmb_delay >= 3U) return 1U;
    if (fps <= 75.0) return 2U;
    return 3U;
}

/* Probe live CP LMB delay D from 0x014B06D8 once at capture start; fall back by mode/FPS. */
static uint8_t p2_gyro_probe_delay(p2_gyro_state_t *g, uint64_t probe_phys, const unsigned char *va_probe,
                                   uint32_t mode_key, uint32_t fps_num, uint32_t fps_den) {
    if (!g) return 2U;
    if (va_probe && g_api.dma_transfer &&
        g_api.dma_transfer(0, (uint64_t)CP_LMB_DLY_CTL_AL_VA, probe_phys, 64U) == 0) {
        uint16_t d = (uint16_t)va_probe[0x18U] | ((uint16_t)va_probe[0x19U] << 8);
        if (d >= 1U && d <= 4U) {
            p2_gyro_set_delay(g, d);
            return g->lmb_delay;
        }
    }
    double fps = (fps_den > 0U) ? ((double)fps_num / (double)fps_den) : 25.0;
    if (fps <= 35.0) {
        p2_gyro_set_delay(g, (mode_key == 0x0880U || mode_key == 0x08C0U || mode_key == 0x0820U) ? 4U : 3U);
    } else {
        p2_gyro_set_delay(g, 2U);
    }
    return g->lmb_delay;
}

/* Pack one 832-byte LMB slot prefix into out_buf + *used_io (28 B hdr + scnt * 12 B).
 * Returns sample_count, or 0 if invalid or out of staging space. */
static uint32_t p2_gyro_pack_lmb_slot(p2_gyro_state_t *g, const unsigned char *slot,
                                      uint32_t video_frame_idx, uint32_t frame_ts_us,
                                      unsigned char *out_buf, uint32_t out_cap, uint32_t *used_io) {
    if (!g || !slot || !out_buf || !used_io) return 0U;
    uint32_t raw_w0 = get_u32_le(slot + 0U);
    uint32_t lmb_seq = raw_w0 >> 8;
    uint16_t hz_g = (uint16_t)slot[22] | ((uint16_t)slot[23] << 8);
    float scale_g = get_f32_le(slot + 32U);
    float scale_a = get_f32_le(slot + 36U);
    float frame_ms = get_f32_le(slot + 8U);
    if (hz_g < 100U || hz_g > 10000U || !(scale_g > 1.0f && scale_g < 10000.0f)) {
        return 0U;
    }

    unsigned char sbuf[44U * 12U];
    uint32_t scnt = 0U;
    uint8_t vsync_idx = 0xFFU;
    uint16_t vsync_sub_us = 0U;

    for (uint32_t bi = 0U; bi < 4U; ++bi) {
        const unsigned char *b = slot + 100U + bi * 180U;
        uint16_t hdr16 = (uint16_t)b[1] | ((uint16_t)b[2] << 8);
        uint32_t cnt = (uint32_t)(hdr16 >> 12);
        if (cnt >= 12U) cnt = 4U;
        for (uint32_t si = 0U; si < cnt && scnt < 44U; ++si) {
            const unsigned char *s = b + 3U + si * 16U;
            if (vsync_idx == 0xFFU && (s[0] & 0x0CU) == 0x0CU) {
                vsync_idx = (uint8_t)scnt;
                vsync_sub_us = (uint16_t)s[14] | ((uint16_t)s[15] << 8);
            }
            unsigned char *dst = sbuf + scnt * 12U;
            memcpy(dst + 0U, s + 7U, 6U); /* gx, gy, gz */
            memcpy(dst + 6U, s + 1U, 6U); /* ax, ay, az */
            if (g->grav_n < 200U) {
                int16_t ax = (int16_t)((uint16_t)s[1] | ((uint16_t)s[2] << 8));
                int16_t ay = (int16_t)((uint16_t)s[3] | ((uint16_t)s[4] << 8));
                int16_t az = (int16_t)((uint16_t)s[5] | ((uint16_t)s[6] << 8));
                double dax = (double)ax, day = (double)ay, daz = (double)az;
                g->grav_sum[0] += dax; g->grav_sum_sq[0] += dax * dax;
                g->grav_sum[1] += day; g->grav_sum_sq[1] += day * day;
                g->grav_sum[2] += daz; g->grav_sum_sq[2] += daz * daz;
                g->grav_n++;
            }
            ++scnt;
        }
    }
    if (scnt == 0U) return 0U;

    uint32_t rec_bytes = P2_GYRO_SLOT_HDR_BYTES + scnt * 12U;
    if (*used_io + rec_bytes > out_cap) return 0U;

    if (g->calib.slot_count == 0U) {
        g->calib.hz_gyro = hz_g;
        g->calib.scale_gyro = scale_g;
        g->calib.scale_accel = (scale_a > 1.0f && scale_a < 100000.0f) ? scale_a : 8192.0f;
        g->calib.accel_offset[0] = get_f32_le(slot + 40U);
        g->calib.accel_offset[1] = get_f32_le(slot + 44U);
        g->calib.accel_offset[2] = get_f32_le(slot + 48U);
        g->calib.dly_gyro_us = (int16_t)((uint16_t)slot[18] | ((uint16_t)slot[19] << 8));
        uint32_t tres = get_u32_le(slot + 28U);
        g->calib.ts_res_us = (tres >= 1U && tres <= 1000U) ? (uint16_t)tres : 1U;
        g->calib.first_lmb_seq = lmb_seq;
    }

    unsigned char *rec = out_buf + *used_io;
    uint32_t fms_x1000 = (frame_ms > 0.5f && frame_ms < 1000.0f) ? (uint32_t)(frame_ms * 1000.0f + 0.5f) : 20000U;
    put_u32_le(rec + 0U, lmb_seq);
    put_u32_le(rec + 4U, video_frame_idx);
    put_u32_le(rec + 8U, fms_x1000);
    memcpy(rec + 12U, slot + 74U, 6U); /* Sony factory per-frame gyro_bias[3] (i16 LE) */
    put_u16_le(rec + 18U, vsync_sub_us);
    rec[20] = (unsigned char)scnt;
    rec[21] = vsync_idx;
    rec[22] = (unsigned char)((slot[52] & 1U) | ((slot[53] & 1U) << 1));
    rec[23] = 0U;
    put_u32_le(rec + 24U, frame_ts_us);
    memcpy(rec + P2_GYRO_SLOT_HDR_BYTES, sbuf, scnt * 12U);

    *used_io += rec_bytes;
    g->calib.slot_count++;
    g->calib.total_samples += scnt;
    return scnt;
}

/* Compute gated start-of-clip gravity vector (in g) from opening ~100 ms LMB accel samples.
 * Returns sample count (>0) only when ||g|| in [0.85, 1.15] and per-axis std <= 0.15g. */
static inline uint16_t p2_gyro_get_gated_gravity(const p2_gyro_state_t *g, float out_xyz[3]) {
    out_xyz[0] = 0.0f; out_xyz[1] = 0.0f; out_xyz[2] = 0.0f;
    if (!g || g->grav_n < 40U) return 0U;
    double scale_a = (g->calib.scale_accel > 1.0f && g->calib.scale_accel < 100000.0f)
                         ? (double)g->calib.scale_accel
                         : 8192.0;
    double n = (double)g->grav_n;
    double mean_g[3];
    for (int i = 0; i < 3; ++i) {
        double m_raw = g->grav_sum[i] / n;
        double var_raw = (g->grav_sum_sq[i] / n) - (m_raw * m_raw);
        if (var_raw < 0.0) var_raw = 0.0;
        double var_g = var_raw / (scale_a * scale_a);
        if (var_g > 0.0225) return 0U; /* std > 0.15g -> camera moving */
        mean_g[i] = (m_raw - (double)g->calib.accel_offset[i]) / scale_a;
    }
    double norm2 = mean_g[0] * mean_g[0] + mean_g[1] * mean_g[1] + mean_g[2] * mean_g[2];
    if (norm2 < 0.7225 || norm2 > 1.3225) return 0U; /* ||g|| outside [0.85g, 1.15g] */
    out_xyz[0] = (float)mean_g[0];
    out_xyz[1] = (float)mean_g[1];
    out_xyz[2] = (float)mean_g[2];
    return (uint16_t)(g->grav_n > 65535U ? 65535U : g->grav_n);
}

static int p2_gyro_dma_read_slot(uint64_t probe_phys, const unsigned char *va_probe,
                                 uint32_t slot_idx, unsigned char out832[CP_LMB_SLOT_READ_BYTES]) {
    if (slot_idx >= CP_LMB_SLOT_COUNT) return -1;
    uint64_t va = (uint64_t)CP_LMB_RING_BASE_VA + (uint64_t)slot_idx * (uint64_t)CP_LMB_SLOT_BYTES;
    uint64_t va_al = va & ~63ULL;
    uint32_t pad = (uint32_t)(va - va_al);
    uint32_t len_al = (pad + CP_LMB_SLOT_READ_BYTES + 63U) & ~63U;
    if (len_al > 4096U) return -2;
    if (g_api.dma_transfer(0, va_al, probe_phys, len_al) != 0) return -3;
    memcpy(out832, va_probe + pad, CP_LMB_SLOT_READ_BYTES);
    return 0;
}

/* Drain all newly finalized 2000 Hz LMB IMU slots from CP ring into out_buf (8-byte padded).
 * Sets *out_slots and *out_bytes (0 if none), and returns latest 24-bit lmb_seq. */
static uint32_t p2_gyro_poll_inline(p2_gyro_state_t *g, uint64_t probe_phys, const unsigned char *va_probe,
                                    uint32_t video_frame_idx, uint32_t frame_ts_us,
                                    unsigned char *out_buf, uint32_t out_cap,
                                    uint8_t *out_slots, uint16_t *out_bytes) {
    if (out_slots) *out_slots = 0U;
    if (out_bytes) *out_bytes = 0U;
    if (!g || !out_buf || out_cap < 64U) return g ? g->last_lmb_seq : 0U;

    if (g_api.dma_transfer(0, (uint64_t)CP_LMB_RING_CTL_AL_VA, probe_phys, 64U) != 0) {
        return g->last_lmb_seq;
    }
    uint32_t cur_idx = get_u32_le(va_probe + 0x28U); /* 0x0140D5A8 */
    if (cur_idx >= CP_LMB_SLOT_COUNT) return g->last_lmb_seq;

    /* Stay 1 full slot behind Sony's lmb_ring_get_delayed_slot(D) = (cur_idx + 9 - D) % 10
     * so both the 400Hz SPI burst packer and tc_collo_notify_lmb have finished writing. */
    uint32_t fin_lag = p2_gyro_fin_lag(g);
    uint32_t max_back = p2_gyro_max_backtrack(g);
    uint32_t fin_idx = (cur_idx + CP_LMB_SLOT_COUNT - fin_lag) % CP_LMB_SLOT_COUNT;
    unsigned char fin_slot[CP_LMB_SLOT_READ_BYTES];
    if (p2_gyro_dma_read_slot(probe_phys, va_probe, fin_idx, fin_slot) != 0) {
        return g->last_lmb_seq;
    }
    uint32_t fin_seq = get_u32_le(fin_slot + 0U) >> 8;
    if (!g->have_seq && fin_seq == 0U) return g->last_lmb_seq;

    uint32_t used = 0U;
    uint8_t nslots = 0U;
    uint32_t safe_cap = out_cap & ~7U;

    if (!g->have_seq) {
        if (p2_gyro_pack_lmb_slot(g, fin_slot, video_frame_idx, frame_ts_us, out_buf, safe_cap, &used) > 0U) {
            g->last_lmb_seq = fin_seq;
            g->have_seq = 1;
            nslots = 1U;
        }
    } else {
        uint32_t delta = (fin_seq - g->last_lmb_seq) & 0xFFFFFFU;
        if (delta > 0U && delta <= 0x7FFFFFU) {
            if (delta > max_back) {
                /* Ring overrun (>max_back finalized slots elapsed since last poll): resync
                 * last_lmb_seq to max_back slots before fin_seq so only guaranteed-safe
                 * finalized slots are packed and gyro capture NEVER deadlocks or reads live slots. */
                g->last_lmb_seq = (fin_seq - max_back) & 0xFFFFFFU;
                delta = max_back;
            }
            unsigned char tmp_slot[CP_LMB_SLOT_READ_BYTES];
            for (uint32_t back = delta - 1U; back > 0U; --back) {
                uint32_t sidx = (fin_idx + CP_LMB_SLOT_COUNT - back) % CP_LMB_SLOT_COUNT;
                if (p2_gyro_dma_read_slot(probe_phys, va_probe, sidx, tmp_slot) == 0) {
                    uint32_t sseq = get_u32_le(tmp_slot + 0U) >> 8;
                    uint32_t sd = (sseq - g->last_lmb_seq) & 0xFFFFFFU;
                    if (sd >= 1U && sd <= max_back + 1U) {
                        if (p2_gyro_pack_lmb_slot(g, tmp_slot, video_frame_idx, frame_ts_us, out_buf, safe_cap, &used) > 0U) {
                            g->last_lmb_seq = sseq;
                            nslots++;
                        }
                    }
                }
            }
            uint32_t fd = (fin_seq - g->last_lmb_seq) & 0xFFFFFFU;
            if (fd >= 1U && fd <= max_back + 1U) {
                if (p2_gyro_pack_lmb_slot(g, fin_slot, video_frame_idx, frame_ts_us, out_buf, safe_cap, &used) > 0U) {
                    g->last_lmb_seq = fin_seq;
                    nslots++;
                }
            }
        }
    }

    if (used > 0U) {
        uint32_t padded = (used + 7U) & ~7U;
        if (padded > safe_cap) padded = used;
        if (padded > used) memset(out_buf + used, 0, padded - used);
        g->total_bytes += (uint64_t)padded;
        if (out_slots) *out_slots = nslots;
        if (out_bytes) *out_bytes = (uint16_t)padded;
    }
    return g->last_lmb_seq;
}

#endif /* A7M4_RAW_REC_GYRO_H */
