#!/usr/bin/env python3
"""Standalone offline Unicorn verification of shipped 3.5K Open Gate (3456x2304) AV & AP plans."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import struct
import unittest

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
from unicorn import arm64_const as arm

import sys
ROOT = Path(__file__).resolve().parents[4]
if str(ROOT / "tools/memdbg") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools/memdbg"))
import memdbg_host as host

PLANS = ROOT / "tools/firmware/ap/open_gate"
AV_PLAN = PLANS / "av_cam_iso_35k.json"
AP_PLAN = PLANS / "libmpr_iso_35k.json"
AV_OFFICIAL = ROOT / "build/official/extracted/nflasha3/AV-CAM.BIN"
AV_SHA = "d70ea2d700bc5fb7aa1bcfdb46eb5adb45e7d8ed703f2167fb7526f89d177d3f"
MPR = ROOT / "build/official/extracted/nflasha15/lib/libmpr.so"

BASE, RAM = 0x1000000, 0x4000000
HANDLER, REQUEST, OUTPUT, STACK, STOP = RAM, RAM + 0x10000, RAM + 0x11000, RAM + 0x20000, RAM + 0x30000
REGS = [getattr(arm, f"UC_ARM64_REG_X{i}") for i in range(31)]
OBSERVED = bytes.fromhex(
    "0000000002000000000f000a0000000000000000f90057800e00000000000000"
    "0000000000000000000000000000000000000000000000001f00000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000070550400000000004024000000000000000001000000"
    "0000000000000000")


class Replay:
    def __init__(self, patched: bool, plan_path: Path = AV_PLAN) -> None:
        raw = bytearray(AV_OFFICIAL.read_bytes())
        assert hashlib.sha256(raw).hexdigest() == AV_SHA
        if patched:
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            for item in plan["patches"]:
                at = int(item["va"], 16)
                old, new = bytes.fromhex(item["old"]), bytes.fromhex(item["new"])
                assert raw[at : at + len(old)] == old and len(old) == len(new)
                raw[at : at + len(new)] = new
        self.mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        self.mu.mem_map(BASE, (len(raw) + 0xFFF) & ~0xFFF)
        self.mu.mem_write(BASE, bytes(raw))
        self.mu.mem_map(RAM, 0x40000)
        self.mu.hook_add(UC_HOOK_CODE, self._hook)

    def _hook(self, mu, pc, size, _) -> None:
        off = pc - BASE
        if off in (0x27274C, 0x27278C):
            mu.reg_write(REGS[0], 0)
        elif off == 0x272CA8:
            dst, src, count = (mu.reg_read(REGS[i]) for i in range(3))
            assert count <= 256
            mu.mem_write(dst, bytes(mu.mem_read(src, count)))
        elif off == 0x2136C4:
            mu.reg_write(REGS[0], 1)
        elif off == 0x13CDF4:
            # Rebase 64-bit absolute kernel jump-table target from 0xFFFFFFC001000000 to BASE
            mu.reg_write(REGS[8], (mu.reg_read(REGS[8]) - 0xFFFFFFC001000000) + BASE)
            return
        else:
            return
        mu.reg_write(arm.UC_ARM64_REG_PC, mu.reg_read(arm.UC_ARM64_REG_LR))

    def call(self, offset: int, *args: int) -> int:
        for i, val in enumerate(args):
            self.mu.reg_write(REGS[i], val)
        self.mu.reg_write(arm.UC_ARM64_REG_SP, STACK)
        self.mu.reg_write(arm.UC_ARM64_REG_LR, STOP)
        saved = {i: 0x12340000 + i for i in range(19, 30)}
        for i, val in saved.items():
            self.mu.reg_write(REGS[i], val)
        self.mu.emu_start(BASE + offset, STOP, count=200000)
        assert self.mu.reg_read(arm.UC_ARM64_REG_PC) == STOP
        assert self.mu.reg_read(arm.UC_ARM64_REG_SP) == STACK
        assert all(self.mu.reg_read(REGS[i]) == val for i, val in saved.items())
        return self.mu.reg_read(REGS[0])

    def prepare(self, quality: int, fps: int, input_fps: int, height: int, chroma: int = 0) -> bytes:
        req = bytearray(OBSERVED[:136] + struct.pack("<4I", 1, 10, 25, 0))
        struct.pack_into("<H", req, 10, height)
        for off, val in ((28, input_fps), (36, fps), (56, quality), (120, chroma), (124, 1)):
            struct.pack_into("<I", req, off, val)
        self.mu.mem_write(REQUEST, bytes(req))
        self.mu.mem_write(HANDLER + 0xE110, bytes(req[:136]))
        return bytes(req)


class Profile35kPathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.av = json.loads(AV_PLAN.read_text(encoding="utf-8"))
        cls.ap = json.loads(AP_PLAN.read_text(encoding="utf-8"))

    def test_plans_match_official_bytes_and_preserve_global_tables(self) -> None:
        for role, plan, raw in (("av", self.av, AV_OFFICIAL.read_bytes()), ("ap", self.ap, MPR.read_bytes())):
            self.assertTrue(host.validate_patch_plan(plan)["valid"])
            for g in plan["guards"]:
                at, exp = int(g["va"], 16), bytes.fromhex(g["expected"])
                self.assertEqual(raw[at : at + len(exp)], exp, f"{role} guard @ {at:#x}")
            for p in plan["patches"]:
                at, old, new = int(p["va"], 16), bytes.fromhex(p["old"]), bytes.fromhex(p["new"])
                self.assertEqual(raw[at : at + len(old)], old, f"{role} old @ {at:#x}")
                self.assertEqual(len(old), len(new))
                if role == "av":
                    for lo, hi in ((0x38393C, 0x39B4EC), (0x3B32CC, 0x3D49CC)):
                        self.assertTrue(at + len(new) <= lo or at >= hi)

    def test_av_3456_lookup_createch_validators_and_starttbl(self) -> None:
        cases = (
            # 4:2:0 10-bit (150M / 75M / 45M)
            (0, 23, (101814, 101815)),
            (0, 31, (101816, 101817)),
            (0, 35, (101818, 101819)),
            # 4:2:2 10-bit (200M / 150M / 100M)
            (1, 21, (101520, 101521)),
            (1, 26, (101518, 101519)),
            (1, 33, (101522, 101523)),
        )
        for chroma, q, ids in cases:
            for fps in (0, 1):
                for input_fps in (0, 60):
                    with self.subTest(chroma=chroma, quality=q, fps=fps, input_fps=input_fps):
                        replay = Replay(True, AV_PLAN)
                        request = bytearray(replay.prepare(q, fps, input_fps, 2304, chroma=chroma))
                        struct.pack_into("<H", request, 8, 3456)
                        replay.mu.mem_write(REQUEST, bytes(request))
                        replay.mu.mem_write(HANDLER + 0xE110, bytes(request[:136]))
                        self.assertEqual(replay.call(0x214664, HANDLER, REQUEST, OUTPUT), 1)
                        create = bytes(replay.mu.mem_read(OUTPUT, 136))
                        profile = bytes(replay.mu.mem_read(HANDLER + 0xE010, 256))
                        self.assertEqual(create[2], 2)
                        self.assertEqual(struct.unpack_from("<2H", create, 8), (3456, 2304))
                        # Guard against clobbering live w9/w10 (EBC_LD/EBC_CD) at 0x214780
                        self.assertEqual((create[16], create[17]), (0, 4))
                        self.assertEqual(replay.call(0x26B2D0, OUTPUT + 8, 0), 0)
                        for off in (4, 0x8A):
                            self.assertEqual(struct.unpack_from("<2H", profile, off), (3456, 2304))
                        self.assertEqual(struct.unpack_from("<2I", profile, 0x34), (3456, 2304))
                        self.assertEqual(struct.unpack_from("<H", profile, 0x56)[0], 1152)
                        self.assertEqual(struct.unpack_from("<I", profile, 0x20)[0], ids[fps])
                        self.assertEqual(profile[0x9E], 156 if fps == 0 else 153)

    def test_av_3840x2560_4k_og_lookup_ebc106_and_starttbl(self) -> None:
        cases = (
            # 4:2:0 10-bit (150M / 75M / 45M) -> EbcModeLD = 0
            (0, 23, (101814, 101815)),
            (0, 31, (101816, 101817)),
            (0, 35, (101818, 101819)),
            # 4:2:2 10-bit (200M / 150M / 100M) -> EbcModeLD = 4 (EBC_10_6)
            (1, 21, (101520, 101521)),
            (1, 26, (101518, 101519)),
            (1, 33, (101522, 101523)),
        )
        for chroma, q, ids in cases:
            for fps in (0, 1):
                for input_fps in (0, 60):
                    with self.subTest(chroma=chroma, quality=q, fps=fps, input_fps=input_fps):
                        replay = Replay(True, AV_PLAN)
                        request = bytearray(replay.prepare(q, fps, input_fps, 2560, chroma=chroma))
                        struct.pack_into("<H", request, 8, 3840)
                        replay.mu.mem_write(REQUEST, bytes(request))
                        replay.mu.mem_write(HANDLER + 0xE110, bytes(request[:136]))
                        self.assertEqual(replay.call(0x214664, HANDLER, REQUEST, OUTPUT), 1)
                        create = bytes(replay.mu.mem_read(OUTPUT, 136))
                        profile = bytes(replay.mu.mem_read(HANDLER + 0xE010, 256))
                        self.assertEqual(create[2], 2)
                        self.assertEqual(struct.unpack_from("<2H", create, 8), (3840, 2560))
                        exp_ebc = 4 if chroma == 1 else 0
                        self.assertEqual((create[16], create[17]), (exp_ebc, 4))
                        self.assertEqual(replay.call(0x26B2D0, OUTPUT + 8, 0), 0)
                        for off in (4, 0x8A):
                            self.assertEqual(struct.unpack_from("<2H", profile, off), (3840, 2560))
                        self.assertEqual(struct.unpack_from("<2I", profile, 0x34), (3840, 2560))
                        self.assertEqual(struct.unpack_from("<H", profile, 0x56)[0], 1280)
                        self.assertEqual(profile[0x92], exp_ebc)
                        self.assertEqual(struct.unpack_from("<I", profile, 0x20)[0], ids[fps])
                        self.assertEqual(profile[0x9E], 156 if fps == 0 else 153)

    def test_av_3200x1792_100p_lookup_ebc106_and_starttbl(self) -> None:
        cases = (
            # 4:2:0 10-bit 100p (200M / 100M / 60M) -> EbcModeLD = 4 (EBC_10_6), L5.2 (156)
            (0, 21, (101809, 101823)),
            (0, 26, (101811, None)),
            (0, 33, (101813, None)),
            # 4:2:2 10-bit 100p (280M / 140M / 84M) -> EbcModeLD = 4 (EBC_10_6), L5.2 (156)
            (1, 16, (101509, 101525)),
            (1, 24, (101511, None)),
            (1, 30, (101513, None)),
        )
        for chroma, q, ids in cases:
            for input_fps, tid in ((0, ids[0]), (100, ids[1])):
                if tid is None:
                    continue
                with self.subTest(chroma=chroma, quality=q, input_fps=input_fps):
                    replay = Replay(True, AV_PLAN)
                    request = bytearray(replay.prepare(q, 8, input_fps, 1792, chroma=chroma))
                    struct.pack_into("<H", request, 8, 3200)
                    replay.mu.mem_write(REQUEST, bytes(request))
                    replay.mu.mem_write(HANDLER + 0xE110, bytes(request[:136]))
                    self.assertEqual(replay.call(0x214664, HANDLER, REQUEST, OUTPUT), 1)
                    create = bytes(replay.mu.mem_read(OUTPUT, 136))
                    profile = bytes(replay.mu.mem_read(HANDLER + 0xE010, 256))
                    self.assertEqual(create[2], 2)
                    self.assertEqual(struct.unpack_from("<2H", create, 8), (3200, 1792))
                    self.assertEqual((create[16], create[17]), (4, 4))
                    self.assertEqual(replay.call(0x26B2D0, OUTPUT + 8, 0), 0)
                    for off in (4, 0x8A):
                        self.assertEqual(struct.unpack_from("<2H", profile, off), (3200, 1792))
                    self.assertEqual(struct.unpack_from("<2I", profile, 0x34), (3200, 1792))
                    self.assertEqual(struct.unpack_from("<H", profile, 0x56)[0], 896)
                    self.assertEqual(profile[0x92], 4)
                    self.assertEqual(struct.unpack_from("<I", profile, 0x20)[0], tid)
                    self.assertEqual(profile[0x9E], 156)

    def test_av_native_2160_and_playback_aspects(self) -> None:
        for fps in (0, 1):
            replay = Replay(True, AV_PLAN)
            replay.prepare(31, fps, 0, 2160)
            self.assertEqual(replay.call(0x214664, HANDLER, REQUEST, OUTPUT), 1)
            self.assertEqual(struct.unpack("<2H", replay.mu.mem_read(OUTPUT + 8, 4)), (3840, 2160))
            self.assertEqual((replay.mu.mem_read(OUTPUT + 16, 1)[0], replay.mu.mem_read(OUTPUT + 17, 1)[0]), (0, 4))
            self.assertEqual(replay.call(0x26B2D0, OUTPUT + 8, 0), 0)
            self.assertNotEqual(struct.unpack("<Q", replay.mu.mem_read(HANDLER + 0xE000, 8))[0], HANDLER + 0xE010)

        replay, native = Replay(True, AV_PLAN), Replay(False)
        for width, height in ((3456, 2304), (3840, 2560)):
            self.assertEqual(replay.call(0x2353EC, 0, width, height), 1)
        self.assertEqual(replay.call(0x2353EC, 0, 3200, 1792), 2)
        for width, height in ((3840, 2160), (1920, 1080), (1280, 720)):
            self.assertEqual(replay.call(0x2353EC, 0, width, height), native.call(0x2353EC, 0, width, height))

    def test_ap_recording_mp4_width_and_playback_validators(self) -> None:
        raw = bytearray(MPR.read_bytes())
        for p in self.ap["patches"]:
            at, new = int(p["va"], 16), bytes.fromhex(p["new"])
            raw[at : at + len(new)] = new
        for base in (0, 0x7F7103F000):
            mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            mu.mem_map(base, 0x500000)
            mu.mem_write(base, bytes(raw))
            ram, stop = 0x8000000000, 0x8000010000
            mu.mem_map(ram, 0x20000)

            # Recording hooks (flag=0 -> 3840x2160, flag=1 -> 3456x2304, flag=2 -> 3840x2560, flag=3 -> 3200x1792 for row 5 & 7; row 4 untouched)
            mu.mem_write(ram, struct.pack("<4H", 1, 0, 3840, 2160))
            for row in (5, 7, 4):
                for flag in (0, 1, 2, 3):
                    dims = (
                        (3456, 2304) if (flag == 1 and row in (5, 7))
                        else (3840, 2560) if (flag == 2 and row in (5, 7))
                        else (3200, 1792) if (flag == 3 and row in (5, 7))
                        else (3840, 2160)
                    )
                    mu.mem_write(base + 0x45EE80, struct.pack("<I", flag))
                    for entry, end in ((0xD2B74, 0xD2B84), (0xD2E54, 0xD2E64), (0xD6874, 0xD6884)):
                        mu.reg_write(arm.UC_ARM64_REG_X0, ram)
                        mu.reg_write(arm.UC_ARM64_REG_X19, ram + 0x1000)
                        mu.reg_write(arm.UC_ARM64_REG_X24, row)
                        mu.reg_write(arm.UC_ARM64_REG_X25, row)
                        mu.reg_write(arm.UC_ARM64_REG_X27, ram)
                        mu.emu_start(base + entry, base + end, count=200)
                        at = 0x110 if entry == 0xD6874 else 0x68
                        self.assertEqual(struct.unpack("<2H", mu.mem_read(ram + 0x1000 + at, 4)), dims)

            # Proxy stays 16:9 when flag=3 (3.2K 100p) vs 3:2 when flag=1/2
            mu.mem_write(ram, struct.pack("<4H", 1, 0, 1920, 1080))
            for flag, exp_proxy in ((0, (1920, 1080)), (1, (1728, 1152)), (3, (1920, 1080))):
                mu.mem_write(base + 0x45EE80, struct.pack("<I", flag))
                mu.reg_write(arm.UC_ARM64_REG_X19, ram + 0x1000)
                mu.reg_write(arm.UC_ARM64_REG_X25, 6)
                mu.reg_write(arm.UC_ARM64_REG_X27, ram)
                mu.emu_start(base + 0xD2B74, base + 0xD2B84, count=200)
                self.assertEqual(struct.unpack("<2H", mu.mem_read(ram + 0x1000 + 0x68, 4)), exp_proxy)

            # MP4 track builder shared hook at 0x222BDC: case 5 (4:2:0, w5=1) and case 7 (4:2:2, w5=2)
            for entry, exp_chroma in ((0x222BCC, 1), (0x222CF0, 2)):
                for flag in (0, 1, 2, 3):
                    exp_h, exp_w = (2304, 3456) if flag == 1 else (2560, 3840) if flag == 2 else (1792, 3200) if flag == 3 else (2160, 3840)
                    mu.mem_write(base + 0x45EE80, struct.pack("<I", flag))
                    mu.mem_write(ram + 0x2000, bytes(0x80))
                    mu.mem_write(ram + 0x2100, bytes(0x40))
                    mu.reg_write(arm.UC_ARM64_REG_X0, ram + 0x2000)
                    mu.reg_write(arm.UC_ARM64_REG_X1, ram + 0x2100)
                    mu.emu_start(base + entry, base + 0x222C10, count=200)
                    self.assertEqual(mu.reg_read(arm.UC_ARM64_REG_W5), exp_chroma)
                    self.assertEqual(struct.unpack("<2H", mu.mem_read(ram + 0x2000 + 0x40, 4)), (exp_h, exp_w))

            # Resolution / packed / level playback checks
            for w, h, exp in ((3840, 2160, 1), (3840, 2560, 1), (3456, 2304, 1), (3200, 1792, 1), (3456, 2560, 0), (3200, 2160, 0)):
                mu.reg_write(arm.UC_ARM64_REG_W1, w | (h << 16))
                mu.reg_write(arm.UC_ARM64_REG_W2, 2)
                mu.reg_write(arm.UC_ARM64_REG_LR, stop)
                mu.emu_start(base + 0x182EE8, stop, count=100)
                self.assertEqual(mu.reg_read(arm.UC_ARM64_REG_W0), exp)

            # hevc_level_chk @ 0x2228A4: 1792 @ 100p (0x640000) -> 0x9C (Level 5.2)
            lvl_info = bytearray(0x40)
            struct.pack_into("<I", lvl_info, 0x20, 0x640000)
            struct.pack_into("<H", lvl_info, 0x28, 1792)
            mu.mem_write(ram + 0x2500, bytes(lvl_info))
            mu.reg_write(arm.UC_ARM64_REG_X1, ram + 0x2500)
            mu.reg_write(arm.UC_ARM64_REG_LR, stop)
            mu.emu_start(base + 0x2228A4, stop, count=100)
            self.assertEqual(mu.reg_read(arm.UC_ARM64_REG_W0), 0x9C)

            # MP4 writer width validators (sub_2240CC, sub_225D30, sub_2256FC)
            for w, rc in ((3456, 0), (3200, 0), (3840, 0), (1920, 0), (3520, 2)):
                info = bytearray(64)
                struct.pack_into("<I", info, 12, 0x68766331)
                struct.pack_into("<2H", info, 40, 2304 if w == 3456 else 1792 if w == 3200 else 2160, w)
                mu.mem_write(ram, bytes(info))
                mu.reg_write(arm.UC_ARM64_REG_X2, ram)
                mu.reg_write(arm.UC_ARM64_REG_X5, ram + 0x100)
                mu.reg_write(arm.UC_ARM64_REG_LR, stop)
                mu.emu_start(base + 0x2240CC, stop, count=200)
                self.assertEqual(mu.reg_read(arm.UC_ARM64_REG_W0), rc)

            for w, rc in ((3456, 0), (3200, 0), (3840, 0), (1920, 0), (3520, 3)):
                mu.reg_write(arm.UC_ARM64_REG_W1, w)
                mu.reg_write(arm.UC_ARM64_REG_X2, ram + 0x200)
                mu.reg_write(arm.UC_ARM64_REG_X3, ram + 0x208)
                mu.reg_write(arm.UC_ARM64_REG_LR, stop)
                mu.emu_start(base + 0x225D30, stop, count=200)
                self.assertEqual(mu.reg_read(arm.UC_ARM64_REG_W0), rc)

            for chroma, cases in (
                (1, ((3456, 3928230, 0, 8857), (3200, 0x640000, 0, 0x229C), (3840, 3928230, 0, 8857), (3520, 3928230, 3, 0))),
                (2, ((3456, 3928230, 0, 9369), (3200, 0x640000, 0, 0x249C), (3840, 3928230, 0, 9369), (3520, 3928230, 3, 0))),
            ):
                for w, fps_q16, rc, prof in cases:
                    info = bytearray(64)
                    struct.pack_into("<I", info, 12, 0x68766331)
                    struct.pack_into("<I", info, 24, chroma)
                    struct.pack_into("<I", info, 36, fps_q16)
                    struct.pack_into("<H", info, 42, w)
                    mu.mem_write(ram, bytes(info))
                    mu.reg_write(arm.UC_ARM64_REG_X1, ram)
                    mu.reg_write(arm.UC_ARM64_REG_X2, ram + 0x300)
                    mu.reg_write(arm.UC_ARM64_REG_LR, stop)
                    mu.emu_start(base + 0x2256FC, stop, count=200)
                    self.assertEqual(mu.reg_read(arm.UC_ARM64_REG_W0), rc)
                    if rc == 0:
                        self.assertEqual(struct.unpack("<I", mu.mem_read(ram + 0x300, 4))[0], prof)

            # XavcsMovieReader: accepts 3456 & 3200 (100p -> 0x39) and publishes pb_wh at +0x45EE84
            props = []
            for w, h, fps_q16 in ((3840, 2160, 3928230), (3456, 2304, 3928230), (3520, 2160, 3928230), (3200, 1792, 0x640000)):
                mu.mem_write(base + 0x45EE84, bytes(4))
                mu.reg_write(arm.UC_ARM64_REG_W1, w)
                mu.reg_write(arm.UC_ARM64_REG_W2, h)
                mu.reg_write(arm.UC_ARM64_REG_W3, fps_q16)
                mu.reg_write(arm.UC_ARM64_REG_LR, stop)
                mu.emu_start(base + 0x10CCEC, stop, count=200)
                props.append(mu.reg_read(arm.UC_ARM64_REG_W0))
                self.assertEqual(struct.unpack("<I", mu.mem_read(base + 0x45EE84, 4))[0], w | (h << 16))
            self.assertNotEqual(props[0], 0)
            self.assertEqual(props[1], props[0])
            self.assertEqual(props[2], 0)
            self.assertEqual(props[3], 0x39)

            # NRT XML VideoLayout sync: rodata enum 3 = "3:2" + sub_117DA8 @ 0x1181D8
            self.assertEqual(bytes(mu.mem_read(base + 0x2DDACC, 8)), b"3:2\x00\x00\x00\x00\x00")
            nrt_in, nrt_out = ram + 0x3000, ram + 0x3400
            for comb, orig_w, orig_h, orig_asp in (
                (5, 3840, 2160, 1),
                (7, 3840, 2160, 1),
                (0, 3840, 2160, 1),
                (3, 1920, 1080, 1),
                (12, 4096, 2160, 2),
            ):
                for flag in (0, 1, 2, 3):
                    mu.mem_write(base + 0x45EE80, struct.pack("<I", flag))
                    mu.mem_write(nrt_in + 0x120, struct.pack("<I", comb))
                    mu.mem_write(nrt_out, bytes(0x60))
                    mu.mem_write(nrt_out + 0x28, struct.pack("<I", orig_asp))
                    mu.mem_write(nrt_out + 0x3C, struct.pack("<H", orig_w))
                    mu.reg_write(arm.UC_ARM64_REG_W0, orig_h)
                    mu.reg_write(arm.UC_ARM64_REG_X19, nrt_out)
                    mu.reg_write(arm.UC_ARM64_REG_X20, nrt_in)
                    mu.emu_start(base + 0x1181D8, base + 0x1181DC, count=100)
                    if flag == 1 and comb in (5, 7):
                        exp_w, exp_h, exp_asp = (3456, 2304, 3)
                    elif flag == 2 and comb in (5, 7):
                        exp_w, exp_h, exp_asp = (3840, 2560, 3)
                    elif flag == 3 and comb in (5, 7):
                        exp_w, exp_h, exp_asp = (3200, 1792, orig_asp)
                    else:
                        exp_w, exp_h, exp_asp = (orig_w, orig_h, orig_asp)
                    self.assertEqual(struct.unpack("<2H", mu.mem_read(nrt_out + 0x3C, 4)), (exp_w, exp_h))
                    self.assertEqual(struct.unpack("<I", mu.mem_read(nrt_out + 0x28, 4))[0], exp_asp)

    def test_av_input_yc_queue_overflow_releases_pin(self) -> None:
        """sub_1406A0 must fall through to av_EncReleaseYcView (0x140DA8) when 6-slot queue push returns 0."""
        for patched, push_ret, expect_release in (
            (False, 0, 0),            # stock AV-CAM leaks when sub_141E7C returns 0
            (True, 0, 1),             # patched CBNZ X0 falls through to 0x140748 -> 0x140DA8
            (True, RAM + 0x5000, 0),  # normal push (non-zero node) still skips release
        ):
            r = Replay(patched=patched)
            released = []

            def stub(mu, pc, size, _):
                off = pc - BASE
                if off in (0x19B9F8, 0x09B744, 0x13FFB8):
                    mu.reg_write(REGS[0], 1)
                elif off == 0x141E7C:
                    mu.reg_write(REGS[0], push_ret)
                elif off == 0x140DA8:
                    released.append((mu.reg_read(REGS[0]), mu.reg_read(REGS[1])))
                    mu.reg_write(REGS[0], 0)
                elif off in (0x1418C0, 0x140084, 0x000D80, 0x08DA6C, 0x140D70, 0x08DAC4):
                    mu.reg_write(REGS[0], 0)
                else:
                    return
                mu.reg_write(arm.UC_ARM64_REG_PC, mu.reg_read(arm.UC_ARM64_REG_LR))

            r.mu.hook_add(UC_HOOK_CODE, stub)
            a1, a2 = RAM + 0x1000, RAM + 0x4000
            r.mu.mem_write(a1 + 0x20, struct.pack("<Q", RAM + 0x4800))
            r.mu.mem_write(a1 + 0xBB8, struct.pack("<Q", RAM + 0x4900))
            r.call(0x1406A0, a1, a2)
            self.assertEqual(len(released), expect_release, (patched, push_ret))

    def test_av_ntsc_47952p_and_95904p_starttbl_and_audio_sync(self) -> None:
        """Verify AV-CAM normal (0x171120) & CacheRec (0x16297C) ENC_OPEN IPC latch (+0x8F/+0x127 clear),
        HEVC 4K & AVC 1080p StartTbl P/Q, and audio/VFC sync hooks."""
        # 1. Both normal ENC_OPEN/ENC_OPEN2 (0x171120 -> 0x172034) and CacheRec (0x16297C -> 0x163504)
        for hook_va, target_va, prm_sz in ((0x171120, 0x172034, 152), (0x171120, 0x172034, 304), (0x16297C, 0x163504, 152)):
            for flag, exp_hevc_pq, exp_avc_pq in ((0, None, None), (1, (5005, 240000), (2002, 192000)), (2, (2002, 192000), (1001, 192000))):
                replay = Replay(True, AV_PLAN)
                cmd, prm = RAM + 0x5000, RAM + 0x5100
                replay.mu.mem_write(prm, bytes(320))
                replay.mu.mem_write(prm + 0x8F, bytes([flag]))
                if prm_sz >= 304:
                    replay.mu.mem_write(prm + 0x127, bytes([flag]))
                replay.mu.mem_write(cmd + 8, struct.pack("<QI", prm, prm_sz))
                replay.mu.reg_write(REGS[0], RAM + 0x5200)
                replay.mu.reg_write(REGS[1], cmd)
                replay.mu.reg_write(arm.UC_ARM64_REG_SP, STACK)
                replay.mu.reg_write(arm.UC_ARM64_REG_LR, STOP)
                replay.mu.emu_start(BASE + hook_va, BASE + target_va, count=100)
                self.assertEqual(struct.unpack("<I", replay.mu.mem_read(BASE + 0xB8A7D8, 4))[0], flag)
                # P1-1: audioInputChForOutputCh2_3 (+0x8F, and Proxy +0x127 for EncOpen2) cleared back to 0!
                self.assertEqual(replay.mu.mem_read(prm + 0x8F, 1)[0], 0)
                if prm_sz >= 304:
                    self.assertEqual(replay.mu.mem_read(prm + 0x127, 1)[0], 0)

                if hook_va == 0x171120 and prm_sz == 152:
                    # Standard 3840x2160 HEVC StartTbl (5.8K>4K 47.952p)
                    replay.prepare(31, 1, 0, 2160)
                    self.assertEqual(replay.call(0x214664, HANDLER, REQUEST, OUTPUT), 1)
                    tbl_ptr = struct.unpack("<Q", replay.mu.mem_read(HANDLER + 0xE000, 8))[0]
                    if exp_hevc_pq is None:
                        self.assertNotEqual(tbl_ptr, HANDLER + 0xE010)
                    else:
                        self.assertEqual(tbl_ptr, HANDLER + 0xE010)
                        prof = bytes(replay.mu.mem_read(HANDLER + 0xE010, 256))
                        self.assertEqual(struct.unpack_from("<H", prof, 0xCE)[0], exp_hevc_pq[0])
                        self.assertEqual(struct.unpack_from("<I", prof, 0xD0)[0], exp_hevc_pq[1])

                    # Standard 1920x1080 AVC StartTbl (5.8K>HD 47.952p: *(H+0xE000)=0, *(H+0xDFF8)=row14)
                    avc_replay = Replay(True, AV_PLAN)
                    avc_replay.mu.mem_write(BASE + 0xB8A7D8, struct.pack("<I", flag))
                    avc_src = BASE + 0x39BCCC + 14 * 256
                    avc_replay.mu.mem_write(HANDLER + 0xDFF8, struct.pack("<QQ", avc_src, 0))
                    avc_replay.mu.mem_write(HANDLER + 0xE010, bytes(256))
                    avc_replay.mu.mem_write(OUTPUT + 8, struct.pack("<HH", 1920, 1080))
                    avc_replay.mu.reg_write(REGS[19], HANDLER)
                    avc_replay.mu.reg_write(REGS[20], OUTPUT)
                    avc_replay.mu.reg_write(arm.UC_ARM64_REG_SP, STACK)
                    avc_replay.mu.emu_start(BASE + 0x21480C, BASE + 0x214810, count=300)
                    avc_ptr = struct.unpack("<Q", avc_replay.mu.mem_read(HANDLER + 0xDFF8, 8))[0]
                    if exp_avc_pq is None:
                        self.assertEqual(avc_ptr, avc_src)
                    else:
                        self.assertEqual(avc_ptr, HANDLER + 0xE010)
                        prof = bytes(avc_replay.mu.mem_read(HANDLER + 0xE010, 256))
                        self.assertEqual(struct.unpack_from("<H", prof, 0xD2)[0], exp_avc_pq[0])
                        self.assertEqual(struct.unpack_from("<I", prof, 0xD4)[0], exp_avc_pq[1])

        # 1b. NULL prmAddress (x8 == 0) MUST still clear stale 0xB8A7D8 in both normal & CacheRec ENC_OPEN
        for hook_va, target_va in ((0x171120, 0x172034), (0x16297C, 0x163504)):
            for prev_flag in (1, 2):
                replay = Replay(True, AV_PLAN)
                cmd = RAM + 0x5000
                replay.mu.mem_write(BASE + 0xB8A7D8, struct.pack("<I", prev_flag))
                replay.mu.mem_write(cmd + 8, struct.pack("<QI", 0, 0))
                replay.mu.reg_write(REGS[0], RAM + 0x5200)
                replay.mu.reg_write(REGS[1], cmd)
                replay.mu.reg_write(arm.UC_ARM64_REG_SP, STACK)
                replay.mu.reg_write(arm.UC_ARM64_REG_LR, STOP)
                replay.mu.emu_start(BASE + hook_va, BASE + target_va, count=100)
                self.assertEqual(struct.unpack("<I", replay.mu.mem_read(BASE + 0xB8A7D8, 4))[0], 0, (hex(hook_va), prev_flag))

        # 2. Audio rational (0x13CDD0), 90 kHz audio offset (0x13BBAC), integer fps (0x19BA30), 1001-flag (0x19BAA4)
        replay = Replay(True, AV_PLAN)
        aud, p_num, p_den = RAM + 0x6000, RAM + 0x6200, RAM + 0x6204
        replay.mu.mem_write(aud, bytes(0x200))
        replay.mu.mem_write(aud + 0x1B0, struct.pack("<I", 48000))  # 48 kHz audio sample rate
        for flag, rate_enum, exp_aud, exp_int, exp_drop, exp_16f_samples in (
            (0, 4, (50000, 1000), 50, 0, 15360),   # PAL 50p untouched: 16 * 960 = 15360
            (0, 6, (50000, 1000), 100, 0, 7680),   # PAL 100p untouched: 16 * 480 = 7680
            (1, 4, (48000, 1001), 48, 1, 16016),   # NTSC 47.952p: exact 16 * 1001 = 16016 (zero drift!)
            (2, 6, (48000, 1001), 96, 1, 8008),    # NTSC 95.904p: exact 8 * 1001 = 8008 (zero drift!)
            (1, 3, (60000, 1001), 30, 1, 25625),   # Stock 29.97p unaffected even if flag=1
        ):
            replay.mu.mem_write(BASE + 0xB8A7D8, struct.pack("<I", flag))
            replay.mu.mem_write(aud + 0xE8, bytes([rate_enum]))
            replay.call(0x13CDD0, aud, p_num, p_den)
            self.assertEqual(struct.unpack("<II", replay.mu.mem_read(p_num, 8)), exp_aud, (flag, rate_enum))
            self.assertEqual(replay.call(0x19BA30, rate_enum), exp_int, (flag, rate_enum))
            self.assertEqual(replay.call(0x19BAA4, rate_enum), exp_drop, (flag, rate_enum))
            self.assertEqual(replay.call(0x13BBAC, aud, 16), exp_16f_samples, (flag, rate_enum))


if __name__ == "__main__":
    unittest.main()
