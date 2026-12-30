#!/usr/bin/env python3
"""Unicorn ARMv7-A regression test for CP boot MMU setup (0x108398..0x108728)
and late runtime unmap (0x581900), verifying the 96 KB independent RX window
(.ext_code @ 0x00110000..0x00128000) under both boot_flag=0 (DRAM) and
boot_flag=1 (NOR XIP 0xD0208000..0xD0220000).
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
for p in (ROOT, ROOT / "build/host-deps"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_MODE_ARM, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_SP,
)

from tools.firmware.abi.abi_constants import (
    CP_BASE_VA,
    CP_EXT_CODE_BYTES,
    CP_EXT_CODE_VA,
    CP_STREAM_BASE_VA,
    CP_STREAM_BYTES,
)

OFFICIAL_CP = ROOT / "build/official/extracted/nflasha8/CPAPP-B.BIN"
DEFAULT_CP = ROOT / "build/dev/cp-hs58k/CPAPP-B.hs4k-lut-lean-v138.BIN"

L1_BASE = 0x01568000
L2_BASE = 0x0156C000
L2_POOL_SLOTS = 32
BOOT_STACK_TOP = 0x00109F20
RT_STACK_TOP = 0x01577000
MMU_SETUP_START = 0x00108398
MMU_SETUP_STOP = 0x00108728
SOLID_MEM_INIT_START = 0x005788D0
CACHE_GEOM_INIT = 0x005838E4
SMP_BARRIER_INIT = 0x0057B548
L2_CACHE_CLEAN = 0x00584320


def translate_va(mu: Uc, va: int) -> tuple[str, int, int, int]:
    """Decode ARMv7 short-descriptor L1/L2 entry for a 4 KB page."""
    l1_idx = va >> 20
    l1 = struct.unpack("<I", mu.mem_read(L1_BASE + l1_idx * 4, 4))[0]
    l1_type = l1 & 3
    if l1_type == 0:
        return ("FAULT", 0, 0, 0)
    if l1_type == 2:
        pa = (l1 & 0xFFF00000) | (va & 0x000FFFFF)
        ap = ((l1 >> 15) & 1) << 2 | ((l1 >> 10) & 3)
        xn = (l1 >> 4) & 1
        return ("SEC", pa, ap, xn)
    if l1_type == 1:
        l2_pa = l1 & 0xFFFFFC00
        l2_idx = (va >> 12) & 0xFF
        l2 = struct.unpack("<I", mu.mem_read(l2_pa + l2_idx * 4, 4))[0]
        if (l2 & 3) == 0:
            return ("L2_FAULT", 0, 0, 0)
        pa = (l2 & 0xFFFFF000) | (va & 0xFFF)
        ap = ((l2 >> 9) & 1) << 2 | ((l2 >> 4) & 3)
        xn = l2 & 1
        return ("PAGE", pa, ap, xn)
    return ("OTHER", 0, 0, 0)


def count_l2_slots(mu: Uc) -> int:
    """Count non-zero 1 KB L2 tables inside 0x0156C000..0x01574000."""
    used = 0
    for i in range(L2_POOL_SLOTS):
        tbl = bytes(mu.mem_read(L2_BASE + i * 0x400, 0x400))
        if any(tbl):
            used += 1
    return used


def build_synthetic_image() -> bytes:
    """Apply the exact cp_boot.S + 0x581900 patches onto official 6.02 CPAPP-B.BIN
    for standalone offline MMU verification without requiring a freshly linked ELF."""
    raw = bytearray(OFFICIAL_CP.read_bytes())
    cur_helper_path = ROOT / "build/dev/cp-hs58k/boot/helper.bin"
    cur_entry_path = ROOT / "build/dev/cp-hs58k/boot/entry.bin"
    if not (cur_helper_path.is_file() and cur_entry_path.is_file()):
        raise FileNotFoundError("existing boot/helper.bin & boot/entry.bin needed for --synthetic-check")
    entry = cur_entry_path.read_bytes()
    helper = bytearray(cur_helper_path.read_bytes())

    # If helper.bin already contains the 0x110000 mapping (`mov r0, #0x110000` = 0xe3a00811),
    # use it as-is instead of injecting a duplicate 28-byte block.
    if struct.pack("<I", 0xE3A00811) in helper:
        new_helper = bytes(helper)
    else:
        # Locate the end of the 0x1044000 mapping (`blx r12` = 0xe12fff3c before `pop {r0,r1}` = 0xe8bd0003)
        pop_sig = struct.pack("<I", 0xE8BD0003)
        ins_off = helper.find(pop_sig)
        assert ins_off > 0 and struct.unpack_from("<I", helper, ins_off - 4)[0] == 0xE12FFF3C

        # Find literal pool entry 0x00108768 so our new `ldr r12, =0x108768` reuses it
        lit_off = helper.find(struct.pack("<I", 0x00108768))
        assert lit_off > ins_off

        # Adjust existing PC-relative LDRs before ins_off that reference the literal pool (shifted by +28 B)
        shift = 28
        for off in range(0, ins_off, 4):
            w = struct.unpack_from("<I", helper, off)[0]
            if (w & 0x0FFF0000) == 0x059F0000:  # LDR Rd, [PC, #+imm12]
                imm = w & 0xFFF
                if off + 8 + imm >= ins_off:
                    struct.pack_into("<I", helper, off, (w & 0xFFFFF000) | (imm + shift))

        new_lit_off = lit_off + shift
        ldr_r12_off = ins_off + 20
        ldr_imm = new_lit_off - (ldr_r12_off + 8)
        assert 0 <= ldr_imm < 0x1000
        patch_insns = struct.pack(
            "<7I",
            0xE3A00811,              # mov r0, #0x110000
            0xE3A01B60,              # mov r1, #0x18000
            0xE59D2050,              # ldr r2, [sp, #0x50]
            0xE2422B60,              # sub r2, r2, #0x18000
            0xE3A0300F,              # mov r3, #15
            0xE59FC000 | ldr_imm,    # ldr r12, =0x108768
            0xE12FFF3C,              # blx r12
        )
        new_helper = bytes(helper[:ins_off]) + patch_insns + bytes(helper[ins_off:])
    assert len(new_helper) == 220 <= 256, len(new_helper)

    def put(va: int, data: bytes) -> None:
        raw[va - CP_BASE_VA : va - CP_BASE_VA + len(data)] = data

    put(0x1086D4, entry)
    put(0x128140, struct.pack("<I", 0x114000))
    put(0x12814C, struct.pack("<I", 0x522000))
    put(0x574CE4, struct.pack("<I", 0xE304340C))
    put(0x1083EC, struct.pack("<I", 0xE3031FFF))
    put(0x5819A4, struct.pack("<I", 0xE3002000))
    put(0x5819B8, struct.pack("<I", 0xE3402011))
    put(0x00D6EEA0, struct.pack("<I", 0x00008000))
    put(0x1044120, new_helper)
    # Sentinel pattern in .ext_code & .stream to verify integrity
    put(CP_EXT_CODE_VA, struct.pack("<I", 0xCAFEBABE))
    put(0x1048000, struct.pack("<I", 0xDEADBEEF))
    return bytes(raw)


def run_boot_and_unmap(cp_bytes: bytes, boot_flag: int) -> dict:
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(0x00000000, 0x04000000)
    mu.mem_write(CP_BASE_VA, cp_bytes)
    mu.mem_write(0x03E42000, bytes([boot_flag, 0]))

    # Track early boot writes into 0x00108000..0x00128000
    boot_writes: list[int] = []

    def on_write(_uc, _access, addr, _size, _value, _user):
        if 0x00108000 <= addr < 0x00128000:
            boot_writes.append(addr)

    # Skip CP15 cache/TLB maintenance (`mcr/mrc p15, ...`) in Unicorn
    def on_code(uc, addr, size, _user):
        w = struct.unpack("<I", uc.mem_read(addr, 4))[0]
        if (w & 0x0F000F10) == 0x0E000F10:
            uc.reg_write(UC_ARM_REG_PC, addr + 4)

    hw = mu.hook_add(UC_HOOK_MEM_WRITE, on_write)
    hc = mu.hook_add(UC_HOOK_CODE, on_code)

    # Stage 1: Boot MMU setup 0x108398..0x108728
    mu.reg_write(UC_ARM_REG_SP, BOOT_STACK_TOP)
    mu.reg_write(UC_ARM_REG_LR, MMU_SETUP_STOP)
    try:
        mu.emu_start(MMU_SETUP_START, MMU_SETUP_STOP, count=5000000)
    except Exception as exc:
        pc = mu.reg_read(UC_ARM_REG_PC)
        raise RuntimeError(
            f"Stage1 failed boot_flag={boot_flag} PC={pc:#x} "
            f"R0={mu.reg_read(UC_ARM_REG_R0):#x} R1={mu.reg_read(UC_ARM_REG_R1):#x} "
            f"R2={mu.reg_read(UC_ARM_REG_R2):#x} R3={mu.reg_read(UC_ARM_REG_R3):#x} "
            f"SP={mu.reg_read(UC_ARM_REG_SP):#x}: {exc}"
        ) from exc

    l2_after_boot = count_l2_slots(mu)
    max_boot_write = max(boot_writes) if boot_writes else 0
    assert max_boot_write < CP_EXT_CODE_VA, (
        f"boot_flag={boot_flag}: boot write {max_boot_write:#x} intruded into .ext_code"
    )

    # Verify .stream copy landed in 0x1564410
    stream_first = mu.mem_read(CP_STREAM_BASE_VA, 4)
    src_first = cp_bytes[0x1048000 - CP_BASE_VA : 0x1048000 - CP_BASE_VA + 4]
    assert bytes(stream_first) == src_first, "boot_helper .stream copy mismatch"

    # Stage 2: Full SOLID memory init loc_5788D0 (runs sub_581900 unmap AND
    # walks 19-entry static memory map table 0x00D6EE60 via sub_598B28 -> sub_5783E0 -> sub_5821C8).
    # Without shrinking 0x00D6EE9C ('BOOT') size from 0x20000 to 0x8000, sub_5783E0
    # overwrites 0x00110000..0x00127FFF to RW+XN=1 (0x41F), causing an instant Prefetch Abort
    # on the first call into .ext_code!
    mu.hook_del(hw)
    unmap_calls: list[tuple[int, int]] = []
    ret_sentinel = 0x03FFFFFC

    def on_mem_init_code(uc, addr, size, _user):
        if addr in (CACHE_GEOM_INIT, SMP_BARRIER_INIT, L2_CACHE_CLEAN):
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
            return
        if addr == 0x00581BA0:
            unmap_calls.append((uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)))
        w = struct.unpack("<I", uc.mem_read(addr, 4))[0]
        if (w & 0x0F000F10) == 0x0E000F10:
            uc.reg_write(UC_ARM_REG_PC, addr + 4)

    mu.hook_del(hc)
    mu.hook_add(UC_HOOK_CODE, on_mem_init_code)
    mu.reg_write(UC_ARM_REG_SP, RT_STACK_TOP)
    mu.reg_write(UC_ARM_REG_LR, ret_sentinel)
    mu.emu_start(SOLID_MEM_INIT_START, ret_sentinel, count=5000000)

    l2_after_unmap = count_l2_slots(mu)

    # Assert 1: All 24 pages of .ext_code (0x00110000..0x00128000) stay mapped RX (XN=0, AP=RO)
    # after BOTH sub_581900 unmap AND 0x00D6EE60 SOLID static memory map remap!
    exp_pa_base = CP_EXT_CODE_VA if boot_flag == 0 else 0xD0208000
    for off in range(0, CP_EXT_CODE_BYTES, 0x1000):
        va = CP_EXT_CODE_VA + off
        kind, pa, ap, xn = translate_va(mu, va)
        assert kind == "PAGE", f"boot_flag={boot_flag} VA {va:#x}: expected PAGE, got {kind}"
        assert pa == exp_pa_base + off, f"boot_flag={boot_flag} VA {va:#x}: PA {pa:#x} != {exp_pa_base + off:#x}"
        assert xn == 0, f"boot_flag={boot_flag} VA {va:#x}: XN must be 0 (executable), got {xn}"
        assert ap == 7, f"boot_flag={boot_flag} VA {va:#x}: AP={ap} (expected 7 = RO, matching flags=15)"

    # Assert 2: After 0x00D6EE60 remap:
    # - 0x00000000 (NULL guard) stays unmapped
    # - 0x00100000..0x00107FFF ('PARAM') is mapped RO+XN=1 (ap=7, xn=1)
    # - 0x00108000..0x0010FFFF ('BOOT', shrunk to 32 KB) is mapped RW+XN=1 (ap=1, xn=1)
    kind, _, _, _ = translate_va(mu, 0x00000000)
    assert kind in ("FAULT", "L2_FAULT"), f"boot_flag={boot_flag} VA 0x0 should stay unmapped, got {kind}"
    kind, pa, ap, xn = translate_va(mu, 0x00100000)
    assert (kind, pa, ap, xn) == ("PAGE", 0x00100000, 7, 1), f"PARAM mismatch: {(kind, hex(pa), ap, xn)}"
    for va in (0x00108000, 0x00109000, 0x0010F000):
        kind, pa, ap, xn = translate_va(mu, va)
        assert (kind, pa, ap, xn) == ("PAGE", va, 1, 1), f"BOOT mismatch at {va:#x}: {(kind, hex(pa), ap, xn)}"

    # Assert 3: Stock .text (0x00128000) still mapped RX
    kind, pa, ap, xn = translate_va(mu, 0x00128000)
    exp_text_pa = 0x00128000 if boot_flag == 0 else 0xD0220000
    assert kind == "PAGE" and pa == exp_text_pa and xn == 0 and ap == 7

    # Assert 4: .boot_helper + .text (0x01044000..0x01046000) & .stream (0x01564000..0x01568000) stay RWX
    # (flags=14 -> APX=0, AP=01 -> ap=1 privileged RW, XN=0 executable)
    for va in (0x01044000, 0x01045000, 0x01564000, 0x01565000, 0x01566000, 0x01567000):
        kind, pa, ap, xn = translate_va(mu, va)
        assert kind == "PAGE" and pa == va and xn == 0 and ap == 1, (
            f"boot_flag={boot_flag} VA {va:#x}: expected RWX PAGE (ap=1, xn=0), got {(kind, hex(pa), ap, xn)}"
        )

    # Assert 5: L2 pool budget matches exact post-loc_5788D0 counts (7/32 DRAM, 16/32 NOR XIP)
    expected_l2 = 7 if boot_flag == 0 else 16
    assert l2_after_unmap == expected_l2, (
        f"boot_flag={boot_flag}: L2 pool used {l2_after_unmap}/32, expected {expected_l2}/32"
    )

    return {
        "boot_flag": boot_flag,
        "max_boot_write_va": hex(max_boot_write),
        "l2_after_boot": f"{l2_after_boot}/{L2_POOL_SLOTS}",
        "l2_after_unmap": f"{l2_after_unmap}/{L2_POOL_SLOTS}",
        "unmap0_range": f"{unmap_calls[0][0]:#x}..{unmap_calls[0][0] + unmap_calls[0][1]:#x}" if unmap_calls else None,
        "ext_code_va": f"{CP_EXT_CODE_VA:#x}..{CP_EXT_CODE_VA + CP_EXT_CODE_BYTES:#x}",
        "ext_code_pa": f"{exp_pa_base:#x}..{exp_pa_base + CP_EXT_CODE_BYTES:#x}",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cp", type=Path, default=DEFAULT_CP, help="Built CPAPP-B.BIN image to verify")
    parser.add_argument(
        "--synthetic-check",
        action="store_true",
        help="Synthesize patched image in memory from official 6.02 + cp_boot.S/0x581900 diff",
    )
    args = parser.parse_args()

    cp_bytes = build_synthetic_image() if args.synthetic_check else args.cp.read_bytes()
    results = [run_boot_and_unmap(cp_bytes, bf) for bf in (0, 1)]
    print(json.dumps({"mode": "synthetic" if args.synthetic_check else str(args.cp), "results": results}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
