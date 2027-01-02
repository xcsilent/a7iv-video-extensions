/*
 * ILCE-7M4 3.2K 100p (0x5220 / tag 0xAC / og_flag == 3) libmpr.so LMB Gyro/RTMD
 * full-chain unlock & 50 Hz -> 100 fps half-slot splitter.
 *
 * Linked directly into verified 0-xref dead debug printer sub_25D6D4 (0x25D6D4..0x25E718,
 * 4164 B) with zero ELF PT_LOAD header changes and zero relocations (pure PC-relative PIC).
 *
 * Architecture:
 *   1. mpr_hook_lmb_fps_gate (0x109CD0 in xavcsMovieMeta_IsLmbSupportedFrameRate):
 *      Allow LMB channel 0 open when fps == 100 AND (a1->lmb_state (+0x6C) != 0 OR
 *      libmpr+0x45EE80 (og_flag) == 3). Checking a1+0x6C guarantees sub_109D00 always
 *      closes /dev/mem + mmap + LMB IPC even if appFw switches mode (og_flag -> 0)
 *      before StreamWorker finishes stopping. Stock FHD 100p (og_flag == 0, state == 0)
 *      remains 100% untouched.
 *   2. mpr_hook_lmb_sync_vfc (0x1093E0 in xavcsMovieMeta_SyncLmbRingToBatchVfc):
 *      When DefStruct::FrameRate == 8 (100p), clear bit 0 of batch start/end VFC
 *      so (sysv_vfc<<8)|0 and (sysv_vfc<<8)|1 match the 50 Hz LMB slot (sysv_vfc<<8)|0.
 *   3. mpr_hook_fetch_lmb_100p (0x109404 in xavcsMovieMeta_FetchLmbImuSlots):
 *      Handle case 8 (100p): peek 50 Hz 20 ms LMB slot (with 1-slot dropped-odd catchup)
 *      and synthesize a clean 10 ms half-slot into xavcsMovieMeta+0xF0 (23,552 B per-instance
 *      buffer unused at >60p):
 *        - slot[5] = 0 (passes 0x19CD58/0x1A1524 natively; ReadStartTimeOffset =
 *          read_start_us + frame_ms * 1000 * (1 - MetaInfo[0x3BF]))
 *        - frame_ms *= 0.5f (20.0 ms -> 10.0 ms)
 *        - Even frame (vfc&1 == 0): IMU bursts 0..1 (0..10 ms), OIS/IBIS 0..1
 *        - Odd  frame (vfc&1 == 1): IMU bursts 2..3 (10..20 ms) with exact synthesized VSYNC
 *          marker shifted by +half_smp - n01 (clamped with exact vsub compensation so
 *          W25 == 1 always holds and sub_19A36C never hits divide-by-zero NaN),
 *          OIS/IBIS 2..3 shifted by -10000 us.
 *   4. mpr_hook_lmb_pop_100p (0x10A924 in xavcsMovieMeta::WriteMetaInfo):
 *      Skip sub_FD968 pop on even 100p frames so the 50 Hz slot stays at the ring head
 *      until the paired odd frame consumes it.
 */
#include <stdint.h>

extern uint64_t mpr_lmb_peek_head(uint64_t ch_ctx, uint32_t vfc);
extern uint64_t mpr_lmb_peek_next(uint64_t ch_ctx, uint32_t vfc);
extern uint64_t mpr_lmb_pop_head(uint64_t ch_ctx);

enum {
    LMB_SLOT_BYTES   = 2084U,
    LMB_IMU_OFF      = 100U,
    LMB_BURST_BYTES  = 180U,
    LMB_OIS_OFF      = 1540U,
    LMB_OIS_STRIDE   = 8U,
    LMB_IBIS_OFF     = 1604U,
    LMB_IBIS_STRIDE  = 12U,
    META_SYNTH_OFF   = 0xF0U,
    META_VFC_VALID   = 0xB2U,
    META_VFC_OFF     = 0x1ECU,
};

static inline uint16_t rd16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}

static inline void wr16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFFU);
    p[1] = (uint8_t)(v >> 8);
}

static inline uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0]
         | ((uint32_t)p[1] << 8)
         | ((uint32_t)p[2] << 16)
         | ((uint32_t)p[3] << 24);
}

static inline float rd_f32(const uint8_t *p) {
    union { uint32_t u; float f; } x;
    x.u = rd32(p);
    return x.f;
}

static inline void wr_f32(uint8_t *p, float f) {
    union { uint32_t u; float f; } x;
    x.f = f;
    p[0] = (uint8_t)(x.u & 0xFFU);
    p[1] = (uint8_t)((x.u >> 8) & 0xFFU);
    p[2] = (uint8_t)((x.u >> 16) & 0xFFU);
    p[3] = (uint8_t)((x.u >> 24) & 0xFFU);
}

static void copy_bytes(uint8_t *dst, const uint8_t *src, uint32_t n) {
    for (uint32_t i = 0U; i < n; ++i) dst[i] = src[i];
}

static inline uint32_t burst_sample_count(const uint8_t *b) {
    uint32_t c = (uint32_t)(rd16(b + 1U) >> 12);
    return (c >= 12U) ? 4U : c;
}

static inline int16_t clamp_i16(int32_t v) {
    if (v > 32767) return 32767;
    if (v < -32768) return -32768;
    return (int16_t)v;
}

/* Unconditionally clear 0x0C VSYNC markers across synth bursts 0..1, and if has_vsync && n_avail > 0,
 * stamp a valid marker inside [0, n_avail - 1] with exact vsub tick compensation when target_vidx
 * falls outside [0, n_avail - 1]. Keeps sub_19A36C on the W25 == 1 exact path (never NaN / +500 us). */
static void stamp_synth_vsync(uint8_t *synth, uint32_t n_avail, int has_vsync,
                              int32_t target_vidx, uint32_t vsub_ticks, uint32_t step_ticks) {
    int32_t stamp_idx = -1;
    uint16_t out_vsub = 0U;
    if (has_vsync && n_avail > 0U) {
        if (target_vidx < 0) {
            uint32_t shift = (uint32_t)(-target_vidx);
            uint32_t adj = vsub_ticks + shift * step_ticks;
            if (adj > 0xFFFEU) adj = 0xFFFEU; /* 0xFFFF means invalid in sub_19A36C */
            stamp_idx = 0;
            out_vsub = (uint16_t)adj;
        } else if (target_vidx >= (int32_t)n_avail) {
            uint32_t shift = (uint32_t)(target_vidx - (int32_t)n_avail + 1);
            uint32_t delta = shift * step_ticks;
            uint32_t adj = (vsub_ticks >= delta) ? (vsub_ticks - delta) : 0U;
            if (adj > 0xFFFEU) adj = 0xFFFEU;
            stamp_idx = (int32_t)n_avail - 1;
            out_vsub = (uint16_t)adj;
        } else {
            stamp_idx = target_vidx;
            out_vsub = (uint16_t)((vsub_ticks > 0xFFFEU) ? 0xFFFEU : vsub_ticks);
        }
    }

    int32_t cur = 0;
    for (uint32_t bi = 0U; bi < 2U; ++bi) {
        uint8_t *b = synth + LMB_IMU_OFF + bi * LMB_BURST_BYTES;
        uint32_t cnt = burst_sample_count(b);
        for (uint32_t si = 0U; si < cnt; ++si) {
            uint8_t *s = b + 3U + si * 16U;
            s[0] &= (uint8_t)~0x0CU;
            if (cur == stamp_idx) {
                s[0] |= 0x0CU;
                wr16(s + 14U, out_vsub);
            }
            ++cur;
        }
    }
}

__attribute__((used, noinline))
uint64_t mpr_fetch_lmb_100p_c(uint8_t *meta_obj, const uint8_t *frame_meta,
                              uint32_t fr_enum, uint64_t *out_pair, uint64_t ch_ctx) {
    (void)fr_enum;
    out_pair[0] = 0ULL;
    out_pair[1] = 0ULL;
    if (!meta_obj || !frame_meta || frame_meta[META_VFC_VALID] == 0U)
        return 0ULL;

    uint32_t raw_vfc = rd32(frame_meta + META_VFC_OFF);
    if (raw_vfc == 0xFFFFFFFFU)
        return 0ULL;

    uint32_t base_vfc = raw_vfc & ~1U;
    uint32_t is_odd   = raw_vfc & 1U;

    const uint8_t *raw_slot = (const uint8_t *)(uintptr_t)mpr_lmb_peek_head(ch_ctx, base_vfc);
    if (!raw_slot) {
        /* If a preceding odd 100p frame was dropped, the previous 50 Hz slot may still sit
         * at the ring head; peek index 1 and drop the single orphaned head slot to resync. */
        if (mpr_lmb_peek_next(ch_ctx, base_vfc) != 0ULL) {
            (void)mpr_lmb_pop_head(ch_ctx);
            raw_slot = (const uint8_t *)(uintptr_t)mpr_lmb_peek_head(ch_ctx, base_vfc);
        }
        if (!raw_slot)
            return 0ULL;
    }

    uint8_t *synth = meta_obj + META_SYNTH_OFF;
    copy_bytes(synth, raw_slot, LMB_SLOT_BYTES);

    /* Normalize slot frequency index to 0 (single-slot frame) and halve frame_ms (20->10 ms).
     * GetSerializedLength_ImagerControlInformation (0x19CD58) and ExecuteSerialize (0x1A1524)
     * accept slot[5]==0 natively and emit ReadStartTimeOffset = read_start_us +
     * frame_ms * 1000 * (1 - MetaInfo[0x3BF]). */
    synth[5] = 0U;
    float fms = rd_f32(raw_slot + 8U);
    float half_ms = fms * 0.5f;
    wr_f32(synth + 8U, half_ms);
    int32_t half_us = (half_ms > 0.0f) ? (int32_t)(half_ms * 1000.0f + 0.5f) : 10000;

    /* Scan all 4 raw bursts (0..3) so we know exact n01, n23, and the true hardware VSYNC
     * even if burst jitter ever shifts VSYNC across the burst 1/2 boundary. */
    uint32_t n01 = 0U;
    uint32_t n23 = 0U;
    int found_v = 0;
    int32_t vidx = 0;
    uint16_t vsub = 0U;
    for (uint32_t bi = 0U; bi < 4U; ++bi) {
        const uint8_t *b = raw_slot + LMB_IMU_OFF + bi * LMB_BURST_BYTES;
        uint32_t cnt = burst_sample_count(b);
        for (uint32_t si = 0U; si < cnt; ++si) {
            const uint8_t *s = b + 3U + si * 16U;
            if (!found_v && (s[0] & 0x0CU) == 0x0CU) {
                found_v = 1;
                vidx = (int32_t)(n01 + n23);
                vsub = rd16(s + 14U);
            }
            if (bi < 2U) ++n01;
            else ++n23;
        }
    }

    uint16_t hz = rd16(raw_slot + 22U);
    if (hz < 100U || hz > 10000U) hz = 2000U;
    uint32_t ts_res = rd32(raw_slot + 28U);
    if (ts_res == 0U || ts_res > 1000U) ts_res = 1U;
    uint32_t dt_us = (1000000U + (uint32_t)hz / 2U) / (uint32_t)hz;
    uint32_t step_ticks = (dt_us + ts_res / 2U) / ts_res;
    if (step_ticks == 0U) step_ticks = 1U;
    uint32_t raw_vsub_ticks = (vsub == 0xFFFFU) ? 0U : (uint32_t)vsub;

    if (!is_odd) {
        /* Even 100p frame: keep bursts 0..1 (0..10 ms) with hardware VSYNC intact, empty 2..3. */
        synth[LMB_IMU_OFF + 2U * LMB_BURST_BYTES + 0U] = 0U;
        synth[LMB_IMU_OFF + 2U * LMB_BURST_BYTES + 1U] = 0U;
        synth[LMB_IMU_OFF + 2U * LMB_BURST_BYTES + 2U] = 0U;
        synth[LMB_IMU_OFF + 3U * LMB_BURST_BYTES + 0U] = 0U;
        synth[LMB_IMU_OFF + 3U * LMB_BURST_BYTES + 1U] = 0U;
        synth[LMB_IMU_OFF + 3U * LMB_BURST_BYTES + 2U] = 0U;

        /* If hardware VSYNC ever landed in bursts 2..3 (vidx >= n01), clamp-stamp it into
         * bursts 0..1 with vsub compensation so even frames also never enter W25 == 0 NaN. */
        if (found_v && vidx >= (int32_t)n01) {
            stamp_synth_vsync(synth, n01, 1, vidx, raw_vsub_ticks, step_ticks);
        }

        synth[LMB_OIS_OFF + 2U * LMB_OIS_STRIDE]   = 1U;
        synth[LMB_OIS_OFF + 3U * LMB_OIS_STRIDE]   = 1U;
        synth[LMB_IBIS_OFF + 2U * LMB_IBIS_STRIDE] = 1U;
        synth[LMB_IBIS_OFF + 3U * LMB_IBIS_STRIDE] = 1U;
    } else {
        /* Odd 100p frame: move bursts 2..3 into 0..1, unconditionally scrub stale 0x0C bits,
         * and stamp the +half_ms VSYNC at target_vidx = vidx + half_smp - n01 (clamped with
         * exact vsub tick compensation when target_vidx < 0 or >= n23). */
        copy_bytes(synth + LMB_IMU_OFF,
                   raw_slot + LMB_IMU_OFF + 2U * LMB_BURST_BYTES,
                   2U * LMB_BURST_BYTES);
        synth[LMB_IMU_OFF + 2U * LMB_BURST_BYTES + 0U] = 0U;
        synth[LMB_IMU_OFF + 2U * LMB_BURST_BYTES + 1U] = 0U;
        synth[LMB_IMU_OFF + 2U * LMB_BURST_BYTES + 2U] = 0U;
        synth[LMB_IMU_OFF + 3U * LMB_BURST_BYTES + 0U] = 0U;
        synth[LMB_IMU_OFF + 3U * LMB_BURST_BYTES + 1U] = 0U;
        synth[LMB_IMU_OFF + 3U * LMB_BURST_BYTES + 2U] = 0U;

        int32_t half_smp = (half_ms > 0.0f)
            ? (int32_t)(half_ms * (float)hz * 0.001f + 0.5f)
            : 20;
        int32_t target_vidx = vidx + half_smp - (int32_t)n01;
        stamp_synth_vsync(synth, n23, found_v, target_vidx, raw_vsub_ticks, step_ticks);

        /* Shift OIS entries 2..3 -> 0..1 and rebase timestamp by -half_us. */
        copy_bytes(synth + LMB_OIS_OFF,
                   raw_slot + LMB_OIS_OFF + 2U * LMB_OIS_STRIDE,
                   2U * LMB_OIS_STRIDE);
        for (uint32_t j = 0U; j < 2U; ++j) {
            uint8_t *e = synth + LMB_OIS_OFF + j * LMB_OIS_STRIDE;
            if (e[0] == 0U) {
                int32_t ts = (int32_t)(int16_t)rd16(e + 2U) - half_us;
                wr16(e + 2U, (uint16_t)clamp_i16(ts));
            }
        }
        synth[LMB_OIS_OFF + 2U * LMB_OIS_STRIDE] = 1U;
        synth[LMB_OIS_OFF + 3U * LMB_OIS_STRIDE] = 1U;

        /* Shift IBIS entries 2..3 -> 0..1 and rebase timestamp by -half_us. */
        copy_bytes(synth + LMB_IBIS_OFF,
                   raw_slot + LMB_IBIS_OFF + 2U * LMB_IBIS_STRIDE,
                   2U * LMB_IBIS_STRIDE);
        for (uint32_t j = 0U; j < 2U; ++j) {
            uint8_t *e = synth + LMB_IBIS_OFF + j * LMB_IBIS_STRIDE;
            if (e[0] == 0U) {
                int32_t ts = (int32_t)(int16_t)rd16(e + 4U) - half_us;
                wr16(e + 4U, (uint16_t)clamp_i16(ts));
            }
        }
        synth[LMB_IBIS_OFF + 2U * LMB_IBIS_STRIDE] = 1U;
        synth[LMB_IBIS_OFF + 3U * LMB_IBIS_STRIDE] = 1U;
    }

    out_pair[0] = (uint64_t)(uintptr_t)synth;
    out_pair[1] = 0ULL;
    return 0ULL;
}

__asm__(
    ".section .text.hooks,\"ax\",@progbits\n"

    /* Hook 1: xavcsMovieMeta_IsLmbSupportedFrameRate @ 0x109CD0 (old: CMP W0, #0x3C)
     * X19 holds xavcsMovieMeta *a1 (saved at 0x109CA0). Allow 100p if LMB ch0 is already
     * open on this instance (*(a1+0x6C) != 0, preventing close leak in sub_109D00 if mode
     * switched before StreamWorker stops) OR og_flag (0x45EE80) == 3. */
    ".global mpr_hook_lmb_fps_gate\n"
    ".type mpr_hook_lmb_fps_gate, %function\n"
    "mpr_hook_lmb_fps_gate:\n"
    "  cmp w0, #0x3c\n"
    "  b.ls 1f\n"
    "  cmp w0, #0x64\n"
    "  b.ne 2f\n"
    "  ldr w1, [x19, #0x6c]\n"
    "  cbnz w1, 1f\n"
    "  adrp x1, mpr_og_flag\n"
    "  ldr w1, [x1, #:lo12:mpr_og_flag]\n"
    "  cmp w1, #3\n"
    "  cset w0, eq\n"
    "  b mpr_ret_109cd8\n"
    "1:\n"
    "  mov w0, #1\n"
    "  b mpr_ret_109cd8\n"
    "2:\n"
    "  mov w0, #0\n"
    "  b mpr_ret_109cd8\n"

    /* Hook 2: sub_109304 @ 0x1093E0 (old: ADD X3, X19, #0x70) */
    ".global mpr_hook_lmb_sync_vfc\n"
    ".type mpr_hook_lmb_sync_vfc, %function\n"
    "mpr_hook_lmb_sync_vfc:\n"
    "  cmp w22, #8\n"
    "  b.ne 1f\n"
    "  and w1, w1, #~1\n"
    "  and w2, w2, #~1\n"
    "1:\n"
    "  add x3, x19, #0x70\n"
    "  b mpr_ret_1093e4\n"

    /* Hook 3: xavcsMovieMeta_FetchLmbImuSlots @ 0x109404 (old: CMP W2, #7) */
    ".global mpr_hook_fetch_lmb_100p\n"
    ".type mpr_hook_fetch_lmb_100p, %function\n"
    "mpr_hook_fetch_lmb_100p:\n"
    "  cmp w2, #8\n"
    "  b.eq mpr_fetch_lmb_100p_c\n"
    "  cmp w2, #7\n"
    "  b mpr_ret_109408\n"

    /* Hook 4: xavcsMovieMeta::WriteMetaInfo @ 0x10A924 (old: ADD X0, X26, #0x74) */
    ".global mpr_hook_lmb_pop_100p\n"
    ".type mpr_hook_lmb_pop_100p, %function\n"
    "mpr_hook_lmb_pop_100p:\n"
    "  ldr w0, [x26, #0x48]\n"
    "  cmp w0, #8\n"
    "  b.ne 1f\n"
    "  ldr w0, [x19, #0x1ec]\n"
    "  tbnz w0, #0, 1f\n"
    "  b mpr_skip_pop_10a92c\n"
    "1:\n"
    "  add x0, x26, #0x74\n"
    "  b mpr_ret_10a928\n"

    /* ---------- NTSC 47.952p (flag==1) / 95.904p (flag==2) hooks ----------
     * Dedicated flag word at libmpr+0x45EE88 (mpr_ntsc_fps_flag), isolated from
     * mpr_og_flag (+0x45EE80) and mpr_pb_wh (+0x45EE84). */

    /* Hook 5: SetEncOpenParam (0xD2C38) & SetEncOpenParam2 (0xD2F0C)
     * Old: STRB WZR, [X19, #0x8F]. Pass mpr_ntsc_fps_flag to AV-CAM via native
     * AvbbcApi_EncOpen+0x8F IPC byte (zero /dev/mem runtime write, preserves X0). */
    ".global mpr_hook_enc_open_ntsc\n"
    ".type mpr_hook_enc_open_ntsc, %function\n"
    "mpr_hook_enc_open_ntsc:\n"
    "  adrp x16, mpr_ntsc_fps_flag\n"
    "  ldr w16, [x16, #:lo12:mpr_ntsc_fps_flag]\n"
    "  strb w16, [x19, #0x8f]\n"
    "  ret\n"

    /* Hook 6: xavcmp4_GetMvhdTimescale (0x225F20, old: MOV W2, #0xF0A6)
     * Keeps sub_222B18 16.16 fps intact (3276800/6553600) so sub_2256FC prof passes. */
    ".global mpr_hook_mp4_mvhd_ts\n"
    ".type mpr_hook_mp4_mvhd_ts, %function\n"
    "mpr_hook_mp4_mvhd_ts:\n"
    "  adrp x2, mpr_ntsc_fps_flag\n"
    "  ldr w2, [x2, #:lo12:mpr_ntsc_fps_flag]\n"
    "  cbz w2, 2f\n"
    "  cmp w1, #0x320, lsl #12\n"
    "  b.ne 1f\n"
    "  mov w0, #0xbb80\n"
    "  ret\n"
    "1:\n"
    "  cmp w1, #0x640, lsl #12\n"
    "  b.ne 2f\n"
    "  mov w0, #0x7700\n"
    "  movk w0, #1, lsl #16\n"
    "  ret\n"
    "2:\n"
    "  mov w2, #0xf0a6\n"
    "  b mpr_ret_225f24\n"

    /* Hook 7: xavcmp4_GetMdhdTimescale (0x225FF4, old: CMP W1, #0x320, LSL #12) */
    ".global mpr_hook_mp4_mdhd_ts\n"
    ".type mpr_hook_mp4_mdhd_ts, %function\n"
    "mpr_hook_mp4_mdhd_ts:\n"
    "  adrp x2, mpr_ntsc_fps_flag\n"
    "  ldr w2, [x2, #:lo12:mpr_ntsc_fps_flag]\n"
    "  cbz w2, 2f\n"
    "  cmp w1, #0x320, lsl #12\n"
    "  b.ne 1f\n"
    "  mov w0, #0xbb80\n"
    "  ret\n"
    "1:\n"
    "  cmp w1, #0x640, lsl #12\n"
    "  b.ne 2f\n"
    "  mov w0, #0x7700\n"
    "  movk w0, #1, lsl #16\n"
    "  ret\n"
    "2:\n"
    "  cmp w1, #0x320, lsl #12\n"
    "  b mpr_ret_225ff8\n"

    /* Hook 8: xavcmp4_GetSttsSampleDelta (0x22637C, old: CMP W1, #0x320, LSL #12) */
    ".global mpr_hook_mp4_stts_delta\n"
    ".type mpr_hook_mp4_stts_delta, %function\n"
    "mpr_hook_mp4_stts_delta:\n"
    "  adrp x2, mpr_ntsc_fps_flag\n"
    "  ldr w2, [x2, #:lo12:mpr_ntsc_fps_flag]\n"
    "  cbz w2, 2f\n"
    "  cmp w1, #0x320, lsl #12\n"
    "  b.eq 1f\n"
    "  cmp w1, #0x640, lsl #12\n"
    "  b.ne 2f\n"
    "1:\n"
    "  mov w0, #1001\n"
    "  ret\n"
    "2:\n"
    "  cmp w1, #0x320, lsl #12\n"
    "  b mpr_ret_226380\n"

    /* Hook 9: mpr::pconv::ConvertFrameRateToNumerAndDenom (0x2C9378, old: CMP W0, #0xB)
     * Drives WaitForVideoInfoAccumulation (0x1188B0) 90 kHz audio chunk sync & NRT XML. */
    ".global mpr_hook_fr_num_den\n"
    ".type mpr_hook_fr_num_den, %function\n"
    "mpr_hook_fr_num_den:\n"
    "  adrp x3, mpr_ntsc_fps_flag\n"
    "  ldr w3, [x3, #:lo12:mpr_ntsc_fps_flag]\n"
    "  cbz w3, 2f\n"
    "  cmp w3, #1\n"
    "  b.ne 1f\n"
    "  sub w4, w0, #4\n"
    "  cmp w4, #1\n"
    "  b.hi 2f\n"
    "  mov w3, #0xbb80\n"
    "  mov w0, #1001\n"
    "  str w3, [x1]\n"
    "  str w0, [x2]\n"
    "  ret\n"
    "1:\n"
    "  cmp w3, #2\n"
    "  b.ne 2f\n"
    "  cmp w0, #8\n"
    "  b.ne 2f\n"
    "  mov w3, #0x7700\n"
    "  movk w3, #1, lsl #16\n"
    "  mov w0, #1001\n"
    "  str w3, [x1]\n"
    "  str w0, [x2]\n"
    "  ret\n"
    "2:\n"
    "  cmp w0, #0xb\n"
    "  b mpr_ret_2c937c\n"

    /* Hook 10: mpr::pconv::ConvertFrameRateToNumer (0x2C9428, old: CMP W0, #0xB) */
    ".global mpr_hook_fr_num\n"
    ".type mpr_hook_fr_num, %function\n"
    "mpr_hook_fr_num:\n"
    "  adrp x1, mpr_ntsc_fps_flag\n"
    "  ldr w1, [x1, #:lo12:mpr_ntsc_fps_flag]\n"
    "  cbz w1, 2f\n"
    "  cmp w1, #1\n"
    "  b.ne 1f\n"
    "  sub w2, w0, #4\n"
    "  cmp w2, #1\n"
    "  b.hi 2f\n"
    "  mov w0, #48\n"
    "  ret\n"
    "1:\n"
    "  cmp w1, #2\n"
    "  b.ne 2f\n"
    "  cmp w0, #8\n"
    "  b.ne 2f\n"
    "  mov w0, #96\n"
    "  ret\n"
    "2:\n"
    "  cmp w0, #0xb\n"
    "  b mpr_ret_2c942c\n"

    /* Hook 11: xavcs_CalcChunkAlignFrameCount (0x11AB84 old: CMP W2, #50; 0x11ABAC old: CMP W2, #100) */
    ".global mpr_hook_chunk_align_48\n"
    ".type mpr_hook_chunk_align_48, %function\n"
    "mpr_hook_chunk_align_48:\n"
    "  cmp w2, #48\n"
    "  b.ne 1f\n"
    "  b mpr_ret_11ab8c\n"
    "1:\n"
    "  cmp w2, #50\n"
    "  b mpr_ret_11ab88\n"

    ".global mpr_hook_chunk_align_96\n"
    ".type mpr_hook_chunk_align_96, %function\n"
    "mpr_hook_chunk_align_96:\n"
    "  cmp w2, #96\n"
    "  b.eq 1f\n"
    "  cmp w2, #100\n"
    "1:\n"
    "  b mpr_ret_11abb0\n"

    /* Hook 12: nrt_LookupTimescaleInfo (0x247E08, old: MOV W10, W1)
     * Dynamically serves (48000,1001) -> (tc=0[24p], double=1, off16=0) and
     * (96000,1001) -> (tc=0[24p], double=0, off16=4) without altering PAL 0x2DC1B0 rows. */
    ".global mpr_hook_nrt_timescale\n"
    ".type mpr_hook_nrt_timescale, %function\n"
    "mpr_hook_nrt_timescale:\n"
    "  ldp w3, w4, [x0]\n"
    "  cmp w4, #1001\n"
    "  b.ne 3f\n"
    "  mov w5, #0xbb80\n"
    "  cmp w3, w5\n"
    "  b.ne 1f\n"
    "  str wzr, [x2]\n"
    "  mov w5, #1\n"
    "  strb w5, [x2, #4]\n"
    "  strb w5, [x2, #5]\n"
    "  strb wzr, [x2, #6]\n"
    "  str wzr, [x2, #8]\n"
    "  mov w0, #1\n"
    "  ret\n"
    "1:\n"
    "  mov w5, #0x7700\n"
    "  movk w5, #1, lsl #16\n"
    "  cmp w3, w5\n"
    "  b.ne 3f\n"
    "  str wzr, [x2]\n"
    "  cmp w1, #3\n"
    "  b.ne 2f\n"
    "  mov w5, #1\n"
    "  strb w5, [x2, #4]\n"
    "  strb w5, [x2, #5]\n"
    "  strb wzr, [x2, #6]\n"
    "  str wzr, [x2, #8]\n"
    "  mov w0, #1\n"
    "  ret\n"
    "2:\n"
    "  strb wzr, [x2, #4]\n"
    "  strb wzr, [x2, #5]\n"
    "  mov w5, #1\n"
    "  strb w5, [x2, #6]\n"
    "  mov w5, #4\n"
    "  str w5, [x2, #8]\n"
    "  mov w0, #1\n"
    "  ret\n"
    "3:\n"
    "  mov w10, w1\n"
    "  b mpr_ret_247e0c\n"

    /* Hook 13: mpr::MoviePlayer::ConvertNumDenomToFrameRate (0x103EB4, old: STP X29, X30, [SP,#-0x40]!)
     * In-camera NTSC playback acceptance: 48000/1001 -> 60000/1001 (enum 7, NTSC 59.94p) &
     * 96000/1001 -> 120000/1001 (enum 9, NTSC 119.88p) so NTSC is_movie_playable_content passes. */
    ".global mpr_hook_mp_conv_fr\n"
    ".type mpr_hook_mp_conv_fr, %function\n"
    "mpr_hook_mp_conv_fr:\n"
    "  lsr x1, x0, #32\n"
    "  cmp w1, #1001\n"
    "  b.ne 2f\n"
    "  mov w2, #0xbb80\n"
    "  cmp w0, w2\n"
    "  b.ne 1f\n"
    "  mov w0, #0xea60\n"
    "  mov x1, #1001\n"
    "  orr x0, x0, x1, lsl #32\n"
    "  b 2f\n"
    "1:\n"
    "  mov w2, #0x7700\n"
    "  movk w2, #1, lsl #16\n"
    "  cmp w0, w2\n"
    "  b.ne 2f\n"
    "  mov w0, #0xd4c0\n"
    "  movk w0, #1, lsl #16\n"
    "  mov x1, #1001\n"
    "  orr x0, x0, x1, lsl #32\n"
    "2:\n"
    "  stp x29, x30, [sp, #-0x40]!\n"
    "  b mpr_ret_103eb8\n"

    /* Hook 14: sub_2504FC @ 0x2505D0 (old: LDP W0, W1, [X19, #0x34])
     * NRT XML AVC videoCodec map (unk_3BD358/3BD3E8) lacks fps_key 4 (47.95p) & 11 (95.90p),
     * returning 153 (UNKNOWN) which aborts <VideoFrame>, <VideoLayout>, <AudioFormat>, <Device>.
     * Map (48000,1001)->(50000,1000) & (96000,1001)->(100000,1000) strictly for codec lookup;
     * sub_252E30 still writes captureFps="47.95p" formatFps="47.95p" independently. */
    ".global mpr_hook_nrt_avc_fps\n"
    ".type mpr_hook_nrt_avc_fps, %function\n"
    "mpr_hook_nrt_avc_fps:\n"
    "  ldp w0, w1, [x19, #0x34]\n"
    "  cmp w1, #1001\n"
    "  b.ne 2f\n"
    "  mov w16, #0xbb80\n"
    "  cmp w0, w16\n"
    "  b.ne 1f\n"
    "  mov w0, #0xc350\n"
    "  mov w1, #1000\n"
    "  b 2f\n"
    "1:\n"
    "  mov w16, #0x7700\n"
    "  movk w16, #1, lsl #16\n"
    "  cmp w0, w16\n"
    "  b.ne 2f\n"
    "  mov w0, #0x86a0\n"
    "  movk w0, #1, lsl #16\n"
    "  mov w1, #1000\n"
    "2:\n"
    "  b mpr_ret_2505d4\n"

    /* Hook 15: mpr::KlvConverter::ExecuteSerialize_Camera @ 0x19DB58 (old: LDR W0, [X20, #0x19C])
     * Emit exact CaptureFrameRate (RTMD tag 0x8106) = 48000/1001 (flag==1) or 96000/1001 (flag==2)
     * strictly when input matches expected shell rates (60000/1001, 24000/1001, 50000/1000 for flag==1;
     * 60000/1001, 120000/1001, 24000/1001, 100000/1000 for flag==2), leaving unrelated rates (e.g.
     * 29.97p/25p/S&Q) untouched. Preserves W2 and restores CMP W1, #1000 flags. */
    ".global mpr_hook_rtmd_fps\n"
    ".type mpr_hook_rtmd_fps, %function\n"
    "mpr_hook_rtmd_fps:\n"
    "  ldr w0, [x20, #0x19c]\n"
    "  adrp x16, mpr_ntsc_fps_flag\n"
    "  ldr w16, [x16, #:lo12:mpr_ntsc_fps_flag]\n"
    "  cbz w16, 4f\n"
    "  cmp w16, #1\n"
    "  b.ne 2f\n"
    "  cmp w1, #1001\n"
    "  b.ne 1f\n"
    "  mov w17, #0xea60\n"
    "  cmp w0, w17\n"
    "  b.eq 0f\n"
    "  mov w17, #0x5dc0\n"
    "  cmp w0, w17\n"
    "  b.ne 4f\n"
    "0:\n"
    "  mov w0, #0xbb80\n"
    "  mov w1, #1001\n"
    "  b 4f\n"
    "1:\n"
    "  cmp w1, #1000\n"
    "  b.ne 4f\n"
    "  mov w17, #0xc350\n"
    "  cmp w0, w17\n"
    "  b.eq 0b\n"
    "  b 4f\n"
    "2:\n"
    "  cmp w16, #2\n"
    "  b.ne 4f\n"
    "  cmp w1, #1001\n"
    "  b.ne 3f\n"
    "  mov w17, #0xea60\n"
    "  cmp w0, w17\n"
    "  b.eq 5f\n"
    "  mov w17, #0xd4c0\n"
    "  movk w17, #1, lsl #16\n"
    "  cmp w0, w17\n"
    "  b.eq 5f\n"
    "  mov w17, #0x5dc0\n"
    "  cmp w0, w17\n"
    "  b.ne 4f\n"
    "5:\n"
    "  mov w0, #0x7700\n"
    "  movk w0, #1, lsl #16\n"
    "  mov w1, #1001\n"
    "  b 4f\n"
    "3:\n"
    "  cmp w1, #1000\n"
    "  b.ne 4f\n"
    "  mov w17, #0x86a0\n"
    "  movk w17, #1, lsl #16\n"
    "  cmp w0, w17\n"
    "  b.eq 5b\n"
    "4:\n"
    "  cmp w1, #0x3e8\n"
    "  b mpr_ret_19db5c\n"

    /* Shared helper for Hooks 16-19: remap PAL shell FrameRate (5->7, 8->9) to NTSC
     * for sidb::recordInfo & MEDIAPRO.XML when mpr_ntsc_fps_flag is 1 (47.952p) or 2 (95.904p).
     * Preserves X16 so compiler-cached large stack-offset regs in EnqueueFileQueueStopCmp stay intact. */
    ".type mpr_ntsc_remap_fr_w0, %function\n"
    "mpr_ntsc_remap_fr_w0:\n"
    "  str x16, [sp, #-16]!\n"
    "  adrp x16, mpr_ntsc_fps_flag\n"
    "  ldr w16, [x16, #:lo12:mpr_ntsc_fps_flag]\n"
    "  cbz w16, 2f\n"
    "  cmp w16, #1\n"
    "  b.ne 1f\n"
    "  cmp w0, #5\n"
    "  b.ne 2f\n"
    "  mov w0, #7\n"
    "  b 2f\n"
    "1:\n"
    "  cmp w16, #2\n"
    "  b.ne 2f\n"
    "  cmp w0, #8\n"
    "  b.ne 2f\n"
    "  mov w0, #9\n"
    "2:\n"
    "  ldr x16, [sp], #16\n"
    "  ret\n"

    /* Hook 16: mpr::EnqueueFileQueueStopCmp @ 0xD42BC (old: LDR W0, [X20, #0x1D8]) */
    ".global mpr_hook_sidb_fr_main\n"
    ".type mpr_hook_sidb_fr_main, %function\n"
    "mpr_hook_sidb_fr_main:\n"
    "  ldr w0, [x20, #0x1d8]\n"
    "  bl mpr_ntsc_remap_fr_w0\n"
    "  b mpr_ret_d42c0\n"

    /* Hook 17: mpr::EnqueueFileQueueStopCmp @ 0xD4370 (old: LDR W0, [X20, #0x208]) */
    ".global mpr_hook_sidb_fr_proxy\n"
    ".type mpr_hook_sidb_fr_proxy, %function\n"
    "mpr_hook_sidb_fr_proxy:\n"
    "  ldr w0, [x20, #0x208]\n"
    "  bl mpr_ntsc_remap_fr_w0\n"
    "  b mpr_ret_d4374\n"

    /* Hook 18: mpr::SetMediaProfileClipInfoParam @ 0xD6890 (old: LDR W0, [X22, #0x1D8]) */
    ".global mpr_hook_mpf_fr_main\n"
    ".type mpr_hook_mpf_fr_main, %function\n"
    "mpr_hook_mpf_fr_main:\n"
    "  ldr w0, [x22, #0x1d8]\n"
    "  bl mpr_ntsc_remap_fr_w0\n"
    "  b mpr_ret_d6894\n"

    /* Hook 19: mpr::SetMediaProfileClipInfoParam @ 0xD6A48 (old: LDR W0, [X22, #0x208]) */
    ".global mpr_hook_mpf_fr_proxy\n"
    ".type mpr_hook_mpf_fr_proxy, %function\n"
    "mpr_hook_mpf_fr_proxy:\n"
    "  ldr w0, [x22, #0x208]\n"
    "  bl mpr_ntsc_remap_fr_w0\n"
    "  b mpr_ret_d6a4c\n"

    /* Hook 20: libXavcMp4 sub_226468 @ 0x2264A8 (old: CMP W1, #0x320, LSL#12)
     * Stateless playback / DB-recovery NTSC recognition via video track mdhd timescale [X20, #4]:
     *   mdhd==48000 && VPRF==50.0  (0x00320000) -> 59.94  (0x003BF0A6, tvSystem=NTSC, stts=1001, enum 7)
     *   mdhd==96000 && VPRF==100.0 (0x00640000) -> 119.88 (0x0077E14F, tvSystem=NTSC, stts=1001, enum 9)
     * Preserves a1+468 VPRF (24/48-frame GOP seek) & a1+460 mdhd (exact 47.952/95.904 fps 90 kHz PTS). */
    ".global mpr_hook_vprf_ntsc\n"
    ".type mpr_hook_vprf_ntsc, %function\n"
    "mpr_hook_vprf_ntsc:\n"
    "  ldr w0, [x20, #4]\n"
    "  mov w16, #0xbb80\n"
    "  cmp w0, w16\n"
    "  b.ne 1f\n"
    "  cmp w1, #0x320, lsl #12\n"
    "  b.ne 2f\n"
    "  mov w1, #0xf0a6\n"
    "  movk w1, #0x003b, lsl #16\n"
    "  b 2f\n"
    "1:\n"
    "  mov w16, #0x7700\n"
    "  movk w16, #1, lsl #16\n"
    "  cmp w0, w16\n"
    "  b.ne 2f\n"
    "  cmp w1, #0x640, lsl #12\n"
    "  b.ne 2f\n"
    "  mov w1, #0xe14f\n"
    "  movk w1, #0x0077, lsl #16\n"
    "2:\n"
    "  cmp w1, #0x320, lsl #12\n"
    "  b mpr_ret_2264ac\n"
);
