"""Authoritative Python schema constants & helpers for the SRAW v3 binary container."""
from __future__ import annotations

import struct

SRAW_FILE_MAGIC = b"A7M4SRAW"
SRAW_VERSION = 3
SRAW_HEADER_SIZE = 512

SRAW_FRAME_MAGIC = 0x334D5246  # "FRM3"
SRAW_FRAME_HEADER_SIZE = 32

SRAW_INDEX_MAGIC = b"A7M4INDX"
SRAW_INDEX_VERSION = 1
SRAW_INDEX_HEADER_SIZE = 32
SRAW_INDEX_ENTRY_SIZE = 16

P2_GYRO_REC_MAGIC = 0x47595232  # "GYR2" / variable-length record header = 28 B + scnt * 12 B
P2_GYRO_REC_HEADER_SIZE = 28
P2_GYRO_SAMPLE_SIZE = 12


def fnv1a_64(data: bytes | bytearray | memoryview) -> int:
    h = 0xCBF29CE484222325
    for b in data:
        h ^= b
        h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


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
