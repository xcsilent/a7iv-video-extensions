#!/usr/bin/env python3
"""Offline end-to-end regression test for SRAW v3 P0/P1/P2 C modules, exFAT writer & PC decoder.

Compiles host-side C harnesses that directly #include tools/raw_rec/src/rawrec_*.c,
generates a full SRAW v3 clip (4096 B header, 64 B per-frame P0/P1/P2 headers, 16-bit Bayer
frames, inline P2 gyro chunks, and O(1) A7M4INDX + tail gyro), then decodes it with
tools/raw_rec/host/decode_sraw.py and verifies:
  1. P0 RTC -> SMPTE TimeCodes, FrameRate, VFC sync math, WAV target PCM bytes.
  2. P1 live appFw.so .bss metadata -> per-frame DNG EXIF SubIFD (34665).
  3. P2 CP 2000 Hz LMB ring DMA polling -> inline + tail gyro + Gyroflow .gcsv + 24-bit wraparound.
  4. Userland O_DIRECT exFAT 1.00 writer (QD=2, truncate, cluster-boundary EOD, exact-limit remove).
  5. raw_rec_ctl.py --selftest & decode_sraw.py CLI range validation.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
RAW_REC_SRC = ROOT / "tools/raw_rec/src"
RAW_REC_INC = ROOT / "tools/raw_rec/include"
RAW_REC_HOST = ROOT / "tools/raw_rec/host"
ABI_DIR = ROOT / "tools/firmware/abi"

C_HARNESS = r"""
#define _GNU_SOURCE
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* Minimal stubs matching raw_rec_plugin.c primitives for direct header testing */
typedef struct __attribute__((packed)) {
    int16_t  tz_offset_min;
    uint16_t year;
    uint8_t  month;
    uint8_t  day;
    uint8_t  hour;
    uint8_t  minute;
    uint8_t  second;
    uint8_t  pad9;
    uint16_t msec;
} sony_localtime_t;

typedef int (*mpr_get_ltm_fn)(sony_localtime_t *out_ltm);
typedef int (*sen_dma_transfer_fn)(int dir, uint64_t src, uint64_t dst, uint32_t len);

typedef struct {
    mpr_get_ltm_fn get_ltm;
    sen_dma_transfer_fn dma_transfer;
} api_t;

static api_t g_api;
static uintptr_t g_appfw_base = 0;

static uint64_t fnv1a_64(const unsigned char *p, size_t n) {
    uint64_t h = 14695981039346656037ULL;
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)p[i];
        h *= 1099511628211ULL;
    }
    return h;
}

static void put_u16_le(unsigned char *p, uint16_t v) {
    p[0] = (unsigned char)(v & 0xFFU);
    p[1] = (unsigned char)((v >> 8) & 0xFFU);
}

static void put_u32_le(unsigned char *p, uint32_t v) {
    p[0] = (unsigned char)(v & 0xFFU);
    p[1] = (unsigned char)((v >> 8) & 0xFFU);
    p[2] = (unsigned char)((v >> 16) & 0xFFU);
    p[3] = (unsigned char)((v >> 24) & 0xFFU);
}

static void put_u64_le(unsigned char *p, uint64_t v) {
    put_u32_le(p, (uint32_t)(v & 0xFFFFFFFFULL));
    put_u32_le(p + 4, (uint32_t)(v >> 32));
}

static void put_f32_le(unsigned char *p, float v) {
    uint32_t u = 0U;
    memcpy(&u, &v, sizeof(u));
    put_u32_le(p, u);
}

static uint32_t get_u32_le(const unsigned char *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static float get_f32_le(const unsigned char *p) {
    uint32_t u = get_u32_le(p);
    float v = 0.0f;
    memcpy(&v, &u, sizeof(v));
    return v;
}

#include "rawrec_meta.c"
#include "rawrec_gyro.c"

/* Mock Sony camera RTC */
static int mock_get_ltm(sony_localtime_t *out) {
    memset(out, 0, sizeof(*out));
    out->tz_offset_min = 480;
    out->year = 2026;
    out->month = 12;
    out->day = 18;
    out->hour = 9;
    out->minute = 30;
    out->second = 15;
    out->msec = 400; /* 20 frames @ 50p */
    return 0;
}

/* Mock CP LMB 10-slot IMU ring */
static unsigned char g_mock_ctl[64];
static unsigned char g_mock_dly_ctl[64];
static int g_mock_dly_enable = 1;
static unsigned char g_mock_ring[CP_LMB_SLOT_COUNT * CP_LMB_SLOT_BYTES];
static unsigned char g_probe_buf[4096];

static void fill_mock_lmb_slot(uint32_t slot_idx, uint32_t lmb_seq, int16_t gx_val, int16_t ay_val) {
    unsigned char *s = g_mock_ring + (size_t)slot_idx * CP_LMB_SLOT_BYTES;
    memset(s, 0, CP_LMB_SLOT_BYTES);
    put_u32_le(s + 0U, (lmb_seq << 8) | 0x01U);
    put_f32_le(s + 8U, 20.0f);     /* 20 ms frame (50p) */
    put_u16_le(s + 18U, 1056U);    /* dly_gyro_us = 1056 */
    put_u16_le(s + 22U, 2000U);    /* 2000 Hz */
    put_u32_le(s + 28U, 1U);       /* 1 us ts_res */
    put_f32_le(s + 32U, 65.5f);    /* gyro LSB/(deg/s) */
    put_f32_le(s + 36U, 8192.0f);  /* accel LSB/g */
    put_f32_le(s + 40U, 10.0f);    /* accel_offset x */
    put_f32_le(s + 44U, -20.0f);   /* accel_offset y */
    put_f32_le(s + 48U, 5.0f);     /* accel_offset z */
    /* per-frame gyro bias = (5, -3, 2) at slot+74..79 */
    put_u16_le(s + 74U, (uint16_t)(int16_t)5);
    put_u16_le(s + 76U, (uint16_t)(int16_t)-3);
    put_u16_le(s + 78U, (uint16_t)(int16_t)2);

    /* 4 bursts x 10 samples = 40 samples */
    for (uint32_t bi = 0U; bi < 4U; ++bi) {
        unsigned char *b = s + 100U + bi * 180U;
        uint16_t hdr16 = (uint16_t)(10U << 12);
        b[1] = (unsigned char)(hdr16 & 0xFFU);
        b[2] = (unsigned char)(hdr16 >> 8);
        for (uint32_t si = 0U; si < 10U; ++si) {
            unsigned char *sp = b + 3U + si * 16U;
            if (bi == 0U && si == 4U) {
                sp[0] = 0x0CU; /* VSync marker at sample 4 */
                put_u16_le(sp + 14U, 250U); /* 250 us sub-offset */
            }
            /* ax, ay, az at +1..+6; gx, gy, gz at +7..+12 */
            put_u16_le(sp + 1U, (uint16_t)(int16_t)10);
            put_u16_le(sp + 3U, (uint16_t)ay_val);
            put_u16_le(sp + 5U, (uint16_t)(int16_t)5);
            put_u16_le(sp + 7U, (uint16_t)gx_val);
            put_u16_le(sp + 9U, (uint16_t)(int16_t)-3);
            put_u16_le(sp + 11U, (uint16_t)(int16_t)2);
        }
    }
}

static int mock_dma_transfer(int dir, uint64_t src, uint64_t dst, uint32_t len) {
    (void)dir;
    assert(dst == 0x410000000ULL);
    assert(len <= sizeof(g_probe_buf));
    if (src == (uint64_t)CP_LMB_RING_CTL_AL_VA) {
        memcpy(g_probe_buf, g_mock_ctl, len);
        return 0;
    }
    if (src == (uint64_t)CP_LMB_DLY_CTL_AL_VA) {
        if (!g_mock_dly_enable) return -1;
        memcpy(g_probe_buf, g_mock_dly_ctl, len);
        return 0;
    }
    uint64_t ring_start = (uint64_t)CP_LMB_RING_BASE_VA;
    uint64_t ring_end = ring_start + sizeof(g_mock_ring);
    if (src + len > ring_start && src < ring_end) {
        memset(g_probe_buf, 0, len);
        for (uint32_t i = 0U; i < len; ++i) {
            uint64_t a = src + i;
            if (a >= ring_start && a < ring_end) {
                g_probe_buf[i] = g_mock_ring[a - ring_start];
            }
        }
        return 0;
    }
    return -1;
}

int main(int argc, char **argv) {
    assert(argc == 2);
    const char *out_path = argv[1];

    /* 1. Verify P0 VFC / FPS / RTC / Timecode math */
    uint32_t vnum = 0U, vden = 0U;
    assert(vfc_period_us_to_rational(20000U, &vnum, &vden) == 1 && vnum == 50000U && vden == 1000U);
    assert(vfc_period_us_to_rational(16683U, &vnum, &vden) == 1 && vnum == 60000U && vden == 1001U);
    uint32_t fnum = 0U, fden = 0U;
    compute_exact_video_fps_rational(50.0, 20000U, &fnum, &fden);
    assert(fnum == 50000U && fden == 1000U);
    assert(vfc24_signed_diff(0x000002U, 0xFFFFFFU) == 3);
    assert(compute_vfc_sync_frames(100U, 99U, 200U, 50000U, 1000U) == 950); /* 960 - 10 */
    assert(compute_vfc_sync_frames(100U, 101U, 0U, 50000U, 1000U) == -960);
    assert(compute_target_wav_pcm_bytes(50ULL, 50000U, 1000U) == 48000ULL * 4ULL);

    /* Verify pack_sraw_frame_hdr_v3_64 preserves lmb_seq even when p1 == NULL */
    {
        unsigned char nhdr[SRAW_FRAME_HDR_BYTES];
        pack_sraw_frame_hdr_v3_64(nhdr, 7U, 4096U, 0U, 0U, 0U, 12345ULL, 0xAABBULL, NULL, 0x00ABCDEFU);
        assert(get_u32_le(nhdr + 60U) == 0x00ABCDEFU);
    }

    g_api.get_ltm = mock_get_ltm;
    g_api.dma_transfer = mock_dma_transfer;
    uint32_t tc_bcd = 0U;
    uint64_t bext_ref = 0ULL;
    uint64_t utc_ns = 0ULL;
    char dt_str[24] = {0};
    compute_tod_smpte_tc_ex(50000U, 1000U, &tc_bcd, &bext_ref, dt_str, &utc_ns);
    assert(strcmp(dt_str, "2026-12-18 09:30:15") == 0);
    assert(tc_bcd == 0x09301520U); /* 09:30:15:20 @ 50p */
    assert(bext_ref == ((9ULL*3600ULL + 30ULL*60ULL + 15ULL)*50ULL + 20ULL) * 960ULL);
    /* 2026-12-18 09:30:15.400 UTC+8 -> 2026-12-18 01:30:15.400 UTC = 1797557415.400 s */
    assert(utc_ns == 1797557415400000000ULL);
    /* Verify 120p halved timebase (tb=60, eff_num=60000) BWF TimeReference */
    uint32_t tc120 = 0U;
    uint64_t bref120 = 0ULL;
    compute_tod_smpte_tc(120000U, 1001U, &tc120, &bref120, NULL);
    assert(tc120 == 0x09301524U); /* 0.400 s * 60 = 24 frames */
    assert(bref120 > 0ULL);

    /* 1b. Verify P2 gyro delay probing, dynamic fin_idx / max_backtrack (D=2 & D=4),
     * poll divider coordination, overrun recovery & 24-bit lmb_seq wrap. */
    {
        p2_gyro_state_t g_gap;
        p2_gyro_init(&g_gap);
        assert(g_gap.lmb_delay == 2U && p2_gyro_fin_lag(&g_gap) == 4U && p2_gyro_max_backtrack(&g_gap) == 5U);

        /* Verify live CP delay probe (0x014B06D8) and DMA-failure fallback */
        put_u16_le(g_mock_dly_ctl + 0x18U, 4U);
        g_mock_dly_enable = 1;
        assert(p2_gyro_probe_delay(&g_gap, 0x410000000ULL, g_probe_buf, 0x0880U, 25000U, 1000U) == 4U);
        assert(p2_gyro_fin_lag(&g_gap) == 6U && p2_gyro_max_backtrack(&g_gap) == 3U);
        assert(p2_gyro_poll_interval_frames(25000U, 1000U, 4U) == 1U);
        assert(p2_gyro_poll_interval_frames(50000U, 1000U, 2U) == 2U);
        assert(p2_gyro_poll_interval_frames(100000U, 1000U, 2U) == 3U);

        g_mock_dly_enable = 0;
        assert(p2_gyro_probe_delay(&g_gap, 0x410000000ULL, g_probe_buf, 0x0880U, 25000U, 1000U) == 4U);
        assert(p2_gyro_probe_delay(&g_gap, 0x410000000ULL, g_probe_buf, 0x0821U, 25000U, 1000U) == 3U);
        assert(p2_gyro_probe_delay(&g_gap, 0x410000000ULL, g_probe_buf, 0x5002U, 50000U, 1000U) == 2U);
        g_mock_dly_enable = 1;

        /* D=2 (fin_lag=4, fin_idx=(cur+6)%10, max_back=5): poison slot 7 (tc_collo_notify_lmb) & slot 1 (guard) */
        fill_mock_lmb_slot(6U, 0xFFFFFEU, 111, 8172);
        fill_mock_lmb_slot(7U, 0xDEAD01U, 999, 8172);
        put_u32_le(g_mock_ctl + 0x28U, 0U); /* cur=0 -> fin_idx=6 -> seq 0xFFFFFE (must NOT read slot 7!) */
        unsigned char gb[P2_GYRO_INLINE_MAX];
        uint8_t gs = 0U;
        uint16_t gby = 0U;
        uint32_t s0 = p2_gyro_poll_inline(&g_gap, 0x410000000ULL, g_probe_buf, 0U, 0U, gb, sizeof(gb), &gs, &gby);
        assert(s0 == 0xFFFFFEU && gs == 1U && gby > 0U);

        /* Jump +20 slots across 24-bit wrap (0xFFFFFE -> 0x000012): fill 5 newest safe finalized slots 2..6 */
        fill_mock_lmb_slot(1U, 0x00000DU, 999, 8172); /* guard slot (cur+1)%10 must NOT be read */
        for (uint32_t k = 0U; k < 5U; ++k) {
            fill_mock_lmb_slot(2U + k, 0x00000EU + k, (int16_t)(200 + k), 8172);
        }
        put_u32_le(g_mock_ctl + 0x28U, 0U); /* fin_idx = 6 -> seq 0x000012 */
        gs = 0U; gby = 0U;
        uint32_t s1 = p2_gyro_poll_inline(&g_gap, 0x410000000ULL, g_probe_buf, 20U, 333333U, gb, sizeof(gb), &gs, &gby);
        assert(s1 == 0x000012U && gs == 5U && gby > 0U);

        /* Next contiguous slot 0x000013 (slot 7 when cur=1) must continue seamlessly */
        fill_mock_lmb_slot(7U, 0x000013U, 300, 8172);
        put_u32_le(g_mock_ctl + 0x28U, 1U); /* fin_idx = 7 -> seq 0x000013 */
        gs = 0U; gby = 0U;
        uint32_t s2 = p2_gyro_poll_inline(&g_gap, 0x410000000ULL, g_probe_buf, 21U, 350000U, gb, sizeof(gb), &gs, &gby);
        assert(s2 == 0x000013U && gs == 1U && gby > 0U);

        /* D=4 (0x0880 2V 25p: fin_lag=6, fin_idx=(cur+4)%10, max_back=3): must read slots 2..4 only! */
        p2_gyro_state_t g_d4;
        p2_gyro_init(&g_d4);
        p2_gyro_set_delay(&g_d4, 4U);
        fill_mock_lmb_slot(4U, 50U, 111, 8172);
        fill_mock_lmb_slot(5U, 51U, 999, 8172); /* un-finalized tc_collo_notify_lmb slot for D=4! */
        put_u32_le(g_mock_ctl + 0x28U, 0U); /* cur=0 -> fin_idx=4 */
        gs = 0U; gby = 0U;
        assert(p2_gyro_poll_inline(&g_d4, 0x410000000ULL, g_probe_buf, 0U, 0U, gb, sizeof(gb), &gs, &gby) == 50U);
        assert(gs == 1U && gby > 0U);
        /* Overrun jump +10 slots -> caps at max_back=3 (slots 2,3,4 = seq 58,59,60), skipping guard slot 1 */
        fill_mock_lmb_slot(1U, 57U, 999, 8172);
        fill_mock_lmb_slot(2U, 58U, 210, 8172);
        fill_mock_lmb_slot(3U, 59U, 211, 8172);
        fill_mock_lmb_slot(4U, 60U, 212, 8172);
        put_u32_le(g_mock_ctl + 0x28U, 0U);
        gs = 0U; gby = 0U;
        assert(p2_gyro_poll_inline(&g_d4, 0x410000000ULL, g_probe_buf, 5U, 200000U, gb, sizeof(gb), &gs, &gby) == 60U);
        assert(gs == 3U && gby > 0U);

        /* Exact 24-bit wrap to fin_seq == 0x000000 while have_seq == 1 must NOT be skipped */
        fill_mock_lmb_slot(5U, 0xFFFFFFU, 150, 8172);
        fill_mock_lmb_slot(6U, 0x000000U, 160, 8172);
        p2_gyro_state_t g_wrap0;
        p2_gyro_init(&g_wrap0);
        put_u32_le(g_mock_ctl + 0x28U, 9U); /* cur=9 -> fin_idx=5 -> seq 0xFFFFFF */
        gs = 0U; gby = 0U;
        assert(p2_gyro_poll_inline(&g_wrap0, 0x410000000ULL, g_probe_buf, 0U, 0U, gb, sizeof(gb), &gs, &gby) == 0xFFFFFFU);
        assert(gs == 1U && gby > 0U);
        put_u32_le(g_mock_ctl + 0x28U, 0U); /* cur=0 -> fin_idx=6 -> seq 0x000000 */
        gs = 0U; gby = 0U;
        assert(p2_gyro_poll_inline(&g_wrap0, 0x410000000ULL, g_probe_buf, 1U, 20000U, gb, sizeof(gb), &gs, &gby) == 0x000000U);
        assert(gs == 1U && gby > 0U);
    }

    /* 2. Verify P1 appFw.so .bss live sampling */
    size_t bss_sz = 0x8200000U;
    unsigned char *fake_appfw = (unsigned char *)calloc(1U, bss_sz);
    assert(fake_appfw != NULL);
    g_appfw_base = (uintptr_t)fake_appfw;

    *(uint32_t *)(fake_appfw + 0x8002E68U) = 6U;       /* Movie S/M */
    *(uint32_t *)(fake_appfw + 0x7FEE2D8U) = 0U;       /* Auto ISO */
    *(uint32_t *)(fake_appfw + 0x802E828U) = 14U;      /* Auto ISO readout = 800 */
    *(uint32_t *)(fake_appfw + 0x7FE6700U) = 1U;       /* Shutter 1/100 */
    *(uint32_t *)(fake_appfw + 0x7FE6704U) = 100U;
    *(uint16_t *)(fake_appfw + 0x7FE7EC8U) = 280U;     /* F2.8 */
    *(uint32_t *)(fake_appfw + 0x8030028U) = 350U;     /* 35.0 mm */
    *(uint32_t *)(fake_appfw + 0x8078D60U) = 0U;       /* EV comp flag52=0 -> 0x7FF3208 */
    *(uint32_t *)(fake_appfw + 0x7FF3208U) = 24U;      /* +1.0 EV */
    *(uint32_t *)(fake_appfw + 0x7FEE998U) = 11U;      /* Kelvin WB */
    *(uint32_t *)(fake_appfw + 0x7FF3BE8U) = 31U;      /* 2500 + 3100 = 5600 K */
    *(int32_t  *)(fake_appfw + 0x81BE258U) = 0;
    *(int32_t  *)(fake_appfw + 0x80038A8U + 11U * 0x60U) = 2;  /* AB +2 */
    *(int32_t  *)(fake_appfw + 0x8003E48U + 11U * 0x60U) = -1; /* GM -1 */
    *(uint32_t *)(fake_appfw + 0x7FD7C70U) = 1U;       /* Lens attached */
    memcpy(fake_appfw + 0x80C2428U, "FE 28-70mm F2.8 GM   ", 22);

    p1_meta_snap_t p1_clip;
    sample_p1_meta_from_appfw(&p1_clip, 1);
    assert(p1_clip.iso == 800U && p1_clip.iso_is_auto == 1U);
    assert(p1_clip.shutter_num == 1U && p1_clip.shutter_den == 100U);
    assert(p1_clip.fnumber_x100 == 280U && p1_clip.focal_mm_x10 == 350U);
    assert(p1_clip.ev_x100 == 100 && p1_clip.wb_kelvin == 5600U);
    assert(p1_clip.wb_ab == 2 && p1_clip.wb_gm == -1);
    assert(strcmp(p1_clip.lens_model, "FE 28-70mm F2.8 GM") == 0);

    /* 3. Verify P2 2000 Hz streaming inline LMB ring polling (3 frames + 1 catch-up + 1 tail = 5 slots = 200 samples) */
    p2_gyro_state_t gyro;
    p2_gyro_init(&gyro);
    sraw_index_t idx;
    sraw_index_init(&idx);
    assert(idx.entries != NULL && !idx.oom);

    /* Populate ring slots 6, 7, 8, 9, 0 with sequential lmb_seq 100..104 (D=2 -> fin_idx=(cur+6)%10) */
    fill_mock_lmb_slot(6U, 100U, 660, 8172); /* gx-bias = +655 (~+10 deg/s), ay-off = +8192 (+1.0g) */
    fill_mock_lmb_slot(7U, 101U, 660, 8172);
    fill_mock_lmb_slot(8U, 102U, -650, 8172);
    fill_mock_lmb_slot(9U, 103U, 5, 8172);
    fill_mock_lmb_slot(0U, 104U, 105, 8172); /* tail slot drained at stop */

    /* 4. Emit full SRAW v3 file (64x32 format-16 16-bit Bayer, 3 frames + inline gyro + A7M4INDX + tail gyro) */
    const uint32_t W = 64U, H = 32U;
    const uint32_t frame_bytes = W * H * 2U; /* 4096 B */
    const uint32_t nframes = 3U;
    const uint64_t clip_uid = 0x123456789ABCDEF1ULL;

    FILE *fp = fopen(out_path, "wb");
    assert(fp != NULL);
    unsigned char hdr[SRAW_HDR_BYTES];
    memset(hdr, 0, sizeof(hdr));
    assert(fwrite(hdr, 1U, sizeof(hdr), fp) == sizeof(hdr));

    unsigned char *pix = (unsigned char *)calloc(1U, frame_bytes);
    assert(pix != NULL);
    /* Non-constant Bayer ramp (4096 + 17*idx) so DNG pixel readback catches broken de-interleave/zero-writes */
    for (uint32_t i = 0U; i < frame_bytes; i += 2U) {
        uint16_t v = (uint16_t)(4096U + ((i / 2U) * 17U) % 50000U);
        put_u16_le(pix + i, v);
    }

    const uint32_t iso_enums[3] = { 14U, 17U, 20U }; /* 800, 1600, 3200 */
    const uint32_t focals[3]    = { 350U, 500U, 700U };
    const uint32_t cur_idxs[3]  = { 0U, 2U, 3U };    /* Frame 0: seq 100; Frame 1: seq 101+102; Frame 2: seq 103 */
    const uint8_t  exp_slots[3] = { 1U, 2U, 1U };
    uint64_t file_pos = SRAW_HDR_BYTES;

    for (uint32_t fi = 0U; fi < nframes; ++fi) {
        *(uint32_t *)(fake_appfw + 0x802E828U) = iso_enums[fi];
        *(uint32_t *)(fake_appfw + 0x8030028U) = focals[fi];
        p1_meta_snap_t fp1;
        sample_p1_meta_from_appfw(&fp1, 0);

        put_u32_le(g_mock_ctl + 0x28U, cur_idxs[fi]);
        unsigned char gbuf[P2_GYRO_INLINE_MAX];
        uint8_t gslots = 0U;
        uint16_t gbytes = 0U;
        uint32_t lmb_seq = p2_gyro_poll_inline(&gyro, 0x410000000ULL, g_probe_buf, fi, fi * 20000U,
                                               gbuf, sizeof(gbuf), &gslots, &gbytes);
        assert(gslots == exp_slots[fi] && gbytes > 0U && (gbytes & 7U) == 0U);

        uint8_t fflags = (uint8_t)(SRAW_FFLAG_P1_PRESENT | SRAW_FFLAG_GYRO_INLINE | ((fi & 1U) ? SRAW_FFLAG_SLOT_ID_BIT : 0U));
        unsigned char mhdr[SRAW_FRAME_HDR_BYTES];
        pack_sraw_frame_hdr_v3_64(mhdr, fi, frame_bytes, gbytes, gslots, fflags,
                                  (uint64_t)fi * 20000000ULL, fnv1a_64(pix, frame_bytes), &fp1, lmb_seq);
        assert(fwrite(mhdr, 1U, sizeof(mhdr), fp) == sizeof(mhdr));
        assert(fwrite(pix, 1U, frame_bytes, fp) == frame_bytes);
        assert(fwrite(gbuf, 1U, gbytes, fp) == gbytes);
        sraw_index_push(&idx, file_pos, frame_bytes, gbytes, gslots, fflags);
        file_pos += (uint64_t)SRAW_FRAME_HDR_BYTES + frame_bytes + gbytes;
    }

    /* Tail drain at stop: cur_idx=4 -> fin_idx=1 (seq 104) */
    put_u32_le(g_mock_ctl + 0x28U, 4U);
    unsigned char tbuf[P2_GYRO_INLINE_MAX];
    uint8_t tslots = 0U;
    uint16_t tbytes = 0U;
    (void)p2_gyro_poll_inline(&gyro, 0x410000000ULL, g_probe_buf, nframes, nframes * 20000U,
                              tbuf, sizeof(tbuf), &tslots, &tbytes);
    assert(tslots == 1U && gyro.calib.slot_count == 5U && gyro.calib.total_samples == 200U);
    assert(sraw_index_count_written(&idx, file_pos) == nframes);

    /* Write EOF A7M4INDX (O(1) index + tail gyro) */
    uint64_t index_off = (uint64_t)ftell(fp);
    assert(index_off == file_pos);
    unsigned char ihdr[SRAW_INDX_HDR_BYTES];
    sraw_index_build_hdr(ihdr, nframes, idx.entries, tbuf, tbytes);
    assert(fwrite(ihdr, 1U, sizeof(ihdr), fp) == sizeof(ihdr));
    assert(fwrite(idx.entries, 1U, nframes * SRAW_INDX_ENTRY_BYTES, fp) == nframes * SRAW_INDX_ENTRY_BYTES);
    assert(fwrite(tbuf, 1U, tbytes, fp) == tbytes);

    /* Patch 4096 B SRAW v3 header at offset 0 */
    build_sraw_header_v3_4096(
        hdr, 0x0B20U, W, H, W, H, frame_bytes, nframes, 16U,
        50000U, 1000U, 20000U, 0x123456U, (1U | 2U | 4U | 8U | 16U), -12,
        tc_bcd, bext_ref, 1, 1U, 0, "C0999", "C0999.WAV", dt_str,
        &p1_clip, index_off, clip_uid, &gyro.calib, 0U);
    assert(fseek(fp, 0L, SEEK_SET) == 0);
    assert(fwrite(hdr, 1U, sizeof(hdr), fp) == sizeof(hdr));
    fclose(fp);

    free(pix);
    sraw_index_free(&idx);
    free(fake_appfw);
    printf("C_HARNESS_OK index_off=%llu gyro_slots=%u gyro_samples=%u\n",
           (unsigned long long)index_off, gyro.calib.slot_count, gyro.calib.total_samples);
    return 0;
}
"""


EXFAT_C_HARNESS = r"""
#define _GNU_SOURCE
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "rawrec_exfat.c"

static void fill_pattern(unsigned char *buf, size_t n, uint32_t seed) {
    uint32_t x = seed ? seed : 0x13579BDFU;
    for (size_t i = 0; i < n; ++i) {
        x = x * 1664525U + 1013904223U;
        buf[i] = (unsigned char)(x >> 24);
    }
}

typedef struct {
    exfat_vol_t    *vol;
    exfat_io_plan_t plan;
    const void     *buf;
    int             rc;
} qd2_test_job_t;

static void *qd2_test_worker(void *arg) {
    qd2_test_job_t *j = (qd2_test_job_t *)arg;
    j->rc = exfat_exec_io_plan(j->vol, &j->plan, j->buf);
    return NULL;
}

static int run_ssd_realistic_test(const char *img_path, const char *sraw_src_path) {
    exfat_vol_t vol;
    uint32_t ts = exfat_make_dos_ts(2026U, 12U, 18U, 16U, 30U, 10U);
    assert(exfat_mount(&vol, img_path, ts) == 0);
    assert(exfat_next_clip_num(&vol) == 1U);
    uint64_t free_initial = exfat_count_free_bytes(&vol);
    assert(free_initial > 16ULL * 1024ULL * 1024ULL);

    /* 1. Copy real SRAW v3 clip into /A7IV_RAW/C0001.SRAW (with seek(0) 4096 B header rewrite) */
    FILE *sf = fopen(sraw_src_path, "rb");
    assert(sf != NULL);
    assert(fseek(sf, 0L, SEEK_END) == 0);
    long sraw_len = ftell(sf);
    assert(sraw_len > 4096L);
    assert(fseek(sf, 0L, SEEK_SET) == 0);
    unsigned char *sraw_buf = (unsigned char *)malloc((size_t)sraw_len);
    assert(sraw_buf != NULL);
    assert(fread(sraw_buf, 1U, (size_t)sraw_len, sf) == (size_t)sraw_len);
    fclose(sf);

    uint64_t fd_sraw = 0ULL, fd_wav = 0ULL;
    assert(exfat_open(&vol, "C0001.SRAW", &fd_sraw, 0, ts) == 0);
    assert(exfat_open(&vol, "C0001.WAV", &fd_wav, 0, ts) == 0);

    /* Write placeholder 4096 B header, then body in odd chunks, then seek(0) and patch real header */
    unsigned char zeros[4096];
    memset(zeros, 0xAA, sizeof(zeros));
    assert(exfat_write(&vol, fd_sraw, zeros, 4096U) == 4096);
    assert(exfat_write(&vol, fd_sraw, sraw_buf + 4096, (uint32_t)(sraw_len - 4096L)) == (int)(sraw_len - 4096L));
    uint64_t pos_out = 999ULL;
    assert(exfat_seek(&vol, fd_sraw, 0, 0, &pos_out) == 0 && pos_out == 0ULL);
    assert(exfat_write(&vol, fd_sraw, sraw_buf, 4096U) == 4096);

    /* Write C0001.WAV (4096 B BWF header + 192000 B PCM), then seek(0) and patch ONLY 44 bytes!
     * This specifically verifies partial-block overwrite preserves bytes 44..4095 (bext chunk). */
    unsigned char wav_hdr[4096];
    fill_pattern(wav_hdr, sizeof(wav_hdr), 0xB100D001U);
    memcpy(wav_hdr, "RIFFXXXXWAVE", 12);
    memcpy(wav_hdr + 36, "bext", 4);
    memcpy(wav_hdr + 332, "C0001_PRESERVED_BEXT_UID", 24);
    unsigned char *pcm = (unsigned char *)malloc(192000U);
    assert(pcm != NULL);
    fill_pattern(pcm, 192000U, 0xA0D10002U);
    assert(exfat_write(&vol, fd_wav, wav_hdr, 4096U) == 4096);
    assert(exfat_write(&vol, fd_wav, pcm, 192000U) == 192000);
    assert(exfat_seek(&vol, fd_wav, 0, 0, &pos_out) == 0 && pos_out == 0ULL);
    unsigned char patch44[44];
    memcpy(patch44, wav_hdr, 44U);
    patch44[4] = 0x11U; patch44[5] = 0x22U; patch44[6] = 0x33U; patch44[7] = 0x44U;
    assert(exfat_write(&vol, fd_wav, patch44, 44U) == 44);

    assert(exfat_close(&vol, fd_wav) == 0);
    assert(exfat_close(&vol, fd_sraw) == 0);
    free(pcm);
    free(sraw_buf);

    /* 2. Multi-cluster 4 MiB aligned + unaligned tail file C0002.SRAW */
    const uint32_t big_aligned = 4U * 1024U * 1024U;
    const uint32_t big_tail = 12345U;
    unsigned char *big_buf = (unsigned char *)exfat_alloc_aligned(big_aligned);
    unsigned char *tail_buf = (unsigned char *)malloc(big_tail);
    assert(big_buf && tail_buf);
    fill_pattern(big_buf, big_aligned, 0xC0002001U);
    fill_pattern(tail_buf, big_tail, 0xC0002002U);

    uint64_t fd_big = 0ULL;
    assert(exfat_open(&vol, "C0002.SRAW", &fd_big, 0, ts) == 0);
    assert(exfat_write(&vol, fd_big, big_buf, big_aligned) == (int)big_aligned);
    assert(exfat_write(&vol, fd_big, tail_buf, 371U) == 371);
    assert(exfat_write(&vol, fd_big, tail_buf + 371U, big_tail - 371U) == (int)(big_tail - 371U));
    assert(exfat_close(&vol, fd_big) == 0);
    free(big_buf);
    free(tail_buf);

    /* 3. Bench write + remove: verify zero cluster leak! */
    uint64_t free_before_bench = exfat_count_free_bytes(&vol);
    unsigned char *bench_buf = (unsigned char *)exfat_alloc_aligned(2U * 1024U * 1024U);
    assert(bench_buf != NULL);
    memset(bench_buf, 0x5AU, 2U * 1024U * 1024U);
    uint64_t fd_bench = 0ULL;
    assert(exfat_open(&vol, "_BENCH.BIN", &fd_bench, 0, ts) == 0);
    assert(exfat_write(&vol, fd_bench, bench_buf, 2U * 1024U * 1024U) == (int)(2U * 1024U * 1024U));
    assert(exfat_close(&vol, fd_bench) == 0);
    free(bench_buf);
    assert(exfat_count_free_bytes(&vol) == free_before_bench - 2ULL * 1024ULL * 1024ULL);
    assert(exfat_remove(&vol, "_BENCH.BIN") == 0);
    assert(exfat_count_free_bytes(&vol) == free_before_bench);
    uint64_t probe_fd = 0ULL;
    assert(exfat_open(&vol, "_BENCH.BIN", &probe_fd, 1, ts) == -ENOENT);
    assert(exfat_next_clip_num(&vol) == 3U);

    /* 3b. QD=2 pipelined exfat_plan_aligned_write + concurrent 2-thread exfat_exec_io_plan + tail + header patch */
    unsigned char *qbuf0 = (unsigned char *)exfat_alloc_aligned(4U * 1024U * 1024U);
    unsigned char *qbuf1 = (unsigned char *)exfat_alloc_aligned(4U * 1024U * 1024U);
    unsigned char *qtail = (unsigned char *)malloc(7777U);
    unsigned char *qhdr  = (unsigned char *)exfat_alloc_aligned(4096U);
    assert(qbuf0 && qbuf1 && qtail && qhdr);
    fill_pattern(qbuf0, 4U * 1024U * 1024U, 0xC0003001U);
    fill_pattern(qbuf1, 4U * 1024U * 1024U, 0xC0003002U);
    fill_pattern(qtail, 7777U, 0xC0003003U);
    fill_pattern(qhdr, 4096U, 0xC0003999U);

    uint64_t fd3 = 0ULL;
    assert(exfat_open(&vol, "/A7IV_RAW/C0003.SRAW", &fd3, 0, ts) == 0);
    qd2_test_job_t j0 = { &vol, {0}, qbuf0, -1 };
    qd2_test_job_t j1 = { &vol, {0}, qbuf1, -1 };
    assert(exfat_plan_aligned_write(&vol, fd3, 4U * 1024U * 1024U, &j0.plan) == 0);
    assert(exfat_plan_aligned_write(&vol, fd3, 4U * 1024U * 1024U, &j1.plan) == 0);
    pthread_t t0, t1;
    assert(pthread_create(&t0, NULL, qd2_test_worker, &j0) == 0);
    assert(pthread_create(&t1, NULL, qd2_test_worker, &j1) == 0);
    pthread_join(t0, NULL);
    pthread_join(t1, NULL);
    assert(j0.rc == 0 && j1.rc == 0);
    assert(exfat_write(&vol, fd3, qtail, 7777U) == 7777);
    uint64_t spos3 = 0ULL;
    assert(exfat_seek(&vol, fd3, 0LL, 0, &spos3) == 0 && spos3 == 0ULL);
    assert(exfat_write(&vol, fd3, qhdr, 4096U) == 4096);
    /* P0-2: Verify sequential 8 MiB file coalesced into O(1) extents (<= 2) */
    assert(vol.files[fd3 - 1ULL].num_extents >= 1U && vol.files[fd3 - 1ULL].num_extents <= 2U);
    assert(exfat_close(&vol, fd3) == 0);
    free(qbuf0); free(qbuf1); free(qtail); free(qhdr);

    /* 3c. P0-3: Verify exfat_truncate() on spilled WAV (512 KiB -> 4096 + 192000 B) frees tail clusters */
    uint64_t free_before_trunc = exfat_count_free_bytes(&vol);
    unsigned char *tbuf = (unsigned char *)exfat_alloc_aligned(512U * 1024U);
    unsigned char *thdr = (unsigned char *)exfat_alloc_aligned(4096U);
    assert(tbuf && thdr);
    fill_pattern(tbuf, 512U * 1024U, 0xC0003777U);
    fill_pattern(thdr, 4096U, 0xC0003888U);
    uint64_t fdw = 0ULL;
    assert(exfat_open(&vol, "/A7IV_RAW/C0003.WAV", &fdw, 0, ts) == 0);
    assert(exfat_write(&vol, fdw, tbuf, 512U * 1024U) == (int)(512U * 1024U));
    assert(exfat_truncate(&vol, fdw, 4096ULL + 192000ULL) == 0);
    uint64_t sposw = 999ULL;
    assert(exfat_seek(&vol, fdw, 0LL, 0, &sposw) == 0 && sposw == 0ULL);
    assert(exfat_write(&vol, fdw, thdr, 4096U) == 4096);
    assert(exfat_close(&vol, fdw) == 0);
    free(tbuf); free(thdr);
    /* 196096 B occupies exactly 2 clusters of 128 KiB = 256 KiB (tail 2 clusters freed!) */
    assert(exfat_count_free_bytes(&vol) == free_before_trunc - 2ULL * 128ULL * 1024ULL);

    /* 3d. Verify concurrent .SRAW + .WAV bitmap isolation, duplicate-open -EBUSY, and ENOSPC rollback */
    {
        uint64_t free_before_conc = exfat_count_free_bytes(&vol);
        uint64_t fd_s = 0ULL, fd_w = 0ULL, fd_dup = 0ULL;
        assert(exfat_open(&vol, "CONC_ISO.SRAW", &fd_s, 0, ts) == 0);
        assert(exfat_open(&vol, "CONC_ISO.SRAW", &fd_dup, 0, ts) == -EBUSY);
        assert(exfat_remove(&vol, "CONC_ISO.SRAW") == -EBUSY);
        assert(exfat_open(&vol, "CONC_ISO.WAV", &fd_w, 0, ts) == 0);

        unsigned char *sbuf = (unsigned char *)exfat_alloc_aligned(512U * 1024U);
        unsigned char *wbuf = (unsigned char *)exfat_alloc_aligned(256U * 1024U);
        assert(sbuf && wbuf);
        fill_pattern(sbuf, 512U * 1024U, 0xCC010001U);
        fill_pattern(wbuf, 256U * 1024U, 0xCC010002U);
        assert(exfat_write(&vol, fd_s, sbuf, 512U * 1024U) == (int)(512U * 1024U));
        assert(exfat_write(&vol, fd_w, wbuf, 256U * 1024U) == (int)(256U * 1024U));
        /* Close WAV while SRAW is STILL OPEN: on-disk bitmap must NOT persist SRAW's 4 uncommitted clusters! */
        assert(exfat_close(&vol, fd_w) == 0);
        {
            exfat_vol_t probe_v;
            assert(exfat_mount(&probe_v, img_path, ts) == 0);
            uint64_t disk_free_mid = exfat_count_free_bytes(&probe_v);
            assert(disk_free_mid == free_before_conc - 256ULL * 1024ULL);
            exfat_unmount(&probe_v);
        }
        /* Now close SRAW: on-disk bitmap must reflect both files cleanly */
        assert(exfat_close(&vol, fd_s) == 0);
        assert(exfat_count_free_bytes(&vol) == free_before_conc - 768ULL * 1024ULL);
        assert(exfat_remove(&vol, "CONC_ISO.SRAW") == 0);
        assert(exfat_remove(&vol, "CONC_ISO.WAV") == 0);
        assert(exfat_count_free_bytes(&vol) == free_before_conc);

        /* ENOSPC rollback test: exhaust volume during a single write, then verify close frees ALL clusters */
        uint64_t fd_full = 0ULL;
        assert(exfat_open(&vol, "ENOSPC_TEST.BIN", &fd_full, 0, ts) == 0);
        int hit_enospc = 0;
        for (int k = 0; k < 128; ++k) {
            if (exfat_write(&vol, fd_full, sbuf, 512U * 1024U) < 0) {
                hit_enospc = 1;
                break;
            }
        }
        assert(hit_enospc == 1);
        /* Force a stage flush failure or close the partially written file, then remove & verify 0 leak */
        int crc_full = exfat_close(&vol, fd_full);
        if (crc_full == 0) {
            assert(exfat_remove(&vol, "ENOSPC_TEST.BIN") == 0);
        }
        assert(exfat_count_free_bytes(&vol) == free_before_conc);
        free(sbuf);
        free(wbuf);
    }

    uint64_t free_after_c3 = exfat_count_free_bytes(&vol);
    assert(exfat_next_clip_num(&vol) == 4U);

    exfat_unmount(&vol);

    /* 4. Re-mount existing volume and confirm persistence */
    assert(exfat_mount(&vol, img_path, ts) == 0);
    assert(exfat_next_clip_num(&vol) == 4U);
    assert(exfat_open(&vol, "C0001.SRAW", &probe_fd, 1, ts) == 0);
    assert(exfat_close(&vol, probe_fd) == 0);
    assert(exfat_count_free_bytes(&vol) == free_after_c3);
    exfat_unmount(&vol);
    return 0;
}

static int run_dir_extend_stress_test(const char *img_path) {
    exfat_vol_t vol;
    uint32_t ts = exfat_make_dos_ts(2026U, 12U, 18U, 16U, 35U, 0U);
    assert(exfat_mount(&vol, img_path, ts) == 0);
    assert(vol.clu_bytes == 4096U);

    unsigned char data[5000];
    /* Create 48 files (each 3 dir entries = 144 entries > 128 per 4 KiB cluster!),
     * deleting every 5th file as we go to exercise fragmentation & slot reuse. */
    for (uint32_t i = 0U; i < 48U; ++i) {
        char name[32];
        snprintf(name, sizeof(name), "F%02u.BIN", i);
        fill_pattern(data, sizeof(data), 0x70000000U + i);
        uint64_t fd = 0ULL;
        assert(exfat_open(&vol, name, &fd, 0, ts) == 0);
        assert(exfat_write(&vol, fd, data, sizeof(data)) == (int)sizeof(data));
        assert(exfat_close(&vol, fd) == 0);
        if (i >= 4U && (i % 5U) == 0U) {
            char del_name[32];
            snprintf(del_name, sizeof(del_name), "F%02u.BIN", i - 4U);
            assert(exfat_remove(&vol, del_name) == 0);
        }
    }
    /* Now create 10 more files to guarantee 2nd directory cluster is definitely allocated */
    for (uint32_t i = 48U; i < 58U; ++i) {
        char name[32];
        snprintf(name, sizeof(name), "F%02u.BIN", i);
        fill_pattern(data, sizeof(data), 0x70000000U + i);
        uint64_t fd = 0ULL;
        assert(exfat_open(&vol, name, &fd, 0, ts) == 0);
        assert(exfat_write(&vol, fd, data, sizeof(data)) == (int)sizeof(data));
        assert(exfat_close(&vol, fd) == 0);
    }
    assert(vol.dir_num_clusters >= 2U);
    /* P0-2: Force allocator wrap-around to start of disk so FRAG_MULTI.BIN spans >=3 deleted 2-cluster holes */
    vol.alloc_cursor = 0U;
    unsigned char *mfrag = (unsigned char *)malloc(120000U);
    assert(mfrag != NULL);
    fill_pattern(mfrag, 120000U, 0x7F00F001U);
    uint64_t fd_frag = 0ULL;
    assert(exfat_open(&vol, "FRAG_MULTI.BIN", &fd_frag, 0, ts) == 0);
    assert(exfat_write(&vol, fd_frag, mfrag, 120000U) == 120000);
    assert(vol.files[fd_frag - 1ULL].num_extents >= 3U);
    assert(exfat_truncate(&vol, fd_frag, 85000U) == 0);
    uint64_t fpos = 999ULL;
    assert(exfat_seek(&vol, fd_frag, 0LL, 0, &fpos) == 0 && fpos == 0ULL);
    unsigned char fhdr[512];
    fill_pattern(fhdr, sizeof(fhdr), 0x7F00F999U);
    assert(exfat_write(&vol, fd_frag, fhdr, sizeof(fhdr)) == (int)sizeof(fhdr));
    assert(exfat_close(&vol, fd_frag) == 0);
    free(mfrag);
    exfat_unmount(&vol);

    /* Re-mount and verify dir_num_clusters >= 2 persists cleanly */
    assert(exfat_mount(&vol, img_path, ts) == 0);
    assert(vol.dir_num_clusters >= 2U);
    uint64_t pfd = 0ULL;
    assert(exfat_open(&vol, "F57.BIN", &pfd, 1, ts) == 0);
    assert(exfat_close(&vol, pfd) == 0);

    /* Cluster-boundary EOD test: create & delete a 16-char filename (4 slots) then create
     * additional entries so slots cross/fill the 128-slot cluster boundary cleanly. */
    {
        uint64_t tfd = 0ULL;
        const char *long_name = "BOUNDARY_16C.BIN";
        assert(exfat_open(&vol, long_name, &tfd, 0, ts) == 0);
        assert(exfat_write(&vol, tfd, data, 1024U) == 1024);
        assert(exfat_close(&vol, tfd) == 0);
        assert(exfat_remove(&vol, long_name) == 0);
        assert(exfat_open(&vol, long_name, &tfd, 1, ts) == -ENOENT);
    }

    /* Phase 3a: io_aborted stop-loss — exfat_close & exfat_remove skip ALL disk metadata commits */
    {
        uint64_t afd = 0ULL;
        const char *ab_name = "ABORTED_CLIP.SRAW";
        assert(exfat_open(&vol, ab_name, &afd, 0, ts) == 0);
        assert(exfat_write(&vol, afd, data, 4096U) == 4096);
        exfat_mark_io_aborted(&vol);
        assert(exfat_close(&vol, afd) == -EIO);
        assert(exfat_remove(&vol, ab_name) == -EIO);
        exfat_unmount(&vol);
        /* Re-mount cleanly: ABORTED_CLIP.SRAW must NOT exist in on-disk directory */
        assert(exfat_mount(&vol, img_path, ts) == 0);
        assert(exfat_open(&vol, ab_name, &afd, 1, ts) == -ENOENT);
    }
    exfat_unmount(&vol);
    return 0;
}

int main(int argc, char **argv) {
    assert(argc == 4);
    assert(run_ssd_realistic_test(argv[1], argv[3]) == 0);
    assert(run_dir_extend_stress_test(argv[2]) == 0);
    printf("EXFAT_HARNESS_OK\n");
    return 0;
}
"""


def _exfat_boot_checksum(sectors_0_to_10: bytes) -> int:
    csum = 0
    for i, b in enumerate(sectors_0_to_10):
        if i in (106, 107, 112):
            continue
        csum = (((csum & 1) << 31) | (csum >> 1)) + b
        csum &= 0xFFFFFFFF
    return csum


def _exfat_name_hash(name: str) -> int:
    h = 0
    for ch in name.upper().encode("utf-16-le"):
        h = (((h & 1) << 15) | (h >> 1)) + ch
        h &= 0xFFFF
    return h


def _exfat_entry_set_checksum(data: bytes) -> int:
    csum = 0
    for i, b in enumerate(data):
        if i in (2, 3):
            continue
        csum = (((csum & 1) << 15) | (csum >> 1)) + b
        csum &= 0xFFFF
    return csum


def _exfat_table_checksum(data: bytes) -> int:
    csum = 0
    for b in data:
        csum = (((csum & 1) << 31) | (csum >> 1)) + b
        csum &= 0xFFFFFFFF
    return csum


def _fill_pattern_py(n: int, seed: int) -> bytes:
    x = seed if seed else 0x13579BDF
    out = bytearray(n)
    for i in range(n):
        x = (x * 1664525 + 1013904223) & 0xFFFFFFFF
        out[i] = (x >> 24) & 0xFF
    return bytes(out)


def _create_exfat_image(path: Path, total_bytes: int, sec_shift: int, clu_shift: int) -> None:
    sec_bytes = 1 << sec_shift
    clu_bytes = 1 << (sec_shift + clu_shift)
    vol_secs = total_bytes // sec_bytes
    fat_off = 24
    # Align heap to cluster boundary (just like Windows/macOS exFAT formatters)
    secs_per_clu = 1 << clu_shift
    est_clus = (vol_secs - fat_off) // secs_per_clu
    fat_len = max(1, ((est_clus + 2) * 4 + sec_bytes - 1) // sec_bytes)
    heap_off = ((fat_off + fat_len + secs_per_clu - 1) // secs_per_clu) * secs_per_clu
    clu_count = (vol_secs - heap_off) // secs_per_clu
    assert clu_count >= 32

    img = bytearray(total_bytes)

    # Sector 0: VBR
    vbr = bytearray(sec_bytes)
    vbr[0:3] = b"\xEB\x76\x90"
    vbr[3:11] = b"EXFAT   "
    struct.pack_into("<QQ", vbr, 64, 0, vol_secs)
    struct.pack_into("<IIIIII", vbr, 80, fat_off, fat_len, heap_off, clu_count, 4, 0x20261218)
    struct.pack_into("<HHBBBB", vbr, 104, 0x0100, 0x0000, sec_shift, clu_shift, 1, 0x80)
    vbr[112] = 0xFF  # PercentInUse = N/A
    vbr[510:512] = b"\x55\xAA"

    boot_region = bytearray(12 * sec_bytes)
    boot_region[0:sec_bytes] = vbr
    for s in range(1, 9):
        boot_region[(s + 1) * sec_bytes - 2 : (s + 1) * sec_bytes] = b"\x55\xAA"
    csum = _exfat_boot_checksum(bytes(boot_region[0 : 11 * sec_bytes]))
    for off in range(0, sec_bytes, 4):
        struct.pack_into("<I", boot_region, 11 * sec_bytes + off, csum)
    # Main + Backup Boot Regions
    img[0 : 12 * sec_bytes] = boot_region
    img[12 * sec_bytes : 24 * sec_bytes] = boot_region

    # FAT entries: 0, 1, 2 (Bitmap), 3 (Upcase), 4 (Root Dir)
    fat_base = fat_off * sec_bytes
    struct.pack_into("<IIIII", img, fat_base, 0xFFFFFFF8, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF)

    def clu_off(c: int) -> int:
        return heap_off * sec_bytes + (c - 2) * clu_bytes

    # Cluster 2: Allocation Bitmap (clusters 2, 3, 4 allocated -> bits 0, 1, 2 = 0x07)
    bm_len = (clu_count + 7) // 8
    assert bm_len <= clu_bytes
    img[clu_off(2)] = 0x07

    # Cluster 3: Up-case Table (ASCII 0..127 -> 256 bytes)
    upcase = bytearray(256)
    for code in range(128):
        uc = code - 32 if (97 <= code <= 122) else code
        struct.pack_into("<H", upcase, code * 2, uc)
    img[clu_off(3) : clu_off(3) + len(upcase)] = upcase
    up_csum = _exfat_table_checksum(bytes(upcase))

    # Cluster 4: Root Directory (0x83 Volume Label, 0x81 Bitmap, 0x82 Up-case)
    ro = clu_off(4)
    # 0x83 Volume Label
    lbl = "A7IV_SSD"
    img[ro + 0] = 0x83
    img[ro + 1] = len(lbl)
    img[ro + 2 : ro + 2 + len(lbl) * 2] = lbl.encode("utf-16-le")
    # 0x81 Allocation Bitmap
    img[ro + 32 + 0] = 0x81
    img[ro + 32 + 1] = 0x00
    struct.pack_into("<IQ", img, ro + 32 + 20, 2, bm_len)
    # 0x82 Up-case Table
    img[ro + 64 + 0] = 0x82
    struct.pack_into("<I", img, ro + 64 + 4, up_csum)
    struct.pack_into("<IQ", img, ro + 64 + 20, 3, len(upcase))

    path.write_bytes(bytes(img))


def _verify_exfat_image(path: Path) -> tuple[dict[str, bytes], int]:
    """Independent Microsoft exFAT 1.00 validator. Returns (files_in_A7IV_RAW, dir_cluster_count)."""
    img = path.read_bytes()
    assert img[3:11] == b"EXFAT   " and img[510:512] == b"\x55\xAA"
    sec_shift, clu_shift, num_fats = img[108], img[109], img[110]
    sec_bytes = 1 << sec_shift
    clu_bytes = 1 << (sec_shift + clu_shift)
    # Verify Main & Backup boot checksums untouched
    exp_csum = _exfat_boot_checksum(img[0 : 11 * sec_bytes])
    assert struct.unpack_from("<I", img, 11 * sec_bytes)[0] == exp_csum
    assert img[0 : 12 * sec_bytes] == img[12 * sec_bytes : 24 * sec_bytes]

    fat_off, fat_len, heap_off, clu_count, root_clu = struct.unpack_from("<IIIII", img, 80)
    fat_base = fat_off * sec_bytes

    def fat_get(c: int) -> int:
        return struct.unpack_from("<I", img, fat_base + c * 4)[0]

    def clu_slice(c: int) -> bytes:
        off = heap_off * sec_bytes + (c - 2) * clu_bytes
        return img[off : off + clu_bytes]

    def load_chain(first: int, no_fat_chain: bool, data_len: int | None) -> list[int]:
        if data_len == 0:
            assert first == 0
            return []
        need = ((data_len + clu_bytes - 1) // clu_bytes) if data_len is not None else None
        if no_fat_chain:
            assert need is not None
            return list(range(first, first + need))
        chain: list[int] = []
        cur = first
        seen: set[int] = set()
        while True:
            assert 2 <= cur < clu_count + 2, f"Out-of-range cluster {cur}"
            assert cur not in seen, f"FAT cycle at cluster {cur}"
            seen.add(cur)
            chain.append(cur)
            nxt = fat_get(cur)
            if nxt >= 0xFFFFFFF8:
                break
            cur = nxt
        if need is not None:
            assert len(chain) == need, f"Chain len {len(chain)} != expected {need}"
        return chain

    def parse_dir(chain: list[int]) -> tuple[list[dict], tuple[int, int] | None, tuple[int, int] | None]:
        raw = b"".join(clu_slice(c) for c in chain)
        n_slots = len(raw) // 32
        entries: list[dict] = []
        bm_info = None
        up_info = None
        i = 0
        eod_seen = False
        while i < n_slots:
            e = raw[i * 32 : (i + 1) * 32]
            et = e[0]
            if et == 0x00:
                eod_seen = True
                i += 1
                continue
            assert not eod_seen, f"Live/deleted entry 0x{et:02X} found after 0x00 EOD at slot {i}!"
            if (et & 0x80) == 0:
                i += 1
                continue
            if et == 0x81:
                bm_info = (struct.unpack_from("<I", e, 20)[0], struct.unpack_from("<Q", e, 24)[0])
                i += 1
            elif et == 0x82:
                up_info = (struct.unpack_from("<I", e, 20)[0], struct.unpack_from("<Q", e, 24)[0])
                i += 1
            elif et == 0x83:
                i += 1
            elif et == 0x85:
                sec_cnt = e[1]
                assert sec_cnt >= 2 and i + 1 + sec_cnt <= n_slots
                eset = raw[i * 32 : (i + 1 + sec_cnt) * 32]
                got_csum = struct.unpack_from("<H", eset, 2)[0]
                exp_set_csum = _exfat_entry_set_checksum(eset)
                assert got_csum == exp_set_csum, f"Entry SetChecksum 0x{got_csum:04X} != 0x{exp_set_csum:04X}"
                attrs = struct.unpack_from("<H", eset, 4)[0]
                e1 = eset[32:64]
                assert e1[0] == 0xC0
                sflags = e1[1]
                nlen = e1[3]
                nhash = struct.unpack_from("<H", e1, 4)[0]
                valid_len = struct.unpack_from("<Q", e1, 8)[0]
                first_c = struct.unpack_from("<I", e1, 20)[0]
                data_len = struct.unpack_from("<Q", e1, 24)[0]
                assert valid_len == data_len, f"ValidDataLength {valid_len} != DataLength {data_len}"
                name_bytes = bytearray()
                for k in range(1, sec_cnt):
                    ek = eset[(1 + k) * 32 : (2 + k) * 32]
                    assert ek[0] == 0xC1
                    name_bytes.extend(ek[2:32])
                name = name_bytes[: nlen * 2].decode("utf-16-le")
                assert nhash == _exfat_name_hash(name), f"NameHash mismatch for {name}"
                entries.append({
                    "name": name, "attrs": attrs, "sflags": sflags,
                    "first_cluster": first_c, "data_len": data_len,
                })
                i += 1 + sec_cnt
            else:
                raise AssertionError(f"Unexpected dir entry type 0x{et:02X}")
        return entries, bm_info, up_info

    # Walk Root Dir
    root_chain = load_chain(root_clu, False, None)
    root_ents, bm_info, up_info = parse_dir(root_chain)
    assert bm_info is not None and up_info is not None
    bm_chain = load_chain(bm_info[0], False, bm_info[1])
    up_chain = load_chain(up_info[0], False, up_info[1])
    bm_bytes = b"".join(clu_slice(c) for c in bm_chain)[: bm_info[1]]

    owned_clusters: set[int] = set()
    def claim(chain: list[int], label: str) -> None:
        for c in chain:
            assert c not in owned_clusters, f"Cross-linked cluster {c} in {label}!"
            owned_clusters.add(c)

    claim(root_chain, "root")
    claim(bm_chain, "bitmap")
    claim(up_chain, "upcase")

    a7_dirs = [e for e in root_ents if e["name"].upper() == "A7IV_RAW"]
    assert len(a7_dirs) == 1 and (a7_dirs[0]["attrs"] & 0x10), f"Bad A7IV_RAW root entry: {a7_dirs}"
    a7_dir = a7_dirs[0]
    dir_chain = load_chain(a7_dir["first_cluster"], bool(a7_dir["sflags"] & 2), a7_dir["data_len"])
    assert a7_dir["data_len"] == len(dir_chain) * clu_bytes
    claim(dir_chain, "A7IV_RAW")

    sub_ents, _, _ = parse_dir(dir_chain)
    files_out: dict[str, bytes] = {}
    for fe in sub_ents:
        assert not (fe["attrs"] & 0x10)
        fchain = load_chain(fe["first_cluster"], bool(fe["sflags"] & 2), fe["data_len"])
        claim(fchain, fe["name"])
        raw_data = b"".join(clu_slice(c) for c in fchain)[: fe["data_len"]]
        assert fe["name"] not in files_out, f"Duplicate filename {fe['name']}"
        files_out[fe["name"]] = raw_data

    # Strict 1:1 Allocation Bitmap check (ZERO leaked or unmarked clusters!)
    bm_set: set[int] = set()
    for idx in range(clu_count):
        if (bm_bytes[idx >> 3] >> (idx & 7)) & 1:
            bm_set.add(idx + 2)
    assert bm_set == owned_clusters, (
        f"Bitmap mismatch! leaked={sorted(bm_set - owned_clusters)[:8]} "
        f"unmarked={sorted(owned_clusters - bm_set)[:8]}"
    )
    return files_out, len(dir_chain)


def _run_exe_args(distro: str, exe: Path, arg_paths: list[Path]) -> str:
    if os.name == "nt":
        def to_wsl(p: Path) -> str:
            return subprocess.check_output(
                ["wsl", "-d", distro, "--exec", "wslpath", "-a", p.resolve().as_posix()],
                text=True, encoding="utf-8",
            ).strip()
        cmd = ["wsl", "-d", distro, "--exec", to_wsl(exe), *[to_wsl(p) for p in arg_paths]]
    else:
        cmd = [str(exe), *[str(p) for p in arg_paths]]
    res = subprocess.run(cmd, text=True, encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if res.returncode != 0:
        raise RuntimeError(f"C harness failed:\n{res.stdout}")
    return res.stdout.strip()


def _read_tiff_ifd(data: bytes, offset: int) -> dict[int, tuple[int, int, bytes]]:
    count = struct.unpack_from("<H", data, offset)[0]
    tags: dict[int, tuple[int, int, bytes]] = {}
    type_sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 10: 8}
    for i in range(count):
        tag, typ, cnt, val_off = struct.unpack_from("<HHII", data, offset + 2 + i * 12)
        total = cnt * type_sizes.get(typ, 1)
        if total <= 4:
            raw = data[offset + 2 + i * 12 + 8 : offset + 2 + i * 12 + 8 + total]
        else:
            raw = data[val_off : val_off + total]
        tags[tag] = (typ, cnt, raw)
    return tags


def _run_gcc(distro: str, src: Path, exe: Path, include_dirs: list[Path]) -> None:
    if os.name == "nt":
        def to_wsl(p: Path) -> str:
            return subprocess.check_output(
                ["wsl", "-d", distro, "--exec", "wslpath", "-a", p.resolve().as_posix()],
                text=True, encoding="utf-8",
            ).strip()
        inc_flags: list[str] = []
        for d in include_dirs:
            inc_flags.extend(["-I", to_wsl(d)])
        cmd = [
            "wsl", "-d", distro, "--exec", "gcc",
            "-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
            *inc_flags, to_wsl(src), "-o", to_wsl(exe), "-lm",
        ]
    else:
        inc_flags = []
        for d in include_dirs:
            inc_flags.extend(["-I", str(d)])
        cmd = [
            "gcc", "-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
            *inc_flags, str(src), "-o", str(exe), "-lm",
        ]
    res = subprocess.run(cmd, text=True, encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if res.returncode != 0:
        raise RuntimeError(f"Host gcc failed:\n{res.stdout}")


def _run_exe(distro: str, exe: Path, arg_path: Path) -> str:
    if os.name == "nt":
        def to_wsl(p: Path) -> str:
            return subprocess.check_output(
                ["wsl", "-d", distro, "--exec", "wslpath", "-a", p.resolve().as_posix()],
                text=True, encoding="utf-8",
            ).strip()
        cmd = ["wsl", "-d", distro, "--exec", to_wsl(exe), to_wsl(arg_path)]
    else:
        cmd = [str(exe), str(arg_path)]
    res = subprocess.run(cmd, text=True, encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if res.returncode != 0:
        raise RuntimeError(f"C harness failed:\n{res.stdout}")
    return res.stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wsl-distro", default="Ubuntu-26.04")
    args = parser.parse_args()

    # 1. Verify raw_rec_ctl.py --selftest
    sys.path.insert(0, str(RAW_REC_HOST))
    import raw_rec_ctl
    assert raw_rec_ctl.run_selftest() == 0

    # 2. Compile & run C harness against real rawrec_meta.c + rawrec_gyro.c
    import decode_sraw as dec

    # Verify negative --frames single index rejection
    try:
        dec._parse_frame_range("-5")
        raise AssertionError("Expected ValueError for negative single frame index")
    except ValueError:
        pass

    inc_dirs = [ABI_DIR, RAW_REC_INC, RAW_REC_SRC]

    with tempfile.TemporaryDirectory(prefix="a7m4_rawrec_test_") as td:
        tmp = Path(td)
        src = tmp / "harness.c"
        exe = tmp / "harness"
        sraw = tmp / "C0999.SRAW"
        out_dir = tmp / "decoded"
        src.write_text(C_HARNESS, encoding="utf-8")

        _run_gcc(args.wsl_distro, src, exe, inc_dirs)
        c_out = _run_exe(args.wsl_distro, exe, sraw)
        assert "C_HARNESS_OK" in c_out, c_out

        # Create a renamed BWF WAV with matching clip_uid in bext OriginatorReference to verify UID pairing
        renamed_wav = tmp / "Scene1_Audio.WAV"
        wav_hdr = bytearray(4096)
        wav_hdr[0:4], wav_hdr[8:12], wav_hdr[36:40] = b"RIFF", b"WAVE", b"bext"
        wav_hdr[332:362] = b"C0999_123456789abcdef1\x00\x00\x00\x00\x00\x00\x00\x00"
        renamed_wav.write_bytes(bytes(wav_hdr))

        # 3. Verify zero-write O(1) A7M4INDX inspect_sraw & full decode with decode_rdc_raw.py
        info = dec.inspect_sraw(sraw)
        assert info["frames"] == 3 and info["used_index"] is True and info["gyro_slots"] == 5, info
        assert info["wav"] == renamed_wav, info

        dec.decode_sraw_container(
            sraw, out_dir,
            max_frames=0, png_count=0, workers=1,
            write_gyro=True, gyro_orientation="XYZ", show_progress=False,
        )
        assert (out_dir / "C0999.WAV").is_file(), "Renamed WAV failed clip_uid pairing!"

        # 4. Verify 6-digit DNG TimeCodes + per-frame changing EXIF SubIFD tags
        expected_isos = [800, 1600, 3200]
        expected_focals = [350, 500, 700]
        for fi in range(3):
            dng = out_dir / f"frame_{fi:06d}.dng"
            assert dng.is_file(), f"Missing {dng}"
            raw = dng.read_bytes()
            ifd0_off = struct.unpack_from("<I", raw, 4)[0]
            ifd0 = _read_tiff_ifd(raw, ifd0_off)
            # SMPTE TimeCodes (51043) = 09:30:15:(20 + fi)
            tc = ifd0[51043][2]
            expected_ff_bcd = ((20 + fi) // 10) << 4 | ((20 + fi) % 10)
            assert tc[0] == expected_ff_bcd and tc[1] == 0x15 and tc[2] == 0x30 and tc[3] == 0x09, tc.hex()
            # FrameRate (51044) = 50000/1000
            assert struct.unpack("<ii", ifd0[51044][2]) == (50000, 1000)
            # EXIF SubIFD (34665)
            exif_off = struct.unpack("<I", ifd0[34665][2])[0]
            exif = _read_tiff_ifd(raw, exif_off)
            assert struct.unpack("<II", exif[33434][2]) == (1, 100)           # ExposureTime
            assert struct.unpack("<II", exif[33437][2]) == (280, 100)         # FNumber
            assert struct.unpack("<H", exif[34855][2])[0] == expected_isos[fi]
            assert struct.unpack("<I", exif[34867][2])[0] == expected_isos[fi]
            assert struct.unpack("<ii", exif[37380][2]) == (100, 100)         # +1.0 EV
            assert struct.unpack("<II", exif[37386][2]) == (expected_focals[fi], 10)
            assert struct.unpack("<H", exif[41987][2])[0] == 1                # Manual Kelvin WB
            assert exif[42036][2].rstrip(b"\x00") == b"FE 28-70mm F2.8 GM"
            assert exif[36867][2].rstrip(b"\x00") == b"2026:12:18 09:30:15"
            # Verify decoded DNG pixel payload matches exact non-constant Bayer ramp
            strip_off = struct.unpack("<I", ifd0[273][2])[0]
            strip_cnt = struct.unpack("<I", ifd0[279][2])[0]
            assert strip_cnt == 64 * 32 * 2
            import numpy as _np
            got_px = _np.frombuffer(raw[strip_off : strip_off + strip_cnt], dtype="<u2")
            exp_px = _np.array([4096 + (i * 17) % 50000 for i in range(64 * 32)], dtype="<u2")
            # Format 16 2x2 de-interleave permutes within 2-row chunks; verify exact sorted multiset & non-constant range
            assert int(got_px.min()) == int(exp_px.min()) and int(got_px.max()) == int(exp_px.max())
            assert _np.array_equal(_np.sort(got_px), _np.sort(exp_px)), "DNG pixel payload mismatch!"

        # 4a-hfr. Verify 100p & 120p SMPTE ST 12-3 frame-pair TimeCode (must advance 1.0 s per 120/100 frames, NOT 2.0 s!)
        tc_120_1s = dec.encode_smpte_timecode_bcd(120, 120000, 1001, 0)
        assert tc_120_1s[:4] == bytes([0x00, 0x01, 0x00, 0x00]), f"120p TC bug: {tc_120_1s.hex()}"
        tc_100_1s = dec.encode_smpte_timecode_bcd(100, 100000, 1000, 0)
        assert tc_100_1s[:4] == bytes([0x00, 0x01, 0x00, 0x00]), f"100p TC bug: {tc_100_1s.hex()}"
        assert dec._resolve_fps_rational({"fps_num": 0, "fps_den": 0}, 119.88) == (120000, 1001)

        # 4a-audio. Compile & run standalone raw_rec_audio.h C test (BWF 4096 B header, 4 GiB RIFF cap, sync math)
        aud_src = tmp / "audio_harness.c"
        aud_exe = tmp / "audio_harness"
        aud_src.write_text(
            r"""
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

typedef int (*fsys_open_fn)(const char *, uint64_t *, int);
typedef int (*fsys_write_fn)(uint64_t, const void *, uint32_t);
typedef int (*fsys_seek_fn)(uint64_t, int64_t, int32_t, uint64_t *);
typedef int (*fsys_close_fn)(uint64_t);
typedef int (*fsys_remove_fn)(const char *);
typedef int (*osal_dyn_alloc_fn)(uint32_t, uint32_t, uint32_t *);
typedef int (*osal_dyn_free_fn)(uint32_t, uint32_t, uintptr_t);
typedef int (*osal_valloc_msg_fn)(uint32_t, void **, uint32_t, uint32_t);
typedef int (*osal_set_msg_src_fn)(void *, uint32_t);
typedef int (*osal_snd_msg_fn)(uint32_t, void *);
typedef int (*osal_rcv_msg_tmo_fn)(uint32_t, void **, int32_t);
typedef int (*osal_free_msg_fn)(uint32_t, void *);
typedef void (*df_ctor_fn)(void *);
typedef void (*df_dtor_fn)(void *);
typedef int  (*df_msg_set_data_fn)(void *, const void *, uint32_t);
typedef void (*df_msg_set_u32_fn)(void *, uint32_t);
typedef int  (*df_sender_send_async_fn)(void *, uint32_t, void *);

typedef struct {
    fsys_open_fn open_fn;
    fsys_write_fn write_fn;
    fsys_seek_fn seek_fn;
    fsys_close_fn close_fn;
    fsys_remove_fn remove_fn;
    osal_dyn_alloc_fn osal_dyn_alloc;
    osal_dyn_free_fn osal_dyn_free;
    osal_valloc_msg_fn osal_valloc;
    osal_set_msg_src_fn osal_set_src;
    osal_snd_msg_fn osal_snd;
    osal_rcv_msg_tmo_fn osal_rcv_tmo;
    osal_free_msg_fn osal_free;
    df_ctor_fn df_msg_ctor;
    df_dtor_fn df_msg_dtor;
    df_msg_set_data_fn df_msg_set_data;
    df_msg_set_u32_fn df_msg_set_src;
    df_msg_set_u32_fn df_msg_set_reply;
    df_ctor_fn df_sender_ctor;
    df_dtor_fn df_sender_dtor;
    df_sender_send_async_fn df_sender_send_async;
    int audio_api_ok;
} api_t;

static api_t g_api;
static void put_u32_le(unsigned char *p, uint32_t v) {
    p[0]=(unsigned char)v; p[1]=(unsigned char)(v>>8); p[2]=(unsigned char)(v>>16); p[3]=(unsigned char)(v>>24);
}
static void put_u64_le(unsigned char *p, uint64_t v) {
    put_u32_le(p, (uint32_t)v); put_u32_le(p + 4, (uint32_t)(v >> 32));
}
static uint32_t get_u32_le(const unsigned char *p) {
    return (uint32_t)p[0]|((uint32_t)p[1]<<8)|((uint32_t)p[2]<<16)|((uint32_t)p[3]<<24);
}
static uint64_t get_u64_le(const unsigned char *p) {
    return (uint64_t)get_u32_le(p)|((uint64_t)get_u32_le(p+4)<<32);
}
static void ring_push_bytes(unsigned char *ring, size_t rsz, uint64_t wpos, const unsigned char *src, size_t n) {
    size_t off = (size_t)(wpos % rsz);
    size_t first = rsz - off;
    if (n <= first) memcpy(ring + off, src, n);
    else { memcpy(ring + off, src, first); memcpy(ring, src + first, n - first); }
}
static void ring_push_zeros(unsigned char *ring, size_t rsz, uint64_t wpos, size_t n) {
    size_t off = (size_t)(wpos % rsz);
    size_t first = rsz - off;
    if (n <= first) memset(ring + off, 0, n);
    else { memset(ring + off, 0, first); memset(ring, 0, n - first); }
}
static uint64_t now_ns(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec*1000000000ULL + (uint64_t)ts.tv_nsec;
}
static void *alloc_aligned_4k(size_t n) {
    void *p = NULL;
    if (posix_memalign(&p, 4096U, (n + 4095U) & ~4095ULL) != 0) return NULL;
    return p;
}
static int32_t vfc24_signed_diff(uint32_t a, uint32_t b) {
    uint32_t d = (a - b) & 0xFFFFFFU;
    return (d >= 0x800000U) ? ((int32_t)d - 0x1000000) : (int32_t)d;
}
static int32_t compute_vfc_sync_frames(uint32_t vv, uint32_t av, uint32_t asub, uint32_t vn, uint32_t vd) {
    (void)vv; (void)av; (void)asub; (void)vn; (void)vd; return 0;
}

#include "rawrec_audio.c"

int main(void) {
    unsigned char hdr[WAV_HDR_ALIGNED_BYTES];
    build_wav_header_4096(hdr, 48000U, 2U, 16U, 192000U, 960000ULL, "C0999", "2026-12-18 09:30:15", 0x123456789ABCDEF1ULL);
    assert(memcmp(hdr, "RIFF", 4) == 0 && memcmp(hdr + 8, "WAVEfmt ", 8) == 0);
    assert(get_u32_le(hdr + 4) == 192000U + WAV_HDR_ALIGNED_BYTES - 8U);
    assert(memcmp(hdr + 36, "bext", 4) == 0 && get_u32_le(hdr + 40) == 602U);
    assert(strstr((const char *)(hdr + 332), "123456789abcdef1") != NULL);
    assert(memcmp(hdr + 4088, "data", 4) == 0 && get_u32_le(hdr + 4092) == 192000U);

    /* Verify 4 GiB RIFF size cap never wraps uint32_t */
    build_wav_header_4096(hdr, 48000U, 2U, 16U, 0xFFFFFF00U, 0ULL, "C0999", "", 0ULL);
    assert(get_u32_le(hdr + 4) >= 0xFFFFFF00U);
    assert(get_u32_le(hdr + 4092) == 0xFFFFF004U);

    /* Verify compute_av_sync_frames positive, negative & +-48000 clamp */
    assert(compute_av_sync_frames(1000000000ULL, 900000000ULL) == 4800);
    assert(compute_av_sync_frames(900000000ULL, 1000000000ULL) == -4800);
    assert(compute_av_sync_frames(5000000000ULL, 0ULL) == 48000);
    assert(compute_av_sync_frames(0ULL, 5000000000ULL) == -48000);

    /* Verify ensure_wav_opened_for_spill sets wav_io_error when seek_fn == NULL (prevents RT spin) */
    (void)adt_audio_rec_thread;
    (void)drain_audio_ring_chunks;
    rec_ctx_t ctx;
    memset(&ctx, 0, sizeof(ctx));
    pthread_mutex_init(&ctx.mu, NULL);
    ctx.audio.enabled = 1;
    g_api.seek_fn = NULL;
    assert(ensure_wav_opened_for_spill(&ctx) == 0);
    assert(ctx.audio.wav_io_error == 1);
    pthread_mutex_destroy(&ctx.mu);
    printf("AUDIO_HARNESS_OK\n");
    return 0;
}
""",
            encoding="utf-8",
        )
        _run_gcc(args.wsl_distro, aud_src, aud_exe, inc_dirs)
        aud_out = _run_exe_args(args.wsl_distro, aud_exe, [])
        assert "AUDIO_HARNESS_OK" in aud_out, aud_out

        # 4b. Verify frame_range slicing preserves exact frame index & SMPTE TimeCode
        slice_dir = tmp / "slice"
        n_slice = dec.decode_sraw_container(
            sraw, slice_dir,
            png_count=0, workers=1, write_gyro=False, copy_wav=False,
            frame_range=(1, 3), show_progress=False,
        )
        assert n_slice == 2
        assert not (slice_dir / "frame_000000.dng").exists()
        assert (slice_dir / "frame_000001.dng").is_file() and (slice_dir / "frame_000002.dng").is_file()
        raw_s2 = (slice_dir / "frame_000002.dng").read_bytes()
        ifd_s2 = _read_tiff_ifd(raw_s2, struct.unpack_from("<I", raw_s2, 4)[0])
        assert ifd_s2[51043][2][0] == 0x22, ifd_s2[51043][2].hex()

        # 4c. Verify power-loss FRM3 sequential recovery (strip A7M4INDX + zero index_offset/total_frames/gyro_totals)
        ploss = tmp / "C0999_powerloss.SRAW"
        pl_bytes = bytearray(sraw.read_bytes()[: info["meta"]["index_off"]])
        struct.pack_into("<Q", pl_bytes, 40, 0)    # total_frames = 0
        struct.pack_into("<Q", pl_bytes, 264, 0)   # index_offset = 0
        struct.pack_into("<II", pl_bytes, 400, 0, 0)  # gyro slots_total=0 (@400), samples_total=0 (@404)
        ploss.write_bytes(bytes(pl_bytes))
        pl_info = dec.inspect_sraw(ploss)
        assert pl_info["frames"] == 3 and pl_info["used_index"] is False and pl_info["gyro_slots"] == 4, pl_info
        pl_dir = tmp / "powerloss_out"
        n_pl = dec.decode_sraw_container(
            ploss, pl_dir, png_count=0, workers=1, write_gyro=True, copy_wav=False, show_progress=False,
        )
        assert n_pl == 3, n_pl
        pl_gcsv_lines = (pl_dir / "C0999_powerloss.gcsv").read_text("utf-8").splitlines()
        pl_rows = pl_gcsv_lines[pl_gcsv_lines.index("t,gx,gy,gz,ax,ay,az") + 1 :]
        assert len(pl_rows) == 160, f"Expected 160 recovered inline gyro samples, got {len(pl_rows)}"

        # 4c-corrupt. Verify corrupt A7M4INDX (huge count + mid-file index_off) recovers all 3 frames without OOM!
        corrupt = tmp / "C0999_corrupt_idx.SRAW"
        c_bytes = bytearray(sraw.read_bytes())
        idx_pos = info["meta"]["index_off"]
        struct.pack_into("<I", c_bytes, idx_pos + 12, 0x7FFFFFFF)  # Huge corrupt entry count
        struct.pack_into("<Q", c_bytes, 264, 4096 + 100)           # Corrupt mid-file index_off
        corrupt.write_bytes(bytes(c_bytes))
        c_meta = dec.parse_sraw_header(corrupt)
        c_entries, _, c_used = dec.load_sraw_index(corrupt, c_meta)
        assert c_used is False and len(c_entries) == 3, (c_used, len(c_entries))

        # 4c-gyrogap. Verify export_gyro_gcsv advances timestamps across missing lmb_seq slots!
        gap_sraw = tmp / "C0999_gyro_gap.SRAW"
        gap_bytes = bytearray(sraw.read_bytes())
        # Patch tail gyro slot's lmb_seq from 104 -> 108 (4 missing slots * 20000 us = +80000 us jump)
        tail_off = info["meta"]["index_off"] + 32 + 3 * 16
        assert struct.unpack_from("<I", gap_bytes, tail_off)[0] == 104
        struct.pack_into("<I", gap_bytes, tail_off, 108)
        # Recompute A7M4INDX CRC over entries + tail_gyro
        blob_start = info["meta"]["index_off"] + 32
        struct.pack_into("<Q", gap_bytes, info["meta"]["index_off"] + 24, dec._fnv1a_64(bytes(gap_bytes[blob_start:])))
        gap_sraw.write_bytes(bytes(gap_bytes))
        gap_meta = dec.parse_sraw_header(gap_sraw)
        gap_ent, gap_tail, gap_ok = dec.load_sraw_index(gap_sraw, gap_meta)
        assert gap_ok is True
        gap_gcsv = tmp / "C0999_gyro_gap.gcsv"
        dec.export_gyro_gcsv(gap_sraw, gap_meta, gap_ent, gap_tail, gap_gcsv)
        gl = gap_gcsv.read_text("utf-8").splitlines()
        grows = gl[gl.index("t,gx,gy,gz,ax,ay,az") + 1 :]
        t159 = int(grows[159].split(",")[0])
        t160 = int(grows[160].split(",")[0])
        assert (t160 - t159) == (500 + 80000), f"Expected 80500 us jump across 4 missing slots, got {t160 - t159}"

        # 4d. Verify format-6 RDC fast uint16 LUT matches float32 inv_compand_b14 bit-for-bit
        import numpy as np
        rng = np.random.default_rng(20261218)
        fake_rdc = rng.integers(0, 256, size=128 * 4, dtype=np.uint8).tobytes()
        u16_fast = dec.decode_rdc_frame_u16(fake_rdc, 128, 4)
        b14_ref = dec.decode_rdc_frame(fake_rdc, 128, 4, linearize=False)
        u16_ref = np.clip(np.round(dec.inv_compand_b14(b14_ref)), 0, 65535).astype(np.uint16)
        assert np.array_equal(u16_fast, u16_ref), "Format-6 RDC fast LUT mismatch!"

        # 5. Verify Gyroflow .gcsv sidecar (4 inline slots + 1 tail slot = 200 samples!)
        gcsv = out_dir / "C0999.gcsv"
        assert gcsv.is_file(), "Missing Gyroflow .gcsv"
        lines = gcsv.read_text(encoding="utf-8").splitlines()
        hdr_idx = lines.index("t,gx,gy,gz,ax,ay,az")
        data_rows = lines[hdr_idx + 1 :]
        assert len(data_rows) == 200, f"Expected 200 gyro samples (inline+tail), got {len(data_rows)}"
        assert any(l == "orientation,XYZ" for l in lines[:hdr_idx])
        assert any(l.startswith("lensprofile,FE 28-70mm F2.8 GM") for l in lines[:hdr_idx])
        assert any(l == "frame_readout_time,8.910" for l in lines[:hdr_idx]), lines[:hdr_idx]
        # Verify default_readout_ms across key sensor modes (PAL & NTSC)
        assert dec.default_readout_ms({"mode_key": 0x5002, "fps_num": 50000, "fps_den": 1000}) == 11.563
        assert dec.default_readout_ms({"mode_key": 0x5002, "fps_num": 60000, "fps_den": 1001}) == 11.551
        assert dec.default_readout_ms({"mode_key": 0x5220, "fps_num": 100000, "fps_den": 1000}) == 8.961
        assert dec.default_readout_ms({"mode_key": 0x0880, "fps_num": 25000, "fps_den": 1000}) == 26.727
        assert dec.default_readout_ms({"mode_key": 0x0880, "fps_num": 30000, "fps_den": 1001}) == 26.734
        assert dec.default_readout_ms({"mode_key": 0x0821, "fps_num": 50000, "fps_den": 1000}) == 13.012
        assert dec.default_readout_ms({"mode_key": 0x0821, "fps_num": 60000, "fps_den": 1001}) == 12.996
        # Slot 0 sample 0: Sony sub_19A36C t0 = vsub - vidx*dt - dly = 250 - 4*500 - 1056 = -2806 us
        # gx=660-5=655, gy=-3-(-3)=0, gz=2-2=0, ax=10-10=0, ay=8172-(-20)=8192, az=5-5=0
        r0 = data_rows[0].split(",")
        assert r0[0] == "-2806", r0
        assert r0[1:4] == ["655", "0", "0"], r0
        assert abs(float(r0[5]) - 8192.0) < 0.01, r0
        # Tail slot (slot 4, sample 160): gx=105-5=100
        r160 = data_rows[160].split(",")
        assert r160[1] == "100", r160

        # 6. Verify Userland O_DIRECT exFAT 1.00 Writer (raw_rec_exfat.h) on 128 KiB & 4 KiB cluster images
        ex_src = tmp / "exfat_harness.c"
        ex_exe = tmp / "exfat_harness"
        img_128k = tmp / "ssd_128k.exfat"
        img_4k = tmp / "stress_4k.exfat"
        ex_src.write_text(EXFAT_C_HARNESS, encoding="utf-8")
        _create_exfat_image(img_128k, 32 * 1024 * 1024, sec_shift=9, clu_shift=8)  # 32 MiB, 128 KiB clusters
        _create_exfat_image(img_4k, 8 * 1024 * 1024, sec_shift=9, clu_shift=3)     # 8 MiB, 4 KiB clusters

        _run_gcc(args.wsl_distro, ex_src, ex_exe, inc_dirs)
        ex_out = _run_exe_args(args.wsl_distro, ex_exe, [img_128k, img_4k, sraw])
        assert "EXFAT_HARNESS_OK" in ex_out, ex_out

        # 6a. Strict independent Microsoft exFAT 1.00 check on 128 KiB SSD image
        files_128k, dir_clus_128k = _verify_exfat_image(img_128k)
        assert dir_clus_128k == 1
        assert sorted(files_128k.keys()) == ["C0001.SRAW", "C0001.WAV", "C0002.SRAW", "C0003.SRAW", "C0003.WAV"], sorted(files_128k.keys())
        assert files_128k["C0001.SRAW"] == sraw.read_bytes(), "C0001.SRAW exFAT readback mismatch!"
        # Verify C0001.WAV partial 44-byte seek(0) overwrite preserved bytes 44..4095 (bext chunk) & PCM!
        wav_got = files_128k["C0001.WAV"]
        assert len(wav_got) == 4096 + 192000
        assert wav_got[0:12] == b"RIFF\x11\x22\x33\x44WAVE"
        assert wav_got[36:40] == b"bext"
        assert wav_got[332:356] == b"C0001_PRESERVED_BEXT_UID", "Partial seek(0) overwrite clobbered bytes 44..4095!"
        assert wav_got[4096:] == _fill_pattern_py(192000, 0xA0D10002)
        # Verify C0002.SRAW multi-cluster aligned + unaligned tail exact byte match
        c2_got = files_128k["C0002.SRAW"]
        assert len(c2_got) == 4 * 1024 * 1024 + 12345
        assert c2_got[: 4 * 1024 * 1024] == _fill_pattern_py(4 * 1024 * 1024, 0xC0002001)
        assert c2_got[4 * 1024 * 1024 :] == _fill_pattern_py(12345, 0xC0002002)
        # Verify C0003.SRAW QD=2 concurrent 2x4 MiB + unaligned tail + seek(0) 4096 B header patch!
        c3_got = files_128k["C0003.SRAW"]
        assert len(c3_got) == 8 * 1024 * 1024 + 7777
        assert c3_got[:4096] == _fill_pattern_py(4096, 0xC0003999)
        assert c3_got[4096 : 4 * 1024 * 1024] == _fill_pattern_py(4 * 1024 * 1024, 0xC0003001)[4096:]
        assert c3_got[4 * 1024 * 1024 : 8 * 1024 * 1024] == _fill_pattern_py(4 * 1024 * 1024, 0xC0003002)
        assert c3_got[8 * 1024 * 1024 :] == _fill_pattern_py(7777, 0xC0003003)
        # Verify C0003.WAV P0-3 exfat_truncate() + seek(0) header patch
        c3w_got = files_128k["C0003.WAV"]
        assert len(c3w_got) == 4096 + 192000
        assert c3w_got[:4096] == _fill_pattern_py(4096, 0xC0003888)
        assert c3w_got[4096:] == _fill_pattern_py(512 * 1024, 0xC0003777)[4096 : 4096 + 192000]
        # Also run decode_rdc_raw.inspect_sraw directly on exFAT-extracted C0001.SRAW
        ext_sraw = tmp / "extracted_C0001.SRAW"
        ext_sraw.write_bytes(files_128k["C0001.SRAW"])
        ext_info = dec.inspect_sraw(ext_sraw)
        assert ext_info["frames"] == 3 and ext_info["used_index"] is True

        # 6b. Strict independent exFAT 1.00 check on 4 KiB directory-extension & fragmentation stress image
        files_4k, dir_clus_4k = _verify_exfat_image(img_4k)
        assert dir_clus_4k >= 2, f"Expected /A7IV_RAW/ to extend to >=2 clusters, got {dir_clus_4k}"
        deleted_ids = {i - 4 for i in range(4, 48) if (i % 5) == 0}
        expected_ids = [i for i in range(58) if i not in deleted_ids]
        expected_names = sorted([f"F{i:02d}.BIN" for i in expected_ids] + ["FRAG_MULTI.BIN"])
        assert sorted(files_4k.keys()) == expected_names
        for i in expected_ids:
            assert files_4k[f"F{i:02d}.BIN"] == _fill_pattern_py(5000, 0x70000000 + i), f"Mismatch F{i:02d}.BIN"
        frag_got = files_4k["FRAG_MULTI.BIN"]
        assert len(frag_got) == 85000
        assert frag_got[:512] == _fill_pattern_py(512, 0x7F00F999)
        assert frag_got[512:] == _fill_pattern_py(120000, 0x7F00F001)[512:85000]

        # 7. Verify USB SSD 7-state FSM, CRC32 persistence, CC1/CC2 polarity, hotplug,
        #    Warm Suspend/Resume, Setup > USB 4-row layout & dynamic strings against real rawrec_store_ssd.c + rawrec_ui.c!
        mock_root = tmp / "ssd_mock"
        for sub in (
            "log", "mock", "proc/udm",
            "sys/devices/platform/soc/f1080000.usbs/f10c0000.usb/power",
            "sys/block/sda/sda1", "sys/block/sda/device", "sys/block/sda/queue",
            "sys/bus/usb/devices/2-1", "dev",
        ):
            (mock_root / sub).mkdir(parents=True, exist_ok=True)
        (mock_root / "proc/udm/fusb").write_text(
            "readouts:\n  vbus[USB_OTG_VBUS_PORT1] =0\n"
            "extcon drd=0(host=1)\nextcon typec orientation=0(flipped=1)\n"
            "extcon typec ss_operation=0(enable=1)\n",
            encoding="utf-8",
        )
        (mock_root / "mock/beets_cc").write_text("DISCONNECTED\n", encoding="utf-8")
        (mock_root / "sys/block/sda/size").write_text("98304\n", encoding="utf-8")
        (mock_root / "sys/block/sda/sda1/size").write_text("98304\n", encoding="utf-8")
        (mock_root / "sys/block/sda/device/vendor").write_text("WDC WDS5\n", encoding="utf-8")
        (mock_root / "sys/block/sda/device/model").write_text("00G2B0C-00PXH0  \n", encoding="utf-8")
        (mock_root / "sys/block/sda/queue/max_sectors_kb").write_text("120\n", encoding="utf-8")
        (mock_root / "sys/block/sda/queue/max_hw_sectors_kb").write_text("1024\n", encoding="utf-8")
        (mock_root / "sys/bus/usb/devices/2-1/idVendor").write_text("0bda\n", encoding="utf-8")
        (mock_root / "sys/bus/usb/devices/2-1/speed").write_text("10000\n", encoding="utf-8")
        (mock_root / "sys/bus/usb/devices/2-1/product").write_text("RTL9210 NVMe\n", encoding="utf-8")
        # Create a clean 48 MiB exFAT image as /dev/sda1 and dummy whole disk /dev/sda
        (mock_root / "dev/sda").write_bytes(bytes(512))
        _create_exfat_image(mock_root / "dev/sda1", 48 * 1024 * 1024, sec_shift=9, clu_shift=8)

        ssd_src = tmp / "ssd_fsm_harness.c"
        ssd_exe = tmp / "ssd_fsm_harness"
        ssd_src.write_text(
            r"""
#define _GNU_SOURCE
#include <assert.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#include "rawrec_abi.h"
#include "rawrec_store.h"

#define ALIGNED_IO_CHUNK (4U * 1024U * 1024U)
#define MAX_FRAME_BYTES  (20U * 1024U * 1024U - 4096U)
#define SRAW_FRAME_HDR_BYTES 64U
#define RAW_RESTR_ENABLED  4230U
#define RAW_RESTR_DISABLED 4234U

typedef struct __attribute__((packed)) {
    int16_t tz_offset_min; uint16_t year; uint8_t month, day, hour, minute, second, pad9; uint16_t msec;
} sony_localtime_t;
typedef int (*fsys_open_fn)(const char *, uint64_t *, int);
typedef int (*fsys_write_fn)(uint64_t, const void *, uint32_t);
typedef int (*fsys_seek_fn)(uint64_t, int64_t, int32_t, uint64_t *);
typedef int (*fsys_close_fn)(uint64_t);
typedef int (*fsys_remove_fn)(const char *);
typedef int (*mpr_get_ltm_fn)(sony_localtime_t *);

typedef struct {
    fsys_open_fn open_fn; fsys_write_fn write_fn; fsys_seek_fn seek_fn;
    fsys_close_fn close_fn; fsys_remove_fn remove_fn; mpr_get_ltm_fn get_ltm;
} api_t;

static api_t g_api;
static uintptr_t g_appfw_base = 0;
static int g_bridge_attached = 0;
static uint64_t (*g_row_objs_ptr)[16] = NULL;
static volatile int g_raw_mode = 0, g_raw6_ok = 0, g_raw16_ok = 0;
static volatile int g_rec_active = 0, g_storage_busy = 0, g_stop_req = 0;
static volatile int g_btn_start_req = 0, g_bench_req = 0;
static volatile int g_power_off_active = 0, g_core_shutdown = 0;
static volatile int g_ui_rec_show = 0, g_ui_ssd_missing = 0;
static volatile uint32_t g_ui_rec_sec = 0, g_ui_frame_dim = 0;
static volatile uint64_t g_ui_rec_start_ns = 0;
static volatile int g_swallow_movie_up = 0, g_swallow_menu_up = 0, g_swallow_pb_up = 0;
static volatile uint32_t g_key_calls = 0, g_key_hist_idx = 0;
static volatile uint32_t g_key_hist_phy[4], g_key_hist_w1[4], g_key_hist_st[4];
static uint32_t g_cached_mode_key = 0x5002U, g_cached_cap_bytes = 0U;
static double g_cached_need6_mbs = 0.0, g_cached_need16_mbs = 0.0, g_cached_target_fps = 50.0;
static pthread_mutex_t g_ctl_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_ctl_cv;
static int g_ctl_cv_init = 0;
static void rawrec_watcher_wake_locked(void) {
    if (g_ctl_cv_init) pthread_cond_broadcast(&g_ctl_cv);
}
static pthread_mutex_t g_menu_mu = PTHREAD_MUTEX_INITIALIZER;
static int g_kick_cnt = 0;
static char g_last_status[512];

static void write_status(const char *fmt, ...) {
    va_list ap; va_start(ap, fmt); vsnprintf(g_last_status, sizeof(g_last_status), fmt, ap); va_end(ap);
}
static void rawrec_kick_ui(void);
static double compute_strict_target_fps(void) { return 50.0; }
static uint32_t read_active_ext_sel(void) { return 2U; }
static int is_ext_mode_raw_blocked(uint32_t s) { return (s == 1U || s == 3U); }
static int resolve_mode_geom(uint32_t mk, uint32_t *w, uint32_t *h, uint32_t *aw, uint32_t *ah) {
    (void)mk; *w = 3520U; *h = 2336U; *aw = 3504U; *ah = 2336U;
    return 1;
}

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}
static double now_sec(void) { return (double)now_ns() * 1e-9; }
static uint32_t get_u32_le(const unsigned char *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint64_t parse_u64(const char *s, int base) {
    if (!s) return 0ULL;
    while (*s == ' ' || *s == '\t') ++s;
    if (base == 0) {
        if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) { base = 16; s += 2; }
        else base = 10;
    } else if (base == 16 && s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        s += 2;
    }
    uint64_t v = 0ULL;
    for (; *s; ++s) {
        int d = -1;
        if (*s >= '0' && *s <= '9') d = *s - '0';
        else if (*s >= 'a' && *s <= 'f') d = 10 + (*s - 'a');
        else if (*s >= 'A' && *s <= 'F') d = 10 + (*s - 'A');
        if (d < 0 || d >= base) break;
        v = v * (uint64_t)base + (uint64_t)d;
    }
    return v;
}
static void *alloc_aligned_4k(size_t sz) {
    void *p = NULL;
    return (posix_memalign(&p, 4096U, sz) == 0) ? p : NULL;
}

#include "rawrec_store_ssd.c"
#include "rawrec_ui.c"

static void set_mock_file(const char *root, const char *rel, const char *txt) {
    char p[512]; snprintf(p, sizeof(p), "%s%s", root, rel);
    int fd = open(p, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    assert(fd >= 0);
    assert(write(fd, txt, strlen(txt)) == (ssize_t)strlen(txt));
    close(fd);
}
static void get_mock_file(const char *root, const char *rel, char *out, size_t sz) {
    char p[512]; snprintf(p, sizeof(p), "%s%s", root, rel);
    int fd = open(p, O_RDONLY);
    assert(fd >= 0);
    ssize_t n = read(fd, out, sz - 1U);
    close(fd);
    assert(n >= 0);
    out[n] = '\0';
}

int main(int argc, char **argv) {
    assert(argc == 2);
    const char *root = argv[1];
    g_ssd_mock_root = root;
    (void)g_kick_cnt;
    (void)rawrec_on_rec_state; (void)rawrec_on_rec_dot; (void)rawrec_on_rec_time;
    (void)rawrec_on_rec_frame_lcd; (void)rawrec_on_rec_frame_evf;
    (void)rawrec_on_key_event; (void)raw_menu_available; (void)raw_menu_get;
    (void)raw_menu_stage; (void)raw_menu_confirm; (void)raw_menu_screen_749;
    (void)rawrec_on_set_str; (void)rawrec_has_ui_updater;
    (void)ssd_handle_host_cmd; (void)store_poll_interval_ns;
    (void)store_prepare_button_rec; (void)store_finish_button_rec;
    (void)store_build_next_clip_path; (void)store_enter_rec; (void)store_exit_rec;
    (void)store_async_write_supported; (void)store_plan_direct_write;
    (void)store_exec_direct_plan; (void)store_truncate_file; (void)store_ensure_dir;
    (void)store_mark_io_aborted;

    /* 1. SCSI display-name seam & truncation tests */
    char nm[32];
    ssd_format_short_name("WDC WDS5", "00G2B0C-00PXH0  ", "", nm, sizeof(nm));
    assert(strcmp(nm, "WDC WDS500G2B0C-00PXH0") == 0);
    ssd_format_short_name("Samsung ", "PSSD T7", "", nm, sizeof(nm));
    assert(strcmp(nm, "Samsung PSSD T7") == 0);
    ssd_format_short_name("VERY_LONG_VENDOR", "SUPER_LONG_SSD_MODEL_1234", "", nm, sizeof(nm));
    assert(strlen(nm) == 24U && strcmp(nm + 21, "...") == 0);
    ssd_format_short_name("", "", "RTL9210 NVMe", nm, sizeof(nm));
    assert(strcmp(nm, "RTL9210 NVMe") == 0);
    ssd_format_short_name("", "", "", nm, sizeof(nm));
    assert(strcmp(nm, "USB-C SSD") == 0);

    /* 2. Persistence CRC32: missing -> 0, save 1 -> 1, corrupt byte -> 0 */
    int en = -1;
    assert(ssd_cfg_load(&en) < 0 && en == 0);
    assert(ssd_cfg_save(1) == 0);
    assert(ssd_cfg_load(&en) == 0 && en == 1);
    {
        char cp[512]; snprintf(cp, sizeof(cp), "%s/log/rawrec_ssd.bin", root);
        int fd = open(cp, O_RDWR); assert(fd >= 0);
        uint8_t b = 0; assert(pread(fd, &b, 1, 8) == 1);
        b ^= 0xFFU; assert(pwrite(fd, &b, 1, 8) == 1);
        close(fd);
    }
    assert(ssd_cfg_load(&en) < 0 && en == 0);
    {
        char cp[512]; snprintf(cp, sizeof(cp), "%s/log/rawrec_ssd.bin", root);
        unlink(cp);
    }

    /* 3. Cold boot default OFF + Option A1 interlock (RAW Rec greyed out & forced OFF while SSD External Rec is OFF) */
    g_raw_mode = 1;
    store_init_state();
    assert(g_raw_mode == 0);
    assert(ssd_en_menu_get() == 0U && ssd_ro_menu_restr() == 1U && ssd_bench_menu_restr() == 1U);
    assert(raw_menu_restr() == 1U);
    update_menu_row_gates();
    assert(g_raw6_ok == 0 && g_raw_mode == 0);
    raw_menu_confirm(5601U); /* rejected while SSD External Rec is OFF */
    assert(g_raw_mode == 0);
    store_poll_idle();
    raw_store_status_t st;
    store_get_status(&st);
    assert(st.ssd_enabled == 0 && st.ssd_state == SSD_ST_OFF && st.ready == 0);
    const char *s = NULL; char dbuf[48];
    rawrec_format_ssd_str(6U, 1, 0, dbuf, sizeof(dbuf), &s); assert(strcmp(s, "-") == 0);
    rawrec_format_ssd_str(7U, 1, 0, dbuf, sizeof(dbuf), &s); assert(strcmp(s, "-") == 0);
    rawrec_format_ssd_str(8U, 1, 0, dbuf, sizeof(dbuf), &s); assert(strcmp(s, "-") == 0);

    /* 4. Enable SSD External Rec via menu -> Beets DRP/Host (role=2), WAITING, persisted;
     *    RAW Rec immediately un-greys even before SSD is attached so user can pre-arm and see NO SSD! */
    ssd_en_menu_confirm(RAWREC_SSD_ITEM_EN_ON);
    assert(ssd_en_menu_get() == 1U && ssd_ro_menu_restr() == 0U && raw_menu_restr() == 0U);
    raw_menu_confirm(5601U);
    assert(g_raw_mode == 1);
    store_poll_idle();
    char rbuf[64];
    get_mock_file(root, "/mock/buspwr_role", rbuf, sizeof(rbuf));
    assert(strncmp(rbuf, "2", 1) == 0);
    store_get_status(&st);
    assert(st.ssd_enabled == 1 && st.ssd_state == SSD_ST_WAITING);
    assert(ssd_cfg_load(&en) == 0 && en == 1);
    rawrec_format_ssd_str(6U, 0, 0, dbuf, sizeof(dbuf), &s); assert(strcmp(s, "Not Connected") == 0);
    rawrec_format_ssd_str(8U, 0, 0, dbuf, sizeof(dbuf), &s); assert(strcmp(s, "Not Connected") == 0);

    /* 5. Attach SSD on CC1 (10 Gbps, exFAT) -> portMonitor=3, orientation=1, dwc3=on, drd=1, READY */
    set_mock_file(root, "/mock/beets_cc", "CC1\n");
    set_mock_file(root, "/proc/udm/fusb",
                  "readouts:\n  vbus[USB_OTG_VBUS_PORT1] =1\n"
                  "extcon drd=0(host=1)\nextcon typec orientation=0(flipped=1)\n"
                  "extcon typec ss_operation=1(enable=1)\n");
    store_poll_idle();
    store_get_status(&st);
    assert(st.ssd_state == SSD_ST_READY && st.ready == 1 && st.can_write_files == 1);
    assert(st.cc_lane == 1U && st.usb_speed_mbps == 10000);
    assert(strcmp(st.display_name, "WDC WDS500G2B0C-00PXH0") == 0);
    assert(st.max_sectors_kb == 1024U);
    get_mock_file(root, "/proc/udm/usb_portMonitor", rbuf, sizeof(rbuf)); assert(strncmp(rbuf, "3", 1) == 0);
    ssd_fusb_info_t fi; assert(ssd_read_fusb(&fi) == 0 && fi.orientation == 1 && fi.drd_host == 1);
    get_mock_file(root, "/sys/devices/platform/soc/f1080000.usbs/f10c0000.usb/power/control", rbuf, sizeof(rbuf));
    assert(strncmp(rbuf, "on", 2) == 0);
    assert(ssd_bench_menu_restr() == 0U);
    rawrec_format_ssd_str(6U, 0, 0, dbuf, sizeof(dbuf), &s); assert(strcmp(s, "WDC WDS500G2B0C-00PXH0") == 0);
    rawrec_format_ssd_str(7U, 0, 0, dbuf, sizeof(dbuf), &s); assert(strcmp(s, "10 Gbps") == 0);
    rawrec_format_ssd_str(8U, 0, 0, dbuf, sizeof(dbuf), &s); assert(strcmp(s, "Not Tested") == 0);

    /* 5b. 10 Gbps dynamic speed gate (PCIe Gen3 2.89 GB/s removes Gen1 590 MB/s cap):
     *     Untested 10 Gbps allows up to 950 MB/s (3.2K 100p / 4K S35 / 3.5K OG S35 / 4K OG S35 / 5.8K 1.2x 50p),
     *     while still rejecting >950 MB/s and >20 MiB DMM frames; once benched, clamps to speed_mbs * 0.98. */
    {
        int o6 = 0, o16 = 0;
        store_compute_menu_gates(573.4, 1146.9, 5734400U, 11468800U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 1 && o16 == 0); /* 3.2K 100p */
        store_compute_menu_gates(727.4, 1454.9, 14548608U, 29097216U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 1 && o16 == 0); /* 3.5K OG S35 50p */
        store_compute_menu_gates(841.5, 1683.0, 16830400U, 33660800U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 1 && o16 == 0); /* 4K OG S35 50p */
        store_compute_menu_gates(933.1, 1866.2, 18662400U, 37324800U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 1 && o16 == 0); /* 5.8K 1.2x 50p */
        store_compute_menu_gates(960.0, 1920.0, 18662400U, 37324800U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 0 && o16 == 0); /* > 950 MB/s bus cap */
        store_compute_menu_gates(697.0, 1394.0, 27878400U, 55756800U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 0 && o16 == 0); /* 7K FF exceeds 20 MiB DMM unit */

        /* Benchmarked at 620.0 MB/s -> 607.6 MB/s usable (0.98): allows 3.2K 100p (573.4), blocks 4K S35 50p (613.9) */
        __atomic_store_n(&g_ssd_ui_speed_x100, 62000U, __ATOMIC_RELAXED);
        store_compute_menu_gates(573.4, 1146.9, 5734400U, 11468800U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 1 && o16 == 0);
        store_compute_menu_gates(613.9, 1227.8, 12278016U, 24556032U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 0 && o16 == 0);

        /* Benchmarked at 580.0 MB/s -> 568.4 MB/s usable (0.98): allows 3.5K OG 60p (493.4), blocks 3.2K 100p (573.4) */
        __atomic_store_n(&g_ssd_ui_speed_x100, 58000U, __ATOMIC_RELAXED);
        store_compute_menu_gates(493.4, 986.8, 8222720U, 16445440U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 1 && o16 == 0);
        store_compute_menu_gates(573.4, 1146.9, 5734400U, 11468800U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 0 && o16 == 0);

        /* Benchmarked above 10 Gbps ceiling (1100 MB/s -> 1078 MB/s) still clamps at 950 MB/s */
        __atomic_store_n(&g_ssd_ui_speed_x100, 110000U, __ATOMIC_RELAXED);
        store_compute_menu_gates(933.1, 1866.2, 18662400U, 37324800U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 1 && o16 == 0);
        store_compute_menu_gates(960.0, 1920.0, 18662400U, 37324800U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 0 && o16 == 0);
        __atomic_store_n(&g_ssd_ui_speed_x100, 0U, __ATOMIC_RELAXED);
    }

    /* 6. Run async speed test confirm + execute real 16 MiB exFAT write bench -> displays "XXX MB/s" */
    /* Verify BOT (default mock) keeps store_async_write_supported() == 0 */
    store_get_status(&st);
    assert(st.is_uasp == 0 && store_async_write_supported() == 0);
    ssd_bench_menu_confirm(RAWREC_SSD_ITEM_BENCH_GO);
    assert(g_bench_req == 1 && ssd_bench_menu_restr() == 1U);
    rawrec_format_ssd_str(8U, 0, 0, dbuf, sizeof(dbuf), &s); assert(strcmp(s, "Testing...") == 0);
    g_bench_req = 0;
    store_handle_bench("auto", 16);
    store_get_status(&st);
    assert(st.ssd_state == SSD_ST_READY && st.speed_mbs > 0.0 && st.bench_failed == 0);
    rawrec_format_ssd_str(8U, 0, 0, dbuf, sizeof(dbuf), &s); assert(strstr(s, " MB/s") != NULL);

    /* 6b. Phase 3a UASP detection: driver=uas + queue_depth=30 -> is_uasp=1, timeout=10, qd2 enabled + bench */
    set_mock_file(root, "/sys/block/sda/device/driver", "../../../../../../../../../bus/usb/drivers/uas\n");
    set_mock_file(root, "/sys/block/sda/device/queue_depth", "30\n");
    set_mock_file(root, "/sys/block/sda/device/timeout", "30\n");
    store_get_status_ex(&st, 1);
    assert(st.is_uasp == 1 && st.queue_depth == 30U && store_async_write_supported() == 1);
    get_mock_file(root, "/sys/block/sda/device/timeout", rbuf, sizeof(rbuf));
    assert(strncmp(rbuf, "10", 2) == 0);
    store_handle_bench("auto", 16);
    store_get_status(&st);
    assert(st.ssd_state == SSD_ST_READY && st.speed_mbs > 0.0 && st.bench_failed == 0);
    set_mock_file(root, "/sys/block/sda/device/driver", "../../../../../../../../../bus/usb/drivers/usb-storage\n");
    set_mock_file(root, "/sys/block/sda/device/queue_depth", "1\n");
    store_get_status_ex(&st, 1);
    assert(st.is_uasp == 0 && st.queue_depth == 1U && store_async_write_supported() == 0);

    /* 7. Refuse disable while recording is active */
    g_rec_active = 1;
    assert(ssd_en_menu_restr() == 1U);
    assert(store_request_ssd_enabled(0) == -EBUSY);
    g_rec_active = 0;

    /* 8. Hot-unplug -> teardown xHCI, return to WAITING, clear speed_mbs */
    set_mock_file(root, "/proc/udm/fusb",
                  "readouts:\n  vbus[USB_OTG_VBUS_PORT1] =0\n"
                  "extcon drd=1(host=1)\nextcon typec orientation=1(flipped=1)\n"
                  "extcon typec ss_operation=0(enable=1)\n");
    store_poll_idle();
    store_get_status(&st);
    assert(st.ssd_state == SSD_ST_WAITING && st.ready == 0 && st.speed_mbs < 0.0);
    assert(ssd_read_fusb(&fi) == 0 && fi.drd_host == 0 && fi.orientation == 0);
    get_mock_file(root, "/sys/devices/platform/soc/f1080000.usbs/f10c0000.usb/power/control", rbuf, sizeof(rbuf));
    assert(strncmp(rbuf, "auto", 4) == 0);

    /* 9. Re-attach on CC2 (5 Gbps) -> portMonitor=4, orientation=0, READY "5 Gbps" */
    set_mock_file(root, "/mock/beets_cc", "CC2\n");
    set_mock_file(root, "/sys/bus/usb/devices/2-1/speed", "5000\n");
    set_mock_file(root, "/proc/udm/fusb",
                  "readouts:\n  vbus[USB_OTG_VBUS_PORT1] =1\n"
                  "extcon drd=0(host=1)\nextcon typec orientation=1(flipped=1)\n"
                  "extcon typec ss_operation=1(enable=1)\n");
    store_poll_idle();
    store_get_status(&st);
    assert(st.ssd_state == SSD_ST_READY && st.cc_lane == 2U && st.usb_speed_mbps == 5000);
    get_mock_file(root, "/proc/udm/usb_portMonitor", rbuf, sizeof(rbuf)); assert(strncmp(rbuf, "4", 1) == 0);
    assert(ssd_read_fusb(&fi) == 0 && fi.orientation == 0 && fi.drd_host == 1);
    rawrec_format_ssd_str(7U, 0, 0, dbuf, sizeof(dbuf), &s); assert(strcmp(s, "5 Gbps") == 0);
    {
        int o6 = 0, o16 = 0;
        store_compute_menu_gates(156.5, 313.1, 3130560U, 6261120U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 1 && o16 == 1);
        store_compute_menu_gates(411.1, 822.3, 8222720U, 16445440U, MAX_FRAME_BYTES, &o6, &o16);
        assert(o6 == 0 && o16 == 0); /* 5 Gbps remains capped at 350 MB/s */
    }

    /* 10. Warm Suspend & Resume (CLOCK_BOOTTIME jump > 800 ms) */
    g_power_off_active = 1;
    store_on_suspend();
    store_get_status(&st);
    assert(st.ssd_enabled == 1 && st.ssd_state == SSD_ST_SUSPENDED);
    get_mock_file(root, "/mock/buspwr_role", rbuf, sizeof(rbuf)); assert(strncmp(rbuf, "1", 1) == 0);
    store_poll_idle();
    store_get_status(&st);
    assert(st.ssd_state == SSD_ST_SUSPENDED);
    g_ssd_mock_boot_extra_ms += 2000ULL;
    store_poll_idle();
    store_get_status(&st);
    assert(st.ssd_state == SSD_ST_WAITING && g_power_off_active == 0);
    get_mock_file(root, "/mock/buspwr_role", rbuf, sizeof(rbuf)); assert(strncmp(rbuf, "2", 1) == 0);

    /* 11. Disable SSD External Rec -> Sink (role=1), OFF, persisted=0, RAW Rec auto-resets to 0 & greyed out! */
    assert(g_raw_mode == 1);
    ssd_en_menu_confirm(RAWREC_SSD_ITEM_EN_OFF);
    assert(g_raw_mode == 0 && raw_menu_restr() == 1U);
    store_poll_idle();
    store_get_status(&st);
    assert(st.ssd_enabled == 0 && st.ssd_state == SSD_ST_OFF);
    /* P2-6: fully OFF state MUST return UINT64_MAX so watcher poll() sleeps with -1 (0 Hz wakeup) */
    assert(store_poll_interval_ns() == UINT64_MAX);
    get_mock_file(root, "/mock/buspwr_role", rbuf, sizeof(rbuf)); assert(strncmp(rbuf, "1", 1) == 0);
    assert(ssd_cfg_load(&en) == 0 && en == 0);

    /* 12. Back-screen layout injection: Still mode (Setup>USB 4 rows ONLY) vs Movie mode (RAW Rec + Setup>USB) */
    static uint32_t lay[8100];
    memset(lay, 0, sizeof(lay));
    lay[1] = 2U; /* 2 tabs: Shooting (type=2) + Setup (type=7) */
    lay[8074] = 2U;
    lay[8075] = 7U;
    uint32_t *t0 = lay + 2U;
    t0[0] = 1U; /* 1 group */
    uint32_t *g0 = t0 + 1U;
    g0[1] = 0U; g0[2] = 2U; g0[3] = 34U; g0[5] = 1567U;
    uint32_t *t1 = lay + 2U + 1009U;
    t1[0] = 1U;
    uint32_t *g1 = t1 + 1U;
    g1[1] = 0x3DU; g1[2] = 3U; g1[3] = 1094U; g1[5] = 1101U; g1[7] = 1102U;

    /* Still mode (g_appfw_base == 0 -> is_movie_menu_mode() == 0): injects ONLY 4 USB rows (3+4=7 -> 1 page!) */
    rawrec_on_layout(lay);
    assert(g0[2] == 2U); /* RAW Rec NOT injected in Still mode */
    assert(g1[2] == 7U);
    assert(g1[9] == 1569U && g1[11] == 1570U && g1[13] == 1571U && g1[15] == 1572U);
    assert(g1[4] == 2U && g1[16] == 2U); /* all 7 USB rows fit on ONE single page! */
    /* Idempotent second call */
    rawrec_on_layout(lay);
    assert(g1[2] == 7U);

    printf("SSD_FSM_HARNESS_OK\n");
    return 0;
}
""",
            encoding="utf-8",
        )
        _run_gcc(args.wsl_distro, ssd_src, ssd_exe, inc_dirs)
        ssd_out = _run_exe_args(args.wsl_distro, ssd_exe, [mock_root])
        assert "SSD_FSM_HARNESS_OK" in ssd_out, ssd_out

        # 7b. Regression guard: a7iv_sony_menu.h row sanitizer MUST clear +0x72 XAVC HS 4K dialog ID (0x000B -> 0x0055)
        #     and monolithic librawrec.so MUST have zero hot-reload supervisor thread (no rawrec_shell.c).
        sony_menu_h = (ROOT / "tools/firmware/plugin_loader/include/a7iv_sony_menu.h").read_text(encoding="utf-8")
        assert "0x00550029U" in sony_menu_h and "r[28] = A7IV_SONY_ROW_SAFE_R28;" in sony_menu_h, (
            "Missing +0x72 dialog-clear regression guard in a7iv_sony_menu.h!"
        )
        rawrec_core_text = (RAW_REC_SRC / "rawrec_core.c").read_text(encoding="utf-8")
        assert "a7iv_menu_init_row_clean(" in rawrec_core_text, "rawrec_core.c must use a7iv_menu_init_row_clean()"
        assert "a7iv_plugin_init(" in rawrec_core_text, "rawrec_core.c must export a7iv_plugin_init()"

        # 8. P1-5: Real rawrec_cp_ctrl.c + rawrec_ui.c mode geometry, ext_sel=0..7, s35_og_val, 100p FPS & fail-closed gate
        p15_src = Path(td) / "p15_geom_gate_harness.c"
        p15_exe = Path(td) / "p15_geom_gate_harness"
        p15_src.write_text(
            r"""
#define _GNU_SOURCE
#pragma GCC diagnostic ignored "-Wunused-function"
#include <assert.h>
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "rawrec_abi.h"
#include "rawrec_store.h"

#define RAWREC_ENABLE_INTERNAL_MEDIA 0
#define RAWREC_ENABLE_RAW16 0
#define SRAW_FRAME_HDR_BYTES 64U
#define MAX_FRAME_BYTES (20U * 1024U * 1024U - 4096U)
#define AP_DMM_PHYS_MIN 0x40000000ULL
#define AP_DMM_PHYS_MAX 0xC0000000ULL
#define RAW_RESTR_ENABLED  4230U
#define RAW_RESTR_DISABLED 4234U

typedef int (*sen_dma_transfer_fn)(int, uint64_t, uint64_t, uint32_t);
typedef uint64_t (*dmm_alloc_fn)(uint32_t, uint32_t *);
typedef int (*dmm_free_fn)(uint32_t);
typedef struct {
    int sencore_ok;
    sen_dma_transfer_fn dma_transfer;
    dmm_alloc_fn dmm_alloc;
    dmm_free_fn dmm_free;
} api_t;

static api_t g_api = { 0, NULL, NULL, NULL };
static uintptr_t g_appfw_base = 0;
static int g_bridge_attached = 0;
static uint64_t (*g_row_objs_ptr)[16] = NULL;
static volatile int g_raw_mode = 0, g_raw6_ok = 0, g_raw16_ok = 0;
static volatile int g_rec_active = 0, g_storage_busy = 0, g_stop_req = 0;
static volatile int g_btn_start_req = 0, g_bench_req = 0;
static volatile int g_power_off_active = 0, g_core_shutdown = 0;
static volatile int g_ssd_ui_enabled = 1, g_ssd_ui_ready = 1, g_ssd_ui_bench_pending = 0;
static volatile int g_ssd_ui_usb_mbps = 10000;
static volatile uint32_t g_ssd_ui_speed_x100 = 0U;
static volatile int g_ui_rec_show = 0, g_ui_ssd_missing = 0;
static volatile uint32_t g_ui_rec_sec = 0, g_ui_frame_dim = 0;
static volatile uint64_t g_ui_rec_start_ns = 0;
static volatile int g_swallow_movie_up = 0, g_swallow_menu_up = 0, g_swallow_pb_up = 0;
static volatile uint32_t g_key_calls = 0, g_key_hist_idx = 0;
static volatile uint32_t g_key_hist_phy[4], g_key_hist_w1[4], g_key_hist_st[4];
static uint32_t g_cached_mode_key = 0x5002U, g_cached_cap_bytes = 0U;
static double g_cached_need6_mbs = 0.0, g_cached_need16_mbs = 0.0, g_cached_target_fps = 50.0;
static char g_last_warn[64];
static pthread_mutex_t g_ctl_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t g_menu_mu = PTHREAD_MUTEX_INITIALIZER;

static void rawrec_watcher_wake_locked(void) {}
static void write_status(const char *fmt, ...) { (void)fmt; }
static void rawrec_kick_ui(void);
static void led_flash_error(int n) { (void)n; }
static void resolve_apis(void) {}
static int is_movie_liveview(void);
static int store_prepare_button_rec(char *d, int *s, char e[48]) { (void)d; (void)s; (void)e; return -1; }
static void store_finish_button_rec(void) {}
static void store_build_next_clip_path(char d, int s, char *p, int *is_sd) {
    (void)d; (void)s; if (p) p[0] = '\0'; if (is_sd) *is_sd = 0;
}
static void upm_sleep_inhibit_begin(void) {}
static void upm_sleep_inhibit_end(void) {}
static void pcie_link_boost_begin(uint32_t target_gen) { (void)target_gen; }
static void pcie_link_boost_end(void) {}
static int handle_rec(char d, int is_sd, uint32_t s1, uint32_t s0, uint32_t s2, uint32_t fb,
                      uint32_t mk, uint32_t w, uint32_t h, uint32_t aw, uint32_t ah,
                      const char *cp, uint32_t af) {
    (void)d;(void)is_sd;(void)s1;(void)s0;(void)s2;(void)fb;(void)mk;(void)w;(void)h;(void)aw;(void)ah;(void)cp;(void)af;
    return 0;
}
static void store_get_status(raw_store_status_t *st) { if (st) { memset(st, 0, sizeof(*st)); st->speed_mbs = 560.0; } }
static void store_get_ssd_ui_snap(raw_ssd_ui_snap_t *s) { if (s) memset(s, 0, sizeof(*s)); }
static int store_request_ssd_enabled(int en) { (void)en; return 0; }
/* Simulate a benchmark-clamped 510 MB/s SSD to verify UI menu gating for high-bitrate modes. */
static void store_compute_menu_gates(double n6, double n16, uint32_t r6, uint32_t r16, uint32_t cap, int *o6, int *o16) {
    *o6  = (r6  <= cap && n6  <= 510.0) ? 1 : 0;
    *o16 = (r16 <= cap && n16 <= 510.0) ? 1 : 0;
}
static uint32_t get_u32_le(const unsigned char *p) { return (uint32_t)p[0] | ((uint32_t)p[1]<<8) | ((uint32_t)p[2]<<16) | ((uint32_t)p[3]<<24); }
static uint64_t get_u64_le(const unsigned char *p) { return (uint64_t)get_u32_le(p) | ((uint64_t)get_u32_le(p+4)<<32); }
static void do_capture(uint64_t a, uint64_t b, uint32_t c, uint32_t d, uint32_t e, uint32_t f, uint32_t g, uint32_t h, uint32_t i, char j, int k, double l, uint32_t m, uint32_t n) {
    (void)a;(void)b;(void)c;(void)d;(void)e;(void)f;(void)g;(void)h;(void)i;(void)j;(void)k;(void)l;(void)m;(void)n;
}
static uint64_t now_ns(void) { return 0ULL; }
static const char *ssd_state_name(int s) { (void)s; return "READY"; }

#include "rawrec_cp_ctrl.c"
#include "rawrec_ui.c"

static void set_u32(uint8_t *base, uint32_t off, uint32_t val) {
    *(volatile uint32_t *)(base + off) = val;
}

int main(void) {
    uint8_t *fake_base = mmap(NULL, 0x09000000U, PROT_READ | PROT_WRITE,
                              MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(fake_base != MAP_FAILED);
    g_appfw_base = (uintptr_t)fake_base;

    /* 1. Direct resolve_mode_geom checks for true CP Port-7 RDC geometry & unknown fail-closed */
    uint32_t w, h, aw, ah;
    assert(resolve_mode_geom(0x5002U, &w, &h, &aw, &ah) == 1 && w == 3520U && h == 2344U && aw == 3504U && ah == 2336U);
    assert(resolve_mode_geom(0x0821U, &w, &h, &aw, &ah) == 1 && w == 4736U && h == 2644U && aw == 4672U && ah == 2628U);
    assert(resolve_mode_geom(0x0822U, &w, &h, &aw, &ah) == 1 && w == 5056U && h == 3366U && aw == 5024U && ah == 3350U);
    assert(resolve_mode_geom(0x0823U, &w, &h, &aw, &ah) == 1 && w == 4736U && h == 3130U && aw == 4672U && ah == 3114U);
    assert(resolve_mode_geom(0x0882U, &w, &h, &aw, &ah) == 1 && w == 5824U && h == 3256U && aw == 5760U && ah == 3240U);
    assert(resolve_mode_geom(0x5220U, &w, &h, &aw, &ah) == 1 && w == 3264U && h == 1824U && aw == 3200U && ah == 1792U);
    assert(resolve_mode_geom(0xDEADU, &w, &h, &aw, &ah) == 0 && w == 0U && h == 0U);
    assert(resolve_mode_geom(0x0000U, &w, &h, &aw, &ah) == 0);

    /* 2. Sweep ext_sel = 0..7 + s35_og_val in PAL (vid_std=1, fmt=6, hs_rate=1) */
    set_u32(fake_base, 0x8003548U, 1U); /* PAL */
    set_u32(fake_base, 0x7FEAED0U, 6U); /* XAVC HS 4K */
    set_u32(fake_base, 0x7FEAF48U, 1U); /* 50p */
    set_u32(fake_base, 0x7FEAF98U, 1U); /* HD 50p */

    /* sel=2 + s35_og_val=0 -> 3.5K OG FF (0x5002 @ 50p = 411.1 MB/s <= 510 -> ALLOWED) */
    set_u32(fake_base, 0x8F60008U, 2U);
    set_u32(fake_base, 0x8F60004U, 0U);
    assert(read_active_ext_sel() == 2U);
    assert(fabs(compute_strict_target_fps() - 50.0) < 1e-6);
    assert(resolve_effective_mode_key(50.0, 0x5002U) == 0x5002U);
    update_menu_row_gates();
    assert(g_raw6_ok == 1);

    /* sel=2 + s35_og_val=1 -> 3.5K OG S35 (0x0823 @ 50p = 727.4 MB/s > 510 -> BLOCKED!) */
    set_u32(fake_base, 0x8F60004U, 1U);
    assert(resolve_effective_mode_key(50.0, 0x5002U) == 0x0823U);
    update_menu_row_gates();
    assert(g_cached_need6_mbs > 720.0 && g_raw6_ok == 0);

    /* sel=6 -> 4K OG S35 (0x0822 @ 50p = 841.5 MB/s > 510 -> BLOCKED!) */
    set_u32(fake_base, 0x8F60008U, 6U);
    set_u32(fake_base, 0x8F60004U, 0U);
    assert(read_active_ext_sel() == 6U);
    assert(fabs(compute_strict_target_fps() - 50.0) < 1e-6);
    assert(resolve_effective_mode_key(50.0, 0x5002U) == 0x0822U);
    update_menu_row_gates();
    assert(g_cached_need6_mbs > 840.0 && g_raw6_ok == 0);

    /* sel=7 -> 3.2K 100p (0x5220 @ 100p = 573.4 MB/s > 510 -> BLOCKED!) */
    set_u32(fake_base, 0x8F60008U, 7U);
    assert(read_active_ext_sel() == 7U);
    assert(fabs(compute_strict_target_fps() - 100.0) < 1e-6);
    assert(resolve_effective_mode_key(100.0, 0x5002U) == 0x5220U);
    update_menu_row_gates();
    assert(g_cached_need6_mbs > 570.0 && g_raw6_ok == 0);

    /* Unknown mode_key with no ext_sel and unknown fmt -> fail-closed blocked! */
    set_u32(fake_base, 0x8F60008U, 0U);
    set_u32(fake_base, 0x7FEAED0U, 99U);
    g_cached_mode_key = 0xBEEFU;
    update_menu_row_gates();
    assert(g_raw6_ok == 0 && g_raw16_ok == 0);

    printf("P15_GEOM_GATE_HARNESS_OK\n");
    return 0;
}
""",
            encoding="utf-8",
        )
        _run_gcc(args.wsl_distro, p15_src, p15_exe, inc_dirs)
        p15_out = _run_exe_args(args.wsl_distro, p15_exe, [])
        assert "P15_GEOM_GATE_HARNESS_OK" in p15_out, p15_out

        # 9. PCIe link speed auto-switch: /proc parser, live 3.2K 100p arbitration,
        #    OSAL validation, FIFO-safe timeout/abort restore & idempotent shutdown guards
        pcie_src = tmp / "pcie_switch_harness.c"
        pcie_exe = tmp / "pcie_switch_harness"
        pcie_proc = tmp / "mock_pcie_link_speed"
        pcie_proc.write_text("1\n", encoding="utf-8")
        pcie_src.write_text(
            r"""
#define _GNU_SOURCE
#pragma GCC diagnostic ignored "-Wunused-function"
#include <assert.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#define STATUS_PATH "/tmp/raw_rec_pcie_test_status"
#define STATUS_TMP  "/tmp/raw_rec_pcie_test_status.tmp"

typedef int (*osal_valloc_msg_wait_fn)(uint32_t dst_id, void **out_msg, uint32_t size, uint32_t flag);
typedef int (*osal_set_msg_src_fn)(void *msg, uint32_t src_id);
typedef int (*osal_snd_msg_fn)(uint32_t dst_id, void *msg);
typedef int (*osal_rcv_msg_tmo_fn)(uint32_t mbx_id, void **out_msg, int32_t tmo);
typedef int (*osal_free_msg_fn)(uint32_t mbx_id, void *msg);
typedef int (*osal_dynamic_id_alloc_fn)(uint32_t, uint32_t, uint32_t *);
typedef int (*osal_dynamic_id_free_fn)(uint32_t, uint32_t, uintptr_t);
typedef uint64_t (*dmm_alloc_fn)(uint32_t, uint32_t *);
typedef void (*dmm_free_fn)(uint32_t);
typedef int (*sen_dma_transfer_fn)(int, uint64_t, uint64_t, uint32_t);
typedef struct { int32_t on_off; int32_t pattern; int32_t param; char name[12]; } indctr_state_t;
typedef void *(*indctr_get_instance_fn)(void);
typedef int (*indctr_set_state_fn)(void *, int, indctr_state_t *);
typedef void (*indctr_release_instance_fn)(void *);
typedef int (*mpr_get_ltm_fn)(void *);
typedef void (*df_ctor_fn)(void *);
typedef void (*df_dtor_fn)(void *);
typedef int (*df_msg_set_data_fn)(void *, void *, uint16_t);
typedef int (*df_msg_set_u32_fn)(void *, uint32_t);
typedef int (*df_sender_send_async_fn)(void *, uint32_t, void *);

static const uint64_t CP_DDR_BUS_MIN   = 0x0500000000ULL;
static const uint64_t CP_DDR_BUS_MAX   = 0x057E000000ULL;
static const uint64_t CP_DDR_LOCAL_MIN = 0x0080000000ULL;
static const uint64_t CP_DDR_LOCAL_MAX = 0x00FE000000ULL;
static const uint32_t MAX_FRAME_BYTES  = (20U * 1024U * 1024U - 4096U);

typedef struct {
    dmm_alloc_fn dmm_alloc;
    dmm_free_fn dmm_free;
    sen_dma_transfer_fn dma_transfer;
    indctr_get_instance_fn indctr_get;
    indctr_set_state_fn indctr_set;
    indctr_release_instance_fn indctr_rel;
    mpr_get_ltm_fn get_ltm;
    osal_dynamic_id_alloc_fn osal_dyn_alloc;
    osal_dynamic_id_free_fn osal_dyn_free;
    osal_valloc_msg_wait_fn osal_valloc;
    osal_set_msg_src_fn osal_set_src;
    osal_snd_msg_fn osal_snd;
    osal_rcv_msg_tmo_fn osal_rcv_tmo;
    osal_free_msg_fn osal_free;
    df_ctor_fn df_msg_ctor;
    df_dtor_fn df_msg_dtor;
    df_msg_set_data_fn df_msg_set_data;
    df_msg_set_u32_fn df_msg_set_src;
    df_msg_set_u32_fn df_msg_set_reply;
    df_ctor_fn df_sender_ctor;
    df_dtor_fn df_sender_dtor;
    df_sender_send_async_fn df_sender_send_async;
    void *dl_sencore;
    void *dl_mpr;
    void *dl_df;
    void *dl_osal;
    int sencore_ok;
    int led_ok;
    int audio_api_ok;
} api_t;

static api_t g_api;
static uintptr_t g_appfw_base = 0;
static volatile int g_stop_req = 0;
static volatile int g_power_off_active = 0;
static volatile int g_core_shutdown = 0;
static volatile int g_storage_busy = 0;
static int g_led_cur_on = -1;
static uint64_t g_led_last_toggle_ns = 0ULL;
static char g_last_warn[96] = "none";
static pthread_mutex_t g_ctl_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_ctl_cv;
static int             g_ctl_cv_init = 0;

static int g_mock_movie_mode = 1;
static uint32_t g_mock_ext_sel = 0U;

static int is_movie_menu_mode(void) { return g_mock_movie_mode; }
static uint32_t read_active_ext_sel(void) { return g_mock_ext_sel; }
static void store_resolve_apis(void) {}

#include "rawrec_sys.c"

static uint32_t g_mock_osal_buf[4];
static uint32_t g_sent_gens[16];
static int g_sent_count = 0;
static int g_free_count = 0;
static int g_valloc_fail_rc = 0;
static int g_snd_fail_rc = 0;
static int g_auto_apply_delay_ms = -1; /* >=0: background thread applies sent gen to proc file */
static char g_proc_file_path[512];

static void write_proc_text(const char *txt) {
    int fd = open(g_proc_file_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    assert(fd >= 0);
    if (txt && txt[0]) {
        assert(write(fd, txt, strlen(txt)) == (ssize_t)strlen(txt));
    }
    close(fd);
}

typedef struct {
    int delay_ms;
    uint32_t gen;
} delayed_apply_t;

static void *delayed_apply_thread(void *arg) {
    delayed_apply_t *da = (delayed_apply_t *)arg;
    struct timespec slp = { da->delay_ms / 1000, (long)(da->delay_ms % 1000) * 1000000L };
    nanosleep(&slp, NULL);
    char buf[16];
    snprintf(buf, sizeof(buf), "%u\n", da->gen);
    write_proc_text(buf);
    free(da);
    return NULL;
}

static void *delayed_stop_thread(void *arg) {
    int delay_ms = *(int *)arg;
    struct timespec slp = { delay_ms / 1000, (long)(delay_ms % 1000) * 1000000L };
    nanosleep(&slp, NULL);
    __atomic_store_n(&g_stop_req, 1, __ATOMIC_RELEASE);
    return NULL;
}

static int mock_osal_valloc(uint32_t dst_id, void **out_msg, uint32_t size, uint32_t flag) {
    assert(dst_id == UPM_QID_PCIE_SPEED);
    assert(size == sizeof(uint32_t));
    assert(flag == 1U);
    if (g_valloc_fail_rc != 0) {
        *out_msg = NULL;
        return g_valloc_fail_rc;
    }
    g_mock_osal_buf[0] = 0U;
    *out_msg = &g_mock_osal_buf[0];
    return 0;
}

static int mock_osal_snd(uint32_t dst_id, void *msg) {
    assert(dst_id == UPM_QID_PCIE_SPEED);
    assert(msg == &g_mock_osal_buf[0]);
    if (g_snd_fail_rc != 0) return g_snd_fail_rc;
    uint32_t gen = *(uint32_t *)msg;
    assert(g_sent_count < 16);
    g_sent_gens[g_sent_count++] = gen;
    if (g_auto_apply_delay_ms >= 0) {
        delayed_apply_t *da = (delayed_apply_t *)malloc(sizeof(*da));
        assert(da != NULL);
        da->delay_ms = g_auto_apply_delay_ms;
        da->gen = gen;
        pthread_t tid;
        assert(pthread_create(&tid, NULL, delayed_apply_thread, da) == 0);
        pthread_detach(tid);
    }
    return 0;
}

static int mock_osal_free(uint32_t mbx_id, void *msg) {
    assert(mbx_id == UPM_QID_PCIE_SPEED);
    assert(msg == &g_mock_osal_buf[0]);
    ++g_free_count;
    return 0;
}

static uint64_t mono_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000ULL + (uint64_t)ts.tv_nsec / 1000000ULL;
}

static void reset_test_state(uint8_t *fake_base) {
    g_sent_count = 0;
    g_free_count = 0;
    g_valloc_fail_rc = 0;
    g_snd_fail_rc = 0;
    g_auto_apply_delay_ms = -1;
    g_stop_req = 0;
    g_power_off_active = 0;
    g_core_shutdown = 0;
    g_mock_movie_mode = 1;
    g_mock_ext_sel = 0U;
    g_pcie_boost_held = 0;
    g_pcie_power_off_seen = 0;
    g_pcie_orig_gen = 0U;
    g_pcie_orig_ext_gen2 = 0U;
    g_pcie_rec_gen = 0U;
    g_pcie_target_gen = 0U;
    strcpy(g_last_warn, "none");
    *(volatile uint32_t *)(fake_base + APPFW_EXT_STATE_PCIE_GEN2) = 0U;
    g_api.osal_valloc = mock_osal_valloc;
    g_api.osal_snd    = mock_osal_snd;
    g_api.osal_free   = mock_osal_free;
}

int main(int argc, char **argv) {
    assert(argc == 2);
    snprintf(g_proc_file_path, sizeof(g_proc_file_path), "%s", argv[1]);
    g_pcie_proc_path_override = g_proc_file_path;

    uint8_t *fake_base = mmap(NULL, 0x09000000U, PROT_READ | PROT_WRITE,
                              MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(fake_base != MAP_FAILED);
    g_appfw_base = (uintptr_t)fake_base;

    /* 1. /proc text parser coverage */
    assert(pcie_parse_link_speed_text("3\n") == 3U);
    assert(pcie_parse_link_speed_text("1") == 1U);
    assert(pcie_parse_link_speed_text("  2 \r\n") == 2U);
    assert(pcie_parse_link_speed_text("link_speed=3 link_width=4\n") == 3U);
    assert(pcie_parse_link_speed_text("link_speed=1\n") == 1U);
    assert(pcie_parse_link_speed_text("Gen2\n") == 2U);
    assert(pcie_parse_link_speed_text("PCIe Gen 3 x4\n") == 3U);
    assert(pcie_parse_link_speed_text("gen1") == 1U);
    assert(pcie_parse_link_speed_text("") == 0U);
    assert(pcie_parse_link_speed_text(NULL) == 0U);
    assert(pcie_parse_link_speed_text("0\n") == 0U);
    assert(pcie_parse_link_speed_text("4\n") == 0U);
    assert(pcie_parse_link_speed_text("10\n") == 0U);
    assert(pcie_parse_link_speed_text("2.5 GT/s\n") == 0U);
    assert(pcie_parse_link_speed_text("unknown\n") == 0U);
    assert(pcie_parse_link_speed_text("link_speed=4\n") == 0U);
    assert(pcie_parse_link_speed_text("oxygen2\n") == 0U);

    /* 2. Restore arbitration matrix */
    assert(pcie_choose_restore_gen(1U, 1U, 1U, 7U) == 2U); /* 3.2K 100p TOCTOU */
    assert(pcie_choose_restore_gen(1U, 1U, 1U, 0U) == 2U); /* pcie_gen2 still set */
    assert(pcie_choose_restore_gen(2U, 1U, 1U, 7U) == 2U); /* normal 3.2K 100p */
    assert(pcie_choose_restore_gen(1U, 0U, 0U, 7U) == 2U); /* sel==7 conservative Gen2 */
    assert(pcie_choose_restore_gen(2U, 1U, 0U, 0U) == 1U); /* exited 3.2K 100p mid-rec */
    assert(pcie_choose_restore_gen(2U, 1U, 0U, 2U) == 1U); /* switched 3.2K 100p -> 3.5K OG */
    assert(pcie_choose_restore_gen(2U, 0U, 0U, 0U) == 2U); /* native Sony Gen2 movie tier preserved */
    assert(pcie_choose_restore_gen(1U, 0U, 1U, 7U) == 2U); /* entered 3.2K 100p mid-rec */
    assert(pcie_choose_restore_gen(0U, 0U, 0U, 0U) == 1U); /* proc unreadable fallback */

    /* 3. OSAL parameter, null-pointer, valloc-fail & snd-fail checks never set held */
    reset_test_state(fake_base);
    assert(upm_send_pcie_link_speed(0U) == -1);
    assert(upm_send_pcie_link_speed(4U) == -1);
    g_api.osal_snd = NULL;
    assert(upm_send_pcie_link_speed(3U) == -2);
    g_api.osal_snd = mock_osal_snd;

    write_proc_text("1\n");
    g_valloc_fail_rc = -4;
    pcie_link_boost_begin(3U);
    assert(g_pcie_boost_held == 0 && g_free_count == 0 && g_sent_count == 0);
    g_valloc_fail_rc = 0;

    g_snd_fail_rc = -5;
    pcie_link_boost_begin(3U);
    assert(g_pcie_boost_held == 0 && g_free_count == 1 && g_sent_count == 0);
    assert(g_pcie_orig_gen == 1U && g_pcie_rec_gen == 1U);
    pcie_link_boost_end();
    assert(g_sent_count == 0);

    /* 4. Already at Gen3 -> no OSAL send, held stays 0 */
    reset_test_state(fake_base);
    write_proc_text("link_speed=3 link_width=4\n");
    pcie_link_boost_begin(3U);
    assert(g_pcie_boost_held == 0 && g_sent_count == 0);
    assert(g_pcie_orig_gen == 3U && g_pcie_rec_gen == 3U);
    pcie_link_boost_end();
    assert(g_sent_count == 0);

    /* 5. Normal Gen1 -> Gen3 boost & Gen1 restore + idempotent 2nd end() */
    reset_test_state(fake_base);
    write_proc_text("1\n");
    g_auto_apply_delay_ms = 20;
    pcie_link_boost_begin(3U);
    assert(g_pcie_boost_held == 1 && g_sent_count == 1 && g_sent_gens[0] == 3U);
    assert(g_pcie_orig_gen == 1U && g_pcie_rec_gen == 3U);
    g_auto_apply_delay_ms = -1;
    pcie_link_boost_end();
    assert(g_pcie_boost_held == 0 && g_sent_count == 2 && g_sent_gens[1] == 1U);
    pcie_link_boost_end(); /* 2nd call must be strict no-op */
    assert(g_sent_count == 2);

    /* 6. 3.2K 100p TOCTOU end-to-end: proc still reads 1 at REC start while pcie_gen2==1 -> restores 2 */
    reset_test_state(fake_base);
    write_proc_text("1\n");
    *(volatile uint32_t *)(fake_base + APPFW_EXT_STATE_PCIE_GEN2) = 1U;
    g_mock_ext_sel = 7U;
    g_auto_apply_delay_ms = 15;
    pcie_link_boost_begin(3U);
    assert(g_pcie_boost_held == 1 && g_pcie_orig_gen == 1U && g_pcie_rec_gen == 3U);
    g_auto_apply_delay_ms = -1;
    pcie_link_boost_end();
    assert(g_pcie_boost_held == 0 && g_sent_count == 2 && g_sent_gens[1] == 2U);

    /* 7. Mid-recording exit from 3.2K 100p (pcie_gen2 1->0, sel 7->0) -> restores 1 */
    reset_test_state(fake_base);
    write_proc_text("Gen2\n");
    *(volatile uint32_t *)(fake_base + APPFW_EXT_STATE_PCIE_GEN2) = 1U;
    g_mock_ext_sel = 7U;
    g_auto_apply_delay_ms = 15;
    pcie_link_boost_begin(3U);
    assert(g_pcie_boost_held == 1 && g_pcie_orig_gen == 2U && g_pcie_rec_gen == 3U);
    *(volatile uint32_t *)(fake_base + APPFW_EXT_STATE_PCIE_GEN2) = 0U;
    g_mock_ext_sel = 0U;
    g_auto_apply_delay_ms = -1;
    pcie_link_boost_end();
    assert(g_pcie_boost_held == 0 && g_sent_count == 2 && g_sent_gens[1] == 1U);

    /* 8. Poll timeout (350 ms) retains held=1 and STILL enqueues restore behind in-flight boost */
    reset_test_state(fake_base);
    write_proc_text("1\n");
    uint64_t t0 = mono_ms();
    pcie_link_boost_begin(3U);
    uint64_t dt_tmo = mono_ms() - t0;
    assert(dt_tmo >= 300ULL);
    assert(g_pcie_boost_held == 1 && g_sent_count == 1 && g_sent_gens[0] == 3U);
    assert(g_pcie_orig_gen == 1U && g_pcie_rec_gen == 1U);
    assert(strncmp(g_last_warn, "pcie_boost_tmo_", 15) == 0);
    pcie_link_boost_end();
    assert(g_pcie_boost_held == 0 && g_sent_count == 2 && g_sent_gens[1] == 1U);

    /* 9. Safety guards (power_off, latched power_off after 6s timeout, core_shutdown, Photo mode):
     *    each skips send AND clears held (idempotent) */
    for (int mode = 0; mode < 4; ++mode) {
        reset_test_state(fake_base);
        write_proc_text("1\n");
        g_auto_apply_delay_ms = 10;
        pcie_link_boost_begin(3U);
        assert(g_pcie_boost_held == 1 && g_sent_count == 1);
        g_auto_apply_delay_ms = -1;
        if (mode == 0) g_power_off_active = 1;
        else if (mode == 1) g_pcie_power_off_seen = 1; /* simulates rawrec_on_power_off 6.0 s timeout reset */
        else if (mode == 2) g_core_shutdown = 1;
        else g_mock_movie_mode = 0;
        pcie_link_boost_end();
        assert(g_pcie_boost_held == 0 && g_pcie_power_off_seen == 0 && g_pcie_orig_gen == 0U && g_sent_count == 1);
        /* Clearing guard afterwards must NOT trigger a delayed stale restore */
        g_power_off_active = 0;
        g_core_shutdown = 0;
        g_mock_movie_mode = 1;
        pcie_link_boost_end();
        assert(g_sent_count == 1);
    }

    /* 10. Mid-poll abort via g_stop_req exits early (<200 ms), skips handle_rec, still restores */
    reset_test_state(fake_base);
    write_proc_text("1\n");
    int stop_delay_ms = 25;
    pthread_t stop_tid;
    assert(pthread_create(&stop_tid, NULL, delayed_stop_thread, &stop_delay_ms) == 0);
    uint64_t t_abort = mono_ms();
    pcie_link_boost_begin(3U);
    uint64_t dt_abort = mono_ms() - t_abort;
    pthread_join(stop_tid, NULL);
    assert(dt_abort < 200ULL);
    assert(g_pcie_boost_held == 1 && g_sent_count == 1 && g_sent_gens[0] == 3U);
    int handle_rec_called = 0;
    if (!__atomic_load_n(&g_stop_req, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
        handle_rec_called = 1;
    }
    assert(handle_rec_called == 0);
    pcie_link_boost_end();
    assert(g_pcie_boost_held == 0 && g_sent_count == 2 && g_sent_gens[1] == 1U);

    printf("PCIE_SWITCH_HARNESS_OK\n");
    return 0;
}
""",
            encoding="utf-8",
        )
        _run_gcc(args.wsl_distro, pcie_src, pcie_exe, inc_dirs)
        pcie_out = _run_exe_args(args.wsl_distro, pcie_exe, [pcie_proc])
        assert "PCIE_SWITCH_HARNESS_OK" in pcie_out, pcie_out

        # 9b. Wiring regression guards in rawrec_core.c, rawrec_cp_ctrl.c & rawrec_capture.c
        core_src_text = (RAW_REC_SRC / "rawrec_core.c").read_text(encoding="utf-8")
        sys_inc_pos = core_src_text.index('#include "rawrec_sys.c"')
        assert core_src_text.index("static int is_movie_menu_mode(void);") < sys_inc_pos
        assert core_src_text.index("static uint32_t read_active_ext_sel(void);") < sys_inc_pos
        assert "g_pcie_power_off_seen" in core_src_text
        cp_ctrl_text = (RAW_REC_SRC / "rawrec_cp_ctrl.c").read_text(encoding="utf-8")
        b_idx = cp_ctrl_text.index("pcie_link_boost_begin(3U);")
        h_idx = cp_ctrl_text.index("(void)handle_rec(")
        e_idx = cp_ctrl_text.index("pcie_link_boost_end();")
        assert b_idx < h_idx < e_idx
        for guard_sym in ("g_stop_req", "g_power_off_active", "g_core_shutdown"):
            assert guard_sym in cp_ctrl_text[b_idx:h_idx], guard_sym
        cap_src_text = (RAW_REC_SRC / "rawrec_capture.c").read_text(encoding="utf-8")
        assert "pcie_gen=%u->%u" in cap_src_text

        # 10. Pipeline unit tests: 4-stripe assembly, abort_frame queue safety, sustained-slow hysteresis,
        #     and QD=2 worker retirement (w[0] error must not let w[1] advance read_pos).
        pipe_src = tmp / "pipeline_uasp_harness.c"
        pipe_exe = tmp / "pipeline_uasp_harness"
        pipe_src.write_text(
            r"""#define _GNU_SOURCE
#pragma GCC diagnostic ignored "-Wunused-function"
#include <assert.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

#define RAWREC_ENABLE_INTERNAL_MEDIA 0
#define ALIGNED_IO_CHUNK    (4U * 1024U * 1024U)
#define WRITER_MIN_IO_CHUNK (8U * 1024U * 1024U)
#define WRITER_MAX_IO_CHUNK (16U * 1024U * 1024U)
#define AUDIO_FLUSH_CHUNK   (1024U * 1024U)
#define AUDIO_SPILL_THRESH  (3U * 1024U * 1024U + 512U * 1024U)

typedef struct __attribute__((packed)) {
    int16_t tz_offset_min; uint16_t year; uint8_t month, day, hour, minute, second, pad9; uint16_t msec;
} sony_localtime_t;
typedef int (*fsys_write_fn)(uint64_t fd, const void *buf, uint32_t len);
typedef int (*sen_dma_transfer_fn)(int dir, uint64_t src, uint64_t dst, uint32_t len);
typedef int (*mpr_get_ltm_fn)(sony_localtime_t *out_ltm);
typedef struct { fsys_write_fn write_fn; sen_dma_transfer_fn dma_transfer; mpr_get_ltm_fn get_ltm; } api_t;
static api_t g_api;
static uintptr_t g_appfw_base = 0;
static volatile int g_stop_req = 0;
static volatile int g_core_shutdown = 0;
static volatile uint32_t g_ui_rec_sec = 0U;
static volatile uint32_t g_ui_drawn_sec = 0xFFFFFFFFU;
static volatile uint32_t g_ui_frame_dim = 0U;

static void rawrec_kick_ui(void) {}
static int rawrec_has_ui_updater(void) { return 0; }
static void led_tick_recording(uint64_t now, uint32_t rpct, uint64_t drps) { (void)now; (void)rpct; (void)drps; }

#include "rawrec_common.c"
#include "rawrec_meta.c"
#include "rawrec_gyro.c"

typedef struct {
    unsigned char *ring_mem;
    size_t ring_bytes;
    uint64_t write_pos;
    uint64_t read_pos;
    int enabled;
    uint64_t wav_fd;
    int wav_open;
    int wav_io_error;
    int wav_io_error_rc;
    uint64_t wav_pcm_written;
    uint64_t target_pcm_bytes;
    char wav_path[128];
} audio_rec_ctx_t;

typedef struct {
    unsigned char *ring_mem;
    size_t ring_bytes;
    uint64_t write_pos;
    uint64_t read_pos;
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

static void drain_audio_ring_chunks(rec_ctx_t *ctx, int final_flush) { (void)ctx; (void)final_flush; }

typedef struct { uint32_t len; uint32_t seq; } store_io_plan_t;
static int g_mock_qd2_enable = 1;
static uint32_t g_mock_plan_seq = 0U;
static int g_mock_fail_seq = -1;
static uint32_t g_mock_max_plan_len = 0U;

static int store_async_write_supported(void) { return g_mock_qd2_enable; }
static int store_plan_direct_write(uint64_t fd, uint32_t len, store_io_plan_t *plan) {
    (void)fd;
    plan->len = len;
    plan->seq = g_mock_plan_seq++;
    if (len > g_mock_max_plan_len) g_mock_max_plan_len = len;
    return 0;
}
static int store_exec_direct_plan(const store_io_plan_t *plan, const void *buf) {
    (void)buf;
    if ((int)plan->seq == g_mock_fail_seq) {
        struct timespec slp = { 0, 10000000L }; /* 10 ms so worker 1 finishes first */
        nanosleep(&slp, NULL);
        return -EIO;
    }
    return 0;
}
static int mock_sync_write(uint64_t fd, const void *buf, uint32_t len) { (void)fd; (void)buf; return (int)len; }

#include "rawrec_pipeline.c"

static void init_ctx(rec_ctx_t *ctx, size_t ring_bytes) {
    memset(ctx, 0, sizeof(*ctx));
    ctx->ring_mem = (unsigned char *)calloc(1U, ring_bytes);
    assert(ctx->ring_mem != NULL);
    ctx->ring_bytes = ring_bytes;
    pthread_mutex_init(&ctx->mu, NULL);
    pthread_cond_init(&ctx->has_chunk, NULL);
    pthread_condattr_t sp;
    pthread_condattr_init(&sp);
    pthread_condattr_setclock(&sp, CLOCK_MONOTONIC);
    pthread_cond_init(&ctx->has_space, &sp);
    pthread_condattr_destroy(&sp);
}

static void destroy_ctx(rec_ctx_t *ctx) {
    pthread_mutex_destroy(&ctx->mu);
    pthread_cond_destroy(&ctx->has_chunk);
    pthread_cond_destroy(&ctx->has_space);
    free(ctx->ring_mem);
}

int main(void) {
    g_api.write_fn = mock_sync_write;

    /* 1. Verify DMM_QUEUE_CAP >= 2 * DMM_MAX_SLOTS + 4 */
    assert(DMM_QUEUE_CAP >= 2U * DMM_MAX_SLOTS + 4U);

    /* 2. 4-stripe assembly + abort_frame resilience in dmm_copy_thread */
    rec_ctx_t ctx;
    init_ctx(&ctx, 1U * 1024U * 1024U);
    sraw_index_t idx;
    sraw_index_init(&idx);

    const uint32_t fbytes = 16384U; /* 4 stripes x 4096 B */
    const uint32_t stride = 4096U;
    unsigned char *va = (unsigned char *)calloc(DMM_MAX_SLOTS, stride);
    assert(va != NULL);
    for (uint32_t s = 0U; s < 4U; ++s) {
        memset(va + s * stride, (int)(0xA0U + s), stride);
    }

    dmm_pipe_t pipe;
    memset(&pipe, 0, sizeof(pipe));
    pthread_mutex_init(&pipe.mu, NULL);
    pthread_cond_init(&pipe.cv_job, NULL);
    pthread_cond_init(&pipe.cv_slot_free, NULL);
    pipe.num_slots = DMM_MAX_SLOTS;
    pipe.num_stripes = 4U;
    pipe.ctx = &ctx;
    pipe.sraw_idx = &idx;
    pipe.va_cached_base = va;
    pipe.slot_stride = stride;
    pipe.frame_bytes = fbytes;
    pipe.first_frame_ns = 1000ULL;

    pthread_t ctid;
    assert(pthread_create(&ctid, NULL, dmm_copy_thread, &pipe) == 0);

    /* Push an aborted partial frame (stripe 0 + abort_frame sentinel), then a complete 4-stripe frame */
    pthread_mutex_lock(&pipe.mu);
    pipe.slot_busy[0] = 1;
    dmm_job_t j0; memset(&j0, 0, sizeof(j0));
    j0.slot_idx = 0U; j0.stripe_idx = 0U; j0.num_stripes = 4U; j0.stripe_off = 0U; j0.stripe_len = stride;
    pipe.jobs[pipe.q_tail++] = j0; pipe.q_count++;

    dmm_job_t jab; memset(&jab, 0, sizeof(jab));
    jab.slot_idx = DMM_MAX_SLOTS; jab.stripe_idx = 1U; jab.num_stripes = 4U; jab.abort_frame = 1U;
    pipe.jobs[pipe.q_tail++] = jab; pipe.q_count++;

    for (uint32_t s = 0U; s < 4U; ++s) {
        pipe.slot_busy[s] = 1;
        dmm_job_t js; memset(&js, 0, sizeof(js));
        js.slot_idx = s; js.stripe_idx = (uint8_t)s; js.num_stripes = 4U;
        js.stripe_off = s * stride; js.stripe_len = stride; js.ts_ns = 2000ULL;
        pipe.jobs[pipe.q_tail++] = js; pipe.q_count++;
    }
    pipe.done = 1;
    pthread_cond_broadcast(&pipe.cv_job);
    pthread_mutex_unlock(&pipe.mu);
    pthread_join(ctid, NULL);

    assert(pipe.frames_copied == 1ULL);
    assert(pipe.ring_drops == 0ULL);
    assert(pipe.slow_stop_req == 0);
    for (uint32_t s = 0U; s < DMM_MAX_SLOTS; ++s) assert(pipe.slot_busy[s] == 0);
    for (uint32_t s = 0U; s < 4U; ++s) {
        assert(ctx.ring_mem[SRAW_FRAME_HDR_BYTES + s * stride] == (unsigned char)(0xA0U + s));
        assert(ctx.ring_mem[SRAW_FRAME_HDR_BYTES + s * stride + stride - 1U] == (unsigned char)(0xA0U + s));
    }

    /* 3. Sustained-slow hysteresis: 2 drops do NOT trigger slow_stop_req; 3rd consecutive DOES */
    memset(&pipe, 0, sizeof(pipe));
    uint32_t consec = 0U, hcnt = 0U, hidx = 0U;
    uint64_t hist[SLOW_STOP_WINDOW_DROPS] = {0};
    pipe_record_ring_drop(&pipe, &consec, hist, &hcnt, &hidx);
    pipe_record_ring_drop(&pipe, &consec, hist, &hcnt, &hidx);
    assert(pipe.ring_drops == 2ULL && pipe.slow_stop_req == 0);
    consec = 0U; /* recovered for 1 frame */
    pipe_record_ring_drop(&pipe, &consec, hist, &hcnt, &hidx);
    pipe_record_ring_drop(&pipe, &consec, hist, &hcnt, &hidx);
    assert(pipe.ring_drops == 4ULL && pipe.slow_stop_req == 0);
    /* 5th drop inside 10s window trips slow_stop_req even with consec=1 */
    consec = 0U;
    pipe_record_ring_drop(&pipe, &consec, hist, &hcnt, &hidx);
    assert(pipe.ring_drops == 5ULL && pipe.slow_stop_req == 1);

    /* 3b. 3 consecutive drops trip slow_stop_req immediately */
    memset(&pipe, 0, sizeof(pipe));
    consec = 0U; hcnt = 0U; hidx = 0U;
    memset(hist, 0, sizeof(hist));
    pipe_record_ring_drop(&pipe, &consec, hist, &hcnt, &hidx);
    pipe_record_ring_drop(&pipe, &consec, hist, &hcnt, &hidx);
    assert(pipe.slow_stop_req == 0);
    pipe_record_ring_drop(&pipe, &consec, hist, &hcnt, &hidx);
    assert(pipe.slow_stop_req == 1);

    sraw_index_free(&idx);
    free(va);
    destroy_ctx(&ctx);

    /* 4. QD=2 sd_writer_thread: 8 MiB flight cap & worker 0 failure blocks worker 1 from advancing read_pos */
    rec_ctx_t wctx;
    init_ctx(&wctx, 32U * 1024U * 1024U);
    wctx.write_pos = 16U * 1024U * 1024U;
    wctx.producer_done = 1;
    g_mock_qd2_enable = 1;
    g_mock_plan_seq = 0U;
    g_mock_fail_seq = 0; /* worker 0 fails after 10ms while worker 1 succeeds immediately */
    g_mock_max_plan_len = 0U;

    pthread_t wtid;
    assert(pthread_create(&wtid, NULL, sd_writer_thread, &wctx) == 0);
    pthread_join(wtid, NULL);

    assert(wctx.qd2_used == 1);
    assert(g_mock_max_plan_len == WRITER_MIN_IO_CHUNK); /* strictly 8 MiB cap under QD=2 */
    assert(wctx.io_error == 1 && wctx.io_error_rc == -EIO);
    assert(wctx.read_pos == 0ULL); /* worker 1 must NOT advance read_pos past failed worker 0 */
    destroy_ctx(&wctx);

    printf("PIPELINE_UASP_HARNESS_OK\n");
    return 0;
}
""",
            encoding="utf-8",
        )
        _run_gcc(args.wsl_distro, pipe_src, pipe_exe, inc_dirs)
        pipe_out = _run_exe_args(args.wsl_distro, pipe_exe, [])
        assert "PIPELINE_UASP_HARNESS_OK" in pipe_out, pipe_out

        # 10b. Verify decode_sraw.py even crop_origin & legacy stride rescue table invariants
        for mk, (cx, cy) in dec._MODE_CROP_ORIGIN.items():
            assert cx >= 0 and cy >= 0 and (cx % 2 == 0) and (cy % 2 == 0), (hex(mk), cx, cy)
        for (mk, lw, lh), (tw, cx, cy, aw) in dec._LEGACY_STRIDE_FIX.items():
            assert tw > lw and (tw % 64 == 0) and (cx % 2 == 0) and (cy % 2 == 0) and cx + aw <= tw
        import numpy as _np
        dummy = _np.arange(20 * 16, dtype=_np.uint16).reshape(16, 20)
        cropped = dec._crop_bayer_active(dummy, (12, 10), (4, 2))
        assert cropped.shape == (10, 12) and int(cropped[0, 0]) == int(dummy[2, 4])
        # Out-of-bounds crop falls back safely to (0, 0)
        fb = dec._crop_bayer_active(dummy, (20, 16), (12, 8))
        assert fb.shape == (16, 20) and int(fb[0, 0]) == int(dummy[0, 0])

    print("PASS: raw_rec offline P0/P1/P2 + DNG EXIF + Gyroflow GCSV + exFAT 1.00 + USB SSD FSM + PCIe switch regression verified!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
