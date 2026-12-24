#!/usr/bin/env python3
"""Offline QEMU-AArch64 functional test for the camera-side worker RPC protocol."""
import hashlib
import os
import secrets
import struct
import subprocess
import tempfile
import time
from pathlib import Path

WORKER_TEST_ELF = Path(__file__).resolve().parent / "build" / "worker_test.elf"
P1_BYTES = 25100288

REQ_FMT = "<8s16sIIQQ64s32s32s32sQ32s8s"
RESP_FMT = "<8s16sIIqQQqqqQ32s32s40s"
READY_FMT = "<8s16sqqqqqqq2sBB4sQ"
ROW_FMT = "<QQ32s32s"

assert struct.calcsize(REQ_FMT) == 256
assert struct.calcsize(RESP_FMT) == 192
assert struct.calcsize(READY_FMT) == 96
assert struct.calcsize(ROW_FMT) == 80


def wait_file(path: Path, timeout: float = 5.0) -> bytes:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file():
            return path.read_bytes()
        time.sleep(0.02)
    raise TimeoutError(f"Timed out waiting for {path}")


def rpc_call(job_dir: Path, nonce: bytes, seq: int, op: int,
             offset: int = 0, length: int = 0, target: str = "",
             sha_a: bytes = b"", sha_b: bytes = b"", sha_c: bytes = b"", flags: int = 0):
    resp_path = job_dir / "resp"
    if resp_path.exists():
        resp_path.unlink()
    req = struct.pack(
        REQ_FMT,
        b"A7IVRQ01",
        nonce,
        seq,
        op,
        offset,
        length,
        target.encode("ascii").ljust(64, b"\x00"),
        sha_a.ljust(32, b"\x00"),
        sha_b.ljust(32, b"\x00"),
        sha_c.ljust(32, b"\x00"),
        flags,
        b"\x00" * 32,
        b"A7IVEND1",
    )
    tmp = job_dir / "req.tmp"
    tmp.write_bytes(req)
    tmp.replace(job_dir / "req")
    raw = wait_file(resp_path)
    vals = struct.unpack(RESP_FMT, raw)
    assert vals[0] == b"A7IVRS01", f"Bad resp magic {vals[0]!r}"
    assert vals[1] == nonce, "Nonce mismatch"
    assert vals[2] == seq, f"Seq mismatch {vals[2]} != {seq}"
    assert vals[3] == op, f"Op mismatch {vals[3]} != {op}"
    return {
        "error": vals[4],
        "data_len": vals[5],
        "total_size": vals[6],
        "extra1": vals[7],
        "extra2": vals[8],
        "rollback": vals[9],
        "flags": vals[10],
        "sha_a": vals[11],
        "sha_b": vals[12],
    }


def main():
    with tempfile.TemporaryDirectory(prefix="a7iv_worker_qemu_") as td:
        root = Path(td)
        # Create fake camera root filesystem
        (root / "dev").mkdir()
        (root / "proc" / "self").mkdir(parents=True)
        (root / "setting" / "updater").mkdir(parents=True)
        (root / "tmp_wbshd").mkdir()

        # Fake dat4 = 6.02 (02 06)
        (root / "setting" / "updater" / "dat4").write_bytes(bytes([0x02, 0x06]))
        (root / "version.txt").write_text("6.02\n", encoding="ascii")
        (root / "proc" / "partitions").write_text(
            "major minor  #blocks  name\n\n"
            " 252      129      24512 cnflasha1\n"
            " 252        2      32768 nflasha2\n",
            encoding="ascii",
        )
        (root / "proc" / "self" / "mountinfo").write_text(
            "15 1 252:2 / /setting rw,noatime - vfat /dev/nflasha2 rw,sync\n",
            encoding="ascii",
        )
        (root / "proc" / "self" / "mounts").write_text(
            "/dev/nflasha2 /setting vfat rw,nodiratime,noatime,sync 0 0\n"
            "/dev/mmca1 /mnt/sd exfat rw,noatime 0 0\n",
            encoding="ascii",
        )
        # Match real Linux procfs where /proc/mounts is a symlink -> self/mounts
        (root / "proc" / "mounts").symlink_to("self/mounts")
        (root / "mnt" / "sd").mkdir(parents=True)

        # Fake 25,100,288-byte cnflasha1 + 64KB nflasha2
        p1_orig = bytearray(b"\x55" * P1_BYTES)
        p1_orig[0:16] = b"FAKE_P1_HEADER!!"
        p1_orig[102400:102432] = b"ORIGINAL_WINDOW_BYTES_0123456789"
        (root / "dev" / "cnflasha1").write_bytes(p1_orig)
        p2_orig = secrets.token_bytes(65536)
        (root / "dev" / "nflasha2").write_bytes(p2_orig)
        b0_orig = secrets.token_bytes(16384)
        (root / "dev" / "nflashaB0").write_bytes(b0_orig)

        job_dir = root / "job"
        job_dir.mkdir()
        nonce = secrets.token_bytes(16)

        proc = subprocess.Popen(
            ["qemu-aarch64", str(WORKER_TEST_ELF), "1234", str(job_dir), nonce.hex(), "30", str(root)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            ready_raw = wait_file(job_dir / "ready")
            r = struct.unpack(READY_FMT, ready_raw)
            assert r[0] == b"A7IVRD01" and r[1] == nonce and r[3] == 0, f"Bad ready: {r}"
            assert r[9] == bytes([0x02, 0x06]) and r[10] == 1, f"Bad dat4 in ready: {r}"
            assert r[11] == 0 and r[13] == P1_BYTES, f"Bad p1 info in ready: {r}"
            print("[PASS] ready record verified")

            # 1. OP_PING
            res = rpc_call(job_dir, nonce, 1, 1)
            assert res["error"] == 0 and res["flags"] == 3 and res["total_size"] == P1_BYTES
            print("[PASS] OP_PING")

            # 2. OP_LIST_PARTITIONS
            res = rpc_call(job_dir, nonce, 2, 2)
            assert res["error"] == 0 and res["data_len"] > 0
            out = (job_dir / "out.bin").read_bytes()
            assert hashlib.sha256(out).digest() == res["sha_a"]
            assert b"cnflasha1" in out and b"MOUNTINFO" in out
            print("[PASS] OP_LIST_PARTITIONS")

            # 3. OP_READ_BLOCK (streaming + allowlist rejection)
            res = rpc_call(job_dir, nonce, 3, 3, offset=0, length=65536, target="nflasha2")
            assert res["error"] == 0 and res["data_len"] == 65536 and res["total_size"] == 65536
            chunk = (job_dir / "out.bin").read_bytes()
            assert chunk == p2_orig and hashlib.sha256(chunk).digest() == res["sha_a"]
            res_bad = rpc_call(job_dir, nonce, 4, 3, offset=0, length=16, target="../etc/passwd")
            assert res_bad["error"] == -13
            print("[PASS] OP_READ_BLOCK + path traversal blocked")

            # 4. OP_HASH_BLOCK
            res = rpc_call(job_dir, nonce, 5, 4, target="cnflasha1")
            assert res["error"] == 0 and res["total_size"] == P1_BYTES
            assert res["sha_a"] == hashlib.sha256(p1_orig).digest()
            print("[PASS] OP_HASH_BLOCK (25.1 MB full SHA-256)")

            # 5. OP_WRITE_DAT4 (6.02 -> 6.01, plus mismatch rejection)
            res_mm = rpc_call(job_dir, nonce, 6, 6, sha_a=bytes([0x01, 0x06, 0x00, 0x00]))
            assert res_mm["error"] == -84
            res = rpc_call(job_dir, nonce, 7, 6, sha_a=bytes([0x02, 0x06, 0x01, 0x06]))
            assert res["error"] == 0 and res["flags"] == 2
            assert (root / "setting" / "updater" / "dat4").read_bytes() == bytes([0x01, 0x06])
            print("[PASS] OP_WRITE_DAT4 atomic update + mismatch rejection")

            # 6. OP_P1_COMMIT (real 25 MB diff window commit + full SHA-256 verify)
            p1_new = bytearray(p1_orig)
            p1_new[102400:102432] = b"PATCHED_UPDATER_BYTES_9876543210"
            off0, len0 = 102400, 4096
            bef = bytes(p1_orig[off0:off0 + len0])
            aft = bytes(p1_new[off0:off0 + len0])
            (job_dir / "w0000").write_bytes(bef + aft)
            table = struct.pack(ROW_FMT, off0, len0, hashlib.sha256(bef).digest(), hashlib.sha256(aft).digest())
            (job_dir / "p1_table").write_bytes(table)
            res = rpc_call(
                job_dir, nonce, 8, 7,
                offset=1,
                length=len(bef) + len(aft),
                sha_a=hashlib.sha256(table).digest(),
                sha_b=hashlib.sha256(p1_orig).digest(),
                sha_c=hashlib.sha256(p1_new).digest(),
            )
            assert res["error"] == 0 and res["flags"] == 15 and res["rollback"] == 0
            assert res["sha_b"] == hashlib.sha256(p1_new).digest()
            assert (root / "dev" / "cnflasha1").read_bytes() == p1_new
            print("[PASS] OP_P1_COMMIT verified + staged files cleaned")

            # 7. OP_P1_COMMIT automatic rollback when expected after_sha is wrong
            p1_bad = bytearray(p1_new)
            p1_bad[102400:102432] = b"SHOULD_ROLLBACK_BYTES_0000000000"
            bef2 = bytes(p1_new[off0:off0 + len0])
            aft2 = bytes(p1_bad[off0:off0 + len0])
            (job_dir / "w0000").write_bytes(bef2 + aft2)
            table2 = struct.pack(ROW_FMT, off0, len0, hashlib.sha256(bef2).digest(), hashlib.sha256(aft2).digest())
            (job_dir / "p1_table").write_bytes(table2)
            res = rpc_call(
                job_dir, nonce, 9, 7,
                offset=1,
                length=len(bef2) + len(aft2),
                sha_a=hashlib.sha256(table2).digest(),
                sha_b=hashlib.sha256(p1_new).digest(),
                sha_c=b"\x00" * 32,  # deliberate post-hash mismatch to trigger rollback!
            )
            assert res["error"] == -84 and res["rollback"] == 1
            assert (root / "dev" / "cnflasha1").read_bytes() == p1_new
            print("[PASS] OP_P1_COMMIT automatic reverse rollback verified")

            # 8. OP_DUMP_TO_SD (fast Flash -> SD card direct copy + .sha256 sidecar + progress)
            res = rpc_call(job_dir, nonce, 10, 8, target="nflasha2")
            assert res["error"] == 0 and res["total_size"] == 65536 and res["extra1"] == 65536
            assert res["sha_a"] == hashlib.sha256(p2_orig).digest()
            sd_dump = root / "mnt" / "sd" / "A7IV_BACKUP" / "nflasha2.bin"
            sd_sha = root / "mnt" / "sd" / "A7IV_BACKUP" / "nflasha2.sha256"
            assert sd_dump.read_bytes() == p2_orig
            assert hashlib.sha256(p2_orig).hexdigest() in sd_sha.read_text()
            assert (job_dir / "out.bin").read_bytes() == b"SD(/dev/mmca1):/A7IV_BACKUP/nflasha2.bin"
            prog = struct.unpack("<8sIIQQqQ", (job_dir / "progress").read_bytes())
            assert prog[0] == b"A7IVPR01" and prog[2] == 4 and prog[3] == 65536
            res_b0 = rpc_call(job_dir, nonce, 11, 8, target="nflashaB0")
            assert res_b0["error"] == 0 and res_b0["total_size"] == 16384
            assert (root / "mnt" / "sd" / "A7IV_BACKUP" / "nflashaB0.bin").read_bytes() == b0_orig
            print("[PASS] OP_DUMP_TO_SD direct Flash->SD backup (nflasha2 + nflashaB0) + .sha256 + progress verified")

            # 8b. Hotplug rollover A->C: stale /dev/mmca1 mount (missing dir) falls back to live /dev/mmcc1
            (root / "mnt" / "sdC").mkdir(parents=True)
            (root / "proc" / "self" / "mounts").write_text(
                "/dev/nflasha2 /setting vfat rw,nodiratime,noatime,sync 0 0\n"
                "/dev/mmca1 /mnt/sdA_gone vfat rw,noatime 0 0\n"
                "/dev/mmcc1 /mnt/sdC vfat rw,noatime 0 0\n",
                encoding="ascii",
            )
            res_c = rpc_call(job_dir, nonce, 12, 8, target="nflasha2")
            assert res_c["error"] == 0 and res_c["sha_a"] == hashlib.sha256(p2_orig).digest()
            assert (job_dir / "out.bin").read_bytes() == b"SD(/dev/mmcc1):/A7IV_BACKUP/nflasha2.bin"
            assert (root / "mnt" / "sdC" / "A7IV_BACKUP" / "nflasha2.bin").read_bytes() == p2_orig
            print("[PASS] OP_DUMP_TO_SD hotplug rollover A->C & stale mount fallback verified")

            # 8c. Reverse-order latest-mount preference: both A and B valid -> picks latest B, and if C is stale falls back to B
            (root / "mnt" / "sdA").mkdir(parents=True)
            (root / "mnt" / "sdB").mkdir(parents=True)
            (root / "proc" / "self" / "mounts").write_text(
                "/dev/nflasha2 /setting vfat rw,nodiratime,noatime,sync 0 0\n"
                "/dev/mmca1 /mnt/sdA vfat rw,noatime 0 0\n"
                "/dev/mmcb1 /mnt/sdB vfat rw,noatime 0 0\n"
                "/dev/mmcc1 /mnt/sdC_gone vfat rw,noatime 0 0\n",
                encoding="ascii",
            )
            res_b = rpc_call(job_dir, nonce, 13, 8, target="nflasha2")
            assert res_b["error"] == 0
            assert (job_dir / "out.bin").read_bytes() == b"SD(/dev/mmcb1):/A7IV_BACKUP/nflasha2.bin"
            assert (root / "mnt" / "sdB" / "A7IV_BACKUP" / "nflasha2.bin").read_bytes() == p2_orig
            print("[PASS] OP_DUMP_TO_SD reverse-order rollover (skip stale C -> pick latest valid B over A) verified")

            # 8d. /dev getdents64 fallback + rollover sort order (C->B->A, part->subpart) + exFAT/FAT sniffing + mmca-char exclusion
            (root / "proc" / "self" / "mounts").write_text(
                "/dev/nflasha2 /setting vfat rw,nodiratime,noatime,sync 0 0\n",
                encoding="ascii",
            )
            exfat_vbr = bytearray(65536)
            exfat_vbr[0:3] = b"\xeb\x76\x90"
            exfat_vbr[3:11] = b"EXFAT   "
            exfat_vbr[510:512] = b"\x55\xaa"
            fat32_vbr = bytearray(65536)
            fat32_vbr[0:3] = b"\xeb\x58\x90"
            fat32_vbr[82:87] = b"FAT32"
            fat32_vbr[510:512] = b"\x55\xaa"
            (root / "dev" / "mmcc1").write_bytes(exfat_vbr)
            (root / "dev" / "mmca1").write_bytes(fat32_vbr)
            (root / "dev" / "mmcba").write_bytes(fat32_vbr)
            (root / "dev" / "mmca-char").write_bytes(exfat_vbr)
            res_ex = rpc_call(job_dir, nonce, 14, 8, target="nflasha2")
            assert res_ex["error"] == -19 and (res_ex["flags"] & 0x10) == 0, f"FAT present should not set exFAT-only flag: {res_ex}"
            diag_txt = (job_dir / "out.bin").read_bytes().decode("ascii")
            idx_c = diag_txt.find("mmcc1(64K,exFAT,m=")
            idx_a = diag_txt.find("mmca1(64K,FAT,m=")
            idx_ba = diag_txt.find("mmcba(64K,FAT,m=")
            assert 0 <= idx_c < idx_a < idx_ba, f"Unexpected rollover sort/diag: {diag_txt!r}"
            assert "mmca-char" not in diag_txt, f"Char dev leaked into diag: {diag_txt!r}"
            # Now remove FAT devices -> only exFAT remains -> must set flags & 0x10
            (root / "dev" / "mmca1").unlink()
            (root / "dev" / "mmcba").unlink()
            res_ex2 = rpc_call(job_dir, nonce, 15, 8, target="nflasha2")
            assert res_ex2["error"] == -19 and (res_ex2["flags"] & 0x10) != 0, f"Expected exFAT flag: {res_ex2}"
            diag_ex2 = (job_dir / "out.bin").read_bytes().decode("ascii")
            assert "mmcc1(64K,exFAT,m=" in diag_ex2
            print(f"[PASS] OP_DUMP_TO_SD /dev fallback + C->A->subpart sort + exFAT-only flag verified: {diag_txt}")

            # 9. Simulate Jiritsu non-atomic SET_FILE2 (0-byte open -> half write -> complete write)
            resp_path = job_dir / "resp"
            if resp_path.exists():
                resp_path.unlink()
            req_raw = struct.pack(
                REQ_FMT, b"A7IVRQ01", nonce, 16, 1, 0, 0,
                b"\x00" * 64, b"\x00" * 32, b"\x00" * 32, b"\x00" * 32, 0,
                b"\x00" * 32, b"A7IVEND1",
            )
            req_file = job_dir / "req"
            with open(req_file, "wb") as f:
                f.flush()
                time.sleep(0.020)  # worker sees 0-byte file mid-open
                f.write(req_raw[:128])
                f.flush()
                time.sleep(0.010)  # worker sees partial 128-byte file without end_magic
                f.write(req_raw[128:])
                f.flush()
            vals = struct.unpack(RESP_FMT, wait_file(resp_path))
            assert vals[2] == 16 and vals[4] == 0, f"Partial write race failed: {vals}"
            print("[PASS] Non-atomic Jiritsu req write tolerance verified")

            # 9b. OP_WRITE_DAT4 when /setting is mounted directly from /dev/cnflasha2
            (root / "proc" / "self" / "mounts").write_text(
                "/dev/cnflasha2 /setting vfat rw,nodiratime,noatime,sync 0 0\n",
                encoding="ascii",
            )
            res_cn2 = rpc_call(job_dir, nonce, 17, 6, sha_a=bytes([0x01, 0x06, 0x02, 0x06]))
            assert res_cn2["error"] == 0 and res_cn2["flags"] == 2, f"cnflasha2 /setting mount rejected: {res_cn2}"
            assert (root / "setting" / "updater" / "dat4").read_bytes() == bytes([0x02, 0x06])
            print("[PASS] OP_WRITE_DAT4 /dev/cnflasha2 /setting mount compatibility verified")

            # 10. OP_EXIT
            res = rpc_call(job_dir, nonce, 18, 99)
            assert res["error"] == 0
            rc = proc.wait(timeout=5)
            assert rc == 0, f"Worker exited with rc={rc}"
            print("[PASS] OP_EXIT clean shutdown (rc=0)")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

        # 11. Verify compiled AArch64 lzss_decompress + FNV-1a reproduces worker.elf byte-for-byte under QEMU
        wdir = Path(__file__).resolve().parent
        worker_elf = wdir / "build" / "worker.elf"
        if worker_elf.is_file():
            lz_c = root / "lz_test.c"
            lz_bin = root / "lz_test.elf"
            lz_out = root / "worker_decomp.elf"
            lz_c.write_text(
                '#include "lzss_tiny.h"\n'
                '#include "worker_blob.h"\n'
                'static u8 g_out[32768];\n'
                'void _start(void) {\n'
                '  i64 n = lzss_decompress(worker_blob, sizeof(worker_blob), g_out, WORKER_RAW_LEN);\n'
                '  if (n != (i64)WORKER_RAW_LEN) sys_exit(10);\n'
                '  u32 fnv = 0x811c9dc5U;\n'
                '  for (u32 i = 0; i < WORKER_RAW_LEN; i++) fnv = (fnv ^ g_out[i]) * 0x01000193U;\n'
                '  if (fnv != WORKER_RAW_FNV) sys_exit(11);\n'
                f'  i64 r = save_new_file("{lz_out}", g_out, WORKER_RAW_LEN, 0600);\n'
                '  sys_exit(r ? 12 : 0);\n'
                '}\n',
                encoding="ascii",
            )
            subprocess.run(
                [
                    os.environ.get("A64_CC", "aarch64-linux-gnu-gcc"),
                    "-Oz", "-ffreestanding", "-nostdlib", "-static", "-fno-pic", "-Wl,-e,_start",
                    f"-I{wdir}", f"-I{wdir / 'build'}", str(lz_c), "-o", str(lz_bin),
                ],
                check=True,
            )
            subprocess.run(["qemu-aarch64", str(lz_bin)], check=True)
            assert lz_out.read_bytes() == worker_elf.read_bytes(), "AArch64 LZSS decompressed ELF mismatch!"
            print(f"[PASS] AArch64 LZSS decompressor + FNV-1a QEMU verification ({len(worker_elf.read_bytes())} B exact match)")


if __name__ == "__main__":
    main()
