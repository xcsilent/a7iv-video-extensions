"""Offline Unicorn regression for Stage 3 4-byte --lens-unfiltered CP patch."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import sys

from unicorn import arm_const as arm

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "tools/firmware/cp/tests"))
sys.path.insert(0, str(ROOT / "tools/firmware/cp"))

import build_cp as builder
from test_cp import load_cp_uc


def run_thumb(mu, start: int, stop: int, regs: dict[int, int] | None = None, count: int = 10000) -> int:
    mu.reg_write(arm.UC_ARM_REG_SP, 0x02060000)
    mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
    if regs:
        for reg, val in regs.items():
            mu.reg_write(reg, val)
    mu.emu_start(start | 1, stop, count=count)
    assert mu.reg_read(arm.UC_ARM_REG_PC) == stop, f"Did not reach 0x{stop:x}, stopped at 0x{mu.reg_read(arm.UC_ARM_REG_PC):x}"
    return mu.reg_read(arm.UC_ARM_REG_R0)


def verify(cp_dir: Path, parent_dir: Path | None = None) -> str:
    mu, meta, image, _ = load_cp_uc(cp_dir)
    assert meta.get("lens_unfiltered") is True, "manifest missing lens_unfiltered=True"

    # 1. Exact 4-byte bypass at 0x997618 (and exact 4-byte diff against stock-filter build if given).
    off = builder.LENS_UNFILTERED_VA - builder.BASE
    assert image[off : off + 4] == builder.LENS_UNFILTERED_NEW
    if parent_dir is not None and (parent_dir / "manifest.json").is_file():
        _, _, parent_img, _ = load_cp_uc(parent_dir)
        diffs = [i for i, (a, b) in enumerate(zip(parent_img, image)) if a != b]
        assert diffs == list(range(off, off + 4)), f"Unexpected diff offsets: {[hex(x) for x in diffs]}"
        assert parent_img[off : off + 4] == builder.LENS_UNFILTERED_OLD

    lr_stop = 0x0200F000
    buf = 0x02001001
    ptr = 0x02003000

    # 2. UpdateModelIdFilter still writes 1 to 0x14F3774 for C559/C55E,
    #    while cp_Mount_IsModelIdFiltered ALWAYS returns 0.
    for mid in (0xC559, 0xC55E, 0xFFFF, 0x8035):
        mu.mem_write(0x104C747, b"\x00")
        mu.mem_write(0x14F3774, b"\x00")
        run_thumb(mu, 0x9975D6, lr_stop, {arm.UC_ARM_REG_R0: mid})
        expected_ram = 1 if (mid >= 0xC000 and (mid & 0xFFF) != 0xFFF) else 0
        assert mu.mem_read(0x14F3774, 1)[0] == expected_ram
        ret = run_thumb(mu, 0x997618, lr_stop)
        assert ret == 0, f"cp_Mount_IsModelIdFiltered returned {ret} for 0x{mid:x}"

    # 3. Verify init reply filters (07, 08, 3D, 09) are all skipped for C559.
    mu.mem_write(0x14F3774, b"\x01")
    msg07 = b"\x07\xff\xff\x90\x01\x00\x00\x04\x12\x34\x59\xc5\xaa\xbb\xcc\xdd" + b"\x55" * 19
    mu.mem_write(buf, msg07)
    run_thumb(mu, 0x3B3CB0, 0x3B3CC2, {arm.UC_ARM_REG_R0: 0xC559, arm.UC_ARM_REG_R4: buf})
    assert bytes(mu.mem_read(buf, len(msg07))) == msg07, "0x07 reply was modified!"

    msg08 = bytes([0x08] + [((i * 37 + 11) & 0xFF) for i in range(1, 202)])
    mu.mem_write(buf, msg08)
    run_thumb(mu, 0x3B3006, 0x3B3014, {arm.UC_ARM_REG_R4: buf})
    assert bytes(mu.mem_read(buf, len(msg08))) == msg08, "0x08 reply was modified!"

    msg3d = bytes([0x3D] + [0xFF] * 63)
    mu.mem_write(buf, msg3d)
    run_thumb(mu, 0x3B321E, 0x3B322C, {arm.UC_ARM_REG_R4: buf})
    assert bytes(mu.mem_read(buf, len(msg3d))) == msg3d, "0x3D reply was modified!"

    msg09 = bytes([0x09] + [0xFF] * 11)
    mu.mem_write(buf, msg09)
    run_thumb(mu, 0x3B3DBA, 0x3B3DC8, {arm.UC_ARM_REG_R4: buf})
    assert bytes(mu.mem_read(buf, len(msg09))) == msg09, "0x09 startup reply was modified!"

    # 4. Verify cp_Mount_EvaluateBlCommand (0x3AD130) honors advertised 0x43/0x4A/0x5F via body profile.
    mu.mem_write(0x1407744, ptr.to_bytes(4, "little"))
    mu.mem_write(0x14F3209, b"\x00")   # profile index 0
    mu.mem_write(0x104C750, b"\x01")   # enable 0x41..0x49
    mu.mem_write(0x14F320C, b"\x00")
    mu.mem_write(ptr, b"\x01" + bytes([0xFF] * 32))
    for cmd in (0x43, 0x4A, 0x5F):
        res = run_thumb(mu, 0x3AD130, lr_stop, {arm.UC_ARM_REG_R0: cmd})
        assert res == 1, f"Expected cmd 0x{cmd:x} allowed when advertised, got {res}"

    # Unadvertised commands remain rejected.
    mu.mem_write(ptr, b"\x01" + bytes.fromhex("ff9f785d8260187e") + bytes(24))
    for cmd in (0x43, 0x4A, 0x5F):
        res = run_thumb(mu, 0x3AD130, lr_stop, {arm.UC_ARM_REG_R0: cmd})
        assert res == 0, f"Unadvertised cmd 0x{cmd:x} must stay rejected"

    # 5. Verify cp_Mount_TestFilteredInfo3DBit (0x3AFC7C) preserves bit 9 (CamCurve) & bit 13 (Breathing).
    mu.mem_write(0x1407528, (5).to_bytes(4, "little"))
    mu.mem_write(ptr + 313, bytes([0x3D, 0x01, 0x22]) + bytes(61))  # bit 0, bit 9 (byte 2 bit 1), bit 13 (byte 2 bit 5)
    for bit in (0, 9, 13):
        res = run_thumb(mu, 0x3AFC7C, lr_stop, {arm.UC_ARM_REG_R0: bit})
        assert res == 1, f"Expected 0x3D bit {bit} allowed, got {res}"

    # 6. Verify cp_Mount_BuildInfoSubMask0A (0x990A46) subscribes to INFO1 0x12..0x15 & INFO2 0x47/49/4A when lens bits set.
    mu.mem_write(0x1407538, (4).to_bytes(4, "little"))  # mount_type = 4 (E-mount)
    mu.mem_write(ptr + 81, b"\x20")                      # 0x08[13].bit5 -> INFO2 0x47
    mu.mem_write(ptr + 346, b"\x00\x90\x20\x30")         # 0x3D[33..36]: 0x1000, 0x8000, 0x200000, 0x10000000, 0x20000000
    mu.mem_write(ptr + 364, b"\x08")                     # 0x3D[51].bit3 -> INFO1 0x15
    sub_out = 0x02004000
    mu.mem_write(sub_out, bytes(20))
    run_thumb(mu, 0x990A46, lr_stop, {arm.UC_ARM_REG_R0: sub_out})
    mask = bytes(mu.mem_read(sub_out + 1, 16))
    assert (mask[2] & 0x3C) == 0x3C, f"Expected INFO1 0x12..0x15 bits set, got mask[2]={mask[2]:#x}"
    assert (mask[8] & 0x80) == 0x80, f"Expected INFO2 0x47 bit set, got mask[8]={mask[8]:#x}"
    assert (mask[9] & 0x06) == 0x06, f"Expected INFO2 0x49/0x4A bits set, got mask[9]={mask[9]:#x}"

    return "Stage 3 4-byte --lens-unfiltered CP patch verified across all init/cmd/3D/0A gates OK"


if __name__ == "__main__":
    cp_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "build/dev/cp-hs58k"
    parent = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    print(verify(cp_dir, parent))
