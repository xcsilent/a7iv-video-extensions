"""Verify data-only H/V/ZAF candidates against the exact recovered r10 image.

Executes the installed selector, staging and original request constructor. This
is a software check, not a CMOS/AF simulation. Never changes the CP image.
"""
import argparse
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import struct
import sys

from hs58k_candidate_harness import (ROOT, B, C, MODE_PLAN, WIRES, CONSTRUCTOR_ARGS,
                                  load_cp_uc, UC_HOOK_CODE, arm)
sys.path.insert(0,str(ROOT / "tools/memdbg"))
from build_hs58k_r10_plan import BASELINES, NAMES, write_plan, validate_standalone

CP = ROOT / "build/dev/cp-hs58k-r10-restored"
OUT = ROOT / "build/analysis/r10-timing"
PLANS = ROOT / "tools/memdbg/plans"
BASE = (424, 3392, 0x1c3501, 600, 1, 783, 1630, 0x260b03)
SHA = "2aac9ab42c5e90adf48bd821643d908c0d0269d549c7fbf4e12249f94f9ca8f3"


def timing(v):
    h = Fraction(1440000, v)
    integer = h.numerator // h.denominator
    f = h - integer
    assert 420 <= h <= 430 and v % 2 == 0
    assert f.denominator <= 255 and f.numerator <= 255
    return integer, v, (f.numerator << 16 | f.denominator << 8 | 1) if f else 0


def candidate(v, z, left=600):
    assert z % 2 == 1 and 1 <= z <= 81 and v - 3240 - z - 101 >= 0
    r10 = (z + 1) // 2
    return (*timing(v), left, 1, 783, 1630, (49-r10) << 16 | r10 << 8 | 3)


def run_cases(cases, *, before_case=None, after_case=None, cp_dir=CP,
              expected_sha=SHA, expected_build="0x4b3236d3"):
    u, meta, _, syms = load_cp_uc(cp_dir)
    assert meta["cp_sha256"] == expected_sha and meta["protocol_build"] == expected_build
    u.reg_write(arm.UC_ARM_REG_C1_C0_2, 0xf00000)
    u.reg_write(arm.UC_ARM_REG_FPEXC, 0x40000000)
    u.mem_map(0x1fd1000, 0x4000)
    controller = 0x12ba16c
    ctx = B + 0xdc8
    stack, stop, msg = 0x2060000, 0x207f000, 0x2068000
    heap = [0x2010000]

    def put(p, v):
        u.mem_write(p, struct.pack("<I", v))

    def get(p):
        return struct.unpack("<I", u.mem_read(p, 4))[0]

    def native(mu, pc, _n, _user):
        if pc == 0x580498:
            size = mu.reg_read(arm.UC_ARM_REG_R0)
            mu.reg_write(arm.UC_ARM_REG_R0, heap[0])
            heap[0] += (size + 7) & ~7
            mu.reg_write(arm.UC_ARM_REG_PC, mu.reg_read(arm.UC_ARM_REG_LR))
        elif pc == 0x42feb4:
            put(MODE_PLAN, 0x821)
            mu.reg_write(arm.UC_ARM_REG_R0, 0x1234)
            mu.reg_write(arm.UC_ARM_REG_PC, mu.reg_read(arm.UC_ARM_REG_LR))
        elif pc == 0xa32386:
            raise AssertionError("native assertion")

    u.hook_add(UC_HOOK_CODE, native)

    def call(target, *args):
        pc = syms[target] if isinstance(target, str) else target
        for i, v in enumerate(args[:4]):
            u.reg_write(getattr(arm, f"UC_ARM_REG_R{i}"), v)
        if len(args) > 4:
            u.mem_write(stack, struct.pack("<" + "I" * (len(args)-4), *args[4:]))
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
    fixture = json.loads((ROOT / "analysis/results/cp/controller_constructor_replay.json").read_text("utf-8"))
    u.mem_write(controller + 0x548, bytes.fromhex(fixture["configuration_hex"]))
    for off, val in ((0, B), (12, ctx), (16, B + 0x2520), (92, B + 0x4c70)):
        put(C + off, val)
    for addr, val in ((B+0x19f4, 7 << 18), (B+0x11a4, 3),
                      (0x123dcf4, 100), (0x123dcf8, 100), (0x143c7c0, 729)):
        put(addr, val)
    select_args = (C, 11, 22, 0, 0, 0, 0, 0, 0, 0, MODE_PLAN)
    results = []
    stock_snapshots = None
    staged_baseline = None
    for name, tune in cases:
        if before_case is not None:
            before_case(u,meta,syms,name,tune)
        u.mem_write(syms["k58_tune"], struct.pack("<8I", *tune))
        h, v, cnq, left, flags, r06, r08, packed = tune
        # 6D765A/6D7670 load the correction with LDRSB, n and q are unsigned.
        correction = int.from_bytes(bytes([cnq & 255]), 'little', signed=True)
        heff = Fraction(h) + Fraction((cnq >> 16) & 255, (cnq >> 8) & 255) * correction
        z = 2*((packed >> 8) & 255)-1
        assert heff*v == 1440000 and flags == 1 and packed & 255 == 3
        assert call("k58_stage_bytes", 0, 30) == 0
        staged = {}
        for i in range(129):
            row = 0xfb33ec + 24*i
            dst = get(row)
            reg = struct.unpack("<H", u.mem_read(dst-2, 2))[0]
            staged[reg] = u.mem_read(dst, 1)[0]
            if reg not in (1, 4, 5, 6, 7, 8, 9, 14, 16, 25):
                assert staged[reg] == u.mem_read(row+4+14, 1)[0]
        assert (staged[1], staged[4], staged[5]) == (3, 1, 5)
        assert staged[6] | staged[7] << 8 == r06
        assert staged[8] | staged[9] << 8 == r08
        assert (staged[14], staged[16], staged[25]) == (packed >> 16, (z+1)//2, (z+1)//2+10)
        if staged_baseline is None:
            staged_baseline = staged.copy()
        formats = []
        for tag, wh in ((0xa9, (3840, 2160)), (0xaa, (1920, 1080))):
            wire = bytearray(WIRES["full50"])
            wire[19], wire[9] = tag, 1
            u.mem_write(msg, bytes(wire))
            put(syms["k60_full_format_desired"], (get(syms["k60_full_format_desired"]) & ~15) + 17)
            call("k60_full_format_commit", msg)
            put(syms["k60_full_format_snapshot"], get(syms["k60_full_format_desired"]))
            call("k60_stream_select", *select_args)
            assert get(MODE_PLAN) == 0x882
            assert call("k60_profile_plan_wh", MODE_PLAN) == wh[0] | wh[1] << 16
            catalog = get(controller + 0x684)
            assert get(catalog+4) == 31
            req = bytes(u.mem_read(get(catalog+16) + 30*348, 348))
            unpack = lambda fmt, off: struct.unpack_from(fmt, req, off)
            tables = {}
            now_stock = {}
            for view, stride in ((5,20),(7,28),(8,14),(9,28),(10,12),(11,24),(12,24),(13,38),(14,38),(15,16),(17,18)):
                addr = get(catalog+4*view)
                now_stock[view] = bytes(u.mem_read(addr, 30*stride))
                tables[str(view)] = list(struct.unpack("<"+"H"*(stride//2), u.mem_read(addr+30*stride, stride)))
            if stock_snapshots is None:
                stock_snapshots = now_stock
            assert now_stock == stock_snapshots, "candidate changed a stock row"
            p, s, d = tables["13"], tables["14"], tables["17"]
            assert (p[2],p[4],p[6],p[13]) == (12+left,5760,4+1248-left,3240)
            assert sum(p[:9]) == 7064 and sum(p[9:]) == 3318
            assert s[13] == z and d[4] == (z+1)//2+10
            read_start_lines=tables["8"][0]+sum(p[9:13])+sum(s[9:14])+s[15]
            assert read_start_lines == 101+z
            assert unpack("<H",0x10) == (1,)
            assert unpack("<3I",0x24) == tune[:3]
            assert unpack("<H",0x50) == (5760,) and unpack("<H",0x62) == (3240,)
            assert unpack("<H",0x88) == (z,)
            assert unpack("<I",0xcc) == (5120000,)
            assert unpack("<H",0xe4) == (5120,)
            assert unpack("<2H",0xc2) == (v//2,v//2)
            # Original 12FDE0 independently rounds start and length, then sums.
            rounded = lambda x: (x.numerator*2+x.denominator)//(2*x.denominator)
            k = heff/72
            assert unpack("<2H",0xe6) == (rounded((101+z)*k*256/1000), rounded(3240*k*256/1000))
            end_ticks = sum(unpack("<2H",0xe6))
            formats.append({"tag":hex(tag), "output":wh, "request_hex":req.hex(),
                "e6_e8_ea_ec":unpack("<4H",0xe6), "frame_ticks_256ms":unpack("<H",0xe4)[0],
                "end_ms_rounded":end_ticks/256, "remaining_ticks":5120-end_ticks,
                "read_start_terms":{"f8_0":tables["8"][0],"primary_9_to_12":sum(p[9:13]),
                    "secondary_9_to_13":sum(s[9:14]),"secondary_15":s[15]},
                "request_f0":unpack("<2H",0xf0), "request_154":unpack("<2H",0x154),
                "request_148":unpack("<4H",0x148), "tables":tables})
        results.append({"name":name, "tune":tune, "tune_hex":struct.pack("<8I",*tune).hex(),
            "h_eff":str(heff), "zaf":z, "blank_lines":v-3240-z-101,
            "end_ms_exact":float(Fraction(20*(3240+z+101),v)),
            "staged":{f"0x{k:04x}":val for k,val in staged.items()},
            "staged_delta_from_baseline":{f"0x{k:04x}":[staged_baseline[k],val]
                                          for k,val in staged.items() if val != staged_baseline[k]},
            "formats":formats, "status":"PASS_OFFLINE_ONLY"})
        if after_case is not None:
            after_case(u,meta,syms,name,tune)
    return results


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-plans", action="store_true")
    parser.add_argument("--plan", type=Path, help="Also execute one standalone candidate's tune offline")
    args=parser.parse_args()
    cases=[("baseline",BASE),
           ("h421_v3420_z21",candidate(3420,21)),
           ("h421_v3420_z49",candidate(3420,49)),
           ("h421_v3420_z51",candidate(3420,51)),
           ("h420_v3424_z53",candidate(3424,53)),
           ("h424_v3392_z37",candidate(3392,37)),
           ("h421_v3420_z49_left576",candidate(3420,49,576)),
           ("undo_left600",candidate(3420,49)),
           ("left584_check",candidate(3420,49,584)),
           ("undo_baseline",BASE)]
    if args.plan:
        target=validate_standalone(json.loads(args.plan.read_text("utf-8")))
        cases[-1:-1]=[(args.plan.stem,struct.unpack("<8I",target))]
    results=run_cases(cases)
    assert results[0]["formats"] == results[-1]["formats"], "undo did not restore baseline request/tables"
    reference=next(r for r in results if r["name"]=="h421_v3420_z49")
    shifted=next(r for r in results if r["name"]=="h421_v3420_z49_left576")
    restored=next(r for r in results if r["name"]=="undo_left600")
    assert restored["formats"]==reference["formats"], "left undo changed the original ZAF49 request"
    assert shifted["staged"]==reference["staged"], "left-only change altered sensor bytes"
    for a,b in zip(reference["formats"],shifted["formats"]):
        ab,bb=bytes.fromhex(a["request_hex"]),bytes.fromhex(b["request_hex"])
        changed=[i for i in range(348) if ab[i]!=bb[i]]
        assert changed and set(changed)<= {0x4c,0x4d,0x54,0x55}, changed
        for view in a["tables"]:
            if view!="13": assert a["tables"][view]==b["tables"][view], view
    enumerated=[]
    for v in range(3348,3430,2):
        try: t=timing(v)
        except AssertionError: continue
        max_z=min(81, v-3240-101-30)
        if max_z % 2 == 0: max_z-=1
        enumerated.append({"timing":t,"h_eff":str(Fraction(1440000,v)),"zaf_max_with_30_blank":max_z if max_z>=1 else None})
    report={"cp_sha256":SHA,"status":"PASS_OFFLINE_ONLY","enumerated_50p":enumerated,
            "cases":results,"notes":["No CMOS, optical or AF validation", "r10 clones stock f5/f8 and does not rebuild ZafSgcTable"]}
    if args.write_plans:
        report["plans"]=[write_plan(tune,NAMES[key]) for key,tune in BASELINES.items()]
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/"verification.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    for r in results:
        f=r["formats"][0]
        print(r["name"], "H="+r["h_eff"], "ZAF=",r["zaf"], "blank=",r["blank_lines"],
              "end_ms=",f["end_ms_rounded"], "F0=",f["request_f0"], "154=",f["request_154"])
    print(json.dumps({k:v for k,v in report.items() if k!="cases"},indent=2))


if __name__ == "__main__": main()
