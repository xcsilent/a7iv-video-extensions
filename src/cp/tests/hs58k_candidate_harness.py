"""Unicorn smoke test for a reconstructed 1V C0036 CP image.

Exercises the installed format selector and original request constructor. It
checks the fields captured on the r10 50p recording boot, without hardware.
Pass --plan to validate and replay AGY's original 32-byte RAM patch on r10.
"""

import argparse
from pathlib import Path
import json
import struct
import sys

from unicorn import UC_HOOK_CODE
from unicorn import arm_const as arm

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "tools/firmware/cp/tests"))
sys.path.insert(0, str(ROOT / "tools/reverse/video5002"))
from test_cp import load_cp_uc, B, C, MODE_PLAN, WIRES
from execute_cp_catalog_request import CONSTRUCTOR_ARGS


def verify(cp_dir: Path, plan_path: Path | None = None, *, zaf_off: bool = False) -> dict:
    assert not zaf_off or plan_path, "ZAF-off requires an explicit r10 patch plan"
    u, meta, _, syms = load_cp_uc(cp_dir)
    assert meta["protocol_build"] == ("0x4b3236d3" if plan_path else "0x4b3236d8")
    if plan_path:
        assert meta["cp_sha256"] == "2aac9ab42c5e90adf48bd821643d908c0d0269d549c7fbf4e12249f94f9ca8f3"
        plan = json.loads(plan_path.read_text("utf-8"))
        assert plan["domain"] == "cp_data" and len(plan["patches"]) == 1
        assert syms["k58_tune"] == int(plan["patches"][0]["va"], 0)
        original = json.loads((ROOT / "analysis/captures/device/memdbg/"
            "20261208_111733_patch-apply_691060/plan_input.json").read_text("utf-8"))
        assert plan["guards"] == original["guards"]
        if not zaf_off:
            assert plan["patches"] == original["patches"]
        else:
            patch = plan["patches"][0]
            assert patch["va"] == original["patches"][0]["va"]
            assert patch["old"] == original["patches"][0]["old"]
            assert struct.unpack("<8I", bytes.fromhex(patch["new"])) == (
                424, 3392, 0x1c3501, 600, 9, 783, 1630, 0x260b03)
        for guard in plan["guards"]:
            expected = bytes.fromhex(guard["expected"])
            assert bytes(u.mem_read(int(guard["va"], 0), len(expected))) == expected, guard
        patch = plan["patches"][0]
        assert patch["kind"] == "data"
        old, new = bytes.fromhex(patch["old"]), bytes.fromhex(patch["new"])
        assert len(old) == len(new) == 32
        addr = int(patch["va"], 0)
        assert bytes(u.mem_read(addr, 32)) == old
        assert struct.unpack("<8I", old) == (424, 3392, 0x1c3501, 624, 1, 783, 1630, 0x1e1303)
        u.mem_write(addr, new)
        assert bytes(u.mem_read(addr, 32)) == new
    u.reg_write(arm.UC_ARM_REG_C1_C0_2, 0xf00000)
    u.reg_write(arm.UC_ARM_REG_FPEXC, 0x40000000)
    u.mem_map(0x1fd1000, 0x4000)
    controller = 0x12ba16c
    ctx, source, owner = B + 0xdc8, B + 0xde8, 0x143f724
    stack, stop, msg = 0x2060000, 0x207f000, 0x2068000
    heap = [0x2010000]

    def put(p, v):
        u.mem_write(p, struct.pack("<I", v))

    def get(p):
        return struct.unpack("<I", u.mem_read(p, 4))[0]

    def ret(value=0):
        u.reg_write(arm.UC_ARM_REG_R0, value)
        u.reg_write(arm.UC_ARM_REG_PC, u.reg_read(arm.UC_ARM_REG_LR))

    def native(mu, pc, _n, _user):
        r0 = mu.reg_read(arm.UC_ARM_REG_R0)
        r1 = mu.reg_read(arm.UC_ARM_REG_R1)
        if pc == 0x580498:
            p = heap[0]
            heap[0] += (r0 + 7) & ~7
            ret(p)
        elif pc == 0x42feb4:
            put(MODE_PLAN, 0x821)
            ret(0x1234)
        elif pc == 0xa32386:
            raise AssertionError("unexpected native assertion")

    u.hook_add(UC_HOOK_CODE, native)

    def call(target, *args):
        pc = syms[target] if isinstance(target, str) else target
        for i, value in enumerate(args[:4]):
            u.reg_write(getattr(arm, f"UC_ARM_REG_R{i}"), value)
        if len(args) > 4:
            u.mem_write(stack, struct.pack("<" + "I" * (len(args) - 4), *args[4:]))
        u.reg_write(arm.UC_ARM_REG_SP, stack)
        u.reg_write(arm.UC_ARM_REG_LR, stop | 1)
        u.emu_start(pc | 1, stop, count=2000000)
        assert u.reg_read(arm.UC_ARM_REG_PC) == stop
        assert u.reg_read(arm.UC_ARM_REG_SP) == stack
        return u.reg_read(arm.UC_ARM_REG_R0)

    args = list(CONSTRUCTOR_ARGS)
    args[0] = controller + 0x68c
    assert call(0x89af70, *args) == args[0]
    put(controller + 0x68c + 12, 1)
    put(controller, 0xc98220)
    put(controller + 0x684, args[0])
    recorded = json.loads((ROOT / "analysis/results/cp/controller_constructor_replay.json").read_text("utf-8"))
    u.mem_write(controller + 0x548, bytes.fromhex(recorded["configuration_hex"]))
    for off, val in ((0, B), (12, ctx), (16, B + 0x2520), (92, B + 0x4c70)):
        put(C + off, val)
    put(B + 0x19f4, 7 << 18)
    put(B + 0x11a4, 3)
    put(0x123dcf4, 100)
    put(0x123dcf8, 100)
    put(0x143c7c0, 729)
    assert call("k58_stage_bytes", 0, 30) == 0
    staged = {}
    for i in range(129):
        row = 0xfb33ec + 24 * i
        dst = get(row)
        addr = struct.unpack("<H", u.mem_read(dst - 2, 2))[0]
        staged[addr] = u.mem_read(dst, 1)[0]
    r10 = json.loads((ROOT / "analysis/captures/device/memdbg/"
        "20261208_111801_probe_hs58k_r10_1v_424_zaf21_l600_rec_b9f711/session.json").read_text("utf-8"))
    off_regs = {4: 0, 5: 1, 14: 0, 16: 0, 25: 0}
    for addr in (1, 4, 5, 6, 7, 8, 9, 14, 16, 25):
        expected = (off_regs[addr] if zaf_off and addr in off_regs
                    else r10["staged_regs"]["raw"][f"0x{addr:04x}"])
        assert staged[addr] == expected, (addr, staged[addr], expected)
    select_args = (C, 11, 22, 0, 0, 0, 0, 0, 0, 0, MODE_PLAN)
    observed = []
    for tag, output_wh in ((0xa9, (3840, 2160)), (0xaa, (1920, 1080))):
        wire = bytearray(WIRES["full50"])
        wire[19] = tag
        wire[9] = 1
        u.mem_write(msg, bytes(wire))
        put(syms["k60_full_format_desired"],
            (get(syms["k60_full_format_desired"]) & ~15) + 17)
        call("k60_full_format_commit", msg)
        put(syms["k60_full_format_snapshot"], get(syms["k60_full_format_desired"]))
        call("k60_stream_select", *select_args)
        assert get(MODE_PLAN) == 0x882
        assert call("k60_profile_plan_wh", MODE_PLAN) == output_wh[0] | output_wh[1] << 16
        catalog = get(controller + 0x684)
        assert catalog != controller + 0x68c and get(catalog + 4) == 31
        req = bytes(u.mem_read(get(catalog + 16) + 30 * 348, 348))
        primary = struct.unpack("<19H", u.mem_read(get(catalog + 13 * 4) + 30 * 38, 38))
        checks = {
            "mode": struct.unpack_from("<I", req, 0x20)[0] == 0x882,
            "v_ratio": struct.unpack_from("<H", req, 0x10)[0] == 1,
            "timing": struct.unpack_from("<3I", req, 0x24) == (424, 3392, 0x1c3501),
            "wh": struct.unpack_from("<H", req, 0x50)[0] == 5760
                  and struct.unpack_from("<H", req, 0x62)[0] == 3240,
            "zaf": struct.unpack_from("<H", req, 0x88)[0] == (0 if zaf_off else 21),
            "primary_crop": (primary[2], primary[4], primary[6], primary[13])
                            == (612, 5760, 652, 3240),
            "frame_time": struct.unpack_from("<I", req, 0xcc)[0] == 5120000,
        }
        assert all(checks.values()), {"checks": checks, "primary": primary}
        assert struct.unpack("<8I", u.mem_read(syms["k58_tune"], 32)) == (
            424, 3392, 0x1c3501, 600, 9 if zaf_off else 1, 783, 1630, 0x260b03)
        observed.append({"tag": hex(tag), "output": output_wh, "checks": checks})
    refresh_cases = []
    if zaf_off:
        # Exercise the actual resident refresh path in both directions. This
        # checks an existing C0036 catalog as well as cold attach, and ensures
        # ZAF-off does not persist after undo/reselection.
        primary_before = bytes(u.mem_read(get(catalog + 13 * 4) + 30 * 38, 38))
        for flags, lines, derived_value in ((1, 21, 21), (9, 0, 0), (1, 21, 21)):
            put(syms["k58_tune"] + 16, flags)
            # LTO inlines k58_catalog_refresh into the installed selector.
            call("k60_stream_select", *select_args)
            assert get(MODE_PLAN) == 0x882
            assert get(controller + 0x684) == catalog
            assert call("k58_stage_bytes", 0, 30) == 0
            req = bytes(u.mem_read(get(catalog + 16) + 30 * 348, 348))
            assert struct.unpack_from("<H", req, 0x88)[0] == lines
            assert struct.unpack_from("<H", req, 0x10)[0] == 1
            assert struct.unpack_from("<3I", req, 0x24) == (424, 3392, 0x1c3501)
            assert struct.unpack_from("<I", req, 0xcc)[0] == 5120000
            assert bytes(u.mem_read(get(catalog + 13 * 4) + 30 * 38, 38)) == primary_before
            secondary = struct.unpack("<19H", u.mem_read(get(catalog + 14 * 4) + 30 * 38, 38))
            derived = struct.unpack("<9H", u.mem_read(get(catalog + 17 * 4) + 30 * 18, 18))
            assert (secondary[13], derived[4]) == (lines, derived_value)
            for i in range(129):
                dst = get(0xfb33ec + 24 * i)
                addr = struct.unpack("<H", u.mem_read(dst - 2, 2))[0]
                if addr in (1, 4, 5, 14, 16, 25):
                    expected = (off_regs[addr] if flags == 9 and addr in off_regs
                                else r10["staged_regs"]["raw"][f"0x{addr:04x}"])
                    assert u.mem_read(dst, 1)[0] == expected
            refresh_cases.append({"flags": flags, "zaf_lines": lines, "status": "PASS"})
    return {"status": "PASS_OFFLINE_ONLY", "cp_sha256": meta["cp_sha256"],
            "plan": plan_path.name if plan_path else None, "cases": observed,
            "zaf_off": zaf_off, "refresh_cases": refresh_cases}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cp_dir", type=Path)
    parser.add_argument("--plan", type=Path, default=None)
    parser.add_argument("--zaf-off", action="store_true", help="Verify the r10 C0036 ZAF-off diagnostic plan")
    args = parser.parse_args()
    print(json.dumps(verify(args.cp_dir, args.plan, zaf_off=args.zaf_off), indent=2))
