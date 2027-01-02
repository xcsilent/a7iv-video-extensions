"""Authoritative Python schema constants & helpers for the SRAW v3 / v3.1 binary container."""
from __future__ import annotations

import struct
from typing import Any

SRAW_FILE_MAGIC = b"A7M4SRAW"
SRAW_VERSION = 3
SRAW_HEADER_MIN_SIZE = 416
SRAW_HEADER_SIZE = 4096

SRAW_FRAME_MAGIC = 0x334D5246  # "FRM3"
SRAW_FRAME_HEADER_SIZE = 64

SRAW_INDEX_MAGIC = b"A7M4INDX"
SRAW_INDEX_VERSION = 1
SRAW_INDEX_HEADER_SIZE = 32
SRAW_INDEX_ENTRY_SIZE = 16

# Authoritative File Header field offsets (0..415)
HDR_OFF_MAGIC = 0
HDR_OFF_VERSION = 8
HDR_OFF_MODE_KEY = 12
HDR_OFF_WIDTH = 16
HDR_OFF_HEIGHT = 20
HDR_OFF_ACTIVE_W = 24
HDR_OFF_ACTIVE_H = 28
HDR_OFF_FRAME_BYTES = 32
HDR_OFF_NUM_FRAMES = 40
HDR_OFF_RAW_FMT = 48
HDR_OFF_FPS_NUM = 52
HDR_OFF_FPS_DEN = 56
HDR_OFF_VFC_US = 60
HDR_OFF_HEADER_SIZE = 64
HDR_OFF_FRAME_HDR_SIZE = 68
HDR_OFF_CFA = 72
HDR_OFF_BLACK_LEVEL = 76
HDR_OFF_WHITE_LEVEL = 80
HDR_OFF_BIT_DEPTH = 84
HDR_OFF_WB_FLAGS = 88
HDR_OFF_START_VFC_FLAGS = 92
HDR_OFF_SYNC_ADJ_FRAMES = 96
HDR_OFF_TC_PACKED = 100
HDR_OFF_BEXT_TIME_REF = 104
HDR_OFF_AUDIO_SR = 112
HDR_OFF_AUDIO_CH = 116
HDR_OFF_AUDIO_BITS = 118
HDR_OFF_MEDIA_SLOT = 120
HDR_OFF_WB_KELVIN = 124
HDR_OFF_MAKE = 128
HDR_OFF_MODEL = 144
HDR_OFF_REEL_NAME = 176
HDR_OFF_WAV_NAME = 208
HDR_OFF_DATETIME = 240
HDR_OFF_INDEX_OFF = 264
HDR_OFF_P1_LENS_MODEL = 272
HDR_OFF_P1_FLAGS = 336
HDR_OFF_CLIP_UID = 364
HDR_OFF_GYRO_HZ = 372
HDR_OFF_GYRO_SLOTS_TOTAL = 400
HDR_OFF_GYRO_SAMPLES_TOTAL = 404
HDR_OFF_FIRST_LMB_SEQ = 408
HDR_OFF_RING_DROPS = 412

# SRAW v3.1 poison-resistant STLV header extension (sector 0: 416..447, sector 1+: 512..4095)
SRAW_STLV_OFFSET = 416
SRAW_STLV_HDR_SIZE = 32
SRAW_STLV_DATA_OFFSET = 512
SRAW_STLV_MAX_PAYLOAD = SRAW_HEADER_SIZE - SRAW_STLV_DATA_OFFSET  # 3584 B
SRAW_STLV_MAGIC = b"STLV"
SRAW_STLV_VERSION = 1

STLV_STATE_DIRTY = 0
STLV_STATE_SEALED = 1
STLV_STATE_TRIMMED = 2

STLV_SEQ_CONTIGUOUS = 0
STLV_SEQ_HW_VFC_SKIP = 1

STLV_FLAG_DROP_ON_TRIM = 1 << 0

STLV_TAG_TCMX = 0x0001
STLV_TAG_SQFR = 0x0002
STLV_TAG_GEOM = 0x0003
STLV_TAG_CLKA = 0x0004
STLV_TAG_HLTH = 0x0005

# Exact base-header slices mutated by legacy v3.0 trim.rs::patch_sraw_header
STLV_BOUND_HDR_RANGES: tuple[tuple[int, int], ...] = (
    (40, 48),    # num_frames
    (100, 112),  # tc_packed (100..104) + bext_time_ref (104..112)
    (208, 240),  # wav_name
    (264, 272),  # index_off
    (400, 412),  # gyro_slots_total + gyro_samples_total + first_lmb_seq
)

P2_GYRO_REC_MAGIC = 0x47595232  # "GYR2" / variable-length record header = 28 B + scnt * 12 B
P2_GYRO_REC_HEADER_SIZE = 28
P2_GYRO_SAMPLE_SIZE = 12


def fnv1a_64(data: bytes | bytearray | memoryview, init: int = 0xCBF29CE484222325) -> int:
    h = init
    for b in data:
        h ^= b
        h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def compute_bound_hdr_hash64(hdr: bytes | bytearray | memoryview) -> int:
    """Compute FNV-1a 64-bit hash over the exact base-header fields mutated by legacy v3.0 trim.rs."""
    if len(hdr) < SRAW_HEADER_MIN_SIZE:
        raise ValueError("Header shorter than 416 bytes")
    mv = memoryview(hdr)
    h = 0xCBF29CE484222325
    for start, end in STLV_BOUND_HDR_RANGES:
        h = fnv1a_64(mv[start:end], init=h)
    return h


def compute_stlv_crc64(hdr: bytes | bytearray | memoryview, payload_bytes: int) -> int:
    """Compute FNV-1a 64-bit checksum over STLV header [416..440) + TLV payload [512..512+payload_bytes)."""
    if payload_bytes < 0 or (payload_bytes & 7) != 0 or payload_bytes > SRAW_STLV_MAX_PAYLOAD:
        raise ValueError(f"Invalid STLV payload_bytes: {payload_bytes}")
    if len(hdr) < SRAW_STLV_DATA_OFFSET + payload_bytes:
        raise ValueError("Header buffer truncated for STLV CRC")
    mv = memoryview(hdr)
    h = fnv1a_64(mv[SRAW_STLV_OFFSET : SRAW_STLV_OFFSET + 24])
    return fnv1a_64(mv[SRAW_STLV_DATA_OFFSET : SRAW_STLV_DATA_OFFSET + payload_bytes], init=h)


def pack_stlv_into_header(
    hdr: bytearray,
    records: list[tuple[int, bytes, int]],
    *,
    recording_state: int = STLV_STATE_SEALED,
    seq_mode: int = STLV_SEQ_CONTIGUOUS,
) -> int:
    """Serialize v3.1 STLV header (416..447) + 8-byte aligned TLVs (512..) into a 4096 B SRAW header."""
    if len(hdr) < SRAW_HEADER_SIZE:
        raise ValueError("Target header must be at least 4096 bytes")
    # Clear STLV header + sector-alignment gap + TLV area
    hdr[SRAW_STLV_OFFSET:SRAW_HEADER_SIZE] = b"\x00" * (SRAW_HEADER_SIZE - SRAW_STLV_OFFSET)
    pos = SRAW_STLV_DATA_OFFSET
    for tag, payload, flags in records:
        padded = (len(payload) + 7) & ~7
        if pos + 8 + padded > SRAW_HEADER_SIZE:
            raise ValueError("STLV payload exceeds 3584-byte limit")
        struct.pack_into("<IHH", hdr, pos, tag, len(payload), flags)
        hdr[pos + 8 : pos + 8 + len(payload)] = payload
        pos += 8 + padded
    payload_bytes = pos - SRAW_STLV_DATA_OFFSET
    bound_hash = compute_bound_hdr_hash64(hdr)
    struct.pack_into(
        "<4sHBBIIQ",
        hdr,
        SRAW_STLV_OFFSET,
        SRAW_STLV_MAGIC,
        SRAW_STLV_VERSION,
        recording_state,
        seq_mode,
        payload_bytes,
        0,
        bound_hash,
    )
    crc = compute_stlv_crc64(hdr, payload_bytes)
    struct.pack_into("<Q", hdr, SRAW_STLV_OFFSET + 24, crc)
    return payload_bytes


def parse_stlv(hdr: bytes | bytearray | memoryview, file_len: int | None = None) -> dict[str, Any]:
    """Deterministically parse SRAW v3.1 STLV with 3-state poison detection.

    Returns dict with `status` in {'absent', 'intact', 'legacy_trimmed', 'corrupt'}.
    """
    eff_len = len(hdr) if file_len is None else file_len
    if len(hdr) < SRAW_HEADER_SIZE or eff_len < SRAW_HEADER_SIZE:
        return {"status": "absent", "records": []}
    if bytes(hdr[0:8]) != SRAW_FILE_MAGIC or struct.unpack_from("<I", hdr, 8)[0] != SRAW_VERSION:
        return {"status": "absent", "records": []}
    magic = bytes(hdr[SRAW_STLV_OFFSET : SRAW_STLV_OFFSET + 4])
    if magic == b"\x00\x00\x00\x00":
        return {"status": "absent", "records": []}
    if magic != SRAW_STLV_MAGIC:
        return {"status": "corrupt", "reason": f"unexpected magic at +416: {magic!r}", "records": []}

    _, ver, rec_state, seq_mode, payload_bytes, reserved, bound_hash, stored_crc = struct.unpack_from(
        "<4sHBBIIQQ", hdr, SRAW_STLV_OFFSET
    )
    if (
        ver != SRAW_STLV_VERSION
        or reserved != 0
        or (payload_bytes & 7) != 0
        or payload_bytes > SRAW_STLV_MAX_PAYLOAD
    ):
        return {"status": "corrupt", "reason": "invalid STLV header fields", "records": []}

    calc_crc = compute_stlv_crc64(hdr, payload_bytes)
    if calc_crc != stored_crc:
        return {"status": "corrupt", "reason": "stlv_crc64 mismatch", "records": []}

    # Walk TLV entries strictly validating bounds
    end = SRAW_STLV_DATA_OFFSET + payload_bytes
    pos = SRAW_STLV_DATA_OFFSET
    raw_records: list[tuple[int, bytes, int]] = []
    while pos < end:
        if pos + 8 > end:
            return {"status": "corrupt", "reason": "truncated TLV entry header", "records": []}
        tag, length, flags = struct.unpack_from("<IHH", hdr, pos)
        padded = (length + 7) & ~7
        if pos + 8 + padded > end:
            return {"status": "corrupt", "reason": "TLV entry exceeds payload_bytes", "records": []}
        data = bytes(hdr[pos + 8 : pos + 8 + length])
        raw_records.append((tag, data, flags))
        pos += 8 + padded

    calc_bound = compute_bound_hdr_hash64(hdr)
    if calc_bound == bound_hash:
        return {
            "status": "intact",
            "stlv_ver": ver,
            "recording_state": rec_state,
            "seq_mode": seq_mode,
            "records": raw_records,
        }

    # Legacy v3.0 trim.rs mutated base header while preserving STLV intact: keep COPY_ON_TRIM only
    kept = [(t, d, f) for (t, d, f) in raw_records if (f & STLV_FLAG_DROP_ON_TRIM) == 0]
    dropped = len(raw_records) - len(kept)
    return {
        "status": "legacy_trimmed",
        "stlv_ver": ver,
        "recording_state": rec_state,
        "seq_mode": seq_mode,
        "dropped_count": dropped,
        "records": kept,
    }


def walk_p2_gyro_records(blob: bytes | memoryview) -> tuple[int, int]:
    """Walk a packed buffer of variable-length P2 gyro records.

    Returns (slot_count, total_samples). Each record is aligned to 8 bytes with
    a 28-byte header where byte offset 20 holds uint8 sample count (`scnt`) and
    total unaligned record length is `28 + scnt * 12`.
    """
    n = len(blob)
    off = 0
    slots = 0
    samples = 0
    while off + P2_GYRO_REC_HEADER_SIZE <= n:
        scnt = blob[off + 20]
        rec_bytes = P2_GYRO_REC_HEADER_SIZE + scnt * P2_GYRO_SAMPLE_SIZE
        aligned = (rec_bytes + 7) & ~7
        if off + rec_bytes > n:
            break
        slots += 1
        samples += scnt
        off += aligned
    return slots, samples


def unpack_index_header(buf: bytes) -> tuple[bytes, int, int, int, int, int]:
    if len(buf) < SRAW_INDEX_HEADER_SIZE:
        raise ValueError("SRAW index header truncated")
    return struct.unpack_from("<8sIIIIQ", buf, 0)
