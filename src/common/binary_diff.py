"""Fast binary diff and SHA-256 helpers shared by audit, deploy, and release tools."""
from __future__ import annotations

import hashlib
from pathlib import Path

try:
    import numpy as _np
except ImportError:
    _np = None


def sha256_bytes(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path | str) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _diff_runs_numpy(base: bytes, target: bytes) -> list[tuple[int, bytes, bytes]]:
    a = _np.frombuffer(base, dtype=_np.uint8)
    b = _np.frombuffer(target, dtype=_np.uint8)
    diff_idx = _np.flatnonzero(a != b)
    if diff_idx.size == 0:
        return []
    # Split contiguous index runs where diff_idx[k] != diff_idx[k-1] + 1.
    breaks = _np.flatnonzero(_np.diff(diff_idx) > 1) + 1
    starts = _np.concatenate(([0], breaks))
    ends = _np.concatenate((breaks, [diff_idx.size]))
    runs: list[tuple[int, bytes, bytes]] = []
    for s_i, e_i in zip(starts.tolist(), ends.tolist()):
        start = int(diff_idx[s_i])
        stop = int(diff_idx[e_i - 1]) + 1
        runs.append((start, base[start:stop], target[start:stop]))
    return runs


def _diff_runs_chunked(base: bytes, target: bytes, chunk_size: int = 65536) -> list[tuple[int, bytes, bytes]]:
    n = len(base)
    mv_a = memoryview(base)
    mv_b = memoryview(target)
    runs: list[tuple[int, bytes, bytes]] = []
    run_start: int | None = None
    pos = 0
    while pos < n:
        end = min(pos + chunk_size, n)
        if mv_a[pos:end] == mv_b[pos:end]:
            if run_start is not None:
                runs.append((run_start, base[run_start:pos], target[run_start:pos]))
                run_start = None
            pos = end
            continue
        for i in range(pos, end):
            if base[i] != target[i]:
                if run_start is None:
                    run_start = i
            elif run_start is not None:
                runs.append((run_start, base[run_start:i], target[run_start:i]))
                run_start = None
        pos = end
    if run_start is not None:
        runs.append((run_start, base[run_start:n], target[run_start:n]))
    return runs


def diff_runs(base: bytes, target: bytes) -> list[tuple[int, bytes, bytes]]:
    """Return contiguous (offset, old_bytes, new_bytes) runs where equal-length buffers differ."""
    if len(base) != len(target):
        raise ValueError(f"size mismatch: {len(base)} vs {len(target)}")
    if base == target:
        return []
    if _np is not None:
        return _diff_runs_numpy(base, target)
    return _diff_runs_chunked(base, target)


def diff_hunks(base: bytes, target: bytes, merge_gap: int = 16) -> list[tuple[int, bytes, bytes]]:
    """Return (offset, old_bytes, new_bytes) hunks, merging runs separated by < merge_gap identical bytes."""
    runs = diff_runs(base, target)
    if not runs or merge_gap <= 1:
        return runs
    merged: list[tuple[int, int]] = []
    cur_start = runs[0][0]
    cur_end = cur_start + len(runs[0][1])
    for off, old_b, _ in runs[1:]:
        if off - cur_end < merge_gap:
            cur_end = off + len(old_b)
        else:
            merged.append((cur_start, cur_end))
            cur_start = off
            cur_end = off + len(old_b)
    merged.append((cur_start, cur_end))
    return [(s, base[s:e], target[s:e]) for s, e in merged]
