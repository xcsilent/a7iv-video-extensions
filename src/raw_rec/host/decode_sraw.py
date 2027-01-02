#!/usr/bin/env python3
"""Decode Sony ILCE-7M4 SRAW v3 containers (and single .bin frames) to CinemaDNG 1.4, PNG & Gyroflow .gcsv.

SRAW v3 Container Layout (clean, zero legacy v1/v2 baggage):
  - 4096 B 4 KiB-aligned header ("A7M4SRAW", version=3):
      * 0..63    : geometry, frame_bytes, total_frames, raw_fmt (6=RDC / 16=linear16), rational FPS, VFC
      * 64..271  : P0 clip metadata (SMPTE TC, BWF bext_ref, RTC datetime, WAV name, EOF index_offset)
      * 272..363 : P1 clip exposure / lens / WB metadata
      * 364..415 : P2 clip gyro calibration, 64-bit clip_uid (shared with WAV bext), ring_drops
  - Frame Stream (offset 4096 .. index_offset):
      * 64 B frame header ("FRM3" magic, seq, payload_len, gyro_bytes, gyro_slots, flags, ts_ns, hash64, 32 B P1)
      * payload_len B pixel data (format 6 RDC 1 B/px or format 16 2x2 RGGB 2 B/px)
      * gyro_bytes B inline 2000 Hz LMB IMU slots (unlimited duration, power-loss safe)
  - EOF O(1) Frame Index ("A7M4INDX" at index_offset):
      * 32 B header (version=1, entry_count, entry_size=16, tail_gyro_bytes, FNV-1a crc64)
      * entry_count * 16 B O(1) seek entries (frame_offset, payload_len, gyro_bytes, gyro_slots, flags)
      * tail_gyro_bytes B final LMB IMU slots drained at stop

Examples:
  python decode_rdc_raw.py C0386.SRAW --info
  python decode_rdc_raw.py C0386.SRAW --frames 0:120 --out-dir C0386_slice
  python decode_rdc_raw.py C0386.SRAW --workers 8 --png-count 1
  python decode_rdc_raw.py D:/Clips/SRAW/            # batch decode all *.SRAW in folder
"""

from __future__ import annotations

import argparse
import atexit
from concurrent.futures import ProcessPoolExecutor
import math
import os
import shutil
import struct
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

# ---------- Format-6 RDC Constants & Precomputed Integer/LUT Tables ----------

SCALE14 = np.array(
    [1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 16.0, 24.0, 32.0, 48.0, 64.0, 96.0, 128.0, 192.0],
    dtype=np.float32,
)
_SCALE14_X2 = np.array([2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384], dtype=np.int32)
IDX_B = [4, 15, 14, 13, 12, 23, 22, 21, 20, 31, 30, 29, 28, 39, 38, 37, 36, 47, 46, 45, 44, 55, 54, 53, 52, 63, 62, 61, 60, 59, 58]
IDX_A = [11, 10, 9, 8, 19, 18, 17, 16, 27, 26, 25, 24, 35, 34, 33, 32, 43, 42, 41, 40, 51, 50, 49, 48, 57, 56]
_IDX_B_ARR = np.array(IDX_B, dtype=np.intp)
_IDX_A_ARR = np.array(IDX_A, dtype=np.intp)

_IMIN_GATHER = np.empty((32, 32), dtype=np.int8)
for _im in range(32):
    for _k in range(32):
        _IMIN_GATHER[_im, _k] = _k if _k < _im else (31 if _k == _im else _k - 1)


def inv_compand_b14(b14: np.ndarray) -> np.ndarray:
    """Reference Sony BIONZ XR piecewise-linear b14 inverse companding (0..16383 -> 16-bit linear 0..65535)."""
    x = b14.astype(np.float32)
    out = x * 0.25
    for lo, hi, base, mul in (
        (4096.0, 6144.0, 1024.0, 0.5),
        (6144.0, 8192.0, 2048.0, 1.0),
        (8192.0, 10240.0, 4096.0, 2.0),
        (10240.0, 12288.0, 8192.0, 4.0),
        (12288.0, 14336.0, 16384.0, 8.0),
    ):
        m = (x >= lo) & (x < hi)
        out[m] = base + (x[m] - lo) * mul
    m6 = x >= 14336.0
    out[m6] = 32768.0 + (x[m6] - 14336.0) * 16.0
    return out


_INV_COMPAND_LUT_U16 = np.clip(
    np.round(inv_compand_b14(np.arange(32769, dtype=np.float32) * 0.5)), 0, 65535
).astype(np.uint16)

KNOWN_GEOMS = {
    3111552:  (2368, 1314, 2334, 1314, 6),   # 0x0B20 FHD alt height (fmt 6)
    3130496:  (2368, 1322, 2334, 1314, 6),   # 0x0B20/0x0BC0/0x0AE0 FHD (fmt 6)
    6260992:  (2368, 1322, 2334, 1314, 16),  # 0x0B20/0x0BC0/0x0AE0 FHD (fmt 15/16)
    5953536:  (3264, 1824, 3200, 1792, 6),   # 0x5220 3.2K 100p (fmt 6, CP Port-7 RDC)
    11907072: (3264, 1824, 3200, 1792, 16),  # 0x5220 3.2K 100p (fmt 15/16)
    8222720:  (3520, 2336, 3504, 2336, 6),   # 0x5002 3.5K Open Gate legacy height (fmt 6)
    8250880:  (3520, 2344, 3504, 2336, 6),   # 0x5002 3.5K Open Gate (fmt 6, CP Port-7 RDC)
    16445440: (3520, 2336, 3504, 2336, 16),  # 0x5002 3.5K Open Gate legacy height (fmt 15/16)
    16501760: (3520, 2344, 3504, 2336, 16),  # 0x5002 3.5K Open Gate (fmt 15/16)
    12521984: (4736, 2644, 4672, 2628, 6),   # 0x0821 S35 4.7K (fmt 6, CP Port-7 RDC)
    25043968: (4736, 2644, 4672, 2628, 16),  # 0x0821 S35 4.7K (fmt 15/16)
    14823680: (4736, 3130, 4672, 3114, 6),   # 0x0823 S35 3.5K OG (fmt 6, CP Port-7 RDC)
    29647360: (4736, 3130, 4672, 3114, 16),  # 0x0823 S35 3.5K OG (fmt 15/16)
    17018496: (5056, 3366, 5024, 3350, 6),   # 0x0822 S35 4K OG (fmt 6, CP Port-7 RDC)
    34036992: (5056, 3366, 5024, 3350, 16),  # 0x0822 S35 4K OG (fmt 15/16)
    18962944: (5824, 3256, 5760, 3240, 6),   # 0x0882 5.8K (fmt 6, CP Port-7 RDC)
    37925888: (5824, 3256, 5760, 3240, 16),  # 0x0882 5.8K (fmt 15/16)
    27878400: (7040, 3960, 7008, 3942, 6),   # 0x0820/0x0880/0x08C0 7K FF (fmt 6)
    55756800: (7040, 3960, 7008, 3942, 16),  # 0x0820/0x0880/0x08C0 7K FF (fmt 15/16)
}

# Even-aligned (crop_x, crop_y) active origins inside CP Port-7 (+0x110) padded RDC canvas
# (preserves RGGB Bayer CFA phase). Applied only when cx+aw<=w and cy+ah<=h.
_MODE_CROP_ORIGIN: dict[int, tuple[int, int]] = {
    0x5002: (6, 4),
    0x5220: (6, 16),
    0x0821: (12, 8),
    0x0823: (12, 8),
    0x0822: (12, 8),
    0x0882: (12, 8),
    0x0820: (12, 8),
    0x0880: (12, 8),
    0x08C0: (12, 8),
}

# Rescue map for early SRAW files recorded with active width instead of CP Port-7 RDC stride.
# Maps (mode_key, legacy_w, legacy_h) -> (true_rdc_w, crop_x, crop_y, active_w).
_LEGACY_STRIDE_FIX: dict[tuple[int, int, int], tuple[int, int, int, int]] = {
    (0x0821, 4672, 2628): (4736, 12, 8, 4672),
    (0x0823, 4672, 3114): (4736, 12, 8, 4672),
    (0x0822, 5024, 3350): (5056, 12, 8, 5024),
    (0x0882, 5760, 3240): (5824, 12, 8, 5760),
    (0x5220, 3200, 1792): (3264, 6, 16, 3200),
}

# ---------- SRAW v3 Binary Struct Definitions ----------

SRAW_FILE_MAGIC = b"A7M4SRAW"
SRAW_FRAME_MAGIC = 0x334D5246              # "FRM3" LE
SRAW_INDX_MAGIC = b"A7M4INDX"
SRAW_HDR_BYTES = 4096
SRAW_FRAME_HDR_BYTES = 64

# SRAW v3.1 STLV header extension (sector 0: 416..447, sector 1+: 512..4095)
SRAW_STLV_OFFSET = 416
SRAW_STLV_DATA_OFFSET = 512
SRAW_STLV_MAX_PAYLOAD = SRAW_HDR_BYTES - SRAW_STLV_DATA_OFFSET  # 3584 B
SRAW_STLV_MAGIC = b"STLV"
SRAW_STLV_VERSION = 1
STLV_SEQ_HW_VFC_SKIP = 1
STLV_FLAG_DROP_ON_TRIM = 1 << 0
STLV_TAG_TCMX = 0x0001
STLV_TAG_GEOM = 0x0003
_STLV_BOUND_HDR_RANGES = ((40, 48), (100, 112), (208, 240), (264, 272), (400, 412))

_HDR_CORE = struct.Struct("<8sIIIIIIQQIIII")                    # 0..63   (64 B)
_HDR_P0 = struct.Struct("<IIIIIIIIiIQIHHI""I16s32s32s32s24sQ") # 64..271 (208 B)
_HDR_P1 = struct.Struct("<64sIIIIHHhBBbbBB")                   # 272..363 (92 B)
_HDR_P2 = struct.Struct("<QIfffffhHIIII")                      # 364..415 (52 B)
_FRAME_P0 = struct.Struct("<IIIHBBQQ")                         # +0..31  (32 B)
_FRAME_P1 = struct.Struct("<IIIHHhHbbBBII")                    # +32..63 (32 B)
_INDX_HDR = struct.Struct("<8sIIIIQ")                          # 32 B
_INDX_ENT = struct.Struct("<QIHBB")                            # 16 B
_GYRO_SLOT = struct.Struct("<IIIhhhHBBBBI")                    # 28 B + scnt * 12 B

P1_FLAG_PRESENT = 1 << 0
P1_FLAG_ISO_VALID = 1 << 1
P1_FLAG_SHUTTER_VALID = 1 << 2
P1_FLAG_FNUM_VALID = 1 << 3
P1_FLAG_FOCAL_VALID = 1 << 4
P1_FLAG_EV_VALID = 1 << 5
P1_FLAG_WB_VALID = 1 << 6
P1_FLAG_LENS_VALID = 1 << 7
P1_FLAG_ISO_AUTO = 1 << 8

_CM1_ILCE7M4_BYTES = b"".join(
    struct.pack("<ii", v, 10000)
    for v in (17382, -4917, -1473, -4268, 11687, 2176, -971, 2286, 7932)
)
_CAM_TO_SRGB = np.array(
    [[1.718, -0.562, -0.155], [-0.186, 1.610, -0.424], [0.001, -0.460, 1.459]],
    dtype=np.float32,
)


def _fnv1a_64(data: bytes | memoryview, init: int = 14695981039346656037) -> int:
    h = init
    prime = 1099511628211
    mask = 0xFFFFFFFFFFFFFFFF
    for b in data:
        h = ((h ^ b) * prime) & mask
    return h


def parse_stlv_header(raw: bytes | bytearray | memoryview, file_size: int) -> dict[str, Any]:
    """3-state SRAW v3.1 STLV parser ('absent' | 'intact' | 'legacy_trimmed' | 'corrupt')."""
    if file_size < SRAW_HDR_BYTES or len(raw) < SRAW_HDR_BYTES:
        return {"status": "absent", "seq_mode": 0, "records": []}
    if bytes(raw[0:8]) != SRAW_FILE_MAGIC or struct.unpack_from("<I", raw, 8)[0] != 3:
        return {"status": "absent", "seq_mode": 0, "records": []}
    magic = bytes(raw[SRAW_STLV_OFFSET : SRAW_STLV_OFFSET + 4])
    if magic == b"\x00\x00\x00\x00":
        return {"status": "absent", "seq_mode": 0, "records": []}
    if magic != SRAW_STLV_MAGIC:
        return {"status": "corrupt", "seq_mode": 0, "records": []}
    _, ver, rec_state, seq_mode, payload_bytes, reserved, bound_hash, stored_crc = struct.unpack_from(
        "<4sHBBIIQQ", raw, SRAW_STLV_OFFSET
    )
    if ver != SRAW_STLV_VERSION or reserved != 0 or (payload_bytes & 7) != 0 or payload_bytes > SRAW_STLV_MAX_PAYLOAD:
        return {"status": "corrupt", "seq_mode": 0, "records": []}
    mv = memoryview(raw)
    crc = _fnv1a_64(mv[SRAW_STLV_OFFSET : SRAW_STLV_OFFSET + 24])
    crc = _fnv1a_64(mv[SRAW_STLV_DATA_OFFSET : SRAW_STLV_DATA_OFFSET + payload_bytes], init=crc)
    if crc != stored_crc:
        return {"status": "corrupt", "seq_mode": 0, "records": []}
    end = SRAW_STLV_DATA_OFFSET + payload_bytes
    pos = SRAW_STLV_DATA_OFFSET
    recs: list[tuple[int, bytes, int]] = []
    while pos < end:
        if pos + 8 > end:
            return {"status": "corrupt", "seq_mode": 0, "records": []}
        tag, length, flags = struct.unpack_from("<IHH", raw, pos)
        padded = (length + 7) & ~7
        if pos + 8 + padded > end:
            return {"status": "corrupt", "seq_mode": 0, "records": []}
        recs.append((tag, bytes(raw[pos + 8 : pos + 8 + length]), flags))
        pos += 8 + padded
    bh = 14695981039346656037
    for s, e in _STLV_BOUND_HDR_RANGES:
        bh = _fnv1a_64(mv[s:e], init=bh)
    if bh == bound_hash:
        return {"status": "intact", "recording_state": rec_state, "seq_mode": seq_mode, "records": recs}
    kept = [(t, d, f) for (t, d, f) in recs if (f & STLV_FLAG_DROP_ON_TRIM) == 0]
    return {
        "status": "legacy_trimmed",
        "recording_state": rec_state,
        "seq_mode": seq_mode,
        "dropped_count": len(recs) - len(kept),
        "records": kept,
    }


def _unpack_frame_p1(p1_raw: bytes | None, clip_lens: str, fallback: dict | None) -> dict | None:
    if not p1_raw or len(p1_raw) < 32:
        return fallback
    iso, ss_n, ss_d, fn100, fl10, ev100, wbk, ab, gm, wbm, expm, flags, _lmb = _FRAME_P1.unpack_from(p1_raw, 0)
    if not (flags & P1_FLAG_PRESENT):
        return fallback
    return {
        "flags": flags, "iso": iso, "shutter_num": ss_n, "shutter_den": ss_d,
        "fnumber_x100": fn100, "focal_mm_x10": fl10, "ev_x100": ev100,
        "wb_kelvin": wbk, "wb_ab": ab, "wb_gm": gm, "wb_mode": wbm, "exp_mode": expm,
        "lens_model": clip_lens,
    }


# ---------- Fast Hardware RAW Frame Decoders ----------

def _decode_rdc_b14_x2(buf: bytes | np.ndarray, width: int, height: int) -> tuple[np.ndarray, np.ndarray, int, int]:
    if width % 64 != 0 or height % 2 != 0:
        raise ValueError(f"RDC geometry must have W%64==0 and H%2==0, got {width}x{height}")
    expected = width * height
    raw = np.frombuffer(buf, dtype=np.uint8) if isinstance(buf, (bytes, bytearray, memoryview)) else buf
    if raw.size < expected:
        raise ValueError(f"Buffer too small: {raw.size} < {expected}")

    rows_half, cols_tile = height // 2, width // 64
    halves = np.ascontiguousarray(
        raw[:expected].reshape(rows_half, cols_tile, 8, 2, 8).transpose(0, 1, 3, 2, 4)
    ).reshape(-1, 64)
    n = halves.shape[0]
    w0 = halves[:, :8].view("<u8").ravel()

    # Ch B (Green, 8-bit delta)
    b_step = ((w0 >> 59) & 0xF).astype(np.intp)
    b_b14_x2 = (((w0 >> 45) & 0x3FFF) << 1).astype(np.int32)
    b_imin = ((w0 >> 40) & 31).astype(np.intp)
    vb32 = np.empty((n, 32), dtype=np.uint8)
    vb32[:, :31] = halves[:, _IDX_B_ARR]
    vb32[:, 31] = 0
    b_x2 = np.take_along_axis(vb32, _IMIN_GATHER[b_imin], axis=1).astype(np.int32)
    b_x2 *= _SCALE14_X2[b_step][:, None]
    b_x2 += b_b14_x2[:, None]

    # Ch A (Red/Blue, 7-bit delta): pure uint8 7-byte group extraction
    a_step = ((w0 >> 28) & 0xF).astype(np.intp)
    a_b14_x2 = (((w0 >> 14) & 0x3FFF) << 1).astype(np.int32)
    a_imin = ((w0 >> 9) & 31).astype(np.intp)
    buf29 = np.empty((n, 29), dtype=np.uint8)
    buf29[:, 0] = halves[:, 1] & 1
    buf29[:, 1] = halves[:, 0]
    buf29[:, 2:28] = halves[:, _IDX_A_ARR]
    buf29[:, 28] = 0
    g = np.lib.stride_tricks.as_strided(buf29, shape=(n, 4, 8), strides=(29, 7, 1))
    va32 = np.empty((n, 4, 8), dtype=np.uint8)
    va32[:, :, 0] = ((g[:, :, 0] << 6) | (g[:, :, 1] >> 2)) & 0x7F
    va32[:, :, 1] = ((g[:, :, 1] << 5) | (g[:, :, 2] >> 3)) & 0x7F
    va32[:, :, 2] = ((g[:, :, 2] << 4) | (g[:, :, 3] >> 4)) & 0x7F
    va32[:, :, 3] = ((g[:, :, 3] << 3) | (g[:, :, 4] >> 5)) & 0x7F
    va32[:, :, 4] = ((g[:, :, 4] << 2) | (g[:, :, 5] >> 6)) & 0x7F
    va32[:, :, 5] = ((g[:, :, 5] << 1) | (g[:, :, 6] >> 7)) & 0x7F
    va32[:, :, 6] = g[:, :, 6] & 0x7F
    va32[:, :, 7] = (g[:, :, 7] >> 1) & 0x7F
    va32 = va32.reshape(n, 32)
    va32[:, 31] = 0
    a_x2 = np.take_along_axis(va32, _IMIN_GATHER[a_imin], axis=1).astype(np.int32)
    a_x2 *= _SCALE14_X2[a_step][:, None]
    a_x2 += a_b14_x2[:, None]
    return a_x2, b_x2, rows_half, cols_tile


def _interleave_rggb(a_ch: np.ndarray, b_ch: np.ndarray, rows_half: int, cols_tile: int) -> np.ndarray:
    a_grid = a_ch.reshape(rows_half, cols_tile, 2, 32)
    b_grid = b_ch.reshape(rows_half, cols_tile, 2, 32)
    bayer = np.empty((rows_half, 2, cols_tile, 32, 2), dtype=a_ch.dtype)
    bayer[:, 0, :, :, 0] = a_grid[:, :, 0, :]
    bayer[:, 0, :, :, 1] = b_grid[:, :, 0, :]
    bayer[:, 1, :, :, 0] = b_grid[:, :, 1, :]
    bayer[:, 1, :, :, 1] = a_grid[:, :, 1, :]
    return bayer.reshape(rows_half * 2, cols_tile * 64)


def decode_rdc_frame_u16(buf: bytes | np.ndarray, width: int, height: int) -> np.ndarray:
    """Fast bit-exact format-6 RDC decoder returning 2D RGGB Bayer uint16 (H, W)."""
    a_x2, b_x2, rows_half, cols_tile = _decode_rdc_b14_x2(buf, width, height)
    np.minimum(a_x2, 32768, out=a_x2)
    np.minimum(b_x2, 32768, out=b_x2)
    return _interleave_rggb(_INV_COMPAND_LUT_U16[a_x2], _INV_COMPAND_LUT_U16[b_x2], rows_half, cols_tile)


def decode_rdc_frame(buf: bytes | np.ndarray, width: int, height: int, linearize: bool = True) -> np.ndarray:
    """Float32 format-6 RDC decoder (linearize=False returns half-integer b14 values)."""
    if linearize:
        return decode_rdc_frame_u16(buf, width, height).astype(np.float32)
    a_x2, b_x2, rows_half, cols_tile = _decode_rdc_b14_x2(buf, width, height)
    return _interleave_rggb(a_x2.astype(np.float32) * 0.5, b_x2.astype(np.float32) * 0.5, rows_half, cols_tile)


def decode_uncompressed_u16_frame_raw(
    buf: bytes | np.ndarray, width: int, height: int, fmt16_interleave_bytes: int = -1,
) -> np.ndarray:
    """Zero-float decoder for format 13..16 uncompressed 16-bit LE Bayer RAW -> contiguous uint16 (H, W)."""
    expected = width * height * 2
    raw = np.frombuffer(buf, dtype=np.uint8) if isinstance(buf, (bytes, bytearray, memoryview)) else buf
    if raw.size < expected:
        raise ValueError(f"Uncompressed RAW buffer too small: {raw.size} < {expected}")
    interleave = 4 if fmt16_interleave_bytes < 0 else fmt16_interleave_bytes
    if interleave > 0:
        if interleave % 2 != 0:
            raise ValueError("fmt16_interleave_bytes must be even")
        px = interleave // 2
        if width % px != 0 or height % 2 != 0:
            raise ValueError(f"Geometry {width}x{height} incompatible with interleave {interleave} B")
        pairs = raw[:expected].view("<u2").reshape(height // 2, width // px, 2, px)
        return np.ascontiguousarray(pairs.transpose(0, 2, 1, 3)).reshape(height, width)
    return np.ascontiguousarray(raw[:expected].view("<u2").reshape(height, width))


def decode_raw_frame_u16(
    buf: bytes | np.ndarray, width: int, height: int, raw_fmt: int = 6, fmt16_interleave_bytes: int = -1,
) -> np.ndarray:
    if raw_fmt in (0, 6):
        return decode_rdc_frame_u16(buf, width, height)
    if raw_fmt in (13, 14, 15, 16):
        return decode_uncompressed_u16_frame_raw(buf, width, height, fmt16_interleave_bytes=fmt16_interleave_bytes)
    raise ValueError(f"Unsupported RAW format {raw_fmt}; expected 6 or 13..16")


def detect_white_level(bayer: np.ndarray, raw_fmt: int, override: int = 0) -> int:
    if override > 0:
        return override
    if raw_fmt in (0, 6, 15, 16):
        return 65535
    return 16383 if int(np.max(bayer)) <= 16383 else 65535


# ---------- SMPTE 12M / ST 12-3 Timecode (NDF + Drop-Frame) & CinemaDNG 1.4 Writer ----------

def _decode_bcd_u8(b: int) -> int:
    return min(9, (b >> 4) & 0xF) * 10 + min(9, b & 0xF)


def _decode_smpte_parts(tc_bcd: int, tb: int) -> tuple[int, int, int, int, bool]:
    ff_raw = tc_bcd & 0xFF
    if tb > 30:
        df_flag = (ff_raw & 0x80) != 0
        ff_bcd = ff_raw & 0x7F
    else:
        df_flag = (ff_raw & 0x40) != 0
        ff_bcd = ff_raw & 0x3F
    ff = min(max(0, tb - 1), _decode_bcd_u8(ff_bcd))
    ss = min(59, _decode_bcd_u8((tc_bcd >> 8) & 0xFF))
    mm = min(59, _decode_bcd_u8((tc_bcd >> 16) & 0xFF))
    hh = min(23, _decode_bcd_u8((tc_bcd >> 24) & 0xFF))
    return hh, mm, ss, ff, df_flag


def decode_smpte_timecode_bcd(tc_bcd: int, fps_num: int, fps_den: int) -> int:
    tb = max(1, int(round(fps_num / max(1, fps_den))))
    if tb >= 100:
        tb //= 2
    hh, mm, ss, ff, df = _decode_smpte_parts(tc_bcd, tb)
    if df and tb in (30, 60):
        drop_cnt = 4 if tb == 60 else 2
        fpm_ten = 10 * 60 * tb - 9 * drop_cnt
        fpm_one = 60 * tb - drop_cnt
        total_mins = hh * 60 + mm
        adj = drop_cnt if ((total_mins % 10) != 0 and ss == 0 and ff >= drop_cnt) else 0
        return (total_mins // 10) * fpm_ten + (total_mins % 10) * fpm_one + ss * tb + ff - adj
    return ((hh * 3600 + mm * 60 + ss) * tb) + ff


def encode_smpte_timecode_bcd(
    frame_idx: int,
    fps_num: int,
    fps_den: int,
    start_tc_bcd: int = 0,
    force_df: bool | None = None,
) -> bytes:
    raw_tb = max(1, int(round(fps_num / max(1, fps_den))))
    halved = raw_tb >= 100
    tb = max(1, raw_tb // 2) if halved else raw_tb
    hh, mm, ss, ff, hdr_df = _decode_smpte_parts(start_tc_bcd, tb)
    df_enabled = (hdr_df if force_df is None else bool(force_df)) and tb in (30, 60)
    # SMPTE ST 12-3: for HFR >=100p, timecode advances 1 tick per frame pair so TC matches real time & BWF WAV.
    step = (max(0, int(frame_idx)) // 2) if halved else max(0, int(frame_idx))

    if df_enabled:
        drop_cnt = 4 if tb == 60 else 2
        fpm_ten = 10 * 60 * tb - 9 * drop_cnt
        fpm_one = 60 * tb - drop_cnt
        frames_per_day = 24 * 6 * fpm_ten
        total_mins = hh * 60 + mm
        adj = drop_cnt if ((total_mins % 10) != 0 and ss == 0 and ff >= drop_cnt) else 0
        cur_df = (total_mins // 10) * fpm_ten + (total_mins % 10) * fpm_one + ss * tb + ff - adj
        rem = (cur_df + step) % frames_per_day
        ten_blocks, rem = divmod(rem, fpm_ten)
        if rem < 60 * tb:
            sub_min, sub_rem = 0, rem
        else:
            after_min0 = rem - 60 * tb
            sub_min = 1 + after_min0 // fpm_one
            sub_rem = after_min0 % fpm_one + drop_cnt
        mins = ten_blocks * 10 + sub_min
        nhh, nmm = divmod(mins, 60)
        nss, nff = divmod(sub_rem, tb)
    else:
        total = (((hh * 60 + mm) * 60 + ss) * tb + ff + step) % (24 * 3600 * tb)
        total_sec, nff = divmod(total, tb)
        total_min, nss = divmod(total_sec, 60)
        nhh, nmm = divmod(total_min, 60)
        nhh %= 24

    if df_enabled and tb == 60:
        pair_ff = nff // 2
        odd_bit = (nff & 1) << 7
        ff_byte = (((pair_ff // 10) << 4) | (pair_ff % 10)) | 0x40 | odd_bit
    elif df_enabled:
        ff_byte = (((nff // 10) << 4) | (nff % 10)) | 0x40
    else:
        ff_byte = ((nff // 10) << 4) | (nff % 10)
    return bytes([
        ff_byte,
        ((nss // 10) << 4) | (nss % 10),
        ((nmm // 10) << 4) | (nmm % 10),
        ((nhh // 10) << 4) | (nhh % 10),
        0, 0, 0, 0,
    ])


def _pack_ifd(entries: list[tuple[int, int, int, bytes]], base_off: int) -> tuple[bytearray, bytearray, dict[int, int]]:
    extra_off = base_off + 2 + len(entries) * 12 + 4
    ifd_buf = bytearray(struct.pack("<H", len(entries)))
    extra = bytearray()
    pos: dict[int, int] = {}
    for tag, typ, cnt, val in entries:
        pos[tag] = len(ifd_buf)
        if len(val) <= 4:
            ifd_buf.extend(struct.pack("<HHI", tag, typ, cnt))
            ifd_buf.extend(val.ljust(4, b"\x00"))
        else:
            if len(extra) & 1:
                extra.append(0)
            off = extra_off + len(extra)
            extra.extend(val)
            ifd_buf.extend(struct.pack("<HHII", tag, typ, cnt, off))
    ifd_buf.extend(b"\x00\x00\x00\x00")
    return ifd_buf, extra, pos


def _crop_bayer_active(
    bayer: np.ndarray,
    active_wh: tuple[int, int] | None,
    crop_origin: tuple[int, int] = (0, 0),
) -> np.ndarray:
    if active_wh is None:
        return bayer
    h, w = bayer.shape
    aw, ah = min(w, active_wh[0]) & ~1, min(h, active_wh[1]) & ~1
    cx = (crop_origin[0] & ~1) if (crop_origin[0] >= 0 and (crop_origin[0] & ~1) + aw <= w) else 0
    cy = (crop_origin[1] & ~1) if (crop_origin[1] >= 0 and (crop_origin[1] & ~1) + ah <= h) else 0
    if cx == 0 and cy == 0 and aw == w and ah == h:
        return bayer
    return bayer[cy : cy + ah, cx : cx + aw]


def write_dng(
    path: str | Path,
    bayer_u16: np.ndarray,
    black_level: int = 512,
    white_level: int = 65535,
    as_shot_neutral: tuple[float, float, float] | None = None,
    active_wh: tuple[int, int] | None = None,
    crop_origin: tuple[int, int] = (0, 0),
    baseline_exposure: float | None = None,
    fps_rational: tuple[int, int] | None = None,
    frame_idx: int = 0,
    start_tc_bcd: int = 0,
    reel_name: str = "",
    datetime_str: str = "",
    p1_meta: dict | None = None,
    raw_fmt: int = 6,
    bit_depth: int = 0,
    orientation: int = 1,
    force_df: bool | None = None,
) -> None:
    """Write a standard uncompressed 16-bit RGGB CFA DNG 1.4 file (DaVinci Resolve / ACR ready)."""
    bayer_u16 = _crop_bayer_active(bayer_u16, active_wh, crop_origin)
    if bayer_u16.dtype != np.dtype("<u2") or not bayer_u16.flags.c_contiguous:
        bayer_u16 = np.ascontiguousarray(bayer_u16, dtype="<u2")
    h, w = bayer_u16.shape

    as_shot_neutral = as_shot_neutral or (1.0, 1.0, 1.0)
    if baseline_exposure is None:
        # Decouple BaselineExposure from WhiteLevel: BIONZ XR 16-bit RDC6/RAW16 uses +1.5 EV; 14-bit native uses 0.0 EV
        baseline_exposure = 1.5 if (raw_fmt in (0, 6, 15, 16) or bit_depth >= 16) else 0.0
    eff_orient = orientation if 1 <= orientation <= 8 else 1

    dt_tiff = (
        (datetime_str[:10].replace("-", ":") + datetime_str[10:19]).encode("ascii", "ignore") + b"\x00"
        if datetime_str else b""
    )
    exif_entries: list[tuple[int, int, int, bytes]] = []
    if p1_meta:
        fl = int(p1_meta.get("flags", 0))
        ss_n, ss_d = int(p1_meta.get("shutter_num", 0)), int(p1_meta.get("shutter_den", 0))
        fn100, iso = int(p1_meta.get("fnumber_x100", 0)), int(p1_meta.get("iso", 0))
        fl10, ev100 = int(p1_meta.get("focal_mm_x10", 0)), int(p1_meta.get("ev_x100", 0))
        wbm, lens = int(p1_meta.get("wb_mode", 0)), str(p1_meta.get("lens_model", "") or "")
        if (fl & P1_FLAG_SHUTTER_VALID) and ss_n > 0 and ss_d > 0:
            exif_entries.append((33434, 5, 1, struct.pack("<II", ss_n, ss_d)))
        if (fl & P1_FLAG_FNUM_VALID) and fn100 > 0:
            exif_entries.append((33437, 5, 1, struct.pack("<II", fn100, 100)))
        if (fl & P1_FLAG_ISO_VALID) and iso > 0:
            exif_entries.append((34855, 3, 1, struct.pack("<HH", min(iso, 65535), 0)))
            exif_entries.append((34864, 3, 1, struct.pack("<HH", 2, 0)))
            exif_entries.append((34867, 4, 1, struct.pack("<I", iso)))
        if fl & P1_FLAG_EV_VALID:
            exif_entries.append((37380, 10, 1, struct.pack("<ii", ev100, 100)))
        if (fl & P1_FLAG_FOCAL_VALID) and fl10 > 0:
            exif_entries.append((37386, 5, 1, struct.pack("<II", fl10, 10)))
        if fl & P1_FLAG_WB_VALID:
            exif_entries.append((41987, 3, 1, struct.pack("<HH", 0 if wbm == 0 else 1, 0)))
        if lens:
            lb = lens.encode("ascii", "ignore") + b"\x00"
            exif_entries.append((42036, 2, len(lb), lb))
    if dt_tiff:
        exif_entries.append((36867, 2, len(dt_tiff), dt_tiff))
        exif_entries.append((36868, 2, len(dt_tiff), dt_tiff))
    has_exif = bool(exif_entries)
    if has_exif:
        exif_entries.append((36864, 7, 4, b"0231"))
        exif_entries.sort(key=lambda e: e[0])

    make_b, model_b, uniq_b = b"SONY\x00", b"ILCE-7M4\x00", b"Sony ILCE-7M4 RDC-RAW\x00"
    as_shot_b = b"".join(struct.pack("<II", max(1, int(round(v * 10000))), 10000) for v in as_shot_neutral)
    entries: list[tuple[int, int, int, bytes]] = [
        (254, 4, 1, struct.pack("<I", 0)),
        (256, 4, 1, struct.pack("<I", w)),
        (257, 4, 1, struct.pack("<I", h)),
        (258, 3, 1, struct.pack("<HH", 16, 0)),
        (259, 3, 1, struct.pack("<HH", 1, 0)),
        (262, 3, 1, struct.pack("<HH", 32803, 0)),
        (271, 2, len(make_b), make_b),
        (272, 2, len(model_b), model_b),
        (273, 4, 1, struct.pack("<I", 0)),
        (274, 3, 1, struct.pack("<HH", eff_orient, 0)),
        (277, 3, 1, struct.pack("<HH", 1, 0)),
        (278, 4, 1, struct.pack("<I", h)),
        (279, 4, 1, struct.pack("<I", bayer_u16.nbytes)),
        (284, 3, 1, struct.pack("<HH", 1, 0)),
        (33421, 3, 2, struct.pack("<HH", 2, 2)),
        (33422, 1, 4, b"\x00\x01\x01\x02"),
        (50706, 1, 4, b"\x01\x04\x00\x00"),
        (50707, 1, 4, b"\x01\x04\x00\x00"),
        (50708, 2, len(uniq_b), uniq_b),
        (50714, 4, 1, struct.pack("<I", black_level)),
        (50717, 4, 1, struct.pack("<I", white_level)),
        (50719, 4, 2, struct.pack("<II", 0, 0)),
        (50720, 4, 2, struct.pack("<II", w, h)),
        (50721, 10, 9, _CM1_ILCE7M4_BYTES),
        (50728, 5, 3, as_shot_b),
        (50730, 10, 1, struct.pack("<ii", int(round(baseline_exposure * 100)), 100)),
        (50778, 3, 1, struct.pack("<HH", 21, 0)),
        (50829, 4, 4, struct.pack("<IIII", 0, 0, h, w)),
    ]
    if dt_tiff:
        entries.append((306, 2, len(dt_tiff), dt_tiff))
    if has_exif:
        entries.append((34665, 4, 1, struct.pack("<I", 0)))
    if fps_rational and fps_rational[0] > 0 and fps_rational[1] > 0:
        fn, fd = fps_rational
        entries.append((51043, 1, 8, encode_smpte_timecode_bcd(frame_idx, fn, fd, start_tc_bcd, force_df=force_df)))
        entries.append((51044, 10, 1, struct.pack("<ii", int(fn), int(fd))))
    if reel_name:
        rb = reel_name.encode("ascii", "ignore") + b"\x00"
        entries.append((51081, 2, len(rb), rb))
    entries.sort(key=lambda e: e[0])

    ifd_buf, extra, pos = _pack_ifd(entries, 8)
    if has_exif:
        if len(extra) & 3:
            extra.extend(b"\x00" * (4 - (len(extra) & 3)))
        exif_off = 8 + len(ifd_buf) + len(extra)
        struct.pack_into("<I", ifd_buf, pos[34665] + 8, exif_off)
        e_ifd, e_ext, _ = _pack_ifd(exif_entries, exif_off)
        extra.extend(e_ifd)
        extra.extend(e_ext)

    pixel_off = 8 + len(ifd_buf) + len(extra)
    if pixel_off & 15:
        pad = 16 - (pixel_off & 15)
        extra.extend(b"\x00" * pad)
        pixel_off += pad
    struct.pack_into("<I", ifd_buf, pos[273] + 8, pixel_off)

    hdr = bytearray(struct.pack("<2sHI", b"II", 42, 8))
    hdr.extend(ifd_buf)
    hdr.extend(extra)
    with open(path, "wb") as f:
        f.write(hdr)
        f.write(memoryview(bayer_u16))


def render_preview_png(
    path: str | Path, bayer: np.ndarray, black_level: float = 512.0,
    active_wh: tuple[int, int] | None = None, crop_origin: tuple[int, int] = (0, 0),
) -> None:
    """Fast half-res sRGB PNG preview from linear RGGB Bayer array (uint16 or float32)."""
    from PIL import Image

    bayer = _crop_bayer_active(bayer, active_wh, crop_origin)
    bf = bayer.astype(np.float32, copy=False)
    r = np.maximum(0.0, bf[0::2, 0::2] - black_level)
    g = np.maximum(0.0, 0.5 * (bf[0::2, 1::2] + bf[1::2, 0::2]) - black_level)
    b = np.maximum(0.0, bf[1::2, 1::2] - black_level)
    rgb = np.maximum(0.0, np.einsum("ij,...j->...i", _CAM_TO_SRGB, np.stack([r, g, b], axis=-1)))
    hi = max(1.0, float(np.percentile(rgb, 99.5)))
    rgb = np.clip(rgb / hi, 0.0, 1.0)
    srgb = np.where(rgb <= 0.0031308, rgb * 12.92, 1.055 * np.power(rgb, 1.0 / 2.4) - 0.055)
    Image.fromarray(np.clip(srgb * 255.0 + 0.5, 0, 255).astype(np.uint8), mode="RGB").save(path)


# ---------- SRAW v3 Header, O(1) A7M4INDX & Streaming Inline P2 Gyro ----------

def parse_sraw_header(sraw_path: Path) -> dict[str, Any]:
    file_size = sraw_path.stat().st_size
    with open(sraw_path, "rb") as f:
        raw = f.read(SRAW_HDR_BYTES)
        if len(raw) >= 68:
            hsz_probe = struct.unpack_from("<I", raw, 64)[0]
            if 4096 < hsz_probe <= 65536 and hsz_probe <= file_size:
                raw += f.read(hsz_probe - len(raw))
    if len(raw) < 416:
        raise ValueError("Truncated SRAW v3 header")
    magic, ver, mode_key, w, h, aw, ah, fb, nf, fmt, fn, fd, vfc_us = _HDR_CORE.unpack_from(raw, 0)
    if magic != SRAW_FILE_MAGIC:
        raise ValueError(f"Bad SRAW magic: {magic!r}")
    if ver != 3:
        raise ValueError(f"Unsupported SRAW version {ver}; expected SRAW v3")

    (
        hsz, fhsz, _cfa, blk, wht, bd, wb_flags, _svfc, sadj, tc, bref,
        asr, ach, abits, _sm, wbk, _mk, _md, cl, wv, dt, index_off,
    ) = _HDR_P0.unpack_from(raw, 64)
    (
        lens_b, p1_fl, c_iso, c_ssn, c_ssd, c_fn100, c_fl10, c_ev100,
        c_wbm, c_expm, c_ab, c_gm, _c_ia, _c_la,
    ) = _HDR_P1.unpack_from(raw, 272)
    (
        clip_uid, ghz, gscale, ascale, oax, oay, oaz,
        gdly, gres, gslots, gsamples, gseq0, ring_drops,
    ) = _HDR_P2.unpack_from(raw, 364)
    stlv = parse_stlv_header(raw, file_size)

    lens_str = lens_b.split(b"\x00", 1)[0].decode("ascii", "ignore").strip()
    clip_p1 = {
        "flags": p1_fl, "iso": c_iso, "shutter_num": c_ssn, "shutter_den": c_ssd,
        "fnumber_x100": c_fn100, "focal_mm_x10": c_fl10, "ev_x100": c_ev100,
        "wb_kelvin": wbk, "wb_mode": c_wbm, "exp_mode": c_expm,
        "wb_ab": c_ab, "wb_gm": c_gm, "lens_model": lens_str,
    } if (p1_fl & P1_FLAG_PRESENT) else None

    return {
        "path": sraw_path, "file_size": file_size, "version": ver, "mode_key": mode_key,
        "width": w, "height": h, "active_w": aw or w, "active_h": ah or h,
        "frame_bytes": fb, "header_frames": nf, "raw_fmt": fmt or (16 if fb >= w * h * 2 else 6),
        "fps_num": fn, "fps_den": fd, "vfc_period_us": vfc_us,
        "header_size": hsz if (416 <= hsz <= 65536) else SRAW_HDR_BYTES,
        "frame_hdr_size": max(SRAW_FRAME_HDR_BYTES, fhsz),
        "black_level": blk, "white_level": wht, "bit_depth": bd, "wb_flags": wb_flags,
        "sync_adj_frames": sadj, "start_tc_bcd": tc, "bext_ref": bref,
        "audio_sr": asr, "audio_ch": ach, "audio_bits": abits, "wb_kelvin": wbk,
        "reel_name": cl.split(b"\x00", 1)[0].decode("ascii", "ignore").strip() or sraw_path.stem,
        "wav_name": wv.split(b"\x00", 1)[0].decode("ascii", "ignore").strip(),
        "datetime_str": dt.split(b"\x00", 1)[0].decode("ascii", "ignore").strip(),
        "index_off": index_off, "clip_uid": clip_uid, "ring_drops": ring_drops,
        "clip_lens_model": lens_str, "clip_p1": clip_p1, "stlv": stlv,
        "gyro_calib": {
            "hz": ghz or 2000,
            "scale_gyro": gscale if gscale > 1.0 else 65.5,
            "scale_accel": ascale if ascale > 1.0 else 8192.0,
            "accel_offset": (oax, oay, oaz),
            "dly_us": gdly if ghz else 1056,
            "ts_res_us": max(1, gres),
            "slots_total": gslots,
            "samples_total": gsamples,
            "first_lmb_seq": gseq0,
        },
    }


def load_sraw_index(sraw_path: Path, meta: dict[str, Any]) -> tuple[list[tuple[int, int, int, int, int]], bytes, bool]:
    """Load O(1) A7M4INDX frame table (entries, tail_gyro_bytes, used_index); falls back to FRM3 scan on power-loss."""
    index_off = meta["index_off"]
    file_size = meta["file_size"]
    header_size = meta["header_size"]
    fhsz = meta["frame_hdr_size"]

    if header_size <= index_off <= file_size - _INDX_HDR.size:
        with open(sraw_path, "rb") as f:
            f.seek(index_off)
            ihdr = f.read(_INDX_HDR.size)
            magic, ver, count, ent_sz, tail_gbytes, stored_crc = _INDX_HDR.unpack(ihdr)
            if magic == SRAW_INDX_MAGIC and ver == 1 and ent_sz == _INDX_ENT.size:
                ent_len = count * ent_sz
                need_blob = ent_len + tail_gbytes
                if index_off + _INDX_HDR.size + need_blob <= file_size:
                    blob = f.read(need_blob)
                    if len(blob) == need_blob and _fnv1a_64(blob) == stored_crc:
                        mv = memoryview(blob)
                        entries = list(_INDX_ENT.iter_unpack(mv[:ent_len]))
                        return entries, bytes(mv[ent_len:]), True

    # Power-loss / corrupt-index recovery via sequential FRM3 chunk scan up to EOF
    # (never clamp data_end to a potentially corrupted index_off; FRM3 magic check stops at A7M4INDX).
    entries = []
    data_end = file_size
    with open(sraw_path, "rb") as f:
        f.seek(header_size)
        while f.tell() + fhsz <= data_end:
            foff = f.tell()
            fh = f.read(fhsz)
            if len(fh) < fhsz:
                break
            fmagic, _seq, plen, gbytes, gslots, flags, _ts, _h64 = _FRAME_P0.unpack_from(fh, 0)
            if fmagic != SRAW_FRAME_MAGIC or foff + fhsz + plen + gbytes > data_end:
                break
            entries.append((foff, plen, gbytes, gslots, flags))
            f.seek(plen + gbytes, 1)
    return entries, b"", False


def default_readout_ms(meta: dict[str, Any]) -> float:
    """Resolve rolling-shutter readout duration (ms) from SRAW mode_key & FPS.

    Values match CPAPP-B.BIN ROM timing tables (sub_130198) and real-device RTMD
    captures (0x5002 PAL=11.563 ms, 0x5220=8.961 ms, 0x0880 PAL=26.727 ms).
    """
    fnum = int(meta.get("fps_num", 0))
    fden = int(meta.get("fps_den", 0))
    fps = (float(fnum) / float(fden)) if (fnum > 0 and fden > 0) else 0.0
    is_pal = fps > 0.0 and (abs(fps - 25.0) < 0.5 or abs(fps - 50.0) < 0.5 or abs(fps - 100.0) < 0.5)
    is_24p = fps > 0.0 and abs(fps - 23.976) < 0.2
    mk = int(meta.get("mode_key", 0))

    if mk == 0x5002:
        return 11.563 if is_pal else 11.551
    if mk == 0x5220:
        return 8.961
    if mk in (0x0880, 0x0820):
        return 26.727 if is_pal else 26.734
    if mk == 0x08C0:
        return 26.727 if is_pal else 26.797
    if mk == 0x0821:
        return 13.012 if is_pal else 12.996
    if mk == 0x0882:
        return 18.898
    if mk == 0x0822:
        return 16.586 if is_pal else 16.566
    if mk == 0x0823:
        return 15.414 if is_pal else 15.398
    if mk == 0x0AE0:
        return 6.504 if is_pal else 6.523
    if mk == 0x0B20:
        return 8.910
    if mk == 0x0BC0:
        return 8.910 if is_pal else 8.934
    if mk == 0:
        w = int(meta.get("active_w") or meta.get("width") or 0)
        h = int(meta.get("active_h") or meta.get("height") or 0)
        if (w, h) in ((3504, 2336), (3520, 2336)):
            return 11.563 if is_pal else 11.551
        if (w, h) == (3200, 1792):
            return 8.961
        if (w, h) in ((7008, 3942), (7040, 3960)):
            if is_24p:
                return 26.797
            return 26.727 if is_pal else 26.734
        if (w, h) == (4672, 2628):
            return 13.012 if is_pal else 12.996
        if (w, h) == (5760, 3240):
            return 18.898
        if (w, h) == (5024, 3350):
            return 16.586 if is_pal else 16.566
        if (w, h) == (4672, 3114):
            return 15.414 if is_pal else 15.398
        if (w, h) in ((2334, 1314), (2368, 1322)):
            if fps >= 90.0:
                return 6.504 if is_pal else 6.523
            return 8.934 if is_24p else 8.910
    return 0.0


def export_gyro_gcsv(
    sraw_path: Path,
    meta: dict[str, Any],
    entries: list[tuple[int, int, int, int, int]],
    tail_gyro: bytes,
    out_gcsv: Path,
    orientation: str = "XYZ",
    readout_ms: float = 0.0,
) -> dict[str, Any] | None:
    """Stream all inline P2 gyro chunks + EOF tail gyro into a Gyroflow-native .gcsv sidecar (unlimited duration)."""
    cal = meta["gyro_calib"]
    hz_gyro = int(cal["hz"])
    scale_g = float(cal["scale_gyro"])
    scale_a = float(cal["scale_accel"])
    off_ax, off_ay, off_az = cal["accel_offset"]
    dly_us = int(cal["dly_us"])
    ts_res_us = int(cal["ts_res_us"])
    dt_us_nom = 1_000_000.0 / float(hz_gyro)
    fhsz = meta["frame_hdr_size"]
    slot_hdr_sz = _GYRO_SLOT.size

    slot_chunks: list[np.ndarray] = []
    bias_chunks: list[np.ndarray] = []
    time_chunks: list[np.ndarray] = []
    parsed_slots = 0
    t0_offset_us: float | None = None
    cur_t_us = 0.0
    prev_lseq: int | None = None

    def _consume_chunk(buf: bytes, max_slots: int | None) -> None:
        nonlocal parsed_slots, t0_offset_us, cur_t_us, prev_lseq
        mv = memoryview(buf)
        pos, total = 0, len(buf)
        local = 0
        while pos + slot_hdr_sz <= total and (max_slots is None or local < max_slots):
            lseq, _vf, fms_x1000, gbx, gby, gbz, vsub, scnt, vidx, _ef, _rsv, _fts = _GYRO_SLOT.unpack_from(mv, pos)
            if scnt == 0 or scnt > 44:
                break
            pos += slot_hdr_sz
            need = scnt * 12
            if pos + need > total:
                break
            slot_dur_us = float(fms_x1000) if (500 <= fms_x1000 <= 1_000_000) else (float(scnt) * dt_us_nom)
            if prev_lseq is not None:
                gap = (lseq - prev_lseq) & 0xFFFFFF
                if 1 < gap < 0x800000:
                    # Advance timeline across any missing/dropped LMB slots so subsequent IMU stays synced
                    cur_t_us += float(gap - 1) * slot_dur_us
            prev_lseq = lseq
            if t0_offset_us is None:
                # Match Sony libmpr.so ExecuteSerialize_Gyroscope (sub_19A36C):
                #   t_sample0_rel_vsync = +vsub * ts_res_us - vidx * dt_us_nom - dly_us
                #   => t(s) = cur_t_us + s * dt_us_nom - t0_offset_us
                t0_offset_us = (
                    float(vidx) * dt_us_nom - float(vsub * ts_res_us) + float(dly_us)
                    if (vidx != 0xFF and vidx < scnt)
                    else float(dly_us)
                )
            time_chunks.append(cur_t_us + np.arange(scnt, dtype=np.float64) * dt_us_nom)
            cur_t_us += float(scnt) * dt_us_nom
            slot_chunks.append(np.frombuffer(mv[pos:pos + need], dtype="<i2").reshape(scnt, 6).copy())
            bias_chunks.append(np.broadcast_to(np.array([gbx, gby, gbz], dtype=np.int32), (scnt, 3)))
            pos += need
            local += 1
            parsed_slots += 1

    with open(sraw_path, "rb") as f:
        for foff, plen, gbytes, gslots, _flags in entries:
            if gbytes > 0 and gslots > 0:
                f.seek(foff + fhsz + plen)
                chunk = f.read(gbytes)
                if len(chunk) == gbytes:
                    _consume_chunk(chunk, gslots)
    if tail_gyro:
        _consume_chunk(tail_gyro, None)

    if not slot_chunks:
        return None

    all_raw = np.concatenate(slot_chunks, axis=0)
    all_bias = np.concatenate(bias_chunks, axis=0)
    all_t_us = np.concatenate(time_chunks, axis=0)
    n_samples = all_raw.shape[0]
    t_arr = np.rint(all_t_us - (t0_offset_us or 0.0)).astype(np.int64)
    g_corr = all_raw[:, :3].astype(np.int32) - all_bias
    a_corr = np.round(all_raw[:, 3:6].astype(np.float64) - np.array([off_ax, off_ay, off_az]), 2)

    gscale_rads = (math.pi / 180.0) / scale_g
    ascale_g = 1.0 / scale_a
    header_lines = [
        "GYROFLOW IMU LOG",
        "version,1.3",
        "id,Sony_ILCE-7M4_RAW",
        f"orientation,{orientation}",
        f"note,Sony ILCE-7M4 SRAW v3 Native {hz_gyro}Hz Inline LMB IMU (dly={dly_us}us slots={parsed_slots})",
        "fwversion,6.02-v27",
        "vendor,Sony",
        f"videofilename,{meta['reel_name']}",
        f"lensprofile,{meta['clip_lens_model'] or 'Unknown'}",
        "tscale,0.000001",
        f"gscale,{gscale_rads:.10f}",
        f"ascale,{ascale_g:.10f}",
    ]
    eff_readout_ms = readout_ms if readout_ms > 0.0 else (0.0 if readout_ms < 0.0 else default_readout_ms(meta))
    if eff_readout_ms > 0.0:
        header_lines.append(f"frame_readout_time,{eff_readout_ms:.3f}")
    header_lines.append("t,gx,gy,gz,ax,ay,az")

    t_l, gx_l, gy_l, gz_l = t_arr.tolist(), g_corr[:, 0].tolist(), g_corr[:, 1].tolist(), g_corr[:, 2].tolist()
    ax_l, ay_l, az_l = a_corr[:, 0].tolist(), a_corr[:, 1].tolist(), a_corr[:, 2].tolist()
    with open(out_gcsv, "w", encoding="utf-8", buffering=1024 * 1024) as wf:
        wf.write("\n".join(header_lines) + "\n")
        for s in range(0, n_samples, 16384):
            e = min(s + 16384, n_samples)
            wf.write("\n".join(f"{t_l[i]},{gx_l[i]},{gy_l[i]},{gz_l[i]},{ax_l[i]},{ay_l[i]},{az_l[i]}" for i in range(s, e)) + "\n")

    return {"gcsv": out_gcsv, "slots": parsed_slots, "samples": n_samples, "hz": hz_gyro}


# ---------- Helpers: FPS, Summary, Smart WAV Pairing & Inspection ----------

def _resolve_fps_rational(meta: dict[str, Any], fps_override: float) -> tuple[int, int] | None:
    if fps_override > 0.0:
        for nom, rat in (
            (23.976, (24000, 1001)), (29.97, (30000, 1001)),
            (59.94, (60000, 1001)), (119.88, (120000, 1001)),
        ):
            if abs(fps_override - nom) < 0.01:
                return rat
        return (int(round(fps_override * 1000.0)), 1000)
    return (int(meta["fps_num"]), int(meta["fps_den"])) if (meta["fps_num"] > 0 and meta["fps_den"] > 0) else None


def _format_header_summary(meta: dict[str, Any], raw_fmt: int, fps_rat: tuple[int, int] | None) -> str:
    fps_s = f" fps={fps_rat[0] / fps_rat[1]:.3f}({fps_rat[0]}/{fps_rat[1]})" if fps_rat else ""
    tc = meta["start_tc_bcd"]
    tc_s = f"{(tc >> 24) & 0xFF:02x}:{(tc >> 16) & 0xFF:02x}:{(tc >> 8) & 0xFF:02x}:{tc & 0xFF:02x}"
    p1 = meta["clip_p1"]
    p1_s = (
        f" P1[ISO={p1['iso']} SS={p1['shutter_num']}/{p1['shutter_den']} F{p1['fnumber_x100'] / 100:.2f} "
        f"{p1['focal_mm_x10'] / 10:.1f}mm EV={p1['ev_x100'] / 100:+.1f} WB=m{p1['wb_mode']}/{p1['wb_kelvin']}K "
        f"Lens={p1['lens_model'] or '-'}]"
    ) if p1 else ""
    return (
        f"SRAW v{meta['version']}: mode=0x{meta['mode_key']:04X} fmt={raw_fmt} "
        f"geom={meta['width']}x{meta['height']} active={meta['active_w']}x{meta['active_h']} "
        f"frames={meta['header_frames']}{fps_s} tc={tc_s} clip={meta['reel_name']} "
        f"uid={meta['clip_uid']:016x} dt={meta['datetime_str'] or '-'}{p1_s}"
    )


def _find_paired_wav(sraw_path: Path, meta: dict[str, Any]) -> Path | None:
    cands: list[Path] = []
    if meta["wav_name"]:
        cands.append(sraw_path.parent / meta["wav_name"])
    cands.extend([sraw_path.with_suffix(".WAV"), sraw_path.with_suffix(".wav")])
    for c in cands:
        if c.is_file():
            return c
    # Fallback: match renamed WAV via shared 64-bit clip_uid in BWF bext OriginatorReference (offset 44+288=332)
    uid = meta.get("clip_uid", 0)
    if uid:
        tag = f"{uid:016x}".encode("ascii")
        for p in sorted(sraw_path.parent.iterdir()):
            if p.is_file() and p.suffix.lower() == ".wav":
                try:
                    with open(p, "rb") as f:
                        hdr = f.read(400)
                    if len(hdr) >= 364 and hdr[36:40] == b"bext" and tag in hdr[332:364]:
                        return p
                except OSError:
                    continue
    return None


def inspect_sraw(sraw_path: Path, fps_override: float = 0.0, fmt_override: int = 0) -> dict[str, Any]:
    """Zero-write O(1)-indexed health & metadata inspection of an SRAW v3 container."""
    meta = parse_sraw_header(sraw_path)
    raw_fmt = fmt_override or meta["raw_fmt"]
    fps_rat = _resolve_fps_rational(meta, fps_override)
    fps_val = (fps_rat[0] / fps_rat[1]) if fps_rat else 0.0
    entries, tail_gyro, used_index = load_sraw_index(sraw_path, meta)
    n_frames = len(entries)
    dur_s = (n_frames / fps_val) if fps_val > 0.0 else 0.0
    inline_gslots = sum(e[3] for e in entries)
    inline_gbytes = sum(e[2] for e in entries) + len(tail_gyro)
    wav_path = _find_paired_wav(sraw_path, meta)

    print(_format_header_summary(meta, raw_fmt, fps_rat))
    print(
        f"  File: {meta['file_size'] / 1e9:.2f} GB | Frames: {n_frames} (dur={dur_s:.2f}s, "
        f"index={'A7M4INDX O(1)' if used_index else 'FRM3 recovery'}, ring_drops={meta['ring_drops']})"
    )
    stlv = meta.get("stlv") or {}
    stlv_st = stlv.get("status", "absent")
    if stlv_st != "absent":
        recs = stlv.get("records", [])
        tags_s = ",".join(f"0x{t:04X}" for t, _, _ in recs)
        utc_s = ""
        for t, d, _ in recs:
            if t == 0x0004 and len(d) >= 8:
                rt_ns = struct.unpack_from("<Q", d, 0)[0]
                if rt_ns >= 946684800_000_000_000:  # >= 2000-01-01T00:00:00Z
                    dt_utc = datetime.fromtimestamp(rt_ns / 1e9, tz=timezone.utc)
                    utc_s = f" utc={dt_utc.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3]}Z"
                break
        print(
            f"  STLV: status={stlv_st} state={stlv.get('recording_state', '-')} "
            f"seq_mode={stlv.get('seq_mode', 0)} tlvs=[{tags_s}]{utc_s}"
        )
    cal = meta["gyro_calib"]
    eff_gslots = max(int(cal["slots_total"]), int(inline_gslots))
    print(
        f"  Gyro: {cal['samples_total']} samples @ {cal['hz']} Hz "
        f"(inline_slots={inline_gslots}, total_slots={eff_gslots}, {inline_gbytes / 1024:.1f} KiB, tail={len(tail_gyro)} B)"
        if (inline_gbytes > 0 or eff_gslots > 0) else "  Gyro: none"
    )
    print(
        f"  Audio: {wav_path.name} ({wav_path.stat().st_size / (1024 * 1024):.2f} MiB)"
        if wav_path else "  Audio: none"
    )
    return {
        "meta": meta, "frames": n_frames, "duration_s": dur_s,
        "used_index": used_index, "gyro_slots": eff_gslots, "wav": wav_path,
    }


# ---------- Persistent Multi-Core Worker Pool ----------

_WORKER_CTX: dict[str, Any] = {}
_WORKER_ATEXIT_REGISTERED = False


def _worker_close() -> None:
    fh = _WORKER_CTX.pop("fh", None)
    if fh is not None:
        try:
            fh.close()
        except Exception:
            pass


def _worker_init(ctx: dict[str, Any]) -> None:
    global _WORKER_ATEXIT_REGISTERED
    _worker_close()
    _WORKER_CTX.clear()
    _WORKER_CTX.update(ctx)
    _WORKER_CTX["fh"] = open(ctx["sraw_path"], "rb")
    if not _WORKER_ATEXIT_REGISTERED:
        atexit.register(_worker_close)
        _WORKER_ATEXIT_REGISTERED = True


def _decode_worker(task: tuple[int, int, int, bool]) -> int:
    frame_off, payload_len, out_idx, do_png = task
    ctx = _WORKER_CTX
    fh = ctx["fh"]
    fh.seek(frame_off)
    fh_bytes = fh.read(ctx["fhsz"])
    payload = fh.read(payload_len)

    bayer_u16 = decode_raw_frame_u16(
        payload, ctx["w"], ctx["h"], raw_fmt=ctx["raw_fmt"], fmt16_interleave_bytes=ctx["fmt16_interleave"],
    )
    p1_meta = _unpack_frame_p1(fh_bytes[32:64], ctx["clip_lens_model"], ctx["clip_p1_fallback"])
    tc_step = out_idx
    if ctx.get("seq_mode", 0) == STLV_SEQ_HW_VFC_SKIP and len(fh_bytes) >= 8:
        fm, fseq = struct.unpack_from("<II", fh_bytes, 0)
        if fm == SRAW_FRAME_MAGIC:
            tc_step = max(0, fseq - ctx.get("seq_base", 0))
    out_dir = ctx["out_dir"]
    write_dng(
        out_dir / f"frame_{out_idx:06d}.dng",
        bayer_u16,
        black_level=ctx["black_level"],
        white_level=ctx["white_level"],
        as_shot_neutral=ctx["wb_neutral"],
        active_wh=(ctx["active_w"], ctx["active_h"]),
        crop_origin=ctx["crop_origin"],
        fps_rational=ctx["fps_rational"],
        frame_idx=tc_step,
        start_tc_bcd=ctx["start_tc_bcd"],
        reel_name=ctx["reel_name"],
        datetime_str=ctx["datetime_str"],
        p1_meta=p1_meta,
        raw_fmt=ctx["raw_fmt"],
        bit_depth=ctx.get("bit_depth", 0),
        force_df=ctx.get("force_df"),
    )
    if do_png:
        render_preview_png(
            out_dir / f"frame_{out_idx:06d}.png", bayer_u16,
            black_level=float(ctx["black_level"]), active_wh=(ctx["active_w"], ctx["active_h"]),
            crop_origin=ctx["crop_origin"],
        )
    return out_idx


def _print_progress(done: int, total: int, t0: float) -> None:
    dt = max(1e-6, time.perf_counter() - t0)
    rate = done / dt
    eta = (total - done) / rate if rate > 0 else 0.0
    print(f"\r  [{done}/{total}] {100.0 * done / total:5.1f}% | {rate:6.1f} fps | ETA {eta:5.1f}s", end="", flush=True)


def decode_sraw_container(
    sraw_path: Path,
    out_dir: Path,
    *,
    frame_range: tuple[int, int | None] | None = None,
    max_frames: int = 0,
    workers: int = 0,
    png_count: int = 1,
    fmt_override: int = 0,
    black_level: int | None = None,
    white_level: int = 0,
    fmt16_interleave: int = -1,
    auto_wb: bool = False,
    fps_override: float = 0.0,
    write_gyro: bool = True,
    gyro_orientation: str = "XYZ",
    readout_ms: float = 0.0,
    copy_wav: bool = True,
    hardlink_wav: bool = False,
    show_progress: bool = True,
    width_override: int = 0,
    height_override: int = 0,
) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = parse_sraw_header(sraw_path)
    raw_fmt = fmt_override or meta["raw_fmt"]
    fps_rat = _resolve_fps_rational(meta, fps_override)
    entries, tail_gyro, used_index = load_sraw_index(sraw_path, meta)

    print(_format_header_summary(meta, raw_fmt, fps_rat))

    w, h = meta["width"], meta["height"]
    aw, ah = meta["active_w"], meta["active_h"]
    crop_origin = _MODE_CROP_ORIGIN.get(meta["mode_key"], (0, 0))
    if width_override > 0:
        w = width_override
        bpp = 2 if raw_fmt in (13, 14, 15, 16) else 1
        h = height_override if height_override > 0 else ((meta["frame_bytes"] // (w * bpp)) & ~1)
        cx, cy = crop_origin
        aw = min(aw, (w - cx) & ~1) if (cx > 0 and cx < w) else min(aw, w)
        ah = min(ah, (h - cy) & ~1) if (cy > 0 and cy < h) else min(ah, h)
    elif height_override > 0:
        h = height_override
        cy = crop_origin[1]
        ah = min(ah, (h - cy) & ~1) if (cy > 0 and cy < h) else min(ah, h)
    elif raw_fmt == 6 and (meta["mode_key"], w, h) in _LEGACY_STRIDE_FIX:
        true_w, cx, cy, true_aw = _LEGACY_STRIDE_FIX[(meta["mode_key"], w, h)]
        usable_h = (meta["frame_bytes"] // true_w) & ~1
        if usable_h >= 64:
            print(f"  NOTE: legacy stride auto-rescue ({w}x{h} -> {true_w}x{usable_h}, active={true_aw}x{(usable_h - cy) & ~1}, crop=({cx},{cy}))")
            w, h = true_w, usable_h
            aw, ah = true_aw, (usable_h - cy) & ~1
            crop_origin = (cx, cy)
    fhsz = meta["frame_hdr_size"]
    eff_black = meta["black_level"] if black_level is None else black_level
    eff_white = white_level if white_level > 0 else meta["white_level"]

    r_start = max(0, frame_range[0]) if frame_range is not None else 0
    r_end = frame_range[1] if (frame_range is not None and frame_range[1] is not None) else len(entries)
    r_end = min(len(entries), r_end)
    if max_frames > 0:
        r_end = min(r_end, r_start + max_frames)

    tasks = [
        (entries[i][0], entries[i][1], i, (i - r_start) < png_count)
        for i in range(r_start, r_end)
    ]

    wb_neutral = (1.0, 1.0, 1.0)
    if tasks and (auto_wb or (eff_white == 0 and raw_fmt not in (0, 6, 15, 16))):
        with open(sraw_path, "rb") as f:
            f.seek(tasks[0][0] + fhsz)
            b0 = decode_raw_frame_u16(f.read(tasks[0][1]), w, h, raw_fmt=raw_fmt, fmt16_interleave_bytes=fmt16_interleave)
        eff_white = detect_white_level(b0, raw_fmt, override=eff_white)
        if auto_wb:
            b0_act = _crop_bayer_active(b0, (aw, ah), crop_origin)
            rm = max(1.0, float(np.median(b0_act[0::2, 0::2])) - float(eff_black))
            gm = max(1.0, float(np.median(b0_act[0::2, 1::2])) - float(eff_black))
            bm = max(1.0, float(np.median(b0_act[1::2, 1::2])) - float(eff_black))
            wb_neutral = (rm / gm, 1.0, bm / gm)
    elif eff_white == 0:
        eff_white = 65535

    if workers <= 0:
        workers = min(os.cpu_count() or 4, 8)

    stlv = meta.get("stlv") or {}
    seq_mode = int(stlv.get("seq_mode", 0))
    force_df = None
    for tag, data, _fl in stlv.get("records", []):
        if tag == STLV_TAG_TCMX and len(data) >= 3:
            force_df = bool(data[2])
            break
    seq_base = 0
    if seq_mode == STLV_SEQ_HW_VFC_SKIP and entries:
        with open(sraw_path, "rb") as f:
            f.seek(entries[0][0])
            h0 = f.read(8)
            if len(h0) == 8:
                fm0, s0 = struct.unpack("<II", h0)
                if fm0 == SRAW_FRAME_MAGIC:
                    seq_base = s0

    worker_ctx = {
        "sraw_path": str(sraw_path), "out_dir": out_dir, "fhsz": fhsz,
        "w": w, "h": h, "active_w": aw, "active_h": ah, "crop_origin": crop_origin,
        "raw_fmt": raw_fmt, "bit_depth": meta["bit_depth"],
        "black_level": eff_black, "white_level": eff_white,
        "wb_neutral": wb_neutral, "fmt16_interleave": fmt16_interleave,
        "fps_rational": fps_rat, "start_tc_bcd": meta["start_tc_bcd"],
        "reel_name": meta["reel_name"], "datetime_str": meta["datetime_str"],
        "clip_lens_model": meta["clip_lens_model"], "clip_p1_fallback": meta["clip_p1"],
        "seq_mode": seq_mode, "seq_base": seq_base, "force_df": force_df,
    }

    t0 = time.perf_counter()
    total = len(tasks)
    if total > 0:
        if workers <= 1 or total <= 8:
            _worker_init(worker_ctx)
            try:
                for i, task in enumerate(tasks, 1):
                    _decode_worker(task)
                    if show_progress and total >= 20 and (i == total or i % 20 == 0):
                        _print_progress(i, total, t0)
            finally:
                _worker_close()
        else:
            chunksize = max(1, min(16, total // (workers * 4)))
            last_rep, done = t0, 0
            with ProcessPoolExecutor(max_workers=workers, initializer=_worker_init, initargs=(worker_ctx,)) as ex:
                for _ in ex.map(_decode_worker, tasks, chunksize=chunksize):
                    done += 1
                    if show_progress and total >= 20:
                        now = time.perf_counter()
                        if done == total or (now - last_rep) >= 1.0:
                            _print_progress(done, total, t0)
                            last_rep = now
        if show_progress and total >= 20:
            print()
    elapsed = time.perf_counter() - t0

    wav_copied: Path | None = None
    if copy_wav:
        cand = _find_paired_wav(sraw_path, meta)
        if cand is not None:
            dst = out_dir / f"{sraw_path.stem}.WAV"
            if cand.resolve() != dst.resolve():
                if hardlink_wav:
                    if dst.exists():
                        dst.unlink()
                    try:
                        os.link(cand, dst)
                    except OSError:
                        shutil.copy2(cand, dst)
                else:
                    shutil.copy2(cand, dst)
            wav_copied = dst

    gyro_info = None
    if write_gyro:
        gyro_info = export_gyro_gcsv(
            sraw_path, meta, entries, tail_gyro, out_dir / f"{sraw_path.stem}.gcsv",
            orientation=gyro_orientation, readout_ms=readout_ms,
        )

    rate_s = f", {total / elapsed:.1f} fps ({elapsed:.2f}s)" if (total > 0 and elapsed > 0) else ""
    print(
        f"Decoded {total}/{len(entries)} frames into {out_dir} "
        f"(fmt={raw_fmt}, idx={'O(1)' if used_index else 'scan'}, black={eff_black}, white={eff_white}, "
        f"wb={[round(x, 4) for x in wb_neutral]}, workers={workers}{rate_s}"
        + (f", audio={wav_copied.name}" if wav_copied else "")
        + (f", gyro={gyro_info['gcsv'].name}({gyro_info['samples']}@{gyro_info['hz']}Hz,slots={gyro_info['slots']})" if gyro_info else "")
        + ")"
    )
    return total


# ---------- CLI Entry Point ----------

def _parse_frame_range(spec: str | None) -> tuple[int, int | None] | None:
    if not spec:
        return None
    parts = spec.split(":")
    if len(parts) == 1:
        idx = int(parts[0])
        if idx < 0:
            raise ValueError(f"Invalid --frames index: {spec!r}")
        return (idx, idx + 1)
    if len(parts) == 2:
        s = int(parts[0]) if parts[0].strip() else 0
        e = int(parts[1]) if parts[1].strip() else None
        if s < 0 or (e is not None and e < s):
            raise ValueError(f"Invalid --frames range: {spec!r}")
        return (s, e)
    raise ValueError(f"Invalid --frames range: {spec!r} (expected START:END)")


_KNOWN_GEOM_CROP: dict[tuple[int, int], tuple[int, int]] = {
    (3264, 1824): (6, 16),
    (3520, 2344): (6, 4),
    (4736, 2644): (12, 8),
    (4736, 3130): (12, 8),
    (5056, 3366): (12, 8),
    (5824, 3256): (12, 8),
    (7040, 3960): (12, 8),
}


def _decode_single_bin(input_path: Path, args: argparse.Namespace) -> None:
    data = input_path.read_bytes()
    w, h, aw, ah, raw_fmt = args.width, args.height, args.active_width, args.active_height, args.fmt
    if w == 0 or h == 0:
        if len(data) in KNOWN_GEOMS:
            w, h, aw_d, ah_d, fmt_d = KNOWN_GEOMS[len(data)]
            aw, ah, raw_fmt = aw or aw_d, ah or ah_d, raw_fmt or fmt_d
        else:
            raise SystemExit(f"Unknown raw size {len(data)}; specify --width and --height")
    raw_fmt = raw_fmt or (16 if len(data) >= w * h * 2 else 6)
    aw, ah = aw or w, ah or h
    crop_origin = _KNOWN_GEOM_CROP.get((w, h), (0, 0))
    bayer_u16 = decode_raw_frame_u16(data, w, h, raw_fmt=raw_fmt, fmt16_interleave_bytes=args.fmt16_interleave)
    eff_white = detect_white_level(bayer_u16, raw_fmt, override=args.white_level)
    out_dng = args.out_dng or input_path.with_suffix(".dng")
    eff_black = args.black_level if args.black_level is not None else 512
    write_dng(out_dng, bayer_u16, black_level=eff_black, white_level=eff_white, active_wh=(aw, ah), crop_origin=crop_origin)
    print(f"Wrote DNG: {out_dng} ({aw}x{ah} fmt={raw_fmt}, min={bayer_u16.min()} med={int(np.median(bayer_u16))} max={bayer_u16.max()})")
    if args.png_count > 0:
        out_png = args.out_png or input_path.with_name(input_path.stem + "_linear_rgb.png")
        render_preview_png(out_png, bayer_u16, black_level=float(eff_black), active_wh=(aw, ah), crop_origin=crop_origin)
        print(f"Wrote PNG: {out_png}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Decode Sony ILCE-7M4 SRAW v3 (.SRAW or .bin) to CinemaDNG, PNG & Gyroflow .gcsv")
    ap.add_argument("inputs", nargs="+", type=Path, help="Input .SRAW file(s), .bin frame(s), or directory of *.SRAW")
    ap.add_argument("--info", action="store_true", help="Inspect SRAW v3 metadata, index, gyro & audio (zero writes)")
    ap.add_argument("--out-dir", type=Path, default=None, help="Output directory (or parent dir in batch mode)")
    ap.add_argument("--out-dng", type=Path, default=None, help="Output .dng path (single .bin mode)")
    ap.add_argument("--out-png", type=Path, default=None, help="Output .png path (single .bin mode)")
    ap.add_argument("--frames", type=str, default=None, help="Slice range START:END (e.g. 0:120, 500:600, 100:)")
    ap.add_argument("--max-frames", type=int, default=0, help="Max frames to decode (0 = all)")
    ap.add_argument("--workers", type=int, default=0, help="Parallel workers (0 = auto up to 8)")
    ap.add_argument("--png-count", type=int, default=1, help="Preview PNG thumbnails per clip (default 1; 0 disables)")
    ap.add_argument("--no-wav", action="store_true", help="Skip copying paired .WAV")
    ap.add_argument("--hardlink-wav", action="store_true", help="Hardlink paired .WAV instead of copying")
    ap.add_argument("--no-gyro", action="store_true", help="Skip exporting Gyroflow .gcsv")
    ap.add_argument("--gyro-orientation", default="XYZ", help="Gyroflow IMU orientation string (default XYZ)")
    ap.add_argument("--readout-ms", type=float, default=0.0, help="Rolling-shutter readout time (ms) for .gcsv (0=auto, >0=override, <0=omit)")
    ap.add_argument("--auto-wb", action="store_true", help="Estimate gray-world AsShotNeutral instead of camera WB (1,1,1)")
    ap.add_argument("--fps", type=float, default=0.0, help="Override CinemaDNG FPS (0 = auto from header)")
    ap.add_argument("--fmt", type=int, default=0, help="RAW format override (0=auto, 6=RDC, 13..16=linear16)")
    ap.add_argument("--fmt16-interleave", type=int, default=-1, help="2-row chunk bytes for fmt 13-16 (-1=auto 4B, 0=flat)")
    ap.add_argument("--black-level", type=int, default=None, help="DNG BlackLevel override (default: from SRAW header or 512)")
    ap.add_argument("--white-level", type=int, default=0, help="DNG WhiteLevel (0 = auto)")
    ap.add_argument("--width", type=int, default=0, help="Padded width (single .bin mode)")
    ap.add_argument("--height", type=int, default=0, help="Padded height (single .bin mode)")
    ap.add_argument("--active-width", type=int, default=0, help="Active crop width (single .bin mode)")
    ap.add_argument("--active-height", type=int, default=0, help="Active crop height (single .bin mode)")
    ap.add_argument("--quiet", action="store_true", help="Suppress progress bar")
    args = ap.parse_args()

    expanded: list[Path] = []
    for p in args.inputs:
        if p.is_dir():
            sraws = sorted(x for x in p.iterdir() if x.is_file() and x.suffix.lower() == ".sraw")
            if not sraws:
                print(f"WARN: no .SRAW files found in {p}", file=sys.stderr)
            expanded.extend(sraws)
        else:
            expanded.append(p)
    if not expanded:
        return 1

    frame_range = _parse_frame_range(args.frames)
    batch = len(expanded) > 1
    for path in expanded:
        with open(path, "rb") as f:
            magic = f.read(8)
        if magic == SRAW_FILE_MAGIC:
            if args.info:
                inspect_sraw(path, fps_override=args.fps, fmt_override=args.fmt)
                continue
            out_dir = ((args.out_dir / path.stem) if batch else args.out_dir) if args.out_dir else path.with_suffix("")
            decode_sraw_container(
                path, out_dir, frame_range=frame_range, max_frames=args.max_frames,
                workers=args.workers, png_count=max(0, args.png_count),
                fmt_override=args.fmt, black_level=args.black_level, white_level=args.white_level,
                fmt16_interleave=args.fmt16_interleave, auto_wb=args.auto_wb, fps_override=args.fps,
                write_gyro=not args.no_gyro, gyro_orientation=args.gyro_orientation, readout_ms=args.readout_ms,
                copy_wav=not args.no_wav, hardlink_wav=args.hardlink_wav, show_progress=not args.quiet,
                width_override=args.width, height_override=args.height,
            )
        else:
            if args.info:
                print(f"Single RAW binary: {path} ({path.stat().st_size} bytes)")
                continue
            _decode_single_bin(path, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
