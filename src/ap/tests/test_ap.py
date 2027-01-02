"""Standalone Unicorn offline regression for Zero-8K Clean AP (Official 6.02 + Custom LUT + 3-Profile Extended Format + libmpr 3.5K OG).

Exercises:
  1. Zero-8K baseline integrity (stock 8K row untouched, zero UXC edits, zero extra .rela.dyn).
  2. Custom LUT avail stubs (2/3/19), 11 .rela.dyn relocs, storage redirect and shared UX layer name, 33 option-row gates,
     all 4 AP->CP LUT1 UIPC hooks, S-Log3 ISP 0x4056/0x402F/0x4010/0x4029/0x4063 sync & boot/wake Bulk4063Post replay.
  3. Zero-8K Extended Format (format=6) wire/MPR/S35/HUD/interlock/AV-CAM hooks in Unicorn:
     - 0xA6 (4K FULL), 0xA7 (3.5K 3:2), 0xA8 (HD 3.5K) wire tags + NTSC 60p / PAL 50p
     - Super35 / APS-C lock-OFF across all 6 hooks
     - SetMovieRecParam (0x361E568) + convert2MovieMainParams (0x3619C1C/0x361A28C) to_fhd (5->6, 7->8) & guarded libmpr+0x45EE80 sync
     - ext_ensure_av_cam_35k() /dev/mem + mmap + 2-pass preimage guard + fast-path verification
  4. Static libmpr.so 3.5K OG build (PT_LOAD[0] 0x2EA000, PT_LOAD[1] 0x164A40, 21 patches + Unicorn recording/muxer/playback checks).
"""
import argparse
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import struct

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_INTR
from unicorn.arm64_const import (
    UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3, UC_ARM64_REG_X4,
    UC_ARM64_REG_X5, UC_ARM64_REG_X6, UC_ARM64_REG_X7, UC_ARM64_REG_X8, UC_ARM64_REG_X16,
    UC_ARM64_REG_X19,
    UC_ARM64_REG_X20, UC_ARM64_REG_X21, UC_ARM64_REG_X22, UC_ARM64_REG_X26, UC_ARM64_REG_X27,
    UC_ARM64_REG_X29, UC_ARM64_REG_SP, UC_ARM64_REG_X30, UC_ARM64_REG_PC,
    UC_ARM64_REG_W0, UC_ARM64_REG_W1, UC_ARM64_REG_W2, UC_ARM64_REG_W3, UC_ARM64_REG_W5,
    UC_ARM64_REG_W6, UC_ARM64_REG_W7, UC_ARM64_REG_W8, UC_ARM64_REG_W11, UC_ARM64_REG_W12,
    UC_ARM64_REG_W14, UC_ARM64_REG_W15, UC_ARM64_REG_W17, UC_ARM64_REG_W19, UC_ARM64_REG_W21,
    UC_ARM64_REG_W22, UC_ARM64_REG_W24, UC_ARM64_REG_W25, UC_ARM64_REG_S0, UC_ARM64_REG_D0,
    UC_ARM64_REG_D1,
)

ROOT = Path(__file__).resolve().parents[4]
OFFICIAL_AP = ROOT / 'build/official/extracted/nflasha15/lib/appFw.so'
OFFICIAL_AV = ROOT / 'build/official/extracted/nflasha3/AV-CAM.BIN'
AV_CAM_PLAN = ROOT / 'tools/firmware/ap/open_gate/av_cam_iso_35k.json'
LIBMPR_PLAN = ROOT / 'tools/firmware/ap/open_gate/libmpr_iso_35k.json'


def verify_libmpr_35k(mpr_path: Path, meta_mpr: dict) -> list[str]:
    raw = mpr_path.read_bytes()
    assert sha256(raw).hexdigest() == meta_mpr['output_sha256']
    elf = ELFFile(BytesIO(raw))
    loads = [s for s in elf.iter_segments() if s['p_type'] == 'PT_LOAD']
    assert len(loads) == 2
    assert loads[0]['p_filesz'] == 0x2EA448 and loads[0]['p_memsz'] == 0x2EA448
    assert loads[1]['p_vaddr'] == 0x2FA448 and loads[1]['p_memsz'] == 0x164A48

    plan = json.loads(LIBMPR_PLAN.read_text('utf-8'))
    for p in plan['patches']:
        va = int(p['va'], 16)
        new_b = bytes.fromhex(p['new'])
        assert raw[va:va + len(new_b)] == new_b, ('libmpr patch missing', p['va'])

    # Unicorn verification of libmpr recording width/height, proxy hooks, muxer & playback validators
    mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    mu.mem_map(0, 0x2F0000)
    mu.mem_write(0, raw[:0x2EA448])
    mu.mem_map(0x2F0000, 0x180000)  # covers PT_LOAD[1] + BSS including 0x45EE80..0x45EE88
    mu.mem_write(loads[1]['p_vaddr'], raw[loads[1]['p_offset']:loads[1]['p_offset'] + loads[1]['p_filesz']])
    mu.mem_map(0x01000000, 0x10000)
    STOP = 0x0100F000
    mu.mem_write(STOP, struct.pack('<I', 0xD503201F))

    def run_mpr(start, stop=STOP, regs=None):
        mu.reg_write(UC_ARM64_REG_SP, 0x01008000)
        mu.reg_write(UC_ARM64_REG_X30, STOP)
        for r, v in (regs or {}).items():
            mu.reg_write(r, v)
        mu.emu_start(start, stop, count=200)
        return mu.reg_read(UC_ARM64_REG_W0)

    # 1) enc_w (0xD2B74) / enc_h (0xD2B7C): Main (comb 5/7) + 3:2 Proxy (comb 6 HEVC, comb 11 AVC)
    COMB = 0x01001000
    for flag, comb_idx, in_w, in_h, exp_w, exp_h in (
        (0, 5, 3840, 2160, 3840, 2160), (1, 5, 3840, 2160, 3456, 2304), (3, 5, 3840, 2160, 3200, 1792),
        (0, 7, 3840, 2160, 3840, 2160), (1, 7, 3840, 2160, 3456, 2304), (3, 7, 3840, 2160, 3200, 1792),
        (0, 6, 1920, 1080, 1920, 1080), (1, 6, 1920, 1080, 1728, 1152), (3, 6, 1920, 1080, 1920, 1080),
        (0, 11, 1280, 720, 1280, 720),  (1, 11, 1280, 720, 1152, 768),  (3, 11, 1280, 720, 1280, 720),
        (1, 8, 1920, 1080, 1920, 1080),  # comb 8 (FHD 4:2:2 main) untouched even when OG flag=1
        (1, 1, 1920, 1080, 1920, 1080),  # comb 1 (AVC FHD) untouched
    ):
        mu.mem_write(COMB, struct.pack('<IHH', 1, in_w, in_h))
        mu.mem_write(0x45EE80, struct.pack('<I', flag))
        w = run_mpr(0xD2B74, 0xD2B78, {UC_ARM64_REG_X27: COMB, UC_ARM64_REG_W25: comb_idx})
        h = run_mpr(0xD2B7C, 0xD2B80, {UC_ARM64_REG_X27: COMB, UC_ARM64_REG_W25: comb_idx})
        assert (w, h) == (exp_w, exp_h), (flag, comb_idx, w, h)

    # 1b) clip_proxy_w (0xD6A20, preserves w0=4) & clip_proxy_h (0xD6A30, preserves w1)
    for flag, comb_idx, in_w, in_h, exp_w, exp_h in (
        (0, 6, 1920, 1080, 1920, 1080), (1, 6, 1920, 1080, 1728, 1152),
        (0, 11, 1280, 720, 1280, 720),  (1, 11, 1280, 720, 1152, 768),
        (1, 1, 1920, 1080, 1920, 1080),
    ):
        mu.mem_write(COMB, struct.pack('<IHH', 1, in_w, in_h))
        mu.mem_write(0x45EE80, struct.pack('<I', flag))
        run_mpr(0xD6A20, 0xD6A24, {UC_ARM64_REG_X26: COMB, UC_ARM64_REG_W24: comb_idx, UC_ARM64_REG_W0: 4})
        assert mu.reg_read(UC_ARM64_REG_W0) == 4
        assert mu.reg_read(UC_ARM64_REG_W1) == exp_w, (flag, comb_idx, mu.reg_read(UC_ARM64_REG_W1))
        run_mpr(0xD6A30, 0xD6A34, {UC_ARM64_REG_X26: COMB, UC_ARM64_REG_W24: comb_idx, UC_ARM64_REG_W1: exp_w})
        assert mu.reg_read(UC_ARM64_REG_W1) == exp_w
        assert mu.reg_read(UC_ARM64_REG_W0) == exp_h, (flag, comb_idx, mu.reg_read(UC_ARM64_REG_W0))

    # 1c) sub_222B18 MP4 header adapters: case 6 (w5=1), case 8 (w5=2 untouched), case 0xB (AVC Proxy)
    for flag, w5, exp_h, exp_w in ((0, 1, 1080, 1920), (1, 1, 1152, 1728), (1, 2, 1080, 1920)):
        mu.mem_write(0x45EE80, struct.pack('<I', flag))
        run_mpr(0x222CE4, 0x222BE4, {UC_ARM64_REG_W5: w5})
        assert (mu.reg_read(UC_ARM64_REG_W6), mu.reg_read(UC_ARM64_REG_W7)) == (exp_h, exp_w)
    for flag, exp_h, exp_w in ((0, 720, 1280), (1, 768, 1152)):
        mu.mem_write(0x45EE80, struct.pack('<I', flag))
        run_mpr(0x222B6C, 0x222B74, {})
        assert (mu.reg_read(UC_ARM64_REG_W6), mu.reg_read(UC_ARM64_REG_W7)) == (exp_h, exp_w)

    # 1d) MP4 muxer width/pasp/profile/packed validators for 3456, 1728, 1152
    for w_ok in (3456, 1728, 1920):
        run_mpr(0x224164, 0x2241C8, {UC_ARM64_REG_W0: w_ok})
        run_mpr(0x225D78, 0x225D94, {UC_ARM64_REG_W1: w_ok})
    for w_ok in (1152, 1280):
        run_mpr(0x224150, 0x2241C8, {UC_ARM64_REG_W0: w_ok})
        run_mpr(0x225D64, 0x225D94, {UC_ARM64_REG_W1: w_ok})
    run_mpr(0x225BB4, 0x225C04, {UC_ARM64_REG_W0: 3456})
    run_mpr(0x225BB4, 0x225BC8, {UC_ARM64_REG_W0: 1728})
    run_mpr(0x225740, 0x22580C, {UC_ARM64_REG_W3: 1152})
    PASP_OUT, PASP_FLG = 0x01001800, 0x01001810
    for packed_wh, exp_a3, exp_a4 in (
        ((2304 << 16) | 3456, 1, 0),
        ((1152 << 16) | 1728, 1, 1),
        ((768 << 16) | 1152, 1, 1),
        ((4320 << 16) | 7680, 1, 0),
    ):
        mu.mem_write(PASP_OUT, struct.pack('<I', 99))
        mu.mem_write(PASP_FLG, b'\x99')
        run_mpr(0x224F98, STOP, {UC_ARM64_REG_W0: packed_wh, UC_ARM64_REG_X2: PASP_OUT, UC_ARM64_REG_X3: PASP_FLG})
        assert struct.unpack('<I', mu.mem_read(PASP_OUT, 4))[0] == exp_a3
        assert mu.mem_read(PASP_FLG, 1)[0] == exp_a4

    # 2) CompareResolution: 4K/3.5K (0x182F30), 1080p/1728x1152 (0x182F40), 720p/1152x768 (0x182F60)
    assert run_mpr(0x182F30, STOP, {UC_ARM64_REG_W3: 3456, UC_ARM64_REG_W1: 2304}) == 1
    assert run_mpr(0x182F30, STOP, {UC_ARM64_REG_W3: 3840, UC_ARM64_REG_W1: 2160}) == 1
    assert run_mpr(0x182F30, STOP, {UC_ARM64_REG_W3: 1234, UC_ARM64_REG_W1: 2304}) == 0
    assert run_mpr(0x182F40, STOP, {UC_ARM64_REG_W3: 1920, UC_ARM64_REG_W1: 1080}) == 1
    assert run_mpr(0x182F40, STOP, {UC_ARM64_REG_W3: 1728, UC_ARM64_REG_W1: 1152}) == 1
    assert run_mpr(0x182F40, STOP, {UC_ARM64_REG_W3: 1728, UC_ARM64_REG_W1: 1080}) == 0
    assert run_mpr(0x182F60, STOP, {UC_ARM64_REG_W3: 1280, UC_ARM64_REG_W1: 720}) == 1
    assert run_mpr(0x182F60, STOP, {UC_ARM64_REG_W3: 1152, UC_ARM64_REG_W1: 768}) == 1
    assert run_mpr(0x182F60, STOP, {UC_ARM64_REG_W3: 1152, UC_ARM64_REG_W1: 720}) == 0

    # 3) XavcsMovieReader (0x10CCEC + 0x10CD5C + 0x10CD24) & hevc_level_chk (0x2228B0)
    mu.mem_write(0x45EE84, struct.pack('<I', 0))
    run_mpr(0x10CCEC, 0x10CCF0, {UC_ARM64_REG_W1: 3456, UC_ARM64_REG_W2: 2304})
    assert struct.unpack('<I', mu.mem_read(0x45EE84, 4))[0] == 0x09000D80
    run_mpr(0x10CD5C, 0x10CE5C, {UC_ARM64_REG_W1: 3456})
    run_mpr(0x10CD5C, 0x10CF0C, {UC_ARM64_REG_W1: 1728})
    run_mpr(0x10CD24, 0x10CD2C, {UC_ARM64_REG_W1: 1152})
    LVL_CTX = 0x01001A00
    for h_in, fps_in, br_in, exp_lvl in (
        (1152, 0x003BF0A6, 16000, 0x7B),  # 1728x1152 @ 59.94p 16M -> L4.1 (123)
        (1152, 0x00320000, 9000,  0x7B),  # 1728x1152 @ 50p 9M     -> L4.1 (123)
        (1152, 0x001DF853, 9000,  0x78),  # 1728x1152 @ 29.97p 9M  -> L4.0 (120)
        (1152, 0x001DF853, 16000, 0x7B),  # 1728x1152 @ 29.97p 16M -> L4.1 (123)
    ):
        mu.mem_write(LVL_CTX, bytes(0x30))
        mu.mem_write(LVL_CTX + 0x10, struct.pack('<I', br_in))
        mu.mem_write(LVL_CTX + 0x20, struct.pack('<I', fps_in))
        assert run_mpr(0x2228B0, STOP, {UC_ARM64_REG_W0: h_in, UC_ARM64_REG_X1: LVL_CTX}) == exp_lvl, (h_in, fps_in, br_in)

    # 4) NRT XML VideoLayout (0x2DDACC "3:2" + sub_117DA8 @ 0x1181D8 for Main + Proxy)
    assert bytes(mu.mem_read(0x2DDACC, 8)) == b'3:2\x00\x00\x00\x00\x00'
    NRT_IN, NRT_OUT = 0x01002000, 0x01002400
    for flag, comb, orig_w, orig_h, orig_asp, exp_w, exp_h, exp_asp in (
        (1, 5, 3840, 2160, 1, 3456, 2304, 3),
        (1, 7, 3840, 2160, 1, 3456, 2304, 3),
        (3, 5, 3840, 2160, 1, 3200, 1792, 1),
        (3, 7, 3840, 2160, 1, 3200, 1792, 1),
        (3, 6, 1920, 1080, 1, 1920, 1080, 1),
        (3, 11, 1280, 720, 1, 1280, 720, 1),
        (1, 6, 1920, 1080, 1, 1728, 1152, 3),
        (1, 11, 1280, 720, 1, 1152, 768, 3),
        (0, 5, 3840, 2160, 1, 3840, 2160, 1),
        (0, 6, 1920, 1080, 1, 1920, 1080, 1),
        (0, 11, 1280, 720, 1, 1280, 720, 1),
        (1, 3, 1920, 1080, 1, 1920, 1080, 1),
        (1, 12, 4096, 2160, 2, 4096, 2160, 2),
    ):
        mu.mem_write(0x45EE80, struct.pack('<I', flag))
        mu.mem_write(NRT_IN + 0x120, struct.pack('<I', comb))
        mu.mem_write(NRT_OUT + 0x28, struct.pack('<I', orig_asp))
        mu.mem_write(NRT_OUT + 0x3C, struct.pack('<H', orig_w))
        run_mpr(0x1181D8, 0x1181DC, {UC_ARM64_REG_W0: orig_h, UC_ARM64_REG_X19: NRT_OUT, UC_ARM64_REG_X20: NRT_IN})
        assert struct.unpack('<2H', mu.mem_read(NRT_OUT + 0x3C, 4)) == (exp_w, exp_h)
        assert struct.unpack('<I', mu.mem_read(NRT_OUT + 0x28, 4))[0] == exp_asp

    # 5) 3.2K 100p LMB Gyro/RTMD unlock & 50 Hz -> 100 fps half-slot splitter (libmpr_gyro_100p.c @ 0x25D6D4)
    g100 = meta_mpr['gyro_100p']
    assert g100['slot_va'] == '0x25d6d4' and 0 < g100['bytes'] <= 0x1044

    # 5a) Hook 1: xavcsMovieMeta_IsLmbSupportedFrameRate @ 0x109CD0
    #     Allows fps <= 60 OR (fps == 100 && (a1->lmb_state(+0x6C) != 0 || og_flag == 3)).
    META_OBJ = 0x01003000
    FMETA = 0x01009000
    for fps_val, flag_val, lmb_state, exp_ok in (
        (24,  0, 0, 1), (50, 0, 0, 1), (60, 0, 0, 1),
        (100, 0, 0, 0),  # stock FHD 100p (closed) MUST stay untouched
        (100, 1, 0, 0),  # 3.5K OG flag=1 MUST NOT unlock 100p
        (100, 2, 0, 0),  # S35 4K OG flag=2 MUST NOT unlock 100p
        (100, 3, 0, 1),  # 3.2K 100p flag=3 opens LMB ch0
        (100, 0, 1, 1),  # P0-2: already-opening instance MUST close cleanly even if og_flag -> 0
        (100, 0, 2, 1),  # P0-2: already-open instance MUST close cleanly in sub_109D00 if mode switched
        (80,  3, 2, 0),  # anti-flag-aliasing guard
        (120, 3, 2, 0),  # 120p MUST stay 0
        (200, 3, 0, 0),
    ):
        mu.mem_write(0x45EE80, struct.pack('<I', flag_val))
        mu.mem_write(META_OBJ + 0x6C, struct.pack('<I', lmb_state))
        got = run_mpr(0x109CD0, 0x109CD8, {UC_ARM64_REG_W0: fps_val, UC_ARM64_REG_X19: META_OBJ})
        assert got == exp_ok, ('lmb_fps_gate', fps_val, flag_val, lmb_state, got, exp_ok)

    # 5b) Hook 2: sub_109304 @ 0x1093E0 (mask VFC bit 0 iff w22 == 8)
    for fr_enum, v1, v2, exp1, exp2 in (
        (8, 0x00081501, 0x00081701, 0x00081500, 0x00081700),
        (8, 0x00081500, 0x00081601, 0x00081500, 0x00081600),
        (5, 0x00081501, 0x00081701, 0x00081501, 0x00081701),
        (7, 0x00081501, 0x00081701, 0x00081501, 0x00081701),
    ):
        run_mpr(0x1093E0, 0x1093E4, {
            UC_ARM64_REG_W22: fr_enum, UC_ARM64_REG_W1: v1, UC_ARM64_REG_W2: v2,
            UC_ARM64_REG_X19: 0x01003000,
        })
        assert mu.reg_read(UC_ARM64_REG_W1) == exp1
        assert mu.reg_read(UC_ARM64_REG_W2) == exp2
        assert mu.reg_read(UC_ARM64_REG_X3) == 0x01003070

    # 5c) Hook 4: WriteMetaInfo @ 0x10A924 (skip pop on even 100p frame, pop on odd 100p & non-100p)
    for fr_enum, raw_vfc, exp_pc in (
        (8, 0x00081500, 0x10A92C),  # even 100p -> skip pop
        (8, 0x00081501, 0x10A928),  # odd  100p -> pop
        (5, 0x00081500, 0x10A928),  # 50p even  -> pop
        (7, 0x00081500, 0x10A928),  # 60p even  -> pop
    ):
        mu.mem_write(META_OBJ + 0x48, struct.pack('<I', fr_enum))
        mu.mem_write(FMETA + 0x1EC, struct.pack('<I', raw_vfc))
        mu.reg_write(UC_ARM64_REG_X26, META_OBJ)
        mu.reg_write(UC_ARM64_REG_X19, FMETA)
        mu.emu_start(0x10A924, exp_pc, count=40)
        assert mu.reg_read(UC_ARM64_REG_PC) == exp_pc
        if exp_pc == 0x10A928:
            assert mu.reg_read(UC_ARM64_REG_X0) == META_OBJ + 0x74

    # 5d) Hook 3: xavcsMovieMeta_FetchLmbImuSlots @ 0x109404 + all 5 KLV lengths, OIS/IBIS & sub_19A36C!
    mu.mem_map(0x01010000, 0x20000)  # meta_obj (0x5CF0) + raw LMB slots + KLV scratch
    META_BIG = 0x01010000
    RAW_SLOT0 = 0x01018000
    RAW_SLOT1 = 0x01019000
    OUT_PAIR = 0x0101A000
    KLV_META = 0x0101B000
    KLV_SCR = 0x0101C000
    RING = []
    POP_COUNT = [0]

    def lmb_stub(uc, addr, size, _ud):
        if addr == 0xFD7DC:  # peek_head(ch_ctx, vfc)
            vfc = uc.reg_read(UC_ARM64_REG_W1)
            uc.reg_write(UC_ARM64_REG_X0, RING[0][1] if (RING and RING[0][0] == vfc) else 0)
        elif addr == 0xFD86C:  # peek_next(ch_ctx, vfc)
            vfc = uc.reg_read(UC_ARM64_REG_W1)
            uc.reg_write(UC_ARM64_REG_X0, RING[1][1] if (len(RING) > 1 and RING[1][0] == vfc) else 0)
        elif addr == 0xFD968:  # pop_head(ch_ctx)
            POP_COUNT[0] += 1
            if RING:
                RING.pop(0)
            uc.reg_write(UC_ARM64_REG_X0, 0)
        elif addr == 0x7D450:  # .fmod(double, double) — faithfully return NaN on b == 0.0 (no masking!)
            a = struct.unpack('<d', struct.pack('<Q', uc.reg_read(UC_ARM64_REG_D0)))[0]
            b = struct.unpack('<d', struct.pack('<Q', uc.reg_read(UC_ARM64_REG_D1)))[0]
            r = math.fmod(a, b) if b != 0.0 else float('nan')
            uc.reg_write(UC_ARM64_REG_D0, struct.unpack('<Q', struct.pack('<d', r))[0])
        else:
            return
        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

    hk = [mu.hook_add(UC_HOOK_CODE, lmb_stub, begin=a, end=a) for a in (0xFD7DC, 0xFD86C, 0xFD968, 0x7D450)]

    def make_50hz_slot(burst_counts=(10, 10, 10, 10), vidx=6, vsub=372) -> bytes:
        buf = bytearray(2084)
        buf[5] = 5  # raw 50 Hz slot index (>4 -> stock Gate 4 rejects!)
        struct.pack_into('<f', buf, 8, 20.0)
        struct.pack_into('<HH', buf, 22, 2000, 2000)  # gyro_hz, accel_hz
        struct.pack_into('<I', buf, 28, 1)            # ts_res_us = 1 us
        struct.pack_into('<ff', buf, 32, 1.0, 1.0)
        buf[52] = 0
        buf[53] = 0
        sample_id = 0
        for bi, cnt in enumerate(burst_counts):
            bo = 100 + bi * 180
            buf[bo] = 1
            struct.pack_into('<H', buf, bo + 1, (cnt & 0xF) << 12)
            for si in range(cnt):
                so = bo + 3 + si * 16
                flags = 0x0C if (vidx is not None and sample_id == vidx) else 0x00
                buf[so] = flags
                struct.pack_into('<hhhhhh', buf, so + 2, sample_id + 1, -(sample_id + 1), sample_id * 2,
                                 sample_id + 100, sample_id + 200, sample_id + 300)
                if vidx is not None and sample_id == vidx:
                    struct.pack_into('<H', buf, so + 14, vsub)
                sample_id += 1
        # 4 OIS entries (8 B each, status=0, i16 ts @ +2)
        for j, ts in enumerate((2000, 7000, 12000, 17000)):
            struct.pack_into('<BBhhh', buf, 1540 + j * 8, 0, 0, ts, 10 + j, 20 + j)
        # 4 IBIS entries (12 B each, status=0, i16 ts @ +4)
        for j, ts in enumerate((1500, 6500, 11500, 16500)):
            struct.pack_into('<BBHhhhh', buf, 1604 + j * 12, 0, 0, 0, ts, 30 + j, 40 + j, 50 + j)
        # Valid Distortion mesh header (byte 1704 <= 8, bytes 1756/1757 <= 9) + sentinel bytes
        buf[1704] = 4
        buf[1756] = 5
        buf[1757] = 5
        for k in range(1760, 2084):
            buf[k] = (k * 7 + 0x33) & 0xFF
        return bytes(buf)

    def reset_19a36c_statics():
        # Clear static globals in libmpr BSS to simulate cold-start recording on first frame
        mu.mem_write(0x36E614, bytes(16))   # flt_36E614, byte_36E618, dword_36E61C
        mu.mem_write(0x3BCCCC, bytes(8))    # flt_3BCCCC

    def fetch_100p(raw_vfc: int) -> int:
        mu.mem_write(FMETA, bytes(0x200))
        mu.mem_write(FMETA + 0xB2, b'\x01')
        mu.mem_write(FMETA + 0x1EC, struct.pack('<I', raw_vfc))
        mu.mem_write(OUT_PAIR, bytes(16))
        mu.reg_write(UC_ARM64_REG_SP, 0x01008000)
        mu.reg_write(UC_ARM64_REG_X30, STOP)
        mu.reg_write(UC_ARM64_REG_X0, META_BIG)
        mu.reg_write(UC_ARM64_REG_X1, FMETA)
        mu.reg_write(UC_ARM64_REG_W2, 8)
        mu.reg_write(UC_ARM64_REG_X3, OUT_PAIR)
        mu.reg_write(UC_ARM64_REG_X4, META_BIG + 0x74)
        mu.emu_start(0x109404, STOP, count=200000)
        p0, p1 = struct.unpack('<QQ', mu.mem_read(OUT_PAIR, 16))
        assert p0 == META_BIG + 0xF0 and p1 == 0
        return p0

    def call_sub_19a36c(slot_addr: int, delay_us: int = 800) -> tuple[int, int]:
        # 2-pass call matching ExecuteSerialize_Gyroscope (0x1A2748)
        buf_dat, n_dat, buf_t0, n_t0 = KLV_SCR, KLV_SCR + 0x800, KLV_SCR + 0x900, KLV_SCR + 0x910
        mu.mem_write(n_dat, bytes(4))
        mu.mem_write(n_t0, bytes(4))
        mu.mem_write(buf_dat, bytes(0x200))
        mu.mem_write(buf_t0, bytes(16))
        sp = 0x01007F00
        for p_dat, p_t0 in ((0, 0), (buf_dat, buf_t0)):
            mu.mem_write(sp, struct.pack('<6Q', n_t0, 0, 0x36E614, 0x36E618, 0x3BCCCC, 0x36E61C))
            mu.reg_write(UC_ARM64_REG_SP, sp)
            mu.reg_write(UC_ARM64_REG_X30, STOP)
            mu.reg_write(UC_ARM64_REG_X0, slot_addr)
            mu.reg_write(UC_ARM64_REG_X1, slot_addr + 100)
            mu.reg_write(UC_ARM64_REG_X2, 0)
            mu.reg_write(UC_ARM64_REG_W3, 0)
            mu.reg_write(UC_ARM64_REG_X4, delay_us & 0xFFFF)
            mu.reg_write(UC_ARM64_REG_X5, p_dat)
            mu.reg_write(UC_ARM64_REG_X6, n_dat)
            mu.reg_write(UC_ARM64_REG_X7, p_t0)
            mu.reg_write(UC_ARM64_REG_S0, struct.unpack('<I', struct.pack('<f', 1.0))[0])
            mu.emu_start(0x19A36C, STOP, count=200000)
            assert mu.reg_read(UC_ARM64_REG_W0) == 0, ('sub_19A36C_rc', p_dat, mu.reg_read(UC_ARM64_REG_W0))
        nd = struct.unpack('<I', mu.mem_read(n_dat, 4))[0]
        nt = struct.unpack('<I', mu.mem_read(n_t0, 4))[0]
        assert nt == 4, nt
        batch_cnt, batch_sz = struct.unpack('>II', mu.mem_read(buf_dat, 8))
        assert batch_sz == 6 and nd == 8 + batch_cnt * 6, (nd, batch_cnt, batch_sz)
        t0_be = struct.unpack('>i', mu.mem_read(buf_t0, 4))[0]
        # Verify static state was NEVER poisoned with NaN!
        f_36e = struct.unpack('<f', mu.mem_read(0x36E614, 4))[0]
        f_3bc = struct.unpack('<f', mu.mem_read(0x3BCCCC, 4))[0]
        assert not math.isnan(f_36e) and not math.isnan(f_3bc), (f_36e, f_3bc)
        return batch_cnt, t0_be

    def count_vsync_markers(slot_bytes: bytes) -> list[tuple[int, int]]:
        out = []
        idx = 0
        for bi in range(4):
            bo = 100 + bi * 180
            cnt = struct.unpack_from('<H', slot_bytes, bo + 1)[0] >> 12
            if cnt >= 12:
                cnt = 4
            for si in range(cnt):
                so = bo + 3 + si * 16
                if (slot_bytes[so] & 0x0C) == 0x0C:
                    out.append((idx, struct.unpack_from('<H', slot_bytes, so + 14)[0]))
                idx += 1
        return out

    try:
        # Prepare valid McIf::MetaInfo flags for all 5 GetSerializedLength_* serializers
        mu.mem_write(KLV_META, bytes(0x400))
        for off in range(149, 160):
            mu.mem_write(KLV_META + off, b'\x01')
        mu.mem_write(KLV_META + 649, b'\x04')  # distortion poly coeff count <= 10
        mu.mem_write(KLV_META + 720, struct.pack('<h', 0))

        all_klv_len_fns = (0x19CD58, 0x19CECC, 0x19CF94, 0x19D060, 0x19D1F4)

        for burst_counts, vidx, vsub, exp_n_even, exp_n_odd in (
            ((10, 10, 10, 10), 6,  372,  20, 20),  # nominal 20+20
            ((9,  10, 10, 11), 6,  372,  19, 21),  # jitter 19+21
            ((11, 10, 10,  9), 0,  372,  21, 19),  # P0-1: target_vidx = -1 -> clamp to 0 w/ +500 us vsub!
            ((10,  9,  9,  9), 18, 1200, 19, 18),  # P0-1: target_vidx = 19 >= 18 -> clamp to 17 w/ -1000 us vsub!
        ):
            raw_slot = make_50hz_slot(burst_counts=burst_counts, vidx=vidx, vsub=vsub)
            mu.mem_write(RAW_SLOT0, raw_slot)

            # Prove stock Gate 4 rejects raw unsplit slot[5]==5
            mu.mem_write(OUT_PAIR, struct.pack('<QQ', RAW_SLOT0, 0))
            mu.mem_write(KLV_SCR, bytes(4))
            rc_raw = run_mpr(0x19CD58, STOP, {UC_ARM64_REG_X0: KLV_META, UC_ARM64_REG_X1: OUT_PAIR, UC_ARM64_REG_X2: KLV_SCR})
            assert rc_raw == 2, ('raw_slot5_must_fail_gate4', rc_raw)

            # Cold-start first frame as ODD frame directly (catches P0-1 NaN when W25==0!)
            RING[:] = [(0x00081500, RAW_SLOT0)]
            mu.mem_write(META_BIG, bytes(0x1000))
            reset_19a36c_statics()
            p0_cold_odd = fetch_100p(0x00081501)
            n_cold_odd, t0_cold_odd = call_sub_19a36c(p0_cold_odd, delay_us=800)
            assert n_cold_odd == exp_n_odd

            # Normal even -> odd sequence
            reset_19a36c_statics()
            p0 = fetch_100p(0x00081500)
            even_slot = bytes(mu.mem_read(p0, 2084))
            assert even_slot[5] == 0 and struct.unpack_from('<f', even_slot, 8)[0] == 10.0
            assert even_slot[1700:2084] == raw_slot[1700:2084]
            assert even_slot[1540 + 16] == 1 and even_slot[1540 + 24] == 1
            assert even_slot[1604 + 24] == 1 and even_slot[1604 + 36] == 1

            # Verify all 5 GetSerializedLength_* serializers pass with positive length
            for fn_va in all_klv_len_fns:
                mu.mem_write(KLV_SCR, bytes(4))
                mu.reg_write(UC_ARM64_REG_SP, 0x01008000)
                mu.reg_write(UC_ARM64_REG_X30, STOP)
                mu.reg_write(UC_ARM64_REG_X0, KLV_META)
                mu.reg_write(UC_ARM64_REG_X1, OUT_PAIR)
                mu.reg_write(UC_ARM64_REG_X2, KLV_SCR)
                mu.emu_start(fn_va, STOP, count=200000)
                assert mu.reg_read(UC_ARM64_REG_W0) == 0, ('even', hex(fn_va), burst_counts)
                assert struct.unpack('<I', mu.mem_read(KLV_SCR, 4))[0] > 0, ('even', hex(fn_va), burst_counts)
            # Verify OIS serializer sub_199D94 counts exactly 2 entries (*a7 = 16 * cnt + 8 = 40 B,
            # proving status=1 cleanly skips entries 2..3 vs 72 B for 4 entries).
            mu.mem_write(KLV_SCR, bytes(16))
            mu.mem_write(KLV_SCR + 0x20, bytes(4))
            run_mpr(0x199D94, STOP, {
                UC_ARM64_REG_X0: p0, UC_ARM64_REG_X1: p0 + 1540, UC_ARM64_REG_X2: 0, UC_ARM64_REG_W3: 0,
                UC_ARM64_REG_X4: KLV_SCR, UC_ARM64_REG_X5: 0, UC_ARM64_REG_X6: KLV_SCR + 0x20,
            })
            assert mu.reg_read(UC_ARM64_REG_W0) == 0 and struct.unpack('<I', mu.mem_read(KLV_SCR + 0x20, 4))[0] == 40

            n_even, t0_even = call_sub_19a36c(p0, delay_us=800)
            assert n_even == exp_n_even, (burst_counts, n_even, exp_n_even)

            # Fetch odd frame (vfc = 0x00081501) from the SAME 50 Hz slot still at ring head
            p0 = fetch_100p(0x00081501)
            odd_slot = bytes(mu.mem_read(p0, 2084))
            assert odd_slot[5] == 0 and struct.unpack_from('<f', odd_slot, 8)[0] == 10.0
            assert odd_slot[1700:2084] == raw_slot[1700:2084]
            assert len(count_vsync_markers(odd_slot)) == 1
            assert struct.unpack_from('<h', odd_slot, 1540 + 2)[0] == 2000
            assert struct.unpack_from('<h', odd_slot, 1540 + 8 + 2)[0] == 7000
            assert odd_slot[1540 + 16] == 1 and odd_slot[1540 + 24] == 1
            assert struct.unpack_from('<h', odd_slot, 1604 + 4)[0] == 1500
            assert struct.unpack_from('<h', odd_slot, 1604 + 12 + 4)[0] == 6500
            assert odd_slot[1604 + 24] == 1 and odd_slot[1604 + 36] == 1

            for fn_va in all_klv_len_fns:
                mu.mem_write(KLV_SCR, bytes(4))
                mu.reg_write(UC_ARM64_REG_SP, 0x01008000)
                mu.reg_write(UC_ARM64_REG_X30, STOP)
                mu.reg_write(UC_ARM64_REG_X0, KLV_META)
                mu.reg_write(UC_ARM64_REG_X1, OUT_PAIR)
                mu.reg_write(UC_ARM64_REG_X2, KLV_SCR)
                mu.emu_start(fn_va, STOP, count=200000)
                assert mu.reg_read(UC_ARM64_REG_W0) == 0, ('odd', hex(fn_va), burst_counts)
                assert struct.unpack('<I', mu.mem_read(KLV_SCR, 4))[0] > 0, ('odd', hex(fn_va), burst_counts)
            n_odd, t0_odd = call_sub_19a36c(p0, delay_us=800)
            assert n_odd == exp_n_odd and t0_odd == t0_cold_odd, (burst_counts, n_odd, t0_odd, t0_cold_odd)
            # Exact continuity across 10 ms frame boundary (<= 1 us float32 truncation-toward-zero
            # quantization inside sub_19A36C when t0 crosses 0, e.g. -427 vs +72 us).
            assert abs((t0_even + n_even * 500) - (10000 + t0_odd)) <= 1, (burst_counts, t0_even, n_even, t0_odd)

        # P0-1 edge case A: hardware VSYNC lands in burst 2..3 (vidx=21, vsub=1200) ->
        # even frame gets safe fallback stamp & odd frame scrubs stale 0x0C (NO -10 ms jump!)
        mu.mem_write(RAW_SLOT0, make_50hz_slot(burst_counts=(10, 10, 10, 10), vidx=21, vsub=1200))
        RING[:] = [(0x00081500, RAW_SLOT0)]
        reset_19a36c_statics()
        p0_e = fetch_100p(0x00081500)
        assert count_vsync_markers(bytes(mu.mem_read(p0_e, 2084))) == [(19, 200)]
        n_e, t0_e = call_sub_19a36c(p0_e, delay_us=800)
        assert n_e == 20 and t0_e == 200 - 19 * 500 - 800
        p0_o = fetch_100p(0x00081501)
        assert count_vsync_markers(bytes(mu.mem_read(p0_o, 2084))) == [(19, 200)]
        n_o, t0_o = call_sub_19a36c(p0_o, delay_us=800)
        assert n_o == 20 and t0_o == 200 - 19 * 500 - 800
        # Also verify underflow clamp-to-0 when vsub < shift * step_ticks (vidx=21, vsub=200 -> [(19, 0)], no NaN!)
        mu.mem_write(RAW_SLOT0, make_50hz_slot(burst_counts=(10, 10, 10, 10), vidx=21, vsub=200))
        reset_19a36c_statics()
        p0_o2 = fetch_100p(0x00081501)
        assert count_vsync_markers(bytes(mu.mem_read(p0_o2, 2084))) == [(19, 0)]
        n_o2, t0_o2 = call_sub_19a36c(p0_o2, delay_us=800)
        assert n_o2 == 20 and t0_o2 == -19 * 500 - 800

        # P0-1 edge case B: found_v == 0 -> odd frame MUST scrub all 0x0C bits cleanly
        mu.mem_write(RAW_SLOT0, make_50hz_slot(burst_counts=(10, 10, 10, 10), vidx=None, vsub=0))
        RING[:] = [(0x00081500, RAW_SLOT0)]
        p0_o = fetch_100p(0x00081501)
        assert count_vsync_markers(bytes(mu.mem_read(p0_o, 2084))) == []

        # Dropped-odd-frame catch-up: orphaned 0x00081400 at head, target 0x00081500 at index 1
        mu.mem_write(RAW_SLOT1, make_50hz_slot())
        RING[:] = [(0x00081400, RAW_SLOT0), (0x00081500, RAW_SLOT1)]
        POP_COUNT[0] = 0
        p0 = fetch_100p(0x00081500)
        assert POP_COUNT[0] == 1 and len(RING) == 1 and RING[0][0] == 0x00081500 and p0 == META_BIG + 0xF0
    finally:
        for h in hk:
            mu.hook_del(h)

    # 6) Stage 1 NTSC 47.952p (flag==1) & Stage 2 95.904p (flag==2) hooks (isolated at +0x45EE88):
    # 6a) Static NRT 47.952p typo fix (0x2DC3EC: 48 -> 48000)
    assert struct.unpack('<I', mu.mem_read(0x2DC3EC, 4))[0] == 48000
    # 6b) SetEncOpenParam (0xD2C38) & SetEncOpenParam2 (0xD2F0C): write flag into [X19, #0x8F], preserve X0
    ENC_OPEN_BUF = 0x01004000
    for site in (0xD2C38, 0xD2F0C):
        for flag in (0, 1, 2):
            mu.mem_write(0x45EE88, struct.pack('<I', flag))
            mu.mem_write(ENC_OPEN_BUF + 0x8F, b'\xFF')
            run_mpr(site, site + 4, {UC_ARM64_REG_X19: ENC_OPEN_BUF, UC_ARM64_REG_W0: 5})
            assert mu.mem_read(ENC_OPEN_BUF + 0x8F, 1)[0] == flag
            assert mu.reg_read(UC_ARM64_REG_W0) == 5
    # 6c) libXavcMp4 3 leaves (mvhd 0x225F20, mdhd 0x225FF4, stts 0x22637C)
    for flag, fp16, exp_mvhd, exp_mdhd, exp_stts in (
        (0, 3276800, 50000, 50000, 1000),  # PAL 50p untouched
        (0, 6553600, 100000, 100000, 1000),  # PAL 100p untouched
        (1, 3276800, 48000, 48000, 1001),  # NTSC 47.952p
        (2, 6553600, 96000, 96000, 1001),  # NTSC 95.904p
        (1, 3928230, 60000, 60000, 1001),  # stock 59.94p untouched
    ):
        mu.mem_write(0x45EE88, struct.pack('<I', flag))
        assert run_mpr(0x225F20, STOP, {UC_ARM64_REG_W1: fp16}) == exp_mvhd
        assert run_mpr(0x225FF4, STOP, {UC_ARM64_REG_W1: fp16}) == exp_mdhd
        assert run_mpr(0x22637C, STOP, {UC_ARM64_REG_W1: fp16}) == exp_stts
    # 6d) ConvertFrameRateToNumerAndDenom (0x2C9378) & ConvertFrameRateToNumer (0x2C9428)
    NUM_P, DEN_P = 0x01004200, 0x01004204
    for flag, fr, exp_nd, exp_n in (
        (0, 5, (50, 1), 50), (0, 8, (100, 1), 100),
        (1, 4, (48000, 1001), 48), (1, 5, (48000, 1001), 48), (1, 8, (100, 1), 100),
        (2, 8, (96000, 1001), 96), (2, 5, (50, 1), 50),
    ):
        mu.mem_write(0x45EE88, struct.pack('<I', flag))
        run_mpr(0x2C9378, STOP, {UC_ARM64_REG_W0: fr, UC_ARM64_REG_X1: NUM_P, UC_ARM64_REG_X2: DEN_P})
        assert struct.unpack('<II', mu.mem_read(NUM_P, 8)) == exp_nd, (flag, fr)
        assert run_mpr(0x2C9428, STOP, {UC_ARM64_REG_W0: fr}) == exp_n, (flag, fr)
    # 6e) xavcs_CalcChunkAlignFrameCount branch hooks (0x11AB84 -> 48, 0x11ABAC -> 96)
    mu.reg_write(UC_ARM64_REG_W2, 48)
    mu.emu_start(0x11AB84, 0x11AB8C, count=20)
    assert mu.reg_read(UC_ARM64_REG_PC) == 0x11AB8C
    mu.reg_write(UC_ARM64_REG_W2, 96)
    mu.emu_start(0x11ABAC, 0x11ABB8, count=20)
    assert mu.reg_read(UC_ARM64_REG_PC) == 0x11ABB8 and mu.reg_read(UC_ARM64_REG_W0) == 48
    # 6f) nrt_LookupTimescaleInfo (0x247E08) dynamic (48000,1001) & (96000,1001)
    NRT_IN, NRT_OUT = 0x01004300, 0x01004320
    mu.mem_write(NRT_IN, struct.pack('<II', 48000, 1001))
    mu.mem_write(NRT_OUT, bytes(16))
    assert run_mpr(0x247E08, STOP, {UC_ARM64_REG_X0: NRT_IN, UC_ARM64_REG_W1: 0, UC_ARM64_REG_X2: NRT_OUT}) == 1
    assert bytes(mu.mem_read(NRT_OUT, 12)) == struct.pack('<IBBBxI', 0, 1, 1, 0, 0)
    mu.mem_write(NRT_IN, struct.pack('<II', 96000, 1001))
    mu.mem_write(NRT_OUT, bytes(16))
    assert run_mpr(0x247E08, STOP, {UC_ARM64_REG_X0: NRT_IN, UC_ARM64_REG_W1: 0, UC_ARM64_REG_X2: NRT_OUT}) == 1
    assert bytes(mu.mem_read(NRT_OUT, 12)) == struct.pack('<IBBBxI', 0, 0, 0, 1, 4)
    # 6g) Playback: XavcsMovieReader::ConvertLibSizeAndFrameRate (0x10CCEC) accepts 47.952p & 95.904p
    assert run_mpr(0x10CCEC, STOP, {UC_ARM64_REG_W1: 3840, UC_ARM64_REG_W2: 2160, UC_ARM64_REG_W3: 3142584, UC_ARM64_REG_X4: 0}) == 29
    assert run_mpr(0x10CCEC, STOP, {UC_ARM64_REG_W1: 1920, UC_ARM64_REG_W2: 1080, UC_ARM64_REG_W3: 3142584, UC_ARM64_REG_X4: 0}) == 19
    assert run_mpr(0x10CCEC, STOP, {UC_ARM64_REG_W1: 3200, UC_ARM64_REG_W2: 1792, UC_ARM64_REG_W3: 6285168, UC_ARM64_REG_X4: 0}) == 57
    # Cover exact Q16.16 (0x2FF3B9, 0x5FE772/0x5FE773), decimal (0x2FF3B6, 0x5FE76C), window edges & out-of-window rejects
    for fp_48 in (0x2FF3B5, 0x2FF3B6, 0x2FF3B9, 0x2FF3BB):
        assert run_mpr(0x10CCEC, STOP, {UC_ARM64_REG_W1: 3840, UC_ARM64_REG_W2: 2160, UC_ARM64_REG_W3: fp_48, UC_ARM64_REG_X4: 0}) == 29, hex(fp_48)
        assert run_mpr(0x10CCEC, STOP, {UC_ARM64_REG_W1: 1920, UC_ARM64_REG_W2: 1080, UC_ARM64_REG_W3: fp_48, UC_ARM64_REG_X4: 0}) == 19, hex(fp_48)
    for fp_96 in (0x5FE76B, 0x5FE76C, 0x5FE772, 0x5FE773, 0x5FE774):
        assert run_mpr(0x10CCEC, STOP, {UC_ARM64_REG_W1: 3200, UC_ARM64_REG_W2: 1792, UC_ARM64_REG_W3: fp_96, UC_ARM64_REG_X4: 0}) == 57, hex(fp_96)
    for fp_bad in (0x2FF3B4, 0x2FF3BC, 0x5FE76A, 0x5FE775):
        assert run_mpr(0x10CCEC, STOP, {UC_ARM64_REG_W1: 3840, UC_ARM64_REG_W2: 2160, UC_ARM64_REG_W3: fp_bad, UC_ARM64_REG_X4: 0}) == 0, hex(fp_bad)
    # 6h) NRT AVC codec-name lookup hook (0x2505D0 in sub_2504FC): (48000,1001)->(50000,1000) & (96000,1001)->(100000,1000)
    AVC_OBJ = 0x01004400
    for (n_in, d_in), (n_exp, d_exp) in (
        ((48000, 1001), (50000, 1000)),
        ((96000, 1001), (100000, 1000)),
        ((24000, 1001), (24000, 1001)),
        ((50000, 1000), (50000, 1000)),
        ((60000, 1001), (60000, 1001)),
    ):
        mu.mem_write(AVC_OBJ + 0x34, struct.pack('<II', n_in, d_in))
        run_mpr(0x2505D0, 0x2505D4, {UC_ARM64_REG_X19: AVC_OBJ})
        assert mu.reg_read(UC_ARM64_REG_PC) == 0x2505D4
        assert (mu.reg_read(UC_ARM64_REG_W0), mu.reg_read(UC_ARM64_REG_W1)) == (n_exp, d_exp), (n_in, d_in)
    # 6i) RTMD 0x8106 CaptureFrameRate hook (0x19DB58 in ExecuteSerialize_Camera):
    #     flag=1 -> (48000,1001) on 60000/1001, 24000/1001, 50000/1000;
    #     flag=2 -> (96000,1001) on 60000/1001, 120000/1001, 24000/1001, 100000/1000;
    #     unrelated rates (29.97p / 25p / S&Q) must stay untouched even if flag is non-zero.
    META_OBJ = 0x01004500
    RTMD_FP = 0x01004600
    for flag, n_in, d_in, exp_pair in (
        (1, 60000, 1001, (48000, 1001)),
        (1, 24000, 1001, (48000, 1001)),
        (1, 50000, 1000, (48000, 1001)),
        (1, 30000, 1001, (30000, 1001)),
        (1, 25000, 1000, (25, 1)),
        (2, 60000, 1001, (96000, 1001)),
        (2, 120000, 1001, (96000, 1001)),
        (2, 24000, 1001, (96000, 1001)),
        (2, 100000, 1000, (96000, 1001)),
        (2, 30000, 1001, (30000, 1001)),
        (2, 50000, 1000, (50, 1)),
        (0, 60000, 1001, (60000, 1001)),
        (0, 50000, 1000, (50, 1)),
    ):
        mu.mem_write(0x45EE88, struct.pack('<I', flag))
        mu.mem_write(META_OBJ + 0x19C, struct.pack('<II', n_in, d_in))
        mu.mem_write(RTMD_FP + 0x44, bytes(8))
        run_mpr(0x19DB58, 0x19DB6C, {UC_ARM64_REG_X20: META_OBJ, UC_ARM64_REG_X29: RTMD_FP,
                                     UC_ARM64_REG_W1: d_in, UC_ARM64_REG_W2: 1})
        assert mu.reg_read(UC_ARM64_REG_PC) == 0x19DB6C
        assert struct.unpack('<II', mu.mem_read(RTMD_FP + 0x44, 8)) == exp_pair, (flag, n_in, d_in)
    # 6j) MoviePlayer::ConvertNumDenomToFrameRate (0x103EB4) maps 48000/1001->60000/1001 (NTSC) & 96000/1001->120000/1001
    for (n_in, d_in), (n_exp, d_exp) in (
        ((48000, 1001), (60000, 1001)),
        ((96000, 1001), (120000, 1001)),
        ((50000, 1000), (50000, 1000)),
        ((60000, 1001), (60000, 1001)),
    ):
        run_mpr(0x103EB4, 0x103EB8, {UC_ARM64_REG_X0: n_in | (d_in << 32)})
        assert mu.reg_read(UC_ARM64_REG_PC) == 0x103EB8
        got = mu.reg_read(UC_ARM64_REG_X0)
        assert (got & 0xFFFFFFFF, got >> 32) == (n_exp, d_exp), (n_in, d_in)
    # 6k) sidb (EnqueueFileQueueStopCmp 0xD42BC/0xD4370) & MEDIAPRO.XML (SetMediaProfileClipInfoParam 0xD6890/0xD6A48)
    # Remap PAL shell 5->7 (flag==1) and 8->9 (flag==2) to NTSC; preserve X16 stack-offset reg & stock rates
    REC_INFO = 0x01004700
    for site, base_reg, off in (
        (0xD42BC, UC_ARM64_REG_X20, 0x1D8),
        (0xD4370, UC_ARM64_REG_X20, 0x208),
        (0xD6890, UC_ARM64_REG_X22, 0x1D8),
        (0xD6A48, UC_ARM64_REG_X22, 0x208),
    ):
        for flag, fr_in, fr_exp in (
            (0, 5, 5), (0, 8, 8), (0, 7, 7),
            (1, 5, 7), (1, 0, 0), (1, 3, 3), (1, 8, 8),
            (2, 8, 9), (2, 5, 5), (2, 7, 7),
        ):
            mu.mem_write(0x45EE88, struct.pack('<I', flag))
            mu.mem_write(REC_INFO + off, struct.pack('<I', fr_in))
            run_mpr(site, site + 4, {base_reg: REC_INFO, UC_ARM64_REG_X16: 0x159C})
            assert mu.reg_read(UC_ARM64_REG_PC) == site + 4
            assert mu.reg_read(UC_ARM64_REG_W0) == fr_exp, (hex(site), flag, fr_in)
            assert mu.reg_read(UC_ARM64_REG_X16) == 0x159C, (hex(site), 'X16 clobbered')
    # 6l) libXavcMp4 sub_226468 (0x2264A8..0x2264CC): stateless mdhd 48000/96000 -> NTSC VPRF 0x3BF0A6/0x77E14F & tvSystem=0
    VTRK = 0x01004800
    VOUT = 0x01004900
    for mdhd, vprf_in, exp_vprf, exp_pal in (
        (48000,  0x00320000, 0x003BF0A6, 0),  # NTSC 47.952p -> 59.94, NTSC
        (96000,  0x00640000, 0x0077E14F, 0),  # NTSC 95.904p -> 119.88, NTSC
        (50000,  0x00320000, 0x00320000, 1),  # Stock PAL 50p untouched
        (100000, 0x00640000, 0x00640000, 1),  # Stock PAL 100p untouched
        (60000,  0x003BF0A6, 0x003BF0A6, 0),  # Stock NTSC 59.94p untouched
        (25000,  0x00190000, 0x00190000, 1),  # Stock PAL 25p untouched
    ):
        mu.mem_write(VTRK + 4, struct.pack('<I', mdhd))
        mu.mem_write(VOUT, bytes(0x20))
        run_mpr(0x2264A8, 0x2264CC, {UC_ARM64_REG_X20: VTRK, UC_ARM64_REG_X4: VOUT,
                                     UC_ARM64_REG_X19: VOUT, UC_ARM64_REG_W1: vprf_in})
        assert mu.reg_read(UC_ARM64_REG_PC) == 0x2264CC
        got_pal, got_vprf = struct.unpack('<II', mu.mem_read(VOUT + 8, 8))
        assert (got_vprf, got_pal) == (exp_vprf, exp_pal), (mdhd, hex(vprf_in), hex(got_vprf), got_pal)
        assert mu.reg_read(UC_ARM64_REG_W1) == exp_vprf
    mu.mem_write(0x45EE88, struct.pack('<I', 0))

    return [
        'libmpr_35k_elf_memsz_and_proxy_patches_verified',
        'libmpr_35k_rec_proxy_pb_and_nrt_xml_unicorn_verified',
        'libmpr_gyro_100p_4hooks_halfslot_klv_continuity_verified',
        'libmpr_ntsc_47952p_95904p_muxer_nrt_audio_pb_verified',
    ]


def verify_av_cam_35k_unicorn(av_plan: dict) -> list[str]:
    """Execute patched AV-CAM.BIN Main + 3:2 Proxy encoder/playback hooks in Unicorn."""
    av_raw = bytearray(OFFICIAL_AV.read_bytes())
    for p in av_plan['patches']:
        off = int(p['va'], 16)
        old_b, new_b = bytes.fromhex(p['old']), bytes.fromhex(p['new'])
        assert av_raw[off:off + len(old_b)] == old_b
        av_raw[off:off + len(new_b)] = new_b

    mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    mu.mem_map(0, 0x400000)
    mu.mem_write(0, bytes(av_raw[:0x400000]))
    mu.mem_map(0xB8A000, 0x1000)  # AV-CAM RW .data page hosting av_ntsc_flag (0xB8A7D8)
    mu.mem_map(0x01000000, 0x40000)

    def run_av(start, stop, regs=None):
        mu.reg_write(UC_ARM64_REG_SP, 0x01030000)
        for r, v in (regs or {}).items():
            mu.reg_write(r, v)
        mu.emu_start(start, stop, count=200)

    from unicorn.arm64_const import UC_ARM64_REG_X9, UC_ARM64_REG_X23, UC_ARM64_REG_NZCV
    preset_base = 0xBACEB0
    mu.mem_map(0xBAC000, 0x2000)
    rows = OFFICIAL_AV.read_bytes()[preset_base:preset_base + 80]
    assert av_raw[preset_base:preset_base + 80] == rows
    mu.mem_write(preset_base, rows)
    for width, height in ((1920, 1080), (3840, 2160), (3456, 2304), (3840, 2560), (3840, 2304)):
        mu.mem_write(0x01001048, struct.pack('<2H', width, height))
        for index in range(4):
            run_av(0x20E7F8, 0x20E7FC, {UC_ARM64_REG_X20: 0x01001000, UC_ARM64_REG_X23: index,
                   UC_ARM64_REG_X8: 20, UC_ARM64_REG_X9: preset_base, UC_ARM64_REG_NZCV: 0xA0000000})
            result = bytes(mu.mem_read(mu.reg_read(UC_ARM64_REG_X8), 20))
            expected = bytearray(rows[20 * index:20 * (index + 1)])
            if index < 2 and (width, height) in ((3456, 2304), (3840, 2560)):
                struct.pack_into('<H', expected, 2, 2560)
                if index == 0:
                    expected[15] = 6
            assert result == expected and mu.reg_read(UC_ARM64_REG_NZCV) == 0xA0000000

    # 1) sub_213BDC cave trampoline preserves live x21 = sp + 0x90 -> 0x214350
    run_av(0x213C64, 0x214350, {UC_ARM64_REG_X21: 0})
    assert mu.reg_read(UC_ARM64_REG_X21) == 0x01030090

    # 2) lookup (0x21B8A0 -> 0x21B8A4): Main 3456x2304(14), Proxy HEVC 1728x1152(21), Proxy AVC 1152x768(20)
    HND = 0x01001000
    for w, h, codec, exp_w, exp_h in (
        (3456, 2304, 14, 3840, 2160),
        (1728, 1152, 21, 1920, 1080),
        (1152, 768,  20, 1280, 720),
        (1728, 1152, 14, 1728, 1152),  # wrong codec -> unchanged
        (1152, 768,  21, 1152, 768),   # wrong codec -> unchanged
        (1920, 1080, 21, 1920, 1080),  # stock -> unchanged
    ):
        mu.mem_write(HND, bytes(0x40))
        mu.mem_write(HND + 8, struct.pack('<HH', w, h))
        mu.mem_write(HND + 24, struct.pack('<I', codec))
        run_av(0x21B8A0, 0x21B8A4, {
            UC_ARM64_REG_X19: HND, UC_ARM64_REG_W15: w,
            UC_ARM64_REG_W11: 0, UC_ARM64_REG_W12: 0, UC_ARM64_REG_W14: 1,
        })
        assert (mu.reg_read(UC_ARM64_REG_W15), mu.reg_read(UC_ARM64_REG_W17)) == (exp_w, exp_h), (w, h, codec)

    # 3) create (0x214780 -> 0x214784): restores packed W/H for 3456x2304, 1728x1152, 1152x768
    DST, SRC = 0x01002000, 0x01002100
    for w, h, base_w, base_h, exp_w, exp_h in (
        (3456, 2304, 3840, 2160, 3456, 2304),
        (1728, 1152, 1920, 1080, 1728, 1152),
        (1152, 768,  1280, 720,  1152, 768),
        (1920, 1080, 1920, 1080, 1920, 1080),
    ):
        mu.mem_write(DST + 8, struct.pack('<HH', base_w, 0))
        mu.mem_write(SRC + 8, struct.pack('<HH', w, h))
        run_av(0x214780, 0x214784, {UC_ARM64_REG_X20: DST, UC_ARM64_REG_X21: SRC, UC_ARM64_REG_W8: base_h})
        assert struct.unpack('<HH', mu.mem_read(DST + 8, 4)) == (exp_w, exp_h), (w, h)

    # 4) start_copy (0x21480C -> 0x214810): Main HEVC, Proxy HEVC (single/dual rows0), Proxy AVC (0xDFF8, +0x8E)
    INST = 0x01010000
    TBL_SRC = 0x01003000
    DESC = 0x01003200
    mu.mem_write(DESC + 8, struct.pack('<I', 0))  # 59.94p
    for w, h, slot_off, wh2_off, orig_rows, exp_rows, exp_lvl in (
        (3456, 2304, 0xE000, 0x8A, 1088, 1152, 156),
        (1728, 1152, 0xE000, 0x8A, 0,    0,    123),
        (1728, 1152, 0xE000, 0x8A, 544,  576,  123),
        (1152, 768,  0xDFF8, 0x8E, 0,    0,    40),
        (1152, 768,  0xDFF8, 0x8E, 352,  384,  40),
    ):
        mu.mem_write(TBL_SRC, bytes(256))
        mu.mem_write(TBL_SRC + 0x56, struct.pack('<H', orig_rows))
        mu.mem_write(TBL_SRC + (0x9E if slot_off == 0xE000 else 0xA7), bytes([123 if slot_off == 0xE000 else 40]))
        mu.mem_write(INST + 0xDFF8, bytes(0x120))
        mu.mem_write(INST + slot_off, struct.pack('<Q', TBL_SRC))
        mu.mem_write(DST + 8, struct.pack('<HH', w, h))
        run_av(0x21480C, 0x214810, {UC_ARM64_REG_X19: INST, UC_ARM64_REG_X20: DST, UC_ARM64_REG_X26: DESC})
        assert mu.reg_read(UC_ARM64_REG_W8) == 0xE470
        new_ptr = struct.unpack('<Q', mu.mem_read(INST + slot_off, 8))[0]
        assert new_ptr == INST + 0xE010
        assert struct.unpack('<HH', mu.mem_read(new_ptr + 4, 4)) == (w, h)
        assert struct.unpack('<II', mu.mem_read(new_ptr + 0x34, 8)) == (w, h)
        assert struct.unpack('<HH', mu.mem_read(new_ptr + wh2_off, 4)) == (w, h)
        assert struct.unpack('<H', mu.mem_read(new_ptr + 0x56, 2))[0] == exp_rows
        lvl_off = 0x9E if slot_off == 0xE000 else 0xA7
        assert mu.mem_read(new_ptr + lvl_off, 1)[0] == exp_lvl

    # 5) get_aspect_ratio fallthrough (0x2354E4): 3:2 sizes -> 1, 3200x1792 (16:9) -> 2, others -> 0x27274C
    for w, h, exp_asp in ((3456, 2304, 1), (3840, 2560, 1), (1728, 1152, 1), (1152, 768, 1), (3200, 1792, 2)):
        run_av(0x2354E4, 0x23552C, {UC_ARM64_REG_W19: w, UC_ARM64_REG_W21: h, UC_ARM64_REG_W0: 6})
        assert mu.reg_read(UC_ARM64_REG_W0) == exp_asp, (w, h)
    run_av(0x2354E4, 0x27274C, {UC_ARM64_REG_W19: 1728, UC_ARM64_REG_W21: 1080, UC_ARM64_REG_W0: 6})
    assert mu.reg_read(UC_ARM64_REG_PC) == 0x27274C

    return ['av_cam_35k_main_and_proxy_unicorn_verified']


def verify_battery_cert_unicorn(official_raw: bytes, patched_raw: bytes) -> list[str]:
    """Verify the 4-instruction soft-cert bypass in infra_wrapper_upm_callback_battery_level (0x3642438)."""
    sites = (
        ('single_main_cert', 0x03642634, 0x39C08261, 0x52800021),
        ('single_sub_cert',  0x03642738, 0x39C08261, 0x52800021),
        ('dual_main_cert',   0x036427E4, 0x39C08260, 0x52800020),
        ('dual_sub_cert',    0x036428E4, 0x39C08260, 0x52800020),
    )
    for name, va, old_u32, new_u32 in sites:
        assert struct.unpack_from('<I', official_raw, va)[0] == old_u32, (name, hex(va))
        assert struct.unpack_from('<I', patched_raw, va)[0] == new_u32, (name, hex(va))
    # Shared tail CMP/CSET/STRB (notify 220 vertical grip +0xD) must stay untouched.
    assert patched_raw[0x03642648:0x03642654] == official_raw[0x03642648:0x03642654]
    assert patched_raw[0x036427F8:0x03642804] == official_raw[0x036427F8:0x03642804]

    def run_variant(img: bytes, cases_in: list[dict]) -> list[list[tuple[int, bytes]]]:
        mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        mu.mem_map(0, 0x050BC000)
        mu.mem_write(0, img[:0x050BBA57])
        mu.mem_map(0x09000000, 0x10000)
        STOP = 0x0900F000
        BL_BUF = 0x09001000
        HEAP_BASE = 0x09002000
        mu.mem_write(STOP, struct.pack('<I', 0xD503201F))

        state = {'dual': 0, 'heap': HEAP_BASE, 'allocs': {}, 'emitted': []}

        def stub_hook(uc, addr, size, _ud):
            if addr == 0x183F3C4:  # sub_183F3C4: dual-battery capability flag
                uc.reg_write(UC_ARM64_REG_X0, state['dual'])
            elif addr == 0x2E8E52C:  # notify msg alloc(size)
                sz = uc.reg_read(UC_ARM64_REG_W0)
                ptr = state['heap']
                state['heap'] += (sz + 15) & ~15
                uc.mem_write(ptr, bytes(sz))
                state['allocs'][ptr] = sz
                uc.reg_write(UC_ARM64_REG_X0, ptr)
            elif addr == 0x2E8EC1C:  # notify dispatch(ptr)
                ptr = uc.reg_read(UC_ARM64_REG_X0)
                sz = state['allocs'][ptr]
                blob = bytes(uc.mem_read(ptr, sz))
                msg_id = struct.unpack_from('<I', blob, 0)[0]
                state['emitted'].append((msg_id, blob))
                uc.reg_write(UC_ARM64_REG_X0, 0)
            elif addr == 0x3641D3C:  # pixel-mapping battery status query -> non-zero skips notify 324
                uc.reg_write(UC_ARM64_REG_X0, 1)
            elif addr == 0x1718450:  # osal_free_msg
                uc.reg_write(UC_ARM64_REG_X0, 0)
            else:
                raise AssertionError(f'Unexpected assert/log call at {addr:#x}')
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

        for target in (0x1718450, 0x183F3C4, 0x2E8E52C, 0x2E8EC1C, 0x3641D3C, 0x364BADC, 0x37258D4):
            mu.hook_add(UC_HOOK_CODE, stub_hook, begin=target, end=target)

        outputs = []
        for cfg in cases_in:
            state['dual'] = cfg['dual']
            state['heap'] = HEAP_BASE
            state['allocs'].clear()
            state['emitted'].clear()
            buf = bytearray(36)
            struct.pack_into('<Hhii', buf, 0x10, cfg['pct'], cfg['state'], cfg['vgrip'], cfg['active_id'])
            struct.pack_into('<b', buf, 0x1C, cfg['batt_id'])
            buf[0x1E] = cfg['conn']
            struct.pack_into('<b', buf, 0x20, cfg['cert'])
            mu.mem_write(BL_BUF, bytes(buf))
            mu.reg_write(UC_ARM64_REG_SP, 0x0900E000)
            mu.reg_write(UC_ARM64_REG_X0, BL_BUF)
            mu.reg_write(UC_ARM64_REG_X30, STOP)
            mu.emu_start(0x3642438, STOP, count=2000)
            assert mu.reg_read(UC_ARM64_REG_PC) == STOP
            outputs.append(list(state['emitted']))
        return outputs

    core_cases = [
        # (dual=0/1) x (main/sub) with pct=73, state=2 (BL_OK), vgrip=2, cert=2 (NG)
        {'dual': 0, 'pct': 73, 'state': 2, 'vgrip': 2, 'active_id': 1, 'batt_id': 1, 'conn': 1, 'cert': 2},
        {'dual': 0, 'pct': 73, 'state': 2, 'vgrip': 2, 'active_id': 1, 'batt_id': 2, 'conn': 2, 'cert': 2},
        {'dual': 1, 'pct': 73, 'state': 2, 'vgrip': 2, 'active_id': 1, 'batt_id': 1, 'conn': 1, 'cert': 2},
        {'dual': 1, 'pct': 73, 'state': 2, 'vgrip': 2, 'active_id': 1, 'batt_id': 2, 'conn': 2, 'cert': 2},
    ]
    edge_cases = [
        # state != 2 (BL_UNKNOWN) -> remain=-1, kind=3, cert_ng=0, vgrip preserved
        {'dual': 1, 'pct': 73, 'state': -1, 'vgrip': 2, 'active_id': 1, 'batt_id': 1, 'conn': 1, 'cert': 2},
        {'dual': 1, 'pct': 73, 'state': -1, 'vgrip': 2, 'active_id': 1, 'batt_id': 2, 'conn': 2, 'cert': 2},
        # pct == 0 passthrough (must not forge non-zero percentage)
        {'dual': 1, 'pct': 0,  'state': 2,  'vgrip': 2, 'active_id': 1, 'batt_id': 1, 'conn': 1, 'cert': 2},
        # vgrip != 2 -> clears sub battery (221) and sets main +0xD = 0
        {'dual': 1, 'pct': 73, 'state': 2,  'vgrip': 1, 'active_id': 1, 'batt_id': 1, 'conn': 1, 'cert': 2},
    ]

    off_out = run_variant(official_raw, core_cases)
    pat_out = run_variant(patched_raw, core_cases + edge_cases)

    # 1) Compare official vs patched across all 4 branches
    for idx, is_main in ((0, True), (1, False), (2, True), (3, False)):
        assert off_out[idx][0] == pat_out[idx][0] and off_out[idx][0][0] == 316, (idx, off_out[idx], pat_out[idx])
        exp_id = 220 if is_main else 221
        off_id, off_b = off_out[idx][1]
        pat_id, pat_b = pat_out[idx][1]
        assert off_id == exp_id and pat_id == exp_id, (idx, off_id, pat_id)
        if is_main:
            # 220: +4 kind, +8 remain, +C cert_ng, +D vgrip
            assert struct.unpack_from('<iiBB', off_b, 4) == (0, 73, 1, 1), (idx, off_b.hex())
            assert struct.unpack_from('<iiBB', pat_b, 4) == (0, 73, 0, 1), (idx, pat_b.hex())
        else:
            # 221: +4 remain, +8 kind, +C vgrip, +D cert_ng
            assert struct.unpack_from('<iiBB', off_b, 4) == (73, 1, 1, 1), (idx, off_b.hex())
            assert struct.unpack_from('<iiBB', pat_b, 4) == (73, 1, 1, 0), (idx, pat_b.hex())

    # 2) Verify patched edge cases
    assert pat_out[4][1][0] == 220 and struct.unpack_from('<iiBB', pat_out[4][1][1], 4) == (3, -1, 0, 1)
    assert pat_out[5][1][0] == 221 and struct.unpack_from('<iiBB', pat_out[5][1][1], 4) == (-1, 3, 1, 0)
    assert pat_out[6][1][0] == 220 and struct.unpack_from('<iiBB', pat_out[6][1][1], 4) == (0, 0, 0, 1)
    assert [m for m, _ in pat_out[7]] == [316, 221, 220]
    assert struct.unpack_from('<iiBB', pat_out[7][1][1], 4) == (0, 3, 0, 0)
    assert struct.unpack_from('<iiBB', pat_out[7][2][1], 4) == (0, 73, 0, 0)

    return ['battery_cert_bypass_4_branches_and_edges_unicorn_verified']


def verify_ap(ap_dir: Path, check_wires: bool = True, *, lut_storage: str = 'setting') -> dict:
    meta = json.loads((ap_dir / 'manifest.json').read_text('utf-8'))
    raw = (ap_dir / 'lib/appFw.so').read_bytes()
    assert sha256(raw).hexdigest() == meta['files']['lib/appFw.so']['output_sha256']
    assert not (ap_dir / 'uxc').exists(), 'Zero-8K build must not emit modified UXC files'

    # 1. Verify Zero-8K cleanliness: stock 8K row (0x40077F8) untouched
    official_raw = OFFICIAL_AP.read_bytes()
    assert raw[0x40077F8:0x4007860] == official_raw[0x40077F8:0x4007860], 'Stock 8K row must remain official'
    assert raw[0x3178E44:0x3178E54] == official_raw[0x3178E44:0x3178E54], 'Legacy v147 boot patch must be gone'
    cases = ['zero_8k_official_baseline_verified']

    # 2. Verify Custom LUT ELF/relocs/Unicorn stubs + UIPC hooks + S-Log3 ISP
    lut = meta['custom_lut']
    ext = meta['extended_format']
    elf = ELFFile(BytesIO(raw))
    loads = [s for s in elf.iter_segments() if s['p_type'] == 'PT_LOAD']
    assert loads[0]['p_filesz'] == int(ext['pt_load0_end'], 16)
    assert loads[0]['p_memsz'] == loads[0]['p_filesz']
    assert loads[1]['p_vaddr'] + loads[1]['p_memsz'] == 0x8F61000

    rela_by_off = {r['r_offset']: r['r_addend'] for r in elf.get_section_by_name('.rela.dyn').iter_relocations()}
    for row in lut['haita_relocs']:
        assert rela_by_off[int(row['table_va'], 16)] == int(row['new_fn_va'], 16)
    cases.append('haita_11_relocs_verified')

    mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    seg_end = (loads[0]['p_filesz'] + 0xFFF) & ~0xFFF
    mu.mem_map(0, seg_end)
    mu.mem_write(0, raw[:loads[0]['p_filesz']])
    mu.mem_map(0x05A58000, 0x2000)   # GOT slot 0x5A58C30 (mpr::SetMovieRecParam)
    mu.mem_map(0x07FDB000, 0x18000)  # AP model globals (shoot_mode/log/gamut/format=0x7FEAED0/iso/pp/select_lut/display_lut)
    mu.mem_map(0x08002000, 0x2000)   # g_exposure_mode (0x8002E68) + g_video_standard (0x8003548)
    mu.mem_map(0x0802E000, 0x2000)   # iso_min / iso_max
    mu.mem_map(0x0806A000, 0x4000)   # exist_user_lut / user_lut_gamut
    mu.mem_map(0x08A8B000, 0x2000)
    mu.mem_write(0x08A8B0FC, struct.pack('<I', 0x8454))
    mu.mem_write(0x08A8B114, struct.pack('<I', 0x8453))
    mu.mem_write(0x08A8B100, struct.pack('<Q', 0x820CB5000))
    mu.mem_map(0x08F5F000, 0x3000)   # g_lut_isp_state (0x8F5FFD0) + ext_state (0x8F60000..0x8F61000)
    mu.mem_map(0x09000000, 0x20000)
    STOP = 0x0901F000
    mu.mem_write(STOP, struct.pack('<I', 0xD503201F))

    mkdir_calls, sent_uipc, sent_infra, sent_bb, dmm_loads, uipc_cur, seq_tok = [], [], [], [], [], [0x09004000], [0x1234]
    cmd_order = []
    model_lock_state = [0, 0]  # [depth, acquire_count]
    bb_reply_err = [0]
    load_handle = 0x8454
    load_size = 48128
    dmm_opens = []
    mpr_rec_calls = []
    pcie_gens = []
    resync_calls = []
    notify_prop_calls = []
    set_text_calls = []
    set_id_calls = []
    native_restr_calls = []
    native_item_restr_ret = [0, 0]  # [format=6, format=8]
    main1_str_init_calls = []
    main1_str_draw_calls = []
    main1_swipe_calls = []
    MAIN1_POS_ADDR = 0x09141000
    CUR_MENU_ID_ADDR = 0x0900E000
    mu.mem_write(CUR_MENU_ID_ADDR, struct.pack('<I', 34))

    def hook64(uc, addr, size, _):
        if addr == 0x1717FA0:  # mkdir@plt
            p = uc.reg_read(UC_ARM64_REG_X0)
            s = bytes(uc.mem_read(p, 32)).split(b'\x00', 1)[0].decode('ascii')
            mkdir_calls.append((s, oct(uc.reg_read(UC_ARM64_REG_X1) & 0xFFFF)))
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1718130:
            b = uipc_cur[0]; uipc_cur[0] += 0x40
            uc.mem_write(uc.reg_read(UC_ARM64_REG_X1), struct.pack('<Q', b))
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x17169C0:
            qid = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
            if qid == 0x8092090C:  # UPM_QID_PCIE_SPEED (3.2K 100p PCIe Gen2 boost / Gen1 drop)
                gen = struct.unpack('<I', uc.mem_read(uc.reg_read(UC_ARM64_REG_X1), 4))[0]
                assert gen in (1, 2), gen
                pcie_gens.append(gen)
            else:
                assert qid == 0x92AE085A, hex(qid)
                uipc_msg = struct.unpack('<14I', uc.mem_read(uc.reg_read(UC_ARM64_REG_X1), 56))
                sent_uipc.append(uipc_msg)
                cmd_order.append(('uipc', uipc_msg[1]))
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1718450:
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x35E7DE4:
            seq_tok[0] += 1
            uc.reg_write(UC_ARM64_REG_X0, seq_tok[0])
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x37279DC:
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x37258D4:  # debug log printf (used by 0x35B6E80 on error)
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x35B8AB4:  # ap_InfraWrapperBb_SendAndWaitCmpI(qid, req, req_sz, rep, rep_sz)
            assert (uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF) == 0x92840747
            req_sz = uc.reg_read(UC_ARM64_REG_W2)
            rep_sz = uc.reg_read(UC_ARM64_REG_X4) & 0xFFFFFFFF
            assert rep_sz == 12
            sent_bb.append(bytes(uc.mem_read(uc.reg_read(UC_ARM64_REG_X1), req_sz)))
            uc.mem_write(uc.reg_read(UC_ARM64_REG_X3), struct.pack('<3I', 0, 0, bb_reply_err[0]))
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x35ED6E0:
            assert (uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF) == 0x90030001
            sz = uc.reg_read(UC_ARM64_REG_X2)
            pkt = bytes(uc.mem_read(uc.reg_read(UC_ARM64_REG_X1), sz))
            sent_infra.append(pkt)
            cmd_order.append(('infra', struct.unpack_from('<H', pkt, 2)[0]))
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x2EE71E8:  # model::model_lock::model_lock()
            model_lock_state[0] += 1
            model_lock_state[1] += 1
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x2EE6EC4:  # model::model_lock::~model_lock()
            assert model_lock_state[0] > 0, 'unbalanced model_unlock'
            model_lock_state[0] -= 1
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x35ED960:
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr in (0x24EF9BC, 0x24F1014):
            resync_calls.append(addr)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x256C714:  # ext_notify_prop
            notify_prop_calls.append(uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x313A1B8:
            dmm_opens.append(addr)
            uc.mem_write(0x08A8B114, struct.pack('<I', 0x8453))
            uc.mem_write(0x08A8B0FC, struct.pack('<I', 0x8454))
            uc.reg_write(UC_ARM64_REG_X0, 1)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x3503930:
            dmm_loads.append((uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, uc.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF))
            uc.mem_write(uc.reg_read(UC_ARM64_REG_X2), struct.pack('<I', load_handle))
            assert all(any(uc.mem_read(p, 4)) for p in (0x08A8B0FC, 0x08A8B114))
            uc.mem_write(uc.reg_read(UC_ARM64_REG_X3), struct.pack('<I', load_size if load_handle else 0))
            uc.reg_write(UC_ARM64_REG_X0, int(bool(load_handle)))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x17185E0:  # mpr::SetMovieRecParam@plt
            p = uc.reg_read(UC_ARM64_REG_X0)
            mpr_rec_calls.append(struct.unpack('<II', uc.mem_read(p + 0x178, 8)))
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x17166A0:  # dlsym@plt
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1714DA0:  # ext_native_set_text
            p = uc.reg_read(UC_ARM64_REG_X1)
            set_text_calls.append(bytes(uc.mem_read(p, 32)).split(b'\x00', 1)[0].decode('utf-8', 'replace'))
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1716EE0:  # ext_native_set_id
            set_id_calls.append(uc.reg_read(UC_ARM64_REG_W1))
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1C9F058:  # ext_native_restriction
            native_restr_calls.append(uc.reg_read(UC_ARM64_REG_W0))
            uc.reg_write(UC_ARM64_REG_X0, 0x1C9F058)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1C8378C:  # ext_native_item_restr (format=6)
            uc.reg_write(UC_ARM64_REG_X0, native_item_restr_ret[0])
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1C8371C:  # ext_native_shd_item_restr (format=8)
            uc.reg_write(UC_ARM64_REG_X0, native_item_restr_ret[1])
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1C157A4:  # ext_native_list_items
            m = uc.reg_read(UC_ARM64_REG_W0)
            out = uc.reg_read(UC_ARM64_REG_X1)
            mx = uc.reg_read(UC_ARM64_REG_W2)
            src = (136, 137, 138, 139, 140) if m == 34 else (1001, 1002)
            n = min(len(src), mx)
            if out and n:
                uc.mem_write(out, struct.pack(f'<{n}I', *src[:n]))
            uc.reg_write(UC_ARM64_REG_X0, n)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1C159E4:  # ext_native_list_count
            m = uc.reg_read(UC_ARM64_REG_W0)
            uc.reg_write(UC_ARM64_REG_X0, 5 if m == 34 else 2)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1C153F8:  # ext_native_selected_item
            m = uc.reg_read(UC_ARM64_REG_W0)
            uc.reg_write(UC_ARM64_REG_X0, 136 if m == 34 else 1001)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1C0E52C:  # ext_native_list_items_util(util, menu, out, max)
            m = uc.reg_read(UC_ARM64_REG_W1)
            out = uc.reg_read(UC_ARM64_REG_X2)
            mx = uc.reg_read(UC_ARM64_REG_W3)
            src = (136, 137, 138, 139, 140) if m == 34 else (1001, 1002)
            n = min(len(src), mx)
            if out and n:
                uc.mem_write(out, struct.pack(f'<{n}I', *src[:n]))
            uc.reg_write(UC_ARM64_REG_X0, n)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1C09974:  # ext_native_item_index_util(util, item)
            item = uc.reg_read(UC_ARM64_REG_W1)
            uc.reg_write(UC_ARM64_REG_X0, item - 136 if 136 <= item <= 140 else 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1C14F8C:  # ext_native_item_index(item)
            item = uc.reg_read(UC_ARM64_REG_W0)
            uc.reg_write(UC_ARM64_REG_X0, item - 136 if 136 <= item <= 140 else 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1C15704:  # ext_native_item_at_index(menu, idx)
            m = uc.reg_read(UC_ARM64_REG_W0)
            idx = uc.reg_read(UC_ARM64_REG_W1)
            src = (136, 137, 138, 139, 140) if m == 34 else (1001, 1002)
            uc.reg_write(UC_ARM64_REG_X0, src[idx] if idx < len(src) else 11062)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x28F18F0:  # ext_current_menu_id_ptr
            uc.reg_write(UC_ARM64_REG_X0, CUR_MENU_ID_ADDR)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1715190:  # ux::wgtsys::Widget::getLocalPos
            uc.reg_write(UC_ARM64_REG_X0, MAIN1_POS_ADDR)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1717EC0:  # ux::wgtsys::Widget::getWidth
            uc.reg_write(UC_ARM64_REG_S0, struct.unpack('<I', struct.pack('<f', 79.0))[0])
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x18A5A88:  # ext_main1_swipe
            box_p = uc.reg_read(UC_ARM64_REG_X2)
            box = list(struct.unpack('<4I', uc.mem_read(box_p, 16)))
            main1_swipe_calls.append((uc.reg_read(UC_ARM64_REG_X0), uc.reg_read(UC_ARM64_REG_W1), tuple(box)))
            box[0] += 100
            uc.mem_write(box_p, struct.pack('<4I', *box))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x18C3B34:  # ext_str_init
            main1_str_init_calls.append(uc.reg_read(UC_ARM64_REG_X0))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x18C4788:  # ext_str_draw
            main1_str_draw_calls.append(uc.reg_read(UC_ARM64_REG_X0))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1715380:  # ext_imgdata_ctor
            poc_icon_calls.append(('ctor', uc.reg_read(UC_ARM64_REG_X0)))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1715BC0:  # ext_imgdata_dtor (_ZN5libra9ImageDataD1Ev)
            poc_icon_calls.append(('dtor', uc.reg_read(UC_ARM64_REG_X0)))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x17172B0:  # ext_create_img_param_ctor (writes full 36 B up to +0x24 like libObj.so 0x1144f4)
            p_addr = uc.reg_read(UC_ARM64_REG_X0)
            w, h, fmt = uc.reg_read(UC_ARM64_REG_W1), uc.reg_read(UC_ARM64_REG_W2), uc.reg_read(UC_ARM64_REG_W3)
            poc_icon_calls.append(('param', w, h, fmt))
            uc.mem_write(p_addr, struct.pack('<HHIHHIQIBxxxI', w, h, fmt, w, h, 0, 0, 0, 0xFF, 0))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1715FD0:  # ext_resmgr_create_image (returns bool in w0)
            img_p = uc.reg_read(UC_ARM64_REG_X1)
            poc_icon_calls.append(('create', img_p))
            cr = icon_fault.get('create_fn', lambda p: icon_fault.get('create_ret', 1))(img_p)
            uc.reg_write(UC_ARM64_REG_X0, cr)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1714DD0:  # ext_imgdata_sys_get
            uc.reg_write(UC_ARM64_REG_X0, icon_fault.get('sys_get_ret', 0x11110000))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1715510:  # ext_gfximg_get_internal
            uc.reg_write(UC_ARM64_REG_X0, icon_fault.get('get_internal_ret', 0x22220000))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1717830:  # ext_bmp_write_lock
            poc_icon_calls.append(('lock', uc.reg_read(UC_ARM64_REG_X0), uc.reg_read(UC_ARM64_REG_W1)))
            lock_rc = icon_fault.get('lock_rc', 0)
            lock_px = icon_fault.get('lock_px', POC_FB_VA)
            uc.mem_write(uc.reg_read(UC_ARM64_REG_X2), struct.pack('<Q', lock_px))
            uc.reg_write(UC_ARM64_REG_X0, lock_rc & 0xFFFFFFFF)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1716D20:  # ext_bmp_write_unlock
            poc_icon_calls.append(('unlock', uc.reg_read(UC_ARM64_REG_X0)))
            if not icon_fault:
                last_p = next(c for c in reversed(poc_icon_calls) if c[0] == 'param')
                poc_icon_fbs.append((last_p[1], last_p[2], bytes(uc.mem_read(POC_FB_VA, last_p[1] * last_p[2] * 2))))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x1716900:  # ext_imgdata_get_res_id
            idx = len([c for c in poc_icon_calls if c[0] == 'get_res_id'])
            poc_icon_calls.append(('get_res_id', uc.reg_read(UC_ARM64_REG_X0)))
            uc.reg_write(UC_ARM64_REG_X0, icon_fault.get('res_id', 0x03003201 + idx))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

    POC_FB_VA = 0x22000000
    mu.mem_map(POC_FB_VA, 0x10000)
    poc_icon_calls = []
    poc_icon_fbs = []
    icon_fault = {}
    mu.hook_add(UC_HOOK_CODE, hook64)

    # Emulate /dev/mem syscalls for ext_ensure_av_cam_35k()
    AV_DRAM = 0x20000000
    mu.mem_map(AV_DRAM, 0xBC0000)
    av_plan = json.loads(AV_CAM_PLAN.read_text('utf-8'))
    av_syscalls = []

    av_fhd_offs = (0x395EE0, 0x395F70, 0x3961B0, 0x396240)

    def reset_av_dram(valid_magic=True, corrupt_first=False):
        mu.mem_write(AV_DRAM, bytes(0x40))
        if valid_magic:
            mu.mem_write(AV_DRAM + 8, struct.pack('<II', 0x4C49524F, 5))
        for i, p in enumerate(av_plan['patches']):
            off = int(p['va'], 16)
            old_b = bytearray.fromhex(p['old'])
            if corrupt_first and i == 0:
                old_b[0] ^= 0xFF
            mu.mem_write(AV_DRAM + off, bytes(old_b))
        for off in av_fhd_offs:
            mu.mem_write(AV_DRAM + off, struct.pack('<I', 0))

    def hook_svc(uc, intno, _):
        nr = uc.reg_read(UC_ARM64_REG_X8)
        a0 = uc.reg_read(UC_ARM64_REG_X0)
        a1 = uc.reg_read(UC_ARM64_REG_X1)
        a2 = uc.reg_read(UC_ARM64_REG_X2)
        a5 = uc.reg_read(UC_ARM64_REG_X5)
        if nr == 56:  # openat
            path = bytes(uc.mem_read(a1, 16)).split(b'\x00', 1)[0]
            assert path == b'/dev/mem' and a2 == 2
            av_syscalls.append(('openat', path.decode()))
            uc.reg_write(UC_ARM64_REG_X0, 42)
        elif nr == 222:  # mmap
            assert a5 >= 0x401000000 and a5 + a1 <= 0x401BC0000
            av_syscalls.append(('mmap', hex(a5), hex(a1)))
            uc.reg_write(UC_ARM64_REG_X0, AV_DRAM + (a5 - 0x401000000))
        elif nr == 215:  # munmap
            av_syscalls.append(('munmap', hex(a1)))
            uc.reg_write(UC_ARM64_REG_X0, 0)
        elif nr == 57:  # close
            assert a0 == 42, (nr, hex(a0), hex(uc.reg_read(UC_ARM64_REG_PC)), av_syscalls[-6:])
            av_syscalls.append(('close',))
            uc.reg_write(UC_ARM64_REG_X0, 0)
        else:
            raise AssertionError(f'Unexpected syscall nr={nr}')

    mu.hook_add(UC_HOOK_INTR, hook_svc)

    def run64(va, x0=0, x1=0, x2=0, x3=0, stop=STOP):
        mu.reg_write(UC_ARM64_REG_SP, 0x09010000)
        mu.reg_write(UC_ARM64_REG_X0, x0); mu.reg_write(UC_ARM64_REG_X1, x1)
        mu.reg_write(UC_ARM64_REG_X2, x2); mu.reg_write(UC_ARM64_REG_X3, x3)
        mu.reg_write(UC_ARM64_REG_X30, STOP)
        mu.emu_start(va, stop, timeout=10_000_000)
        return mu.reg_read(UC_ARM64_REG_W0)

    for limit in (2, 3, 4, 13, 14, 15, 19, 26):
        va = int(lut['stubs'][f'avail_lt_{limit}'], 16)
        assert run64(va, 0) == 1 and run64(va, limit - 1) == 1 and run64(va, limit) == 0
    # Run the original ADRP/ADD/BL and inspect the argument at ux::core::ID::genID.
    assert raw[0x1869A84:0x1869AA4] == official_raw[0x1869A84:0x1869AA4]
    run64(0x1869A84, stop=0x1716450)
    assert mu.reg_read(UC_ARM64_REG_PC) == 0x1716450
    assert mu.reg_read(UC_ARM64_REG_X0) == 0x4B95C67
    name = bytes(mu.mem_read(0x4B95C67, 4))
    assert name == b'AAA\x00', f'first UX layer name corrupted: {name!r}'
    cases.append('lut_shared_ux_layer_AAA_verified')

    root, aaa_va = {'setting': ('/setting/lut', 0x4B95C5A), 'cert': ('/cert/lut', 0x4B95C5D),
                    'cert-link': ('/usr/data/lut', 0x4B95C59)}[lut_storage]
    assert lut['storage']['dir'] == root and lut['storage']['aaa_dir'] == root + '/AAA'
    assert int(lut['storage']['aaa_va'], 16) == aaa_va
    assert bytes(mu.mem_read(0x4B95C6B, 14)) == root.encode().ljust(14, b'\x00')
    assert bytes(mu.mem_read(0x4B95C59, 18)) == (root + '/AAA\x00').encode().rjust(18, b'\x00')
    assert bytes(mu.mem_read(aaa_va, len(root) + 5)) == (root + '/AAA\x00').encode()
    if lut_storage == 'cert-link':
        assert raw[0x4B95C59:0x4B95C79] == official_raw[0x4B95C59:0x4B95C79]
        assert raw[0x313A934:0x313A938] == official_raw[0x313A934:0x313A938]
        assert lut['storage']['link_target'] == '/cert/lut'
        root = '/cert/lut'
        cases.append('lut_cert_link_stock_paths_verified')
    assert run64(0x313A8E8) == 0 and mkdir_calls == [(root, '0o755'), (root + '/AAA', '0o755')]
    assert run64(0x313A938) == 0
    cases.append('lut_avail_stubs_and_storage_verified')

    # Verify Custom Key/Dial Set col19 unlocks (DisplayLUTSwitch 0x59c, SelectLUT 0x1f5, ISO/EI 0x542, BaseISOSwitch 0x543)
    # and Fn Menu Setting col19 unlocks (ISO/EI, Base ISO, Select LUT, Display LUT) by running native
    # sub_1C17B78 & sub_1C17EE8 in Unicorn.
    ck_rows = {row['name']: row for row in lut['custom_key_col19']}
    assert set(ck_rows) == {'DisplayLUTSwitch_0x59c', 'SelectLUT_0x1f5', 'ISO_EI_0x542', 'BaseISOSwitch_0x543'}
    fn_rows = {row['name']: row for row in lut['fn_menu_col19']}
    assert set(fn_rows) == {'Fn_ISO_EI_0x542', 'Fn_BaseISO_0x1c4', 'Fn_SelectLUT_0x1f5', 'Fn_DisplayLUT_0x43c'}
    # Fake util_instance object & vtable for sub_1C17B78 / sub_1C17EE8:
    #   +1248 (0x4E0): get_model_col -> returns 19
    #   +2808 (0xAF8): is_menu_enabled -> returns 1
    CK_OBJ, CK_VT, CK_STUBS = 0x0900C000, 0x0900C100, 0x0900D000
    mu.mem_write(CK_OBJ, struct.pack('<Q', CK_VT))
    mu.mem_write(CK_STUBS, struct.pack('<6I', 0x52800260, 0xD65F03C0, 0x52800020, 0xD65F03C0, 0x2A0003E0, 0xD65F03C0))
    mu.mem_write(CK_VT + 1248, struct.pack('<Q', CK_STUBS))
    mu.mem_write(CK_VT + 2808, struct.pack('<Q', CK_STUBS + 8))
    # Intercept sub_1C17824 (func_id -> logical_id) inside sub_1C17B78 / sub_1C17EE8 without C++ rb_tree init.
    ck_mid_to_lid = {0x59C: 0x586, 0x1F5: 0x1E9, 0x542: 0x52C, 0x543: 0x52D, 0x1C4: 0x1B8, 0x43C: 0x429}

    def hook_ck_map(uc, addr, size, _):
        if addr == 0x1C17824:
            mid = uc.reg_read(UC_ARM64_REG_W0)
            uc.reg_write(UC_ARM64_REG_X0, ck_mid_to_lid[mid])
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

    h_ck = mu.hook_add(UC_HOOK_CODE, hook_ck_map, begin=0x1C17824, end=0x1C17828)
    try:
        for name, exp_mid, item_va, col19_va, exp_flags, exp_mtypes in (
            ('DisplayLUTSwitch_0x59c', 0x59C, 0x3F9E5BC, 0x3F9E6CA,
             bytes((0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 1, 1, 1)), {14, 15, 19, 20, 21}),
            ('SelectLUT_0x1f5', 0x1F5, 0x3F44E90, 0x3F44F9E,
             bytes((0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 1, 0, 0)), {14, 15, 19}),
            ('ISO_EI_0x542', 0x542, 0x3F3B658, 0x3F3B766,
             bytes((0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 1, 1, 0, 0)), {14, 15, 16, 17, 19}),
            ('BaseISOSwitch_0x543', 0x543, 0x3F3B890, 0x3F3B99E,
             bytes((0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 1, 0, 0)), {14, 15, 19}),
        ):
            assert int(ck_rows[name]['item_va'], 16) == item_va
            assert int(ck_rows[name]['va'], 16) == col19_va
            assert struct.unpack_from('<I', official_raw, item_va)[0] == exp_mid
            assert official_raw[col19_va:col19_va + 14] == b'\x00' * 14
            assert raw[col19_va:col19_va + 14] == exp_flags
            assert raw[item_va + 4 + 18 * 14:item_va + 4 + 19 * 14] == exp_flags  # matches col 18 reference
            for mtype in range(8, 22):
                got = run64(0x1C17B78, CK_OBJ, mtype, item_va)
                exp = 1 if mtype in exp_mtypes else 0
                assert got == exp, (name, mtype, got, exp)
        for name, exp_fid, item_va, col19_va in (
            ('Fn_ISO_EI_0x542',     0x542, 0x3F011D8, 0x3F01215),
            ('Fn_BaseISO_0x1c4',    0x1C4, 0x3F01218, 0x3F01255),
            ('Fn_SelectLUT_0x1f5',  0x1F5, 0x3F03314, 0x3F03351),
            ('Fn_DisplayLUT_0x43c', 0x43C, 0x3F13F64, 0x3F13FA1),
        ):
            assert int(fn_rows[name]['item_va'], 16) == item_va
            assert int(fn_rows[name]['va'], 16) == col19_va
            assert struct.unpack_from('<I', official_raw, item_va)[0] == exp_fid
            assert official_raw[col19_va:col19_va + 3] == b'\x00\x00\x00'
            assert raw[col19_va:col19_va + 3] == b'\x00\x01\x00'
            assert raw[item_va + 4 + 18 * 3:item_va + 4 + 19 * 3] == b'\x00\x01\x00'  # matches col 18
            for mtype, exp in ((27, 0), (28, 1), (29, 0)):
                got = run64(0x1C17EE8, CK_OBJ, mtype, item_va)
                assert got == exp, (name, mtype, got, exp)
    finally:
        mu.hook_del(h_ck)
    cases.append('lut_custom_key_and_fn_menu_col19_verified')

    A1, A2 = 0x09009000, 0x09009100
    def set_model(shoot_mode=3, log_sh=1, gamut=0, pp=0, iso=14, iso_min=5, iso_max=26, display_lut=0,
                  still_movie_sw=None, direct_rec=1, iso_pp_min=14, iso_pp_max=35):
        if still_movie_sw is None:
            still_movie_sw = 1 if 3 <= shoot_mode <= 6 else 0
        mu.mem_write(0x07FDB4B8, struct.pack('<I', shoot_mode))
        mu.mem_write(0x07FE28D8, struct.pack('<I', direct_rec))
        mu.mem_write(0x08002328, struct.pack('<I', still_movie_sw))
        mu.mem_write(0x07FEC770, struct.pack('<I', log_sh))
        mu.mem_write(0x07FEC798, struct.pack('<I', gamut))
        mu.mem_write(0x07FEE2D8, struct.pack('<I', iso))
        mu.mem_write(0x07FEEAC8, struct.pack('<I', pp))
        mu.mem_write(0x07FF1908, struct.pack('<I', display_lut))
        mu.mem_write(0x0802E948, struct.pack('<I', iso_pp_min))  # g_iso_pp_min (14 -> wire 20 = ISO 800 for PP8)
        mu.mem_write(0x0802E990, struct.pack('<I', iso_pp_max))  # g_iso_pp_max (35 -> wire 41 = ISO 102400)
        mu.mem_write(0x0802ED68, struct.pack('<I', iso_min))
        mu.mem_write(0x0802EE40, struct.pack('<I', iso_max))

    set_model(shoot_mode=3, log_sh=1, gamut=0, pp=0, display_lut=0)
    mu.mem_write(A1, struct.pack('<12I', 3, 1, 99, 0, 1, 0, 1, 0, 0, 1, 0, 3))
    run64(0x35E7A68, A1, A2)
    assert len(sent_infra) == 4
    assert struct.unpack_from('<3I', sent_infra[0], 0) == (0x40100005, 0x1235, 0)
    assert struct.unpack_from('<3I', sent_infra[1], 0) == (0x402F0005, 0x1235, 0xFF)
    assert (sent_infra[2][8], sent_infra[2][26], sent_infra[2][31], sent_infra[2][33], sent_infra[2][54]) == (11, 12, 5, 0xF9, 1)
    assert tuple(sent_infra[3][8:14]) == (20, 20, 32, 20, 41, 0)
    assert [msg[1] for msg in sent_uipc] == [2, 1]
    assert sent_uipc[-2][:3] == (0x4C555431, 2, 1)
    assert sent_uipc[-1][:4] == (0x4C555431, 1, 3, 1)

    # Stock SetUserLut precedes a separate SetLutParam. A later parameter
    # refresh must preserve both a valid descriptor and an invalidation.
    descriptor = 0x09009200
    for handle, expected in ((0x8454, (0x20CB5000, 8, 0xBB80)), (0, (0, 0, 0))):
        mu.mem_write(descriptor, struct.pack('<5I', 0, 0x62A, handle, 0, 0xBB80))
        sent_uipc.clear()
        run64(0x35E7A78, descriptor, A2)
        run64(0x35E7A68, A1, A2)
        assert [msg[1] for msg in sent_uipc] == [3, 2, 1]
        assert sent_uipc[0][2:5] == expected

    # Bulk4063Post cold-boot replay
    INP = 0x0900B000
    mu.mem_write(0x07FEEAF8, struct.pack('<I', 3))
    mu.mem_write(0x0806A250, struct.pack('<I', 1))
    mu.mem_write(0x0806C3E8, struct.pack('<I', 1))
    mu.mem_write(INP, bytes(520 * 4))
    sent_uipc.clear(); dmm_loads.clear()
    run64(int(lut['uipc_bridge']['hooks']['Bulk4063Post']['target_va'], 16), INP, A2)
    assert dmm_loads == [(3, 1)] and len(sent_uipc) == 3
    assert sent_uipc[0][1:5] == (3, 0x20CB5000, 8, 0xBB80)
    assert sent_uipc[1][:3] == (0x4C555431, 2, 1)
    cases.append('custom_lut_isp_uipc_and_boot_replay_verified')

    # Bulk metadata and DMM handle can survive independently of the payload.
    set_model(log_sh=0, pp=12)
    mu.mem_write(0x0806CF78, struct.pack('<I', 3))  # PPLUT1 Basic Look = User1
    post_bulk = int(lut['uipc_bridge']['hooks']['Bulk4063Post']['target_va'], 16)
    for bulk_slot, bulk_handle, load_handle, load_size, valid in (
        (3, 0,      0x8454, 48128, True),   # failed early read, post-bulk load succeeds
        (4, 0x8454, 0x8454, 48128, True),   # snapshot refers to another slot
        (3, 0x8454, 0,      0,     False),  # stale success followed by a read failure
        (3, 0x8454, 0x8454, 48123, False),  # missing the end of the grid
        (3, 0x8454, 0x8455, 48128, False),  # handle differs from the CP allocation
        (3, 0x8454, 0x8454, 48124, True),
    ):
        mu.mem_write(INP + 482 * 4, struct.pack('<2I', bulk_slot, 1))
        mu.mem_write(INP + 509 * 4, struct.pack('<2I', bulk_handle, 0xBB80))
        sent_uipc.clear()
        dmm_loads.clear()
        run64(post_bulk, INP, A2)
        assert dmm_loads == [(3, 1)] and [msg[1] for msg in sent_uipc] == [3, 2, 1]
        assert sent_uipc[0][2:5] == ((0x20CB5000, 8, 0xBB80) if valid else (0, 0, 0))
        assert sent_uipc[-1][2:4] == (3, 1)  # registration survives a transfer failure
        assert sent_uipc[1][2] == 0  # PPLUT bake
    cases.append('pplut_restore_invalid_handle_and_recovery_verified')

    # With a saved PPLUT1 -> User1, active Log must restore Select LUT -> User2.
    set_model(log_sh=1, pp=12)
    mu.mem_write(0x07FEEAF8, struct.pack('<I', 4))
    mu.mem_write(0x0806A254, struct.pack('<I', 1))
    for missing in (0x08A8B114, 0x08A8B0FC):
        mu.mem_write(missing, bytes(4))
        sent_uipc.clear()
        dmm_loads.clear()
        dmm_opens.clear()
        run64(post_bulk, INP, A2)
        assert len(dmm_opens) == 1 and dmm_loads == [(4, 1)]
        assert [msg[1] for msg in sent_uipc] == [3, 2, 1]
        assert sent_uipc[0][2:5] == (0x20CB5000, 8, 0xBB80)
        assert sent_uipc[1][2] == 1 and sent_uipc[2][2:4] == (4, 1)

    for log, slot in ((1, 1), (1, 5), (0, 3)):  # built-in, empty slot, ordinary PP
        set_model(log_sh=log, pp=0)
        mu.mem_write(0x07FEEAF8, struct.pack('<I', slot))
        sent_uipc.clear()
        dmm_loads.clear()
        run64(post_bulk, INP, A2)
        assert not dmm_loads and [msg[1] for msg in sent_uipc] == [2, 1]
    cases.append('cold_boot_log_slot_dmm_and_mode_gates_verified')

    hooks = lut['uipc_bridge']['hooks']
    for log, pp, user_gamut, rec_gamut, expected in (
        (0, 12, 0, 0, 11), (0, 13, 0, 1, 11), (0, 14, 1, 1, 11), (0, 15, 1, 0, 11),
        (1, 0, 1, 1, 10), (1, 0, 0, 0, 11),
    ):
        set_model(log_sh=log, pp=pp, gamut=rec_gamut)
        if not log:
            mu.mem_write(0x0806CF78 + (pp - 12) * 0x38, struct.pack('<I', 3))
        mu.mem_write(0x0806C3E8, struct.pack('<I', user_gamut))
        mu.mem_write(A1, struct.pack('<12I', 3, 1, 0, pp, log, 0, user_gamut, rec_gamut, 0, 1, 0, 0))
        run64(0x35E7A68, A1, A2)
        assert sent_infra[-2][8] == expected
        assert sent_infra[-2][26] == 12
        assert sent_uipc[-1][8:10] == (user_gamut, rec_gamut)
        for name, size, pp_off in (('PP4056', 48, 0), ('Bulk4063', 0x884, 0x2A4)):
            mu.mem_write(INP, bytes(size))
            run64(int(hooks[name]['target_va'], 16), 0, INP, size)
            assert mu.mem_read(INP + pp_off, 1)[0] == expected
        run64(post_bulk, INP, A2)
        assert sent_uipc[-1][8:10] == (user_gamut, rec_gamut)
    cases.append('pplut_gamut_single_bulk_and_manual_verified')

    # Photo mode & Photo Direct Rec MUST disable Log Shooting completely even if Movie has Log Shooting ON
    # and shoot_mode temporarily flips to 3 (Movie) during Direct Rec!
    for sw_v, dr_v in ((0, 1), (0, 0), (1, 0)):
        set_model(shoot_mode=3, log_sh=1, gamut=0, pp=0, display_lut=0, still_movie_sw=sw_v, direct_rec=dr_v)
        mu.mem_write(0x08F5FFD0, bytes(16))  # clear g_lut_isp_state
        # Single PP hook & Bulk 0x4063 hook MUST NOT inject S-Log3 (pp_enable stays 0, DRO/CL/ISO untouched)
        for name, size, pp_off in (('PP4056', 48, 0), ('Bulk4063', 0x884, 0x2A4)):
            mu.mem_write(INP, bytes(size))
            run64(int(hooks[name]['target_va'], 16), 0, INP, size)
            assert mu.mem_read(INP + pp_off + 46, 1)[0] == 0, ('photo_no_slog3', sw_v, dr_v, name)
        # Bulk4063Post MUST NOT load User LUT DMM, MUST send mode=2 (OFF) and en=0
        sent_uipc.clear(); dmm_loads.clear()
        run64(post_bulk, INP, A2)
        assert not dmm_loads and [msg[1] for msg in sent_uipc] == [2, 1]
        assert sent_uipc[0][2] == 2 and sent_uipc[1][11] == 0, ('photo_post_bulk_off', sw_v, dr_v, sent_uipc)
        # SetLutParam MUST NOT send S-Log3 ISP cmds and MUST force mode=2 + en=0
        sent_infra.clear(); sent_uipc.clear()
        mu.mem_write(A1, struct.pack('<12I', 3, 1, 0, 0, 1, 0, 1, 0, 0, 1, 0, 3))
        run64(0x35E7A68, A1, A2)
        assert sent_infra == [] and [msg[1] for msg in sent_uipc] == [2, 1]
        assert sent_uipc[0][2] == 2 and sent_uipc[1][11] == 0, ('photo_set_lut_off', sw_v, dr_v, sent_uipc)
    set_model(shoot_mode=3, log_sh=1, gamut=0, pp=0, display_lut=0, still_movie_sw=1, direct_rec=1)
    cases.append('photo_and_direct_rec_log_disabled_verified')

    # Playback embedded-LUT & Display LUT alignment (A7C II mechanism on A7M4 InfraBB 0x200D/0x0162,0x0165,0x0166)
    # 2a) sequence_lut_memory_alloc (0x321C5A0): idempotent DMM 0x62A open on cold boot straight into Playback
    mu.mem_write(0x08A8B0FC, bytes(4))
    dmm_opens.clear()
    assert run64(0x321C5A0) == 1 and len(dmm_opens) == 1
    assert run64(0x321C5A0) == 1 and len(dmm_opens) == 1  # idempotent when already open

    # 2b) video_set_base_setting (0x35BF0D4, API 51) -> 0x200D/0x0162 (12 B SetLut {0, en, en, en})
    # A7M4 mode_t (0x3489E00): 3=Rec Movie, 4=Still Playback (incl. MP4 preview), 5/6=Movie Playback
    for disp_lut, sw, smode, sys_mode, exp_en in (
        (0, 1, 4, 12, 1),  # Still Playback browsing MP4 + Display LUT ON (live memdbg repro!)
        (0, 0, 4, 11, 1),  # Still Playback + Display LUT ON
        (1, 1, 4, 12, 0),  # Still Playback browsing MP4 + Display LUT OFF
        (0, 1, 5, 12, 1),  # Movie Playback (5) + Display LUT ON
        (0, 0, 5, 11, 1),  # Movie Playback (5) sys=11 + Display LUT ON
        (0, 1, 6, 12, 1),  # Movie Playback (6) + Display LUT ON
        (1, 1, 5, 12, 0),  # Movie Playback + Display LUT OFF
        (1, 0, 5, 11, 0),  # Still Playback + Display LUT OFF
        (0, 1, 3,  4, 1),  # Movie Shooting + Display LUT ON
        (0, 0, 0,  1, 0),  # Photo Shooting + Display LUT ON -> OFF
        (0, 0, 2,  1, 0),  # Rec Still (2) + Display LUT ON -> OFF
        (0, 1, 4, 10, 0),  # Playback (4) non-11/12 sys_mode -> OFF
        (0, 1, 5, 10, 0),  # Playback (5) non-11/12 sys_mode -> OFF
    ):
        sent_bb.clear()
        bb_reply_err[0] = 0
        mu.mem_write(A1, struct.pack('<4I', disp_lut, sw, smode, sys_mode))
        mu.mem_write(A2, struct.pack('<I', 0xDEAD))
        run64(0x35BF0D4, A1, A2)
        assert len(sent_bb) == 1 and len(sent_bb[0]) == 12
        assert struct.unpack('<HHHH4B', sent_bb[0]) == (0x200D, 0x0162, 12, 0x8001, 0, exp_en, exp_en, exp_en)
        assert struct.unpack('<I', mu.mem_read(A2, 4))[0] == 0
    # Verify real ROM sub_35B6E80 error mapping (reply[2]=1 -> 109)
    bb_reply_err[0] = 1
    mu.mem_write(A1, struct.pack('<4I', 0, 1, 5, 12))
    run64(0x35BF0D4, A1, A2)
    assert struct.unpack('<I', mu.mem_read(A2, 4))[0] == 109
    bb_reply_err[0] = 0

    # 2c) video_set_disp_lut_procam (0x35BF0E4, API 53) -> auto-init 0x0166 once + 0x0165 (20 B SetLookname)
    # Failed 0x0166 MUST NOT latch g_lut_isp_state[0]=1 so next call retries cleanly
    mu.mem_write(0x08F5FFD0, bytes(4))  # g_lut_isp_state[0] = 0 (boot state)
    set_model(gamut=0)                  # SG3.Cine -> 0x0166 gamut=1
    bb_reply_err[0] = 1
    sent_bb.clear()
    mu.mem_write(A1, struct.pack('<7I', 1, 0, 0, 0, 0, 0, 0))  # s709
    run64(0x35BF0E4, A1, A2)
    assert len(sent_bb) == 2 and struct.unpack('<I', mu.mem_read(0x08F5FFD0, 4))[0] == 0
    bb_reply_err[0] = 0
    sent_bb.clear()
    run64(0x35BF0E4, A1, A2)
    assert len(sent_bb) == 2 and struct.unpack('<I', mu.mem_read(0x08F5FFD0, 4))[0] == 1
    assert struct.unpack('<HHHH2B', sent_bb[0]) == (0x200D, 0x0166, 10, 0x8001, 1, 0)
    assert struct.unpack('<HHHH2BHII', sent_bb[1]) == (0x200D, 0x0165, 20, 0x8001, 0, 3, 0, 0, 0)
    # Subsequent calls MUST NOT re-send 0x0166; test presets, HQ (48124/48128/tuple -> 48124),
    # non-HQ SD-card 48000 -> 48000, uninitialized non-zero a1[4] ignored when a1[2]!=0, and fallback
    for a1_vals, exp_cat, exp_name, exp_h, exp_sz in (
        ((0, 0, 0, 0, 0, 0, 0),                   0, 1, 0,      0),      # S-Log3 THRU
        ((2, 0, 0, 0, 0, 0, 0),                   0, 2, 0,      0),      # 709(800%)
        ((3, 0x8454, 0, 0, 48000, 48000, 124),    1, 0, 0x8454, 48124),  # Embedded/User HQ tuple -> 48124
        ((18, 0x8454, 48124, 0, 0, 0, 0),         1, 0, 0x8454, 48124),  # HQ 48124 -> 48124
        ((3, 0x8454, 48128, 0, 0xDEADBEEF, 0, 0), 1, 0, 0x8454, 48124),  # Real HQ 0xBC00 + stale a1[4] -> 48124
        ((3, 0x8454, 48000, 0, 0xCAFEBABE, 0, 0), 1, 0, 0x8454, 48000),  # SD-card non-HQ 48000 + stale a1[4] -> 48000
        ((3, 0x8454, 0, 0, 48000, 0, 0),          0, 1, 0,      0),      # Incomplete HQ tuple -> THRU
        ((3, 0, 0, 0, 0, 0, 0),                   0, 1, 0,      0),      # Missing .cube fallback -> THRU
        ((3, 0x8454, 1234, 0, 0, 0, 0),           0, 1, 0,      0),      # Invalid size fallback -> THRU
    ):
        sent_bb.clear()
        mu.mem_write(A1, struct.pack('<7I', *a1_vals))
        run64(0x35BF0E4, A1, A2)
        assert len(sent_bb) == 1 and len(sent_bb[0]) == 20
        assert struct.unpack('<HHHH2BHII', sent_bb[0]) == (
            0x200D, 0x0165, 20, 0x8001, exp_cat, exp_name, 0, exp_h, exp_sz
        )
    # NULL a1/a2 defensive checks
    sent_bb.clear()
    mu.mem_write(A2, struct.pack('<I', 0xDEAD))
    run64(0x35BF0E4, 0, A2)
    assert sent_bb == [] and struct.unpack('<I', mu.mem_read(A2, 4))[0] == 0
    run64(0x35BF0D4, 0, 0)
    assert len(sent_bb) == 1 and struct.unpack('<HHHH4B', sent_bb[0]) == (0x200D, 0x0162, 12, 0x8001, 0, 0, 0, 0)

    # 2d) video_set_lookname_procam (0x35BF0F4, API 55) -> 0x200D/0x0166 (10 B SetInputGamut)
    for in_gamut, exp_wire in ((0, 1), (1, 0)):
        sent_bb.clear()
        mu.mem_write(0x08F5FFD0, bytes(4))
        mu.mem_write(A1, struct.pack('<I', in_gamut))
        run64(0x35BF0F4, A1, A2)
        assert len(sent_bb) == 1 and struct.unpack('<HHHH2B', sent_bb[0]) == (0x200D, 0x0166, 10, 0x8001, exp_wire, 0)
        assert struct.unpack('<I', mu.mem_read(0x08F5FFD0, 4))[0] == 1
    # Failed 0x0166 via API 55 MUST NOT latch g_lut_isp_state[0]
    mu.mem_write(0x08F5FFD0, bytes(4))
    bb_reply_err[0] = 1
    mu.mem_write(A1, struct.pack('<I', 0))
    run64(0x35BF0F4, A1, A2)
    assert struct.unpack('<I', mu.mem_read(0x08F5FFD0, 4))[0] == 0
    bb_reply_err[0] = 0
    sent_bb.clear()
    mu.mem_write(A1, struct.pack('<I', 2))
    mu.mem_write(A2, struct.pack('<I', 0xDEAD))
    run64(0x35BF0F4, A1, A2)
    assert sent_bb == [] and struct.unpack('<I', mu.mem_read(A2, 4))[0] == 0
    cases.append('playback_lut_infrabb_and_dmm_alloc_verified')

    # Verify 96 option-row gates (33 Custom LUT + 56 Cine EI + 7 E-Shutter 1/10000..1/25600) + User1 index 3
    assert len(lut['menu_opt_col19']) == 96
    assert len(lut['menu_col19']) == 14
    assert len(lut['haita_relocs']) == 19
    # Verify LogShooting_opt enables (0=Off, 2=FlexISO, 3=Cine EI Quick, 4=Cine EI) and leaves row[1]=On disabled
    assert [struct.unpack_from('<H', raw, 0x404B470 + i * 0x80 + 0x6A)[0] for i in range(5)] == [1, 0, 1, 1, 1]
    # Verify BaseISO_opt enables (0=ISO 800, 2=ISO 3200, 4='-') and leaves row[1]=2500, row[3]=12800 disabled
    assert [struct.unpack_from('<H', raw, 0x3FCFC70 + i * 0x80 + 0x6A)[0] for i in range(5)] == [1, 0, 1, 0, 1]
    # Verify ShutterSpeed_opt enables col19 on 5505=1/10000..5511=1/25600 while keeping 5512=1/32000 disabled
    assert [struct.unpack_from('<H', raw, 0x404F6F0 + i * 0x80 + 0x6A)[0] for i in range(9)] == [1, 1, 1, 1, 1, 1, 1, 1, 0]
    # Verify stock ap_ShutterSpeed_IsValueInRange (0x2E2D034) dynamic range filter in Unicorn
    # (keeps >1/8000 hidden for Mech/EFCS, >1/12800 hidden for 14-bit, and gates 1/3 EV vs 1/2 EV cleanly)
    def _ss_avail(val_id, max_den, ev_third):
        mu.mem_write(A1, struct.pack('<9I', 1, 8000, 0, 0, 1, max_den, 30, 1, 0))
        mu.reg_write(UC_ARM64_REG_X4, 0)
        return run64(0x2E2D034, val_id, A1, ev_third, 0) & 0xFF
    assert [_ss_avail(v, 12800, 1) for v in range(0x44, 0x4D)] == [1, 1, 0, 1, 0, 0, 0, 0, 0]
    assert [_ss_avail(v, 12000, 0) for v in range(0x44, 0x4D)] == [1, 0, 1, 0, 0, 0, 0, 0, 0]
    assert [_ss_avail(v, 25600, 1) for v in range(0x44, 0x4D)] == [1, 1, 0, 1, 1, 1, 0, 1, 0]
    assert [_ss_avail(v, 16000, 0) for v in range(0x44, 0x4D)] == [1, 0, 1, 0, 1, 0, 0, 0, 0]
    assert [_ss_avail(v, 8000, 1)  for v in range(0x44, 0x4D)] == [1, 0, 0, 0, 0, 0, 0, 0, 0]
    assert [_ss_avail(v, 8000, 0)  for v in range(0x44, 0x4D)] == [1, 0, 0, 0, 0, 0, 0, 0, 0]
    # Verify 10 exact 4-byte 800/3200 calibration + Cine EI UI patches (zero UXC edits)
    assert struct.unpack_from('<I', raw, 0x02E883E4)[0] == 0x52819001  # extern_BASE_ISO: MOVZ W1, #3200
    assert struct.unpack_from('<I', raw, 0x03FCFD78)[0] == 0x0200A062  # BaseISO_452 row[2].res = "ISO 3200"
    assert struct.unpack_from('<I', raw, 0x03FCFD90)[0] == 0x02000376  # BaseISO_452 row[2].ico1 = "3200"
    assert struct.unpack_from('<I', raw, 0x03FCFD94)[0] == 0x02002CBE  # BaseISO_452 row[2].ico2 = "3200"
    assert struct.unpack_from('<I', raw, 0x0244272C)[0] == 0x52806EC0  # Main1 BaseISO High icon: MOV W0, #0x0376 ("3200")
    assert struct.unpack_from('<I', raw, 0x01C0D888)[0] == 0x7100501F  # ResolveHighBaseIsoItem: CMP W0, #20
    assert struct.unpack_from('<I', raw, 0x022374AC)[0] == 0x528000E1  # sub_223748C Low Base header: MOV W1, #7 (800)
    assert struct.unpack_from('<I', raw, 0x02237528)[0] == 0x528001A1  # sub_223748C High Base header: MOV W1, #13 (3200)
    assert struct.unpack_from('<I', raw, 0x02410748)[0] == 0x528000E1  # sub_241072C Low Base header: MOV W1, #7 (800)
    assert struct.unpack_from('<I', raw, 0x024107C4)[0] == 0x528001A1  # sub_241072C High Base header: MOV W1, #13 (3200)
    # Verify 5 Live View HUD col19 visibility bytes (scr0132_0002 EI/LUT + scr0132_0001 EI/Bg/LUT)
    assert len(lut['hud_widget_col19']) == 5
    for hud_va in (0x042F07B3, 0x042F0243, 0x042EB0F3, 0x042E8A53, 0x042E84E3):
        assert raw[hud_va] == 1, hex(hud_va)
    # Verify 4 Main1 (主1) Movie tile col19 slots (BaseISO 1,7; ISO/EI 1,8; SelectLUT 1,11; DisplayLUT 1,15)
    assert len(lut['main1_tile_col19']) == 4
    for m1_row in lut['main1_tile_col19']:
        m1_off = int(m1_row['file_off'], 16)
        assert struct.unpack_from('<II', official_raw, m1_off) == (0, 0), m1_row
        assert struct.unpack_from('<II', raw, m1_off) == (m1_row['page'], m1_row['slot']), m1_row
        assert struct.unpack_from('<II', raw, m1_off - 8) == (m1_row['page'], m1_row['slot']), m1_row  # matches col 18
    enabled_sel = [
        struct.unpack_from('<I', raw, 0x3FD6170 + i * 0x80 + 4)[0]
        for i in range(19)
        if struct.unpack_from('<H', raw, 0x3FD6170 + i * 0x80 + 0x6A)[0] == 1
    ]
    assert len(enabled_sel) == 19 and enabled_sel.index(0x87A) == 3
    cases.append('lut_and_cine_ei_menus_89_option_rows_verified')

    # 2e) Cine EI / Cine EI Quick Unicorn verification (0x35E7C68 ap_ei_set, dword_806CF10/18/28=20,
    #     800/3200 physical ISO wire 20/26 locking, ap_iso_hook op=4 (C1), Quick auto-switch,
    #     Bulk4063 replay, Cine EI -> Log OFF w/ PP8 ISO unlock (C2), and boundary clamping)
    mu.mem_write(0x08F5FFD0, bytes(16))  # clear g_lut_isp_state
    mu.mem_write(0x0806CF10, struct.pack('<7I', 26, 0, 26, 0, 0, 0, 26))  # pretend stock 12800 before hook forces 20 (3200)
    set_model(shoot_mode=3, log_sh=3, gamut=0, pp=0, iso=14, iso_min=5, iso_max=26, display_lut=0)
    mu.mem_write(0x07FEE3C0, struct.pack('<I', 0))   # g_base_iso = 0 (Low 800)
    mu.mem_write(0x07FEE3E8, struct.pack('<I', 13))  # g_base_iso_switch_ei = 13 (3200 EI)
    mu.mem_write(0x07FEE420, struct.pack('<I', 10))  # g_ei_auto = 10 (1600 EI)
    mu.mem_write(0x07FEE458, struct.pack('<I', 10))  # g_ei_low  = 10 (1600 EI)
    mu.mem_write(0x07FEE490, struct.pack('<I', 16))  # g_ei_high = 16 (6400 EI)
    sent_infra.clear(); sent_uipc.clear()
    mu.mem_write(A2, struct.pack('<I', 0xDEAD))
    run64(0x35E7C68, 0, A2)
    assert struct.unpack('<I', mu.mem_read(0x0806CF10, 4))[0] == 20
    assert struct.unpack('<I', mu.mem_read(0x0806CF18, 4))[0] == 20
    assert struct.unpack('<I', mu.mem_read(0x0806CF28, 4))[0] == 20
    assert struct.unpack('<I', mu.mem_read(A2, 4))[0] == 0
    assert len(sent_infra) == 1 and struct.unpack_from('<I', sent_infra[0], 0)[0] == 0x40290005
    assert tuple(sent_infra[0][8:14]) == (20, 20, 20, 20, 41, 0)  # locked Low Base ISO 800
    assert len(sent_uipc) == 1 and sent_uipc[0][:5] == (0x4C555431, 4, 1, 1600, 800)
    # Same Base ISO (800), change EI 1600 -> 400 (idx=4): NO duplicate 0x4029, immediate op=4
    mu.mem_write(0x07FEE458, struct.pack('<I', 4))
    sent_infra.clear(); sent_uipc.clear()
    run64(0x35E7C68, 0, A2)
    assert sent_infra == [] and len(sent_uipc) == 1 and sent_uipc[0][:5] == (0x4C555431, 4, 1, 400, 800)
    # Switch to High Base ISO 3200 (g_base_iso=1, g_ei_high=16 -> 6400 EI): 0x4029 wire=26 BEFORE op=4
    mu.mem_write(0x07FEE3C0, struct.pack('<I', 1))
    sent_infra.clear(); sent_uipc.clear()
    run64(0x35E7C68, 0, A2)
    assert len(sent_infra) == 1 and tuple(sent_infra[0][8:14]) == (26, 26, 26, 26, 41, 0)
    assert len(sent_uipc) == 1 and sent_uipc[0][:5] == (0x4C555431, 4, 1, 6400, 3200)
    # C1 + P2-1 regression: PRMIDs 1637..1640 (menu/dial EI & SwitchEI) invoke sid 182 -> sub_35A094C ->
    # ap_iso_post_hook -> native sub_35F6678 (calls ap_iso_hook -> sends synchronous 0x4029) -> sends 'LUT1' op=4!
    # Verify exact ordering: 0x4029 wire=26 completes strictly BEFORE 'LUT1' op=4 (1, 12800, 3200)!
    iso_post = int(hooks['ISO4029Post']['target_va'], 16)
    mu.mem_write(0x07FEE490, struct.pack('<I', 19))  # g_ei_high = 19 (12800 EI)
    mu.mem_write(A1, struct.pack('<7I', 0x5555, 14, 5, 26, 14, 35, 0))
    sent_uipc.clear(); sent_infra.clear(); cmd_order.clear()
    run64(iso_post, A1, A2)
    assert len(sent_infra) == 1 and tuple(sent_infra[0][8:14]) == (26, 26, 26, 26, 41, 0)
    assert len(sent_uipc) == 1 and sent_uipc[0][:5] == (0x4C555431, 4, 1, 12800, 3200)
    assert cmd_order == [('infra', 0x4029), ('uipc', 4)], cmd_order
    # Bulk4063 (0x4063) locks wire 26, forces 0x806CF10/18/28 = 20 under model_lock, clamps g_base_iso==2 -> 0
    # (P1-2 crash prevention for 0x1C0FC3C/0x1BAE630/0x1BE892C), clamps stock out-of-range NVRAM
    # SwitchEI=14 -> 13, EI_Auto=20 (16000EI, OOB for 3200 base) -> 7 (800EI), EI_Low=0 -> 7, EI_High=25 -> 13,
    # and repairs PRMID 8085/8086/8087 latitude offsets from -1 (0xFFFFFFFF) to valid 6 (6.0E / 0.0 EV).
    mu.mem_write(0x0806CF10, bytes(28))
    mu.mem_write(0x07FEE3C0, struct.pack('<3I', 2, 0, 2))    # P1-2: invalid g_base_iso==2 must clamp to 0 (Low 800)!
    mu.mem_write(0x07FEE3E8, struct.pack('<I', 14))          # stock A7M4 NVRAM default 4000EI
    mu.mem_write(0x07FEE420, struct.pack('<I', 20))          # out-of-range 16000EI -> caused Cine EI Quick '-'
    mu.mem_write(0x07FEE458, struct.pack('<I', 0))           # disabled 160EI -> clamp to 7 (800EI)
    mu.mem_write(0x07FEE490, struct.pack('<I', 25))          # out-of-range 51200EI -> clamp to 13 (3200EI)
    for ev_va in (0x0806D168, 0x0806D198, 0x0806D1C8):
        mu.mem_write(ev_va, struct.pack('<I', 0xFFFFFFFF))   # -1 (renders '-' & hides HUD)
    mu.mem_write(INP, bytes(0x884))
    lock_before = model_lock_state[1]
    run64(int(hooks['Bulk4063']['target_va'], 16), 0x4063, INP, 0x884)
    assert model_lock_state[0] == 0 and model_lock_state[1] > lock_before  # P2-2 balanced model_lock!
    assert tuple(mu.mem_read(INP + 0x198, 5)) == (20, 20, 20, 20, 41)      # clamped g_base_iso==2 -> Low 800 (wire 20)
    assert struct.unpack('<I', mu.mem_read(0x07FEE3C0, 4))[0] == 0
    assert struct.unpack('<I', mu.mem_read(0x07FEE3C8, 4))[0] == 0
    assert struct.unpack('<I', mu.mem_read(0x0806CF10, 4))[0] == 20
    assert struct.unpack('<I', mu.mem_read(0x07FEE3E8, 4))[0] == 13
    assert struct.unpack('<I', mu.mem_read(0x07FEE3F0, 4))[0] == 13
    assert struct.unpack('<I', mu.mem_read(0x07FEE420, 4))[0] == 7
    assert struct.unpack('<I', mu.mem_read(0x07FEE428, 4))[0] == 7
    assert struct.unpack('<I', mu.mem_read(0x07FEE458, 4))[0] == 7
    assert struct.unpack('<I', mu.mem_read(0x07FEE490, 4))[0] == 13
    for ev_va in (0x0806D168, 0x0806D170, 0x0806D198, 0x0806D1A0, 0x0806D1C8, 0x0806D1D0):
        assert struct.unpack('<I', mu.mem_read(ev_va, 4))[0] == 6, hex(ev_va)
    # Restore g_base_iso=1 & g_ei_low/high for subsequent Cine EI Quick tests
    mu.mem_write(0x07FEE3C0, struct.pack('<I', 1))
    mu.mem_write(0x07FEE458, struct.pack('<I', 4))
    mu.mem_write(0x07FEE490, struct.pack('<I', 19))
    # Cine EI Quick (log_sh=2, switch_ei=13 -> 3200 EI): auto-switch Low(800) <-> High(3200) via ap_iso_post_hook & ap_ei_set
    set_model(shoot_mode=3, log_sh=2, gamut=0, pp=0, iso=14, iso_min=5, iso_max=26, display_lut=0)
    mu.mem_write(0x07FEE420, struct.pack('<I', 10))  # 1600 EI < 3200 -> Low 800
    sent_infra.clear(); sent_uipc.clear()
    run64(0x35E7C68, 0, A2)
    assert len(sent_infra) == 1 and tuple(sent_infra[0][8:14]) == (20, 20, 20, 20, 41, 0)
    assert len(sent_uipc) == 1 and sent_uipc[0][:5] == (0x4C555431, 4, 1, 1600, 800)
    # Change SwitchEI from 13 (3200) -> 10 (1600) while EI=1600 via ISO4029Post: 0x4029 wire 26 BEFORE op=4 (1, 1600, 3200)!
    mu.mem_write(0x07FEE3E8, struct.pack('<I', 10))
    mu.mem_write(A1, struct.pack('<7I', 0x5556, 14, 5, 26, 14, 35, 0))
    sent_uipc.clear(); sent_infra.clear(); cmd_order.clear()
    run64(iso_post, A1, A2)
    assert len(sent_infra) == 1 and tuple(sent_infra[0][8:14]) == (26, 26, 26, 26, 41, 0)
    assert len(sent_uipc) == 1 and sent_uipc[0][:5] == (0x4C555431, 4, 1, 1600, 3200)
    assert cmd_order == [('infra', 0x4029), ('uipc', 4)], cmd_order
    # Boundary clamp checks: sw=0 (uninit -> default 13=3200), idx=99 (OOB -> default 7=800 / 13=3200)
    mu.mem_write(0x07FEE3E8, struct.pack('<I', 0))
    mu.mem_write(0x07FEE420, struct.pack('<I', 10))  # 1600 < default 3200 -> Low 800
    sent_uipc.clear(); sent_infra.clear()
    run64(iso_post, A1, A2)
    assert len(sent_infra) == 1 and tuple(sent_infra[0][8:14]) == (20, 20, 20, 20, 41, 0)
    assert sent_uipc[0][:5] == (0x4C555431, 4, 1, 1600, 800)
    mu.mem_write(0x07FEE3E8, struct.pack('<I', 13))
    mu.mem_write(0x07FEE420, struct.pack('<I', 19))  # 12800 EI >= 3200 -> High 3200
    sent_infra.clear(); sent_uipc.clear()
    run64(0x35E7C68, 0, A2)
    assert len(sent_infra) == 1 and tuple(sent_infra[0][8:14]) == (26, 26, 26, 26, 41, 0)
    assert len(sent_uipc) == 1 and sent_uipc[0][:5] == (0x4C555431, 4, 1, 12800, 3200)
    # Bulk4063Post cold-boot replay under Cine EI Quick replays op=4 (1, 12800, 3200)
    mu.mem_write(0x07FEEAF8, struct.pack('<I', 0))  # Select LUT = S-Log3 (THRU)
    sent_uipc.clear(); dmm_loads.clear()
    run64(post_bulk, INP, A2)
    assert [msg[1] for msg in sent_uipc] == [2, 1, 4]
    assert sent_uipc[2][:5] == (0x4C555431, 4, 1, 12800, 3200)
    # C2 + P1-1 regression: Exiting Cine EI (High 3200) -> Log Shooting = Off with PP8 (a1[3]=8) via SetLutParam ONLY:
    # MUST unlock CP physical ISO back to user g_iso=17 (wire 23) AND preserve PP8 floor (pp_min=20, pp_max=41)
    # instead of zeroing to ISO 100 (+3 EV overexposure), AND neutralize op=4 (0, 800, 800)!
    set_model(shoot_mode=3, log_sh=0, gamut=0, pp=8, iso=17, iso_min=5, iso_max=26, display_lut=0,
              iso_pp_min=14, iso_pp_max=35)
    sent_infra.clear(); sent_uipc.clear()
    mu.mem_write(A1, struct.pack('<12I', 0, 0, 0, 8, 0, 0, 1, 0, 0, 0, 0, 3))
    run64(0x35E7A68, A1, A2)
    assert len(sent_infra) == 1 and struct.unpack_from('<I', sent_infra[0], 0)[0] == 0x40290005
    assert tuple(sent_infra[0][8:14]) == (23, 11, 32, 20, 41, 0)  # user ISO unlocked + PP8 ISO 800 floor preserved!
    assert [msg[1] for msg in sent_uipc] == [2, 1, 4]
    assert sent_uipc[2][:5] == (0x4C555431, 4, 0, 800, 800)
    # Verify PP OFF (pp=0) exit still sends pp_min=0, pp_max=0 (matching stock sub_35F6678)
    set_model(shoot_mode=3, log_sh=3, gamut=0, pp=0, iso=17, iso_min=5, iso_max=26, display_lut=0)
    run64(0x35E7C68, 0, A2)
    set_model(shoot_mode=3, log_sh=0, gamut=0, pp=0, iso=17, iso_min=5, iso_max=26, display_lut=0)
    sent_infra.clear(); sent_uipc.clear()
    run64(0x35E7C68, 0, A2)
    assert len(sent_infra) == 1 and tuple(sent_infra[0][8:14]) == (23, 11, 32, 0, 0, 0)
    assert len(sent_uipc) == 1 and sent_uipc[0][:5] == (0x4C555431, 4, 0, 800, 800)
    # Re-enter Cine EI High 3200 -> exit to Flexible ISO (log_sh=1) via SetExposureIndex: unlocks ISO + pp_min=20
    set_model(shoot_mode=3, log_sh=3, gamut=0, pp=0, iso=17, iso_min=5, iso_max=26, display_lut=0)
    mu.mem_write(0x07FEE3C0, struct.pack('<I', 1))
    run64(0x35E7C68, 0, A2)
    set_model(shoot_mode=3, log_sh=1, gamut=0, pp=0, iso=17, iso_min=5, iso_max=26, display_lut=0)
    sent_infra.clear(); sent_uipc.clear()
    run64(0x35E7C68, 0, A2)
    assert len(sent_infra) == 1 and tuple(sent_infra[0][8:14]) == (23, 20, 32, 20, 41, 0)  # iso 17+6=23 unlocked!
    assert len(sent_uipc) == 1 and sent_uipc[0][:5] == (0x4C555431, 4, 0, 800, 800)
    # Photo mode / Direct Rec while g_log_shooting=3 MUST neutralize to (0, 800, 800)
    set_model(shoot_mode=3, log_sh=3, gamut=0, pp=0, iso=14, still_movie_sw=0, direct_rec=1)
    sent_infra.clear(); sent_uipc.clear()
    run64(0x35E7C68, 0, A2)
    assert sent_infra == [] and len(sent_uipc) == 1 and sent_uipc[0][:5] == (0x4C555431, 4, 0, 800, 800)
    assert model_lock_state[0] == 0
    set_model(shoot_mode=3, log_sh=1, gamut=0, pp=0, display_lut=0, still_movie_sw=1, direct_rec=1)
    mu.mem_write(0x08F5FFD0, bytes(16))
    cases.append('cine_ei_800_3200_ap_uipc_and_iso_lock_verified')

    # 3. Verify AV-CAM.BIN auto-patcher (ext_ensure_av_cam_35k)
    syms = ext['symbols']
    # 3a) Bad ORIL magic -> fail with 0 writes
    reset_av_dram(valid_magic=False)
    av_syscalls.clear()
    assert run64(syms['ext_ensure_av_cam_35k']) == 0
    assert struct.unpack('<II', mu.mem_read(AV_DRAM + 0x3838CC, 8)) == (0x0, 0x473)
    # 3b) Preimage mismatch -> fail with 0 writes
    reset_av_dram(valid_magic=True, corrupt_first=True)
    assert run64(syms['ext_ensure_av_cam_35k']) == 0
    assert struct.unpack('<II', mu.mem_read(AV_DRAM + 0x3838CC, 8)) == (0x0, 0x473)
    # 3c) Valid official AV-CAM.BIN -> applies all 18 OG patches and leaves 1080p HEVC 50M rows untouched (0)
    reset_av_dram(valid_magic=True)
    av_syscalls.clear()
    assert run64(syms['ext_ensure_av_cam_35k']) == 1
    for p in av_plan['patches']:
        off = int(p['va'], 16)
        assert bytes(mu.mem_read(AV_DRAM + off, len(p['new']) // 2)) == bytes.fromhex(p['new'])
    for off in av_fhd_offs:
        assert struct.unpack('<I', mu.mem_read(AV_DRAM + off, 4))[0] == 0
    # Subsequent calls verify the normal-recording NTSC ENC_OPEN sentinel hook (0x171120) in a single page.
    av_syscalls.clear()
    assert run64(syms['ext_ensure_av_cam_35k']) == 1
    assert [c for c in av_syscalls if c[0] == 'mmap'] == [('mmap', '0x401171000', '0x1000')]
    cases.append('av_cam_35k_auto_patch_and_fastpath_verified')

    # 4. Verify Zero-8K (format=6) wire, S35, MPR guarded sync & to_fhd (comb + qual=14) hooks
    # Map fake libmpr.so at 0x30000000 to verify guarded +0x45EE80 sync
    FAKE_MPR = 0x30000000
    mu.mem_map(FAKE_MPR, 0x460000)
    mu.mem_write(0x05A58C30, struct.pack('<Q', FAKE_MPR + 0xF2EA0))  # GOT slot -> SetMovieRecParam
    # 4a) Unpatched libmpr -> MUST NOT write +0x45EE80
    mu.mem_write(0x07FE28D8, struct.pack('<I', 1))   # direct_rec = OFF (Movie dial)
    mu.mem_write(0x08002328, struct.pack('<I', 1))   # still_movie_switch = Movie/S&Q dial
    mu.mem_write(0x07FEAED0, struct.pack('<I', 6))   # format = 6 (XAVC HS 4K)
    mu.mem_write(0x08002E68, struct.pack('<I', 5))   # movie exposure mode (bit 5 in 0x83E0)
    mu.mem_write(0x08F60000, bytes(0x40))
    mu.mem_write(0x08F60008, struct.pack('<II', 2, 2))  # selected = 2 (3.5K OG)
    REC = 0x0900D000
    mu.mem_write(REC + 0x178, struct.pack('<II', 5, 35))
    mpr_rec_calls.clear()
    run64(0x361E568, REC, stop=0x361E56C)
    assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0, 'Guard failed on unpatched libmpr!'
    assert mpr_rec_calls == [(5, 35)]
    # 4b) Patched libmpr (NTSC-capable enc_h hook + expanded PH1.p_memsz=0x164A48):
    #     Confirm stale 6.03/S35 words AND stale 6.04 p_memsz=0x164A40 are rejected!
    mu.mem_write(FAKE_MPR + 0x78, struct.pack('<II', 1, 6))       # PT_LOAD, RW
    mu.mem_write(FAKE_MPR + 0x88, struct.pack('<Q', 0x2FA448))    # p_vaddr
    mu.mem_write(FAKE_MPR + 0xA0, struct.pack('<Q', 0x164A40))    # stale 6.04 p_memsz
    mu.mem_write(FAKE_MPR + 0xD2B7C, struct.pack('<I', 0x94085CCF))
    mu.mem_write(0x08F60010, bytes(8))
    run64(0x361E568, REC, stop=0x361E56C)
    assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0, 'Guard failed on stale 0x164A40 libmpr!'
    mu.mem_write(FAKE_MPR + 0xA0, struct.pack('<Q', 0x164A48))    # Stage 1 p_memsz (covers 0x45EE88)
    for stale_word in (0x94085CC6, 0x94085CC9):
        mu.mem_write(0x08F60010, bytes(8))  # clear cached mpr_og_flag ptr
        mu.mem_write(FAKE_MPR + 0xD2B7C, struct.pack('<I', stale_word))
        run64(0x361E568, REC, stop=0x361E56C)
        assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0, ('Guard failed on stale libmpr', hex(stale_word))
    mu.mem_write(FAKE_MPR + 0xD2B7C, struct.pack('<I', 0x94085CCF))
    for pal_val, rate_val, fmt_val, sel, comb_in, qual_in, exp_flag in (
        (0, 0, 6, 2, 5, 35, 1), (0, 0, 6, 2, 7, 22, 1),
        (1, 1, 6, 6, 5, 35, 2), (1, 1, 6, 6, 7, 22, 2),
        (0, 0, 6, 6, 5, 35, 2),  # Stage 2a: S35 4K 3:2 47.952p active in NTSC (og=2, ntsc=1)
        (0, 1, 6, 6, 5, 35, 0),  # rate mismatch in NTSC -> inactive
        (0, 0, 6, 7, 5, 35, 0),  # 3.2K 100p PAL-only here (96p isolated to feat/ntsc-96p)
        (0, 0, 8, 2, 5, 35, 0),  # format mismatch -> inactive
        (0, 0, 8, 3, 3, 14, 0),  # XAVC S 3.5K HD 50M 4:2:2 10bit pass-through
        (0, 0, 8, 3, 1, 14, 0),  # XAVC S 3.5K HD 50M 4:2:0 8bit pass-through
        (0, 0, 8, 3, 1,  8, 0),  # XAVC S 3.5K HD 25M 4:2:0 8bit pass-through
        (0, 0, 6, 1, 5, 35, 0), (0, 0, 6, 0, 5, 35, 0),
    ):
        mu.mem_write(0x08003548, struct.pack('<I', pal_val))
        mu.mem_write(0x07FEAF48, struct.pack('<I', rate_val))
        mu.mem_write(0x07FEAED0, struct.pack('<I', fmt_val))
        mu.mem_write(0x08F60008, struct.pack('<II', sel, sel))
        mu.mem_write(REC + 0x178, struct.pack('<II', comb_in, qual_in))
        mpr_rec_calls.clear()
        run64(0x361E568, REC, stop=0x361E56C)
        assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == exp_flag, (pal_val, fmt_val, sel, comb_in)
        assert mpr_rec_calls == [(comb_in, qual_in)], (fmt_val, sel, comb_in, qual_in, mpr_rec_calls)
        mu.mem_write(REC + 0x178, struct.pack('<II', comb_in, qual_in))
        mpr_rec_calls.clear()
        run64(0x361E65C, REC, stop=0x361E660)
        assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == exp_flag, ('65c', fmt_val, sel, comb_in)
        assert mpr_rec_calls == [(comb_in, qual_in)], ('65c', fmt_val, sel, comb_in, qual_in, mpr_rec_calls)
    # 4b-2) sel=7 (3.2K 100p, PAL): sets mpr_og_flag=3, forces FrameRate(+0x180)=8 (100p),
    #       VQuality(+0x17C)=22 (comb=5 4:2:0 200M) / 46 (comb=7 4:2:2 280M), and Proxy FrameRate(+0x1B0)=8 iff proxy_en!=0
    mu.mem_write(0x08003548, struct.pack('<I', 1))
    mu.mem_write(0x07FEAF48, struct.pack('<I', 1))
    mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
    mu.mem_write(0x08F60008, struct.pack('<II', 7, 7))
    for comb_in, qual_in, proxy_en, exp_qual, exp_pfr in (
        (5, 35, 0, 22, 1),
        (5, 35, 1, 22, 8),
        (7, 22, 0, 46, 1),
        (7, 22, 1, 46, 8),
    ):
        for hook_va in (0x361E568, 0x361E65C):
            mu.mem_write(REC, bytes(0x1C0))
            mu.mem_write(REC + 0x178, struct.pack('<III', comb_in, qual_in, 1))
            mu.mem_write(REC + 0x1A6, bytes([proxy_en]))
            mu.mem_write(REC + 0x1B0, struct.pack('<I', 1))
            mpr_rec_calls.clear()
            run64(hook_va, REC, stop=hook_va + 4)
            assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 3
            assert mpr_rec_calls == [(comb_in, exp_qual)]
            assert struct.unpack('<I', mu.mem_read(REC + 0x180, 4))[0] == 8
            assert struct.unpack('<I', mu.mem_read(REC + 0x1B0, 4))[0] == exp_pfr
    mu.mem_write(0x08003548, struct.pack('<I', 0))
    mu.mem_write(0x07FEAF48, struct.pack('<I', 0))
    cases.append('mpr_og_guard_and_native_xavc_s_hd_passthrough_verified')

    # 4d) ext_format_input (0x359F2CC), ext_format_wire (0x35F8DF8), ext_apsc_wire, ext_frame_size_wire, 4 S35 hooks
    REQ = 0x0900D500
    for std, exp_rate in ((0, 20), (1, 18)):
        mu.mem_write(0x08003548, struct.pack('<I', std))
        for rate_va in (0x7FEAF48, 0x7FEAF98):
            mu.mem_write(rate_va, struct.pack('<I', std))
        for sel, base_fmt, exp_tag in ((1, 6, 0xA6), (2, 6, 0xA7), (3, 8, 0xA8)):
            mu.mem_write(0x07FEAED0, struct.pack('<I', base_fmt))
            mu.mem_write(0x08F60008, struct.pack('<II', sel, sel))
            mu.mem_write(REQ, struct.pack('<8I', 99, 1, 1, 1, 0, 0, 0, 0))
            run64(0x359F2CC, REQ, stop=0x359F2D0)
            vals = struct.unpack('<8I', mu.mem_read(REQ, 32))
            assert vals == (99, 4, 2, exp_rate, 1, 0, 0x4C4C4655, 0), (std, sel, vals)
            # ext_format_wire at 0x35F8DF8 writes 0xA6/A7/A8 into [x29, #0x4B]
            FP = 0x0900E000
            mu.mem_write(FP, bytes(0x60))
            mu.reg_write(UC_ARM64_REG_X19, REQ)
            mu.reg_write(UC_ARM64_REG_X29, FP)
            run64(0x35F8DF8, stop=0x35F8DFC)
            assert mu.mem_read(FP + 0x4B, 1)[0] == exp_tag
    # Format mismatch (sel=3 while fmt=6) and photo mode (exp=0) MUST NOT overwrite req!
    mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
    mu.mem_write(0x08F60008, struct.pack('<II', 3, 3))
    mu.mem_write(REQ, struct.pack('<8I', 77, 1, 1, 1, 0, 0, 0, 0))
    run64(0x359F2CC, REQ, stop=0x359F2D0)
    assert struct.unpack('<8I', mu.mem_read(REQ, 32)) == (77, 1, 1, 1, 0, 0, 0, 0)
    mu.mem_write(0x08002E68, struct.pack('<I', 0))  # steady-state photo mode (selected cleared)
    mu.mem_write(0x08F60008, struct.pack('<II', 0, 2))
    mu.mem_write(REQ, struct.pack('<8I', 77, 1, 1, 1, 0, 0, 0, 0))
    run64(0x359F2CC, REQ, stop=0x359F2D0)
    assert struct.unpack('<8I', mu.mem_read(REQ, 32)) == (77, 1, 1, 1, 0, 0, 0, 0)
    mu.mem_write(0x08F60008, struct.pack('<II', 2, 2))
    # Movie mode S35 behavior:
    # - sel=1 (4K Full) / sel=3 (3.5K HD): OFF (2) & restricted (1)
    # - sel=2 (3.5K OG): UNLOCKED (restr=0, item restr 571/572/573 -> ext_not_restricted=0);
    #   s35_og_val (0=Off, 1=On, 2=Auto) toggles 0xA7 (0x5002 FF) <-> 0xA5 (0x0823 S35 1.50x)
    # - sel=6 (S35 4K 3:2, PAL): ON (0) & restricted (1)
    mu.mem_write(0x08002E68, struct.pack('<I', 5))  # movie mode
    mu.mem_write(0x08F60004, struct.pack('<I', 0))  # s35_og_val = 0 (Off)
    mu.mem_write(0x08F60008, struct.pack('<II', 1, 1))
    assert run64(0x1C7B2F4) == 2   # ext_s35_value -> OFF (2) for sel=1
    assert run64(0x1C7B214) == 1   # ext_s35_restr -> restricted (1) for sel=1
    run64(0x1CA21DC)               # ext_s35_set -> no-op return
    run64(0x1CD2FD8)               # ext_s35_action -> no-op return for sel=1
    # sel=2 (3.5K OG): unlocked S35 menu + wire tag 0xA7/0xA5 + custom-key toggle 0x1BA2D98
    for ridx in (571, 572, 573):
        assert run64(0x1C9F054, x0=ridx) == 0x1C9F058, ('s35_restr_sel1_passthrough', ridx)
    mu.mem_write(0x08F60008, struct.pack('<II', 2, 2))
    assert run64(0x1C7B214) == 0   # ext_s35_restr -> unlocked (0) for sel=2
    assert run64(0x1C7B2F4) == 2   # s35_og_val=0 -> OFF (2)
    for ridx in (571, 572, 573):
        cb_va = run64(0x1C9F054, x0=ridx)
        assert cb_va == ext['symbols']['ext_not_restricted'] and run64(cb_va) == 0, (ridx, hex(cb_va))
    # Photo mode (exp=0) even with sel=2 must fall through to native restriction for 571..573
    mu.mem_write(0x08002E68, struct.pack('<I', 0))
    for ridx in (571, 572, 573):
        assert run64(0x1C9F054, x0=ridx) == 0x1C9F058, ('s35_restr_photo_passthrough', ridx)
    mu.mem_write(0x08002E68, struct.pack('<I', 5))
    # Stub ext_save_sidecar/ext_enqueue_apsc/ext_enqueue_movie_format/ext_notify_prop to test ext_s35_action & toggle
    s35_stubs = (ext['symbols']['ext_save_sidecar'], 0x24F1014, 0x24EF9BC, 0x256C714)
    s35_saved = {va: bytes(mu.mem_read(va, 4)) for va in s35_stubs}
    for stub_va in s35_stubs:
        mu.mem_write(stub_va, struct.pack('<I', 0xD65F03C0))  # RET
    run64(0x1CD2FD8, x0=633)  # menu click On (633) -> s35_og_val=1
    assert struct.unpack('<I', mu.mem_read(0x08F60004, 4))[0] == 1
    assert run64(0x1C7B2F4) == 0   # ext_s35_value -> ON (0)
    mu.mem_write(REQ, struct.pack('<8I', 99, 4, 2, 20, 1, 0, 0x4C4C4655, 0))
    mu.mem_write(FP, bytes(0x60))
    mu.reg_write(UC_ARM64_REG_X19, REQ); mu.reg_write(UC_ARM64_REG_X29, FP)
    run64(0x35F8DF8, stop=0x35F8DFC)
    assert mu.mem_read(FP + 0x4B, 1)[0] == 0xA5  # 0x0823 S35 3.5K 3:2
    # Invalid menu item args (including 0 and 999) MUST be safe no-ops
    for bad_arg in (0, 632, 636, 999):
        run64(0x1CD2FD8, x0=bad_arg)
        assert struct.unpack('<I', mu.mem_read(0x08F60004, 4))[0] == 1, ('bad_s35_arg', bad_arg)
    run64(0x1CD2FD8, x0=634)  # menu click Auto (634) -> s35_og_val=2 (acts as FF)
    assert struct.unpack('<I', mu.mem_read(0x08F60004, 4))[0] == 2
    assert run64(0x1C7B2F4) == 1   # ext_s35_value -> AUTO (1)
    mu.mem_write(FP, bytes(0x60))
    mu.reg_write(UC_ARM64_REG_X19, REQ); mu.reg_write(UC_ARM64_REG_X29, FP)
    run64(0x35F8DF8, stop=0x35F8DFC)
    assert mu.mem_read(FP + 0x4B, 1)[0] == 0xA7  # Auto falls back to FF 0x5002
    run64(0x1CD2FD8, x0=635)  # menu click Off (635) -> s35_og_val=0
    assert struct.unpack('<I', mu.mem_read(0x08F60004, 4))[0] == 0
    assert run64(0x1C7B2F4) == 2   # ext_s35_value -> OFF (2)
    mu.mem_write(FP, bytes(0x60))
    mu.reg_write(UC_ARM64_REG_X19, REQ); mu.reg_write(UC_ARM64_REG_X29, FP)
    run64(0x35F8DF8, stop=0x35F8DFC)
    assert mu.mem_read(FP + 0x4B, 1)[0] == 0xA7
    # Custom-key toggle at 0x1BA2D98: Off(0) -> On(1) -> Off(0), branching to 0x1BA2E48
    run64(0x1BA2D98, stop=0x1BA2E48)
    assert struct.unpack('<I', mu.mem_read(0x08F60004, 4))[0] == 1
    run64(0x1BA2D98, stop=0x1BA2E48)
    assert struct.unpack('<I', mu.mem_read(0x08F60004, 4))[0] == 0
    # Custom-key toggle in non-sel=2 extended mode (sel=1) branches cleanly to 0x1BA2DF0
    mu.mem_write(0x08F60008, struct.pack('<II', 1, 1))
    run64(0x1BA2D98, stop=0x1BA2DF0)
    assert struct.unpack('<I', mu.mem_read(0x08F60004, 4))[0] == 0
    # Custom-key toggle native fallthrough (Still / Direct-Rec / S&Q / native sel=0) -> 0x1BA2D9C with x0==x19
    for sw_v, dr_v, exp_v, sel_v in ((0, 1, 5, 2), (1, 0, 5, 2), (1, 1, 12, 2), (1, 1, 5, 0)):
        mu.mem_write(0x08002328, struct.pack('<I', sw_v))
        mu.mem_write(0x07FE28D8, struct.pack('<I', dr_v))
        mu.mem_write(0x08002E68, struct.pack('<I', exp_v))
        mu.mem_write(0x08F60008, struct.pack('<II', sel_v, sel_v))
        mu.reg_write(UC_ARM64_REG_X19, 0xCAFEBABE12340000)
        run64(0x1BA2D98, stop=0x1BA2D9C)
        assert mu.reg_read(UC_ARM64_REG_X0) == 0xCAFEBABE12340000, (sw_v, dr_v, exp_v, sel_v)
    mu.mem_write(0x08002328, struct.pack('<I', 1))
    mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
    mu.mem_write(0x08002E68, struct.pack('<I', 5))
    # Restore stubs
    for stub_va, orig_b in s35_saved.items():
        mu.mem_write(stub_va, orig_b)
    # sel=6 (S35 4K 3:2, PAL): menu displays ON (0) & stays restricted, while wire still sends Full Frame to CP
    mu.mem_write(0x08003548, struct.pack('<I', 1))  # PAL
    mu.mem_write(0x07FEAF48, struct.pack('<I', 1))  # 50p
    mu.mem_write(0x08F60008, struct.pack('<II', 6, 6))
    assert run64(0x1C7B2F4) == 0   # ext_s35_value -> ON (0) for sel=6
    assert run64(0x1C7B214) == 1   # ext_s35_restr -> restricted (1)
    assert run64(0x35E5474, x0=1, stop=0x35E5478) == 2  # wire still forces FF for CP 0xAB -> 0x0822
    mu.mem_write(0x08003548, struct.pack('<I', 0))  # restore NTSC
    mu.mem_write(0x07FEAF48, struct.pack('<I', 0))  # restore 60p
    mu.mem_write(0x08F60008, struct.pack('<II', 2, 2))
    # ext_apsc_wire (0x35E5474) forces w0=2; ext_frame_size_wire (0x35F2DE0) forces w0=0 while preserving w1/w2
    assert run64(0x35E5474, x0=1, stop=0x35E5478) == 2
    mu.mem_write(REQ + 8, struct.pack('<I', 1))
    assert run64(0x35F2DE0, x0=REQ, x1=0xAAA, x2=0xBBB, stop=0x35F2DE4) == 0
    assert mu.reg_read(UC_ARM64_REG_W1) == 0xAAA and mu.reg_read(UC_ARM64_REG_W2) == 0xBBB

    # 4d-2) Direct Rec / Still->Movie transition regression:
    # Entering Still mode clears ext_state.selected=0 while keeping preference=1/2/3.
    # On pressing REC, enter_rec_movie_mode_proc sends 0x4063 (0x35E5474 ext_apsc_wire)
    # BEFORE 0x4000 (0x359F2CC ext_format_input). Both wire hooks MUST lazily restore
    # selected and force Full Frame immediately so CP never receives 0x40A2=2 (APS-C).
    mu.mem_write(0x08003548, struct.pack('<I', 0))  # NTSC
    for rate_va in (0x7FEAF48, 0x7FEAF98):
        mu.mem_write(rate_va, struct.pack('<I', 0))  # 60p
    for pref, base_fmt, exp_og in ((1, 6, 0), (2, 6, 1), (3, 8, 0)):
        # A) ext_apsc_wire (0x35E5474) fires first with selected=0, ready=1, movie exp=5
        mu.mem_write(0x08002E68, struct.pack('<I', 5))
        mu.mem_write(0x07FEAED0, struct.pack('<I', base_fmt))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, pref))
        mu.mem_write(FAKE_MPR + 0x45EE80, struct.pack('<I', 0))
        assert run64(0x35E5474, x0=1, x1=1, x2=0xCCC, stop=0x35E5478) == 2, ('direct_rec_apsc', pref)
        assert mu.reg_read(UC_ARM64_REG_W1) == 1 and mu.reg_read(UC_ARM64_REG_W2) == 0xCCC
        assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (pref, pref)
        assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == exp_og
        # B) ext_frame_size_wire (0x35F2DE0) also restores lazily if reached with selected=0
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, pref))
        mu.mem_write(FAKE_MPR + 0x45EE80, struct.pack('<I', 0))
        mu.mem_write(REQ + 8, struct.pack('<I', 1))
        assert run64(0x35F2DE0, x0=REQ, x1=0xDDD, x2=0xEEE, stop=0x35F2DE4) == 0, ('direct_rec_fs', pref)
        assert mu.reg_read(UC_ARM64_REG_W1) == 0xDDD and mu.reg_read(UC_ARM64_REG_W2) == 0xEEE
        assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (pref, pref)
        assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == exp_og
    # Negative guards: ready==2 (ext_confirm transition), Still mode (exp=0), Photo dial / Direct Rec,
    # format/rate mismatch MUST NOT restore or override
    for ready_v, exp_v, fmt_v, rate_v, pref_v, sw_v, dr_v in (
        (2, 5, 6, 0, 1, 1, 1),  # ext_confirm in-flight
        (1, 0, 6, 0, 1, 1, 1),  # Still exposure mode
        (1, 5, 6, 0, 2, 0, 0),  # Photo Direct Rec (switch=Still, direct_rec=ON, exp=Movie!)
        (1, 5, 6, 0, 1, 0, 1),  # Photo dial (switch=Still)
        (1, 5, 6, 0, 2, 1, 0),  # Direct Rec active (direct_rec=ON)
        (1, 5, 6, 0, 3, 1, 1),  # format mismatch (pref=3 expects fmt=8)
        (1, 5, 6, 4, 1, 1, 1),  # rate mismatch (24p != 60p)
    ):
        mu.mem_write(0x08002328, struct.pack('<I', sw_v))
        mu.mem_write(0x07FE28D8, struct.pack('<I', dr_v))
        mu.mem_write(0x08002E68, struct.pack('<I', exp_v))
        mu.mem_write(0x07FEAED0, struct.pack('<I', fmt_v))
        mu.mem_write(0x07FEAF48, struct.pack('<I', rate_v))
        mu.mem_write(0x08F60000, struct.pack('<4I', ready_v, 0, 0, pref_v))
        mu.mem_write(FAKE_MPR + 0x45EE80, struct.pack('<I', 0))
        assert run64(0x35E5474, x0=1, x1=1, stop=0x35E5478) == 1, ('neg_apsc', ready_v, exp_v, fmt_v, rate_v, pref_v)
        assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (0, pref_v)
        mu.mem_write(REQ + 8, struct.pack('<I', 1))
        assert run64(0x35F2DE0, x0=REQ, stop=0x35F2DE4) == 1, ('neg_fs', ready_v, exp_v, fmt_v, rate_v, pref_v)
        assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (0, pref_v)
        if sw_v == 0 or dr_v == 0:
            # Photo Direct Rec MUST fall back cleanly to stock File Format (0x4000 untouched, MPR OG=0, pref preserved)
            mu.mem_write(REQ, struct.pack('<8I', 55, 1, 1, 1, 0, 0, 0, 0))
            run64(0x359F2CC, REQ, stop=0x359F2D0)
            assert struct.unpack('<8I', mu.mem_read(REQ, 32)) == (55, 1, 1, 1, 0, 0, 0, 0)
            run64(0x361E568, REC, stop=0x361E56C)
            assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (0, pref_v)
            assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0
    mu.mem_write(0x08002328, struct.pack('<I', 1))
    mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
    mu.mem_write(0x07FEAF48, struct.pack('<I', 0))

    # 4d-3) Movie->Still transition (Direct Rec stop / dial back to Still) regression:
    # enter_rec_still_mode_proc sends 0x4000 (sub_34689B8 -> 0x359F2CC) BEFORE 0x3003/0x3012
    # while CP is still in Movie LV (kind=7, 0x5002) and ext_state.selected is still 1/2/3.
    # Dropping the 0xA6/A7/A8 tag here kicks CP out of 0x5002 into 0x0B20 (16:9) before Still LV,
    # visibly flashing 3.5K OG 3:2 -> 16:9 + black bars -> Still 3:2.
    for sel, base_fmt, exp_tag in ((1, 6, 0xA6), (2, 6, 0xA7), (3, 8, 0xA8)):
        mu.mem_write(0x08002E68, struct.pack('<I', 0))  # Still exposure mode already active
        mu.mem_write(0x07FEAED0, struct.pack('<I', base_fmt))
        mu.mem_write(0x08003548, struct.pack('<I', 0))  # NTSC
        for rate_va in (0x7FEAF48, 0x7FEAF98):
            mu.mem_write(rate_va, struct.pack('<I', 0))  # 60p
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
        mu.mem_write(FAKE_MPR + 0x45EE80, struct.pack('<I', 1 if sel == 2 else 0))
        # A) Pre-0x3003 0x4000 MUST preserve the active profile tag while selected != 0
        mu.mem_write(REQ, struct.pack('<8I', 99, 1, 1, 1, 0, 0, 0, 0))
        run64(0x359F2CC, REQ, stop=0x359F2D0)
        vals = struct.unpack('<8I', mu.mem_read(REQ, 32))
        assert vals == (99, 4, 2, 20, 1, 0, 0x4C4C4655, 0), ('movie_to_still_4000', sel, vals)
        FP = 0x0900E000
        mu.mem_write(FP, bytes(0x60))
        mu.reg_write(UC_ARM64_REG_X19, REQ)
        mu.reg_write(UC_ARM64_REG_X29, FP)
        run64(0x35F8DF8, stop=0x35F8DFC)
        assert mu.mem_read(FP + 0x4B, 1)[0] == exp_tag, ('movie_to_still_tag', sel)
        # Still APSC wire must still pass through untouched
        assert run64(0x35E5474, x0=1, x1=0, stop=0x35E5478) == 1, ('movie_to_still_apsc', sel)
        # B) Post-0x3012 SetMovieRecParam clears selected=0 & libmpr OG flag without redundant Still resync
        resync_calls.clear()
        mpr_rec_calls.clear()
        mu.mem_write(REC + 0x178, struct.pack('<II', 5, 35))
        run64(0x361E568, REC, stop=0x361E56C)
        assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (0, sel), ('still_clear_sel', sel)
        assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0
        assert resync_calls == [], ('still_no_redundant_resync', sel, resync_calls)
        # C) Steady-state Still mode (selected=0, preference=sel) MUST NOT tag 0x4000
        mu.mem_write(REQ, struct.pack('<8I', 88, 1, 1, 1, 0, 0, 0, 0))
        run64(0x359F2CC, REQ, stop=0x359F2D0)
        assert struct.unpack('<8I', mu.mem_read(REQ, 32)) == (88, 1, 1, 1, 0, 0, 0, 0), ('steady_still_4000', sel)
    # Negative guards during Still transition (ready==2, format mismatch, rate mismatch) MUST NOT tag 0x4000
    for ready_v, fmt_v, rate_v, sel_v in (
        (2, 6, 0, 2),  # ext_confirm in-flight
        (1, 6, 0, 3),  # format mismatch
        (1, 6, 4, 2),  # rate mismatch (24p != 60p)
    ):
        mu.mem_write(0x08002E68, struct.pack('<I', 0))
        mu.mem_write(0x07FEAED0, struct.pack('<I', fmt_v))
        mu.mem_write(0x07FEAF48, struct.pack('<I', rate_v))
        mu.mem_write(0x08F60000, struct.pack('<4I', ready_v, 0, sel_v, sel_v))
        mu.mem_write(REQ, struct.pack('<8I', 66, 1, 1, 1, 0, 0, 0, 0))
        run64(0x359F2CC, REQ, stop=0x359F2D0)
        assert struct.unpack('<8I', mu.mem_read(REQ, 32)) == (66, 1, 1, 1, 0, 0, 0, 0), (
            'neg_still_4000', ready_v, fmt_v, rate_v, sel_v
        )
    # Movie-mode SetMovieRecParam still triggers ext_resync_cp(1U) when selected transitions 0 -> pref
    mu.mem_write(0x08002E68, struct.pack('<I', 5))
    mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
    mu.mem_write(0x07FEAF48, struct.pack('<I', 0))
    mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 2))
    resync_calls.clear()
    run64(0x361E568, REC, stop=0x361E56C)
    assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (2, 2)
    assert resync_calls == [0x24F1014, 0x24EF9BC], ('movie_resync_still_fires', resync_calls)
    # 4d-4) Exiting Extended Format via stock File Format confirm (0x1CD2F40 -> ext_file_format_confirm):
    # Cross-format exit (e.g. XAVC HS 3.5K>4K FF fmt=6 -> XAVC S 4K 50p fmt=7 or S-I 4K fmt=9) MUST
    # still enqueue 0x71 (SetAPSCMode 0x40A2) so CP restores B+0x254 (0x0821 S35 1.5x crop) instead of
    # falling back to 0x0B20 with GetInfo.cpp:1891, without duplicating 0xF3.
    # Same-format exit (6->6) or rejected request (format stays 6) MUST enqueue both 0x71 and 0xF3.
    # Native-to-native (was_ext==0) MUST NOT emit extra resync.
    ff_state = {'reject': False, 'old_sel': 0, 'expect_pre': None, 'post_s35': None}
    def _ff_confirm_hook(uc, addr, sz, _):
        if addr == 0x1C34968:  # ext_native_format
            uc.reg_write(UC_ARM64_REG_X0, struct.unpack('<I', uc.mem_read(0x07FEAED0, 4))[0])
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x26D43FC:  # ext_request(svc, fmt)
            # When exiting extended mode into S35 4K 50p/60p, 0x71 MUST already be enqueued BEFORE ext_request;
            # when exiting into HD (fmt 8/10) or 4K 24p/25p/30p, pre-0x71 MUST be skipped even when Sony's HAITA
            # held 0x7FEC918 == 0 during fmt==6 50p/60p (live-captured 20261228_152702).
            if ff_state['expect_pre'] is None:
                if ff_state['old_sel']:
                    assert resync_calls == [0x24F1014], (ff_state, resync_calls)
            else:
                exp_pre = [0x24F1014] if ff_state['expect_pre'] else []
                assert resync_calls == exp_pre, (ff_state, resync_calls)
            if not ff_state['reject']:
                uc.mem_write(0x07FEAED0, struct.pack('<I', uc.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF))
                if ff_state['post_s35'] is not None:
                    uc.mem_write(0x07FEC918, struct.pack('<I', ff_state['post_s35']))
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == syms['ext_save_sidecar']:
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
    ff_h = mu.hook_add(UC_HOOK_CODE, _ff_confirm_hook)
    try:
        mu.mem_write(0x07FEAF48, struct.pack('<I', 1))  # HS 4K 50p
        mu.mem_write(0x07FEAF70, struct.pack('<I', 1))  # S 4K 50p
        mu.mem_write(0x07FEAFC0, struct.pack('<I', 1))  # S-I 4K 50p
        mu.mem_write(0x07FEC918, struct.pack('<I', 0))  # HAITA forces 0x7FEC918=0 in fmt=6 50p
        for old_sel, old_fmt, target_fmt, reject_req, exp_resync in (
            (1, 6, 7, False, [0x24F1014]),             # 3.5K>4K FF -> XAVC S 4K 50p (repro case)
            (1, 6, 9, False, [0x24F1014]),             # 3.5K>4K FF -> XAVC S-I 4K 50p
            (2, 6, 7, False, [0x24F1014]),             # 3.5K OG -> XAVC S 4K 50p
            (1, 6, 6, False, [0x24F1014, 0x24EF9BC]),  # 3.5K>4K FF -> stock XAVC HS 4K 50p
            (1, 6, 7, True,  [0x24F1014, 0x24EF9BC]),  # rejected cross-format exit (stays 6)
            (0, 6, 7, False, []),                      # native -> native (no extra resync)
        ):
            ff_state['reject'] = reject_req
            ff_state['old_sel'] = old_sel
            ff_state['expect_pre'] = None
            ff_state['post_s35'] = None
            mu.mem_write(0x08002E68, struct.pack('<I', 7))
            mu.mem_write(0x08003548, struct.pack('<I', 1))  # PAL
            mu.mem_write(0x07FEAED0, struct.pack('<I', old_fmt))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, old_sel, old_sel))
            mu.mem_write(FAKE_MPR + 0x45EE80, struct.pack('<I', 1 if old_sel == 2 else 0))
            resync_calls.clear()
            run64(0x1CD2F40, x0=0x0900E200, x1=target_fmt, stop=0x1CD2F44)
            assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (0, 0), (old_sel, old_fmt, target_fmt)
            assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0
            assert resync_calls == exp_resync, (old_sel, old_fmt, target_fmt, reject_req, resync_calls)
        # 4d-4b) FOV-jump regression matrix (models real HAITA 0x7FEC918: 0 in fmt=6 50p -> restored to
        # user s35_post inside ext_request): exiting fmt=6 -> HD (fmt=8/10) or 4K 24p/25p/30p (rate>1)
        # MUST NOT emit pre-0x71 even though pre_s35==0; user Super35=ON (post_s35==0) emits post-0x71.
        for old_sel, old_fmt, target_fmt, pre_s35, post_s35, rates, reject_req, expect_pre, exp_resync in (
            (7, 6, 8,  0, 1, (1, 3, 1), False, False, []),                     # EXACT live repro (20261228_152702): 3.2K 100p -> XAVC S HD 50p (HAITA 0->1)
            (7, 6, 10, 0, 1, (1, 1, 1), False, False, []),                     # 3.2K 100p -> XAVC S-I HD 50p (HAITA 0->1)
            (1, 6, 8,  0, 1, (1, 1, 1), False, False, []),                     # 3.5K>4K FF -> XAVC S HD 50p (HAITA 0->1)
            (2, 6, 10, 0, 2, (1, 1, 1), False, False, []),                     # 3.5K OG -> XAVC S-I HD 50p (user OFF, HAITA 0->2)
            (7, 6, 7,  0, 1, (1, 3, 1), False, False, []),                     # 3.2K 100p -> XAVC S 4K 25p (scenario 3d, HAITA 0->1)
            (7, 6, 7,  0, 1, (1, 4, 1), False, False, []),                     # 3.2K 100p -> XAVC S 4K 24p (HAITA 0->1)
            (1, 6, 7,  0, 1, (0, 2, 0), False, False, []),                     # 3.5K>4K FF -> XAVC S 4K 30p NTSC (HAITA 0->1)
            (7, 6, 9,  0, 1, (1, 1, 3), False, False, []),                     # 3.2K 100p -> XAVC S-I 4K 25p (HAITA 0->1)
            (7, 6, 7,  0, 0, (1, 1, 3), False, True,  [0x24F1014]),            # 3.2K 100p -> XAVC S 4K 50p (pre-0x71)
            (1, 6, 7,  0, 0, (0, 0, 2), False, True,  [0x24F1014]),            # 3.5K>4K FF -> XAVC S 4K 60p NTSC (pre-0x71)
            (7, 6, 9,  0, 0, (1, 3, 1), False, True,  [0x24F1014]),            # 3.2K 100p -> XAVC S-I 4K 50p (pre-0x71)
            (7, 6, 8,  0, 1, (1, 1, 1), True,  False, [0x24F1014, 0x24EF9BC]), # rejected HD exit -> post-request resync
            (7, 6, 8,  0, 0, (1, 1, 1), False, False, [0x24F1014]),            # user Super35=ON (stays 0 after ext_request) -> post-0x71 restores S35
            (3, 8, 7,  1, 0, (1, 1, 1), False, False, [0x24F1014]),            # 3.5K>HD -> S 4K 50p (HAITA 1->0): post-0x71 safe, no stale pre-0x71
            (3, 8, 10, 1, 1, (1, 1, 1), False, False, []),                     # 3.5K>HD -> S-I HD (AUTO): no resync needed
            (3, 8, 10, 0, 0, (1, 1, 1), False, False, [0x24F1014]),            # 3.5K>HD -> S-I HD (user ON): post-0x71 restores S35
            (3, 8, 8,  1, 1, (1, 1, 1), False, False, [0x24F1014, 0x24EF9BC]), # 3.5K>HD -> stock XAVC S HD resyncs
        ):
            ff_state['reject'] = reject_req
            ff_state['old_sel'] = old_sel
            ff_state['expect_pre'] = expect_pre
            ff_state['post_s35'] = post_s35
            hs_r, s4k_r, si4k_r = rates
            mu.mem_write(0x08002E68, struct.pack('<I', 7))
            mu.mem_write(0x08003548, struct.pack('<I', 1 if hs_r == 1 else 0))
            mu.mem_write(0x07FEAED0, struct.pack('<I', old_fmt))
            mu.mem_write(0x07FEAF48, struct.pack('<I', hs_r))
            mu.mem_write(0x07FEAF70, struct.pack('<I', s4k_r))
            mu.mem_write(0x07FEAFC0, struct.pack('<I', si4k_r))
            mu.mem_write(0x07FEC918, struct.pack('<I', pre_s35))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, old_sel, old_sel))
            mu.mem_write(FAKE_MPR + 0x45EE80, struct.pack('<I', 1 if old_sel == 2 else 0))
            resync_calls.clear()
            notify_prop_calls.clear()
            run64(0x1CD2F40, x0=0x0900E200, x1=target_fmt, stop=0x1CD2F44)
            assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (0, 0), (old_sel, old_fmt, target_fmt)
            assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0
            assert resync_calls == exp_resync, (old_sel, old_fmt, target_fmt, pre_s35, post_s35, rates, reject_req, resync_calls)
            exp_notified = [1327, 1335] if old_sel >= 4 else []
            assert notify_prop_calls == exp_notified, (old_sel, notify_prop_calls)
        # NTSC 47.952p (sel=4..6) exit to stock 60p must notify 1327/1335 so Main1/HUD refreshes 48p -> 60p
        for old_sel, old_fmt in ((4, 6), (5, 8), (6, 6)):
            ff_state['reject'] = False
            ff_state['old_sel'] = old_sel
            ff_state['expect_pre'] = (old_fmt == 6)
            ff_state['post_s35'] = 1
            mu.mem_write(0x08002E68, struct.pack('<I', 7))
            mu.mem_write(0x08003548, struct.pack('<I', 0))  # NTSC
            mu.mem_write(0x07FEAED0, struct.pack('<I', old_fmt))
            mu.mem_write(0x07FEAF48, struct.pack('<I', 0))  # HS 4K 60p
            mu.mem_write(0x07FEAF98, struct.pack('<I', 0))  # S HD 60p
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, old_sel, old_sel))
            resync_calls.clear()
            notify_prop_calls.clear()
            run64(0x1CD2F40, x0=0x0900E200, x1=old_fmt, stop=0x1CD2F44)
            assert notify_prop_calls == [1327, 1335], (old_sel, notify_prop_calls)
    finally:
        mu.hook_del(ff_h)
    # 4d-5) Direct-target ext_confirm in-flight guards (ready==2 & selected!=0):
    # - ext_format_interlock (0x2649B78) preserves selected/preference during ready==2, still clears when ready==1
    # - ext_apsc_wire / ext_frame_size_wire force FF during cross-fmt ready==2 with selected!=0
    # - ext_before_set_movie_rec_param applies 3.2K 100p overrides during ready==2 without emitting extra resync
    PROP_OBJ = 0x0900E300
    mu.mem_write(PROP_OBJ, bytes(32))
    mu.mem_write(PROP_OBJ + 16, struct.pack('<I', 1324))
    mu.mem_write(0x08F60000, struct.pack('<4I', 2, 0, 5, 5))
    mu.reg_write(UC_ARM64_REG_X19, PROP_OBJ)
    mu.reg_write(UC_ARM64_REG_X20, 6)  # format != base_fmt(5)==8 while ready==2 -> preserved
    run64(0x2649B78, x0=0x07FEAED0, stop=0x2649B7C)
    assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (5, 5)
    mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 5, 5))
    mu.reg_write(UC_ARM64_REG_X19, PROP_OBJ)
    mu.reg_write(UC_ARM64_REG_X20, 6)  # format != base_fmt(5)==8 while ready==1 -> cleared
    run64(0x2649B78, x0=0x07FEAED0, stop=0x2649B7C)
    assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (0, 0)
    # Cross-fmt ready==2 & selected!=0 forces FF in APS-C / frame_size wire
    mu.mem_write(0x08002E68, struct.pack('<I', 7))
    mu.mem_write(0x08003548, struct.pack('<I', 1))
    mu.mem_write(0x07FEAED0, struct.pack('<I', 9))  # still on old_fmt=9 before ext_request writes 6
    mu.mem_write(0x07FEAF48, struct.pack('<I', 1))
    mu.mem_write(0x08F60000, struct.pack('<4I', 2, 0, 4, 4))
    assert run64(0x35E5474, x0=1, x1=1, stop=0x35E5478) == 2
    mu.mem_write(REQ + 8, struct.pack('<I', 1))
    assert run64(0x35F2DE0, x0=REQ, stop=0x35F2DE4) == 0
    # ready==2 & selected==7 on SetMovieRecParam applies 100p/280M overrides without extra resync
    mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
    mu.mem_write(0x08F60000, struct.pack('<4I', 2, 0, 7, 7))
    mu.mem_write(REC + 0x178, struct.pack('<III', 7, 35, 1))
    resync_calls.clear()
    run64(0x361E568, REC, stop=0x361E56C)
    assert struct.unpack('<III', mu.mem_read(REC + 0x178, 12)) == (7, 46, 8)
    assert resync_calls == [], resync_calls
    # P1-13: leaving 3.2K 100p (pcie_gen2==1) drops to Gen1 for Movie fmt=6/7/9,
    # leaves fmt=8 (auto-dropped by UPM DFS) and Photo (!movie, native Gen3) untouched!
    for sw_m, exp_m, fmt_m, want_gens in (
        (1, 7, 6, [1]),  # Movie XAVC HS 4K -> drop Gen1
        (1, 7, 7, [1]),  # Movie XAVC S 4K -> drop Gen1 (live-verified stuck at Gen2)
        (1, 7, 9, [1]),  # Movie XAVC S-I 4K -> drop Gen1 (live-verified stuck at Gen2)
        (1, 7, 8, []),   # Movie XAVC S HD -> UPM DFS auto-drops to Gen1
        (0, 0, 6, []),   # Photo dial -> NEVER send Gen1 (native Gen3!)
    ):
        mu.mem_write(0x08002328, struct.pack('<I', sw_m))
        mu.mem_write(0x08002E68, struct.pack('<I', exp_m))
        mu.mem_write(0x07FEAED0, struct.pack('<I', fmt_m))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 0))
        mu.mem_write(0x08F60000 + 0x8D8, struct.pack('<I', 1))  # ext_state.pcie_gen2 = 1
        pcie_gens.clear()
        run64(0x361E568, REC, stop=0x361E56C)
        assert pcie_gens == want_gens, (sw_m, exp_m, fmt_m, pcie_gens, want_gens)
        assert struct.unpack('<I', mu.mem_read(0x08F60000 + 0x8D8, 4))[0] == 0
    mu.mem_write(0x08002328, struct.pack('<I', 1))
    mu.mem_write(0x08002E68, struct.pack('<I', 7))
    mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 0))
    cases.append('zero_8k_format6_wire_and_s35_lock_verified')

    # 4e) VDT Proxy output pin hook (0x35BD250 -> ext_vdt_proxy_pin_fmt)
    VDT_ARG, VDT_FP = 0x0900E400, 0x0900E800
    for pal_val, rate_val, exp_mode, fmt_val, sel, proxy_idx, exp_w, exp_h in (
        (0, 0, 5, 6, 2, 0, 1728, 1152),  # 3.5K OG + HEVC Proxy -> 1728x1152
        (0, 0, 5, 6, 2, 1, 1152, 768),   # 3.5K OG + AVC Proxy  -> 1152x768
        (1, 1, 5, 6, 6, 0, 1728, 1152),  # S35 4K OG (PAL) + HEVC Proxy -> 1728x1152
        (1, 1, 5, 6, 6, 1, 1152, 768),   # S35 4K OG (PAL) + AVC Proxy  -> 1152x768
        (1, 1, 5, 6, 7, 0, 1920, 1080),  # 3.2K 100p (PAL, 16:9) + HEVC Proxy -> native 1920x1080
        (1, 1, 5, 6, 7, 1, 1280, 720),   # 3.2K 100p (PAL, 16:9) + AVC Proxy  -> native 1280x720
        (0, 0, 5, 6, 6, 0, 1728, 1152),  # Stage 2a: S35 4K 3:2 48p (NTSC) + HEVC Proxy -> 1728x1152
        (0, 0, 5, 6, 6, 1, 1152, 768),   # Stage 2a: S35 4K 3:2 48p (NTSC) + AVC Proxy  -> 1152x768
        (0, 0, 5, 6, 1, 0, 1920, 1080),  # 4K Full + HEVC Proxy -> stock 1920x1080
        (0, 0, 5, 6, 1, 1, 1280, 720),   # 4K Full + AVC Proxy  -> stock 1280x720
        (0, 0, 5, 8, 3, 0, 1920, 1080),  # 3.5K HD + HEVC Proxy -> stock 1920x1080
        (0, 0, 5, 6, 0, 0, 1920, 1080),  # Stock 4K + HEVC Proxy -> stock 1920x1080
        (0, 0, 0, 6, 2, 0, 1920, 1080),  # Photo mode -> stock 1920x1080
    ):
        mu.mem_write(0x08003548, struct.pack('<I', pal_val))
        mu.mem_write(0x07FEAF48, struct.pack('<I', rate_val))
        mu.mem_write(0x08002E68, struct.pack('<I', exp_mode))
        mu.mem_write(0x07FEAED0, struct.pack('<I', fmt_val))
        mu.mem_write(0x08F60008, struct.pack('<II', sel, sel))
        mu.mem_write(VDT_ARG, bytes(0x20))
        mu.mem_write(VDT_ARG + 0x10, struct.pack('<I', proxy_idx))
        mu.mem_write(VDT_FP, bytes(0x80))
        mu.reg_write(UC_ARM64_REG_X19, VDT_ARG)
        mu.reg_write(UC_ARM64_REG_X29, VDT_FP)
        run64(0x35BD250, stop=0x35BD1F8)
        assert struct.unpack('<2H', mu.mem_read(VDT_FP + 0x60, 4)) == (exp_w, exp_h), (pal_val, exp_mode, fmt_val, sel, proxy_idx)
    mu.mem_write(0x08003548, struct.pack('<I', 0))
    mu.mem_write(0x07FEAF48, struct.pack('<I', 0))
    # 4e-2) VDT frame rate hook (0x35BD1F8 -> ext_vdt_rate_hook): forces w0=21 (100p) for
    #       REC_MAIN (0x101) & PROXY (0x303) when sel==7 (PAL), else native [x19,#0xc]
    for pal_val, rate_val, exp_mode, fmt_val, sel, pin_id, native_rate, exp_w0 in (
        (1, 1, 5, 6, 7, 0x101, 18, 21),  # 3.2K 100p REC_MAIN -> 21 (100p)
        (1, 1, 5, 6, 7, 0x303, 18, 21),  # 3.2K 100p PROXY    -> 21 (100p)
        (1, 1, 5, 6, 7, 0x202, 18, 18),  # 3.2K 100p HDMI     -> native 18 (50p)
        (1, 1, 5, 6, 7, 0x404, 18, 18),  # 3.2K 100p other    -> native 18
        (0, 0, 5, 6, 7, 0x101, 20, 20),  # NTSC sel=7 inactive (96p isolated to feat/ntsc-96p) -> native 20
        (0, 0, 5, 6, 6, 0x101, 20, 18),  # Stage 2a: 4K 3:2 48p (NTSC) REC_MAIN -> 18 (50p shell)
        (1, 1, 5, 6, 6, 0x101, 18, 18),  # sel=6 PAL -> native 18
        (1, 1, 0, 6, 7, 0x101, 18, 18),  # Photo -> native 18
    ):
        mu.mem_write(0x08003548, struct.pack('<I', pal_val))
        mu.mem_write(0x07FEAF48, struct.pack('<I', rate_val))
        mu.mem_write(0x08002E68, struct.pack('<I', exp_mode))
        mu.mem_write(0x07FEAED0, struct.pack('<I', fmt_val))
        mu.mem_write(0x08F60008, struct.pack('<II', sel, sel))
        mu.mem_write(VDT_ARG, bytes(0x20))
        mu.mem_write(VDT_ARG + 0x0C, struct.pack('<I', native_rate))
        mu.mem_write(VDT_FP, bytes(0x80))
        mu.mem_write(VDT_FP + 0x58, struct.pack('<I', pin_id))
        mu.reg_write(UC_ARM64_REG_X19, VDT_ARG)
        mu.reg_write(UC_ARM64_REG_X29, VDT_FP)
        got_w0 = run64(0x35BD1F8, stop=0x35BD1FC)
        assert got_w0 == exp_w0, (pal_val, sel, hex(pin_id), got_w0, exp_w0)
    # Lazy-restore case: selected==0, preference==7 (WBI / early wake) -> restores sel=7 and returns 21
    mu.mem_write(0x08003548, struct.pack('<I', 1))
    mu.mem_write(0x07FEAF48, struct.pack('<I', 1))
    mu.mem_write(0x08002E68, struct.pack('<I', 5))
    mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
    mu.mem_write(0x08F60008, struct.pack('<II', 0, 7))
    mu.mem_write(VDT_ARG + 0x0C, struct.pack('<I', 18))
    mu.mem_write(VDT_FP + 0x58, struct.pack('<I', 0x101))
    mu.reg_write(UC_ARM64_REG_X19, VDT_ARG)
    mu.reg_write(UC_ARM64_REG_X29, VDT_FP)
    assert run64(0x35BD1F8, stop=0x35BD1FC) == 21
    assert struct.unpack('<I', mu.mem_read(0x08F60008, 4))[0] == 7
    mu.mem_write(0x08003548, struct.pack('<I', 0))
    mu.mem_write(0x07FEAF48, struct.pack('<I', 0))
    cases.append('vdt_proxy_pin_format_32_and_rate_100p_hooks_verified')

    # 4f) 5.8K profiles (K58_MENU): XAVC HS 5.8K->4K 1.2x (sel=4, format=6, 0xA9) & XAVC S 5.8K->HD 1.2x (sel=5, format=8, 0xAA)
    if ext.get('hs58k'):
        # Menu strings (0x18C4C38 -> ext_set_string)
        set_text_calls.clear(); set_id_calls.clear()
        run64(0x18C4C38, 0, 0x0200FFF2, stop=0x18C4C3C)
        run64(0x18C4C38, 0, 0x0200FFF4, stop=0x18C4C3C)
        run64(0x18C4C38, 0, 0x0200FFF5, stop=0x18C4C3C)
        run64(0x18C4C38, 0, 0x0200FFF6, stop=0x18C4C3C)
        assert set_text_calls == [
            'XAVC HS 3.5K>4K FF', 'XAVC S 3.5K>HD FF',
            'XAVC HS 5.8K>4K 1.2x', 'XAVC S 5.8K>HD 1.2x',
        ], set_text_calls
        assert set_id_calls == []

        # Restriction callbacks: 4232 (5.8K->4K, format=6) and 4233 (5.8K->HD, format=8)
        cb_4k = run64(0x1C9F054, 4232)
        cb_hd = run64(0x1C9F054, 4233)
        assert cb_4k == syms['ext_58k_hs_restr'] and cb_hd == syms['ext_58k_hd_restr']
        # NTSC (0) -> both blocked; PAL (1) -> delegates to format=6 / format=8 native item restriction
        mu.mem_write(0x08003548, struct.pack('<I', 0))
        native_item_restr_ret[:] = [0, 0]
        assert run64(cb_4k) == 1 and run64(cb_hd) == 1
        mu.mem_write(0x08003548, struct.pack('<I', 1))
        assert run64(cb_4k) == 0 and run64(cb_hd) == 0
        native_item_restr_ret[:] = [1, 0]
        assert run64(cb_4k) == 1 and run64(cb_hd) == 0
        native_item_restr_ret[:] = [0, 1]
        assert run64(cb_4k) == 0 and run64(cb_hd) == 1
        native_item_restr_ret[:] = [0, 0]

        # Frame-rate restriction (P1-9 full Movie+format+PAL+rate check):
        # sel=5 blocks XAVC S HD non-50p (131..135), NOT HS4K 24p (117);
        # sel=4 blocks HS4K 24p (117), NOT XAVC S HD (131..135)
        mu.mem_write(0x08002328, struct.pack('<I', 1))
        mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
        mu.mem_write(0x08002E68, struct.pack('<I', 5))
        mu.mem_write(0x08003548, struct.pack('<I', 1))  # PAL
        mu.mem_write(0x07FEAF48, struct.pack('<I', 1))  # HS 50p
        mu.mem_write(0x07FEAF98, struct.pack('<I', 1))  # XAVC S HD 50p
        mu.mem_write(0x07FEAED0, struct.pack('<I', 8))
        mu.mem_write(0x08F60008, struct.pack('<II', 5, 5))
        for idx in range(131, 136):
            assert run64(0x1C9F054, idx) == syms['ext_always_blocked'], ('58k_hd_block', idx)
        assert run64(0x1C9F054, 117) == 0x1C9F058
        mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
        mu.mem_write(0x08F60008, struct.pack('<II', 4, 4))
        assert run64(0x1C9F054, 117) == syms['ext_always_blocked']
        for idx in range(131, 136):
            assert run64(0x1C9F054, idx) == 0x1C9F058
        # P1-9 negative checks on 0x1C9F054: Still dial / Direct Rec / wrong rate fall through to native
        mu.mem_write(0x08002328, struct.pack('<I', 0))
        assert run64(0x1C9F054, 117) == 0x1C9F058
        mu.mem_write(0x08002328, struct.pack('<I', 1))
        mu.mem_write(0x07FE28D8, struct.pack('<I', 0))
        assert run64(0x1C9F054, 117) == 0x1C9F058
        mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
        mu.mem_write(0x07FEAF48, struct.pack('<I', 4))
        assert run64(0x1C9F054, 117) == 0x1C9F058

        # Wire tags (0xA9 / 0xAA), HUD labels, format interlock & MPR pass-through
        mu.mem_write(0x08002328, struct.pack('<I', 1))
        mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
        mu.mem_write(0x08002E68, struct.pack('<I', 5))
        mu.mem_write(0x08003548, struct.pack('<I', 1))  # PAL
        mu.mem_write(0x07FEAF48, struct.pack('<I', 1))  # HS 50p
        mu.mem_write(0x07FEAF98, struct.pack('<I', 1))  # XAVC S HD 50p
        for sel, base_fmt, exp_tag, exp_hud, bad_fmt in (
            (4, 6, 0xA9, '4K 5.8K', 8),
            (5, 8, 0xAA, 'HD 5.8K', 10),
        ):
            mu.mem_write(0x07FEAED0, struct.pack('<I', base_fmt))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
            mu.mem_write(REQ, struct.pack('<8I', 99, 1, 1, 1, 0, 0, 0, 0))
            run64(0x359F2CC, REQ, stop=0x359F2D0)
            assert struct.unpack('<8I', mu.mem_read(REQ, 32)) == (99, 4, 2, 18, 1, 0, 0x4C4C4655, 0)
            FP = 0x0900E000
            mu.mem_write(FP, bytes(0x60))
            mu.reg_write(UC_ARM64_REG_X19, REQ)
            mu.reg_write(UC_ARM64_REG_X29, FP)
            run64(0x35F8DF8, stop=0x35F8DFC)
            assert mu.mem_read(FP + 0x4B, 1)[0] == exp_tag
            # HUD label
            mu.reg_write(UC_ARM64_REG_X21, 0x12345678)
            run64(0x18B48AC, stop=0x18B48B0)
            hud_p = mu.reg_read(UC_ARM64_REG_X3)
            assert bytes(mu.mem_read(hud_p, 16)).split(b'\x00', 1)[0].decode('ascii') == exp_hud
            # Wrong format (e.g. old format=10 for sel=5) falls back to x21 & does not tag 0x4000
            mu.mem_write(0x07FEAED0, struct.pack('<I', bad_fmt))
            mu.reg_write(UC_ARM64_REG_X21, 0x12345678)
            run64(0x18B48AC, stop=0x18B48B0)
            assert mu.reg_read(UC_ARM64_REG_X3) == 0x12345678
            mu.mem_write(REQ, struct.pack('<8I', 77, 1, 1, 1, 0, 0, 0, 0))
            run64(0x359F2CC, REQ, stop=0x359F2D0)
            assert struct.unpack('<8I', mu.mem_read(REQ, 32)) == (77, 1, 1, 1, 0, 0, 0, 0)
            # Format interlock (0x2649B78): base_fmt preserves selected; bad_fmt clears selected
            PROP = 0x0900E200
            mu.mem_write(PROP + 16, struct.pack('<I', 1324))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
            mu.reg_write(UC_ARM64_REG_X19, PROP)
            mu.reg_write(UC_ARM64_REG_X20, base_fmt)
            run64(0x2649B78, 0x07FEAED0, stop=0x2649B7C)
            assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (sel, sel)
            mu.reg_write(UC_ARM64_REG_X19, PROP)
            mu.reg_write(UC_ARM64_REG_X20, bad_fmt)
            run64(0x2649B78, 0x07FEAED0, stop=0x2649B7C)
            assert struct.unpack('<II', mu.mem_read(0x08F60008, 8)) == (0, 0)
            # MPR SetMovieRecParam pass-through with libmpr OG flag = 0
            mu.mem_write(0x07FEAED0, struct.pack('<I', base_fmt))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
            mu.mem_write(REC + 0x178, struct.pack('<II', 3 if sel == 5 else 5, 14 if sel == 5 else 35))
            mpr_rec_calls.clear()
            run64(0x361E568, REC, stop=0x361E56C)
            assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0
            assert mpr_rec_calls == [(3 if sel == 5 else 5, 14 if sel == 5 else 35)]
        # Stage 1 + 2 NTSC 47.952p: sel=4 -> 0xAD ("5.8K 48p"), sel=5 -> 0xAE ("HD 48p"),
        # sel=6 -> 0xB0 ("4K 3:2 48p", og_flag=2). All emit req[3]=18 (50p shell), set ntsc_fps_flag=1,
        # rewrite rec_param+0x180=5 (+proxy +0x1B0=5), force VDT rate=18, and show "48p" (0x02010001).
        mu.mem_write(0x08003548, struct.pack('<I', 0))  # NTSC
        mu.mem_write(0x07FEAF48, struct.pack('<I', 0))  # HS 60p shell
        mu.mem_write(0x07FEAF98, struct.pack('<I', 0))  # XAVC S HD 60p shell
        for sel, base_fmt, exp_tag, exp_hud, rate_item, exp_og in (
            (4, 6, 0xAD, '5.8K 48p', 149, 0),
            (5, 8, 0xAE, 'HD 48p', 170, 0),
            (6, 6, 0xB0, '4K 3:2 48p', 149, 2),
        ):
            mu.mem_write(0x07FEAED0, struct.pack('<I', base_fmt))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
            mu.mem_write(REQ, struct.pack('<8I', 55, 1, 1, 1, 0, 0, 0, 0))
            run64(0x359F2CC, REQ, stop=0x359F2D0)
            assert struct.unpack('<8I', mu.mem_read(REQ, 32)) == (55, 4, 2, 18, 1, 0, 0x4C4C4655, 0)
            FP = 0x0900E000
            mu.mem_write(FP, bytes(0x60))
            mu.reg_write(UC_ARM64_REG_X19, REQ)
            mu.reg_write(UC_ARM64_REG_X29, FP)
            run64(0x35F8DF8, stop=0x35F8DFC)
            assert mu.mem_read(FP + 0x4B, 1)[0] == exp_tag
            # HUD label
            mu.reg_write(UC_ARM64_REG_X21, 0x12345678)
            run64(0x18B48AC, stop=0x18B48B0)
            hud_p = mu.reg_read(UC_ARM64_REG_X3)
            assert bytes(mu.mem_read(hud_p, 16)).split(b'\x00', 1)[0].decode('ascii') == exp_hud
            # SetMovieRecParam: og_flag=exp_og, ntsc_fps_flag=1, +0x180=5, proxy +0x1B0=5
            mu.mem_write(REC, bytes(0x1C0))
            mu.mem_write(REC + 0x178, struct.pack('<III', 3 if sel == 5 else 5, 14 if sel == 5 else 35, 7))
            mu.mem_write(REC + 0x1A6, b'\x01')
            mu.mem_write(REC + 0x1B0, struct.pack('<I', 7))
            run64(0x361E568, REC, stop=0x361E56C)
            assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == exp_og
            assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE88, 4))[0] == 1
            assert struct.unpack('<I', mu.mem_read(REC + 0x180, 4))[0] == 5
            assert struct.unpack('<I', mu.mem_read(REC + 0x1B0, 4))[0] == 5
            # VDT rate hook (0x35BD1F8): 0x101 & 0x303 -> 18 (50p shell)
            for pin in (0x101, 0x303):
                mu.mem_write(FP + 0x58, struct.pack('<I', pin))
                mu.mem_write(REQ + 0xC, struct.pack('<I', 20))
                mu.reg_write(UC_ARM64_REG_X19, REQ)
                mu.reg_write(UC_ARM64_REG_X29, FP)
                assert run64(0x35BD1F8, stop=0x35BD1FC) == 18
            # Menu Rec Frame Rate text virtualization: item 149 / 170 -> 0x02010001 -> "48p"
            assert run64(syms['ext_k32_item_res'], rate_item, 0) == 0x02010001
            set_text_calls.clear()
            run64(0x18C4C38, 0, 0x02010001, stop=0x18C4C3C)
            assert set_text_calls == ['48p']
        # Negative guard: sel=7 (3.2K 1.1x) stays PAL-only on feat/ntsc-48p (96p on feat/ntsc-96p)
        mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 7, 7))
        mu.mem_write(REQ, struct.pack('<8I', 55, 1, 1, 1, 0, 0, 0, 0))
        run64(0x359F2CC, REQ, stop=0x359F2D0)
        assert struct.unpack('<8I', mu.mem_read(REQ, 32)) == (55, 1, 1, 1, 0, 0, 0, 0)
        for sid, exp_s in ((0x0200FFF8, 'XAVC HS 3.2K 1.1x'), (0x02010000, '3.2K\n1.1x')):
            set_text_calls.clear()
            run64(0x18C4C38, 0, sid, stop=0x18C4C3C)
            assert set_text_calls == [exp_s], (hex(sid), set_text_calls)
        # Clear ntsc_fps_flag cleanly on returning to stock format
        mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 0))
        run64(0x361E568, REC, stop=0x361E56C)
        assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE88, 4))[0] == 0
        cases.append('hs58k_4k_and_xavc_s_hd_profiles_verified')
        cases.append('ntsc_58k_47952p_ap_wire_mpr_proxy_vdt_hud_verified')

    # 4g) Scheme A: Screen 749 merged File Format list (0x221F658/0x2221878/0x2221054/0x2221214/0x2221A00)
    #     + Main1 File Format tile display (0x18A5AFC) with strict tab & Photo/S&Q/Timelapse/Direct-Rec isolation
    mu.mem_map(0x07E59000, 0x2000)  # ext_layout1 tab_types array at 0x7E59878
    mu.mem_write(0x07E59878, struct.pack('<8I', 0, 1, 2, 3, 4, 5, 6, 7))  # 0=MyMenu, 1=Main, 2=Shooting
    mu.mem_write(0x07FE6258, struct.pack('<I', 1))  # Main tab active (主 -> 主1)
    ext_items_expected = (
        (5594, 5595, 5596, 5597, 5598, 5599, 5610) if ext.get('rows', 0) >= 8
        else (5594, 5595, 5596, 5597, 5598, 5599) if ext.get('rows', 0) >= 7
        else (5594, 5595, 5596, 5597, 5598) if ext.get('hs58k')
        else (5594, 5595, 5596)
    )
    ext_merged_expected = (136, 137, 138, 139, 140) + ext_items_expected
    LIST_BUF = 0x0900E400
    FAKE_PRESENTER = 0x0900E800
    FAKE_PRES_INNER = 0x0900E900
    mu.mem_write(FAKE_PRESENTER + 0x30, struct.pack('<Q', FAKE_PRES_INNER))
    mu.mem_write(FAKE_PRES_INNER + 0x40, struct.pack('<I', 0))  # non-0x35 (normal menu 34 presenter)

    # Active Movie mode (dial=1, direct_rec=1, exp=7, ready=1): merged list + scroll count + selected item
    mu.mem_write(0x08002328, struct.pack('<I', 1))
    mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
    mu.mem_write(0x08002E68, struct.pack('<I', 7))
    mu.mem_write(0x08003548, struct.pack('<I', 1))  # PAL
    mu.mem_write(0x07FEAF48, struct.pack('<I', 1))  # HS4K 50p
    mu.mem_write(0x07FEAF98, struct.pack('<I', 1))  # SHD 50p
    mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 0))
    for hook_va in (0x221F658, 0x2221878):
        mu.mem_write(LIST_BUF, bytes(64))
        mu.reg_write(UC_ARM64_REG_X19, FAKE_PRESENTER)
        cnt = run64(hook_va, 34, LIST_BUF, 75, stop=hook_va + 4)
        assert cnt == len(ext_merged_expected), (hex(hook_va), cnt)
        assert struct.unpack(f'<{cnt}I', mu.mem_read(LIST_BUF, 4 * cnt)) == ext_merged_expected
    # Max-capacity clamp (max=6 must NOT write past index 5)
    mu.mem_write(LIST_BUF, struct.pack('<8I', *([0xDEADBEEF] * 8)))
    cnt = run64(0x221F658, 34, LIST_BUF, 6, stop=0x221F65C)
    assert cnt == 6 and struct.unpack('<8I', mu.mem_read(LIST_BUF, 32)) == (136, 137, 138, 139, 140, 5594, 0xDEADBEEF, 0xDEADBEEF)
    # Non-34 menu passes through untouched
    mu.mem_write(LIST_BUF, bytes(32))
    assert run64(0x221F658, 35, LIST_BUF, 75, stop=0x221F65C) == 2
    assert struct.unpack('<2I', mu.mem_read(LIST_BUF, 8)) == (1001, 1002)
    # Scroll item count (0x2221054)
    assert run64(0x2221054, 34, stop=0x2221058) == len(ext_merged_expected)
    assert run64(0x2221054, 35, stop=0x2221058) == 2
    # Selected item (0x2221214 & 0x2221A00): native when selected=0, 5593+sel when active
    for hook_va in (0x2221214, 0x2221A00):
        mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 0))
        assert run64(hook_va, 34, stop=hook_va + 4) == 136
        assert run64(hook_va, 35, stop=hook_va + 4) == 1001
        for sel, fmt in ((1, 6), (2, 6), (3, 8)) + (((4, 6), (5, 8)) if ext.get('hs58k') else ()) + (((6, 6),) if ext.get('rows', 0) >= 7 else ()) + (((7, 6),) if ext.get('rows', 0) >= 8 else ()):
            mu.mem_write(0x07FEAED0, struct.pack('<I', fmt))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
            assert run64(hook_va, 34, stop=hook_va + 4) == (5610 if sel == 7 else 5593 + sel)

    # Tab isolation: Shooting tab (拍摄 -> 影像质量/记录, tab_type=2), MyMenu (0), Setup (7), OOB tab_idx=8
    # MUST keep File Format (menu 34) strictly native 5 items even while an Extended Format is active
    mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
    mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 1, 1))
    for tab_idx in (0, 2, 7, 8):
        mu.mem_write(0x07FE6258, struct.pack('<I', tab_idx))
        assert run64(0x221F658, 34, LIST_BUF, 75, stop=0x221F65C) == 5, tab_idx
        assert struct.unpack('<5I', mu.mem_read(LIST_BUF, 20)) == (136, 137, 138, 139, 140)
        assert run64(0x2221054, 34, stop=0x2221058) == 5, tab_idx
        assert run64(0x2221214, 34, stop=0x2221218) == 136, tab_idx
        assert run64(0x2221A00, 34, stop=0x2221A04) == 136, tab_idx
    # Dynamic slot index check: Main tab at tab_idx=0 (MyMenu hidden) still merges
    mu.mem_write(0x07E59878, struct.pack('<8I', 1, 2, 3, 4, 5, 6, 7, 0))
    mu.mem_write(0x07FE6258, struct.pack('<I', 0))
    assert run64(0x2221054, 34, stop=0x2221058) == len(ext_merged_expected)
    assert run64(0x2221214, 34, stop=0x2221218) == 5594
    # Restore standard tab table with Main tab active for non-movie isolation checks below
    mu.mem_write(0x07E59878, struct.pack('<8I', 0, 1, 2, 3, 4, 5, 6, 7))
    mu.mem_write(0x07FE6258, struct.pack('<I', 1))

    # Strict compatibility isolation: Photo dial, Photo exp, S&Q exp, Timelapse exp, Direct-Rec, ready=0
    non_movie_cases = (
        (0, 1, 7, 1),   # Photo dial (still_movie_switch=0)
        (1, 0, 7, 1),   # Direct-Rec from Photo (direct_rec=0)
        (1, 1, 0, 1),   # Photo Auto (exp=0)
        (1, 1, 4, 1),   # Photo M (exp=4)
        (1, 1, 10, 1),  # S&Q P (exp=10)
        (1, 1, 12, 1),  # S&Q S (exp=12)
        (1, 1, 14, 1),  # S&Q M (exp=14)
        (1, 1, 16, 1),  # S&Q Auto (exp=16)
        (1, 1, 24, 1),  # Timelapse (exp=24)
        (1, 1, 29, 1),  # Timelapse (exp=29)
        (1, 1, 7, 0),   # Before ext_init (ready=0)
    )
    for sw, drec, exp_m, rdy in non_movie_cases:
        mu.mem_write(0x08002328, struct.pack('<I', sw))
        mu.mem_write(0x07FE28D8, struct.pack('<I', drec))
        mu.mem_write(0x08002E68, struct.pack('<I', exp_m))
        mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
        mu.mem_write(0x08F60000, struct.pack('<4I', rdy, 0, 1, 1))
        assert run64(0x221F658, 34, LIST_BUF, 75, stop=0x221F65C) == 5
        assert struct.unpack('<5I', mu.mem_read(LIST_BUF, 20)) == (136, 137, 138, 139, 140)
        assert run64(0x2221054, 34, stop=0x2221058) == 5
        if rdy:
            assert run64(0x2221214, 34, stop=0x2221218) == 136
            assert run64(0x2221A00, 34, stop=0x2221A04) == 136

    # Main1 File Format tile display (0x18A5AFC -> ext_main1_icon_tile)
    FAKE_MAIN1 = 0x09100000
    FAKE_PARAM = 0x09140000
    FAKE_RECT = 0x09141100
    mu.mem_map(FAKE_MAIN1, 0x42000)
    mu.mem_write(MAIN1_POS_ADDR, struct.pack('<ff', 42.0, 100.0))
    mu.mem_write(FAKE_RECT, struct.pack('<4I', 10, 20, 79, 76))
    mu.mem_write(FAKE_MAIN1 + 1184, struct.pack('<Q', FAKE_PARAM))
    mu.mem_write(FAKE_MAIN1 + 568 + 12, bytes([1]))  # slot 12 grayed=1 check

    # Verify Main1 2-line strings via 0x18C4C38 (ext_set_string)
    m1_sids = (
        (0x0200FFFA, '3.5K>4K\nFF'),
        (0x0200FFFB, 'XAVC HS\n3.5K OG'),
        (0x0200FFFC, '3.5K>HD\nFF'),
    ) + (((0x0200FFFD, '5.8K>4K\n1.2x'), (0x0200FFFE, '5.8K>HD\n1.2x')) if ext.get('hs58k') else ()) + (((0x0200FFFF, '5K>4K\nS35 3:2'),) if ext.get('rows', 0) >= 7 else ()) + (((0x02010000, '3.2K\n1.1x'),) if ext.get('rows', 0) >= 8 else ())
    set_text_calls.clear(); set_id_calls.clear()
    for sid, _ in m1_sids:
        run64(0x18C4C38, 0, sid, stop=0x18C4C3C)
    assert set_text_calls == [s for _, s in m1_sids], set_text_calls
    assert set_id_calls == []

    if not ext.get('ext_menu_icons'):
        # Legacy 2-line text fallback at 0x18A5AFC (used only with --no-ext-icons)
        mu.mem_write(0x08002328, struct.pack('<I', 1))
        mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
        mu.mem_write(0x08002E68, struct.pack('<I', 7))
        for sel, fmt, icon_id, orient, exp_font in (
            (1, 6, 0x02003A78, 0, 0x0207A01A),
            (2, 6, 0x02003A78, 2, 0x0207A00D),
            (3, 8, 0x02003A7F, 0, 0x0207A01A),
        ) + (((4, 6, 0x02003A78, 0, 0x0207A01A), (5, 8, 0x02003A7F, 2, 0x0207A00D)) if ext.get('hs58k') else ()) + (((6, 6, 0x02003A78, 0, 0x0207A01A),) if ext.get('rows', 0) >= 7 else ()) + (((7, 6, 0x02003A78, 0, 0x0207A01A),) if ext.get('rows', 0) >= 8 else ()):
            mu.mem_write(0x07FEAED0, struct.pack('<I', fmt))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
            mu.mem_write(FAKE_MAIN1 + 520, struct.pack('<I', orient))
            mu.mem_write(FAKE_MAIN1 + 227160, bytes([0]))
            mu.mem_write(FAKE_MAIN1 + 768 + 4 * 12, struct.pack('<I', icon_id))
            mu.mem_write(FAKE_PARAM, bytes(0x400))
            main1_str_init_calls.clear(); main1_str_draw_calls.clear(); main1_swipe_calls.clear()
            run64(0x18A5AFC, FAKE_MAIN1, FAKE_RECT, 0, 12)
            assert main1_str_init_calls == [FAKE_MAIN1 + 157800]
            assert main1_str_draw_calls == [FAKE_MAIN1 + 157800]
            assert main1_swipe_calls == []
            assert mu.mem_read(FAKE_PARAM + 44, 1)[0] == 1
            assert struct.unpack('<I', mu.mem_read(FAKE_PARAM + 48, 4))[0] == 0x0200FFF9 + sel
            assert struct.unpack('<Q', mu.mem_read(FAKE_PARAM + 56, 8))[0] == 0  # direct_str MUST remain NULL
            assert struct.unpack('<4I', mu.mem_read(FAKE_PARAM + 24, 16)) == (10, 20, 79, 76)
            assert struct.unpack('<4I', mu.mem_read(FAKE_PARAM + 68, 16)) == (exp_font, 0x0207A000, 0x02066026, 1)
            assert mu.mem_read(FAKE_PARAM + 853, 1)[0] == 1
            assert struct.unpack('<3I', mu.mem_read(FAKE_PARAM + 856, 12)) == (1, 0, 0)

        # Swipe animation branch (a1[227160] == 1)
        mu.mem_write(FAKE_MAIN1 + 227160, bytes([1]))
        main1_str_init_calls.clear(); main1_str_draw_calls.clear(); main1_swipe_calls.clear()
        run64(0x18A5AFC, FAKE_MAIN1, FAKE_RECT, 0, 12)
        assert main1_swipe_calls == [(FAKE_MAIN1, 12, (42, 20, 79, 76))]
        assert struct.unpack('<4I', mu.mem_read(FAKE_PARAM + 24, 16)) == (142, 20, 79, 76)
        assert main1_str_init_calls == [FAKE_MAIN1 + 157800] and main1_str_draw_calls == [FAKE_MAIN1 + 157800]

        # Negative controls on 0x18A5AFC: Photo, S&Q, Timelapse, Direct-Rec, native selected=0, other icon -> fall through to 0x18A5B00
        mu.mem_write(FAKE_MAIN1 + 227160, bytes([0]))
        for sw, drec, exp_m, sel, icon_id in (
            (0, 1, 7, 1, 0x02003A78),   # Photo dial
            (1, 0, 7, 1, 0x02003A78),   # Direct-Rec
            (1, 1, 0, 1, 0x02003A78),   # Photo exp
            (1, 1, 12, 1, 0x02003A78),  # S&Q exp
            (1, 1, 24, 1, 0x02003A78),  # Timelapse exp
            (1, 1, 7, 0, 0x02003A78),   # Native format active (selected=0)
            (1, 1, 7, 1, 0x02001234),   # Unrelated tile icon
        ):
            mu.mem_write(0x08002328, struct.pack('<I', sw))
            mu.mem_write(0x07FE28D8, struct.pack('<I', drec))
            mu.mem_write(0x08002E68, struct.pack('<I', exp_m))
            mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
            mu.mem_write(FAKE_MAIN1 + 768 + 4 * 12, struct.pack('<I', icon_id))
            main1_str_draw_calls.clear()
            run64(0x18A5AFC, FAKE_MAIN1, FAKE_RECT, 0, 12, stop=0x18A5B00)
            assert main1_str_draw_calls == []
            assert mu.reg_read(UC_ARM64_REG_X0) == FAKE_MAIN1
            assert mu.reg_read(UC_ARM64_REG_X1) == FAKE_RECT
            assert mu.reg_read(UC_ARM64_REG_W2) == 0 and mu.reg_read(UC_ARM64_REG_W3) == 12
            assert mu.reg_read(UC_ARM64_REG_SP) == 0x09010000 - 0x70
    else:
        # Native 70x60 Main1 tile icon hook at 0x18A5C74 (str w1, [x19, #0x3c] -> ext_main1_icon_hook)
        M1_PARAM = 0x09141500
        mu.mem_write(0x08002328, struct.pack('<I', 1))
        mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
        mu.mem_write(0x08002E68, struct.pack('<I', 7))
        for k, fmt, norm_id, sel_id in (
            (0, 6, 0x02003A78, 0x02003A79),
            (1, 6, 0x02003A78, 0x02003A79),
            (2, 8, 0x02003A7F, 0x02003A80),
            (3, 6, 0x02003A78, 0x02003A79),
            (4, 8, 0x02003A7F, 0x02003A80),
            (5, 6, 0x02003A78, 0x02003A79),
            (6, 6, 0x02003A78, 0x02003A79),
        ):
            mu.mem_write(0x07FEAED0, struct.pack('<I', fmt))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, k + 1, k + 1))
            for native_id, exp_id in ((norm_id, 0x03003203 + k * 4), (sel_id, 0x03003204 + k * 4)):
                mu.mem_write(M1_PARAM + 0x3C, struct.pack('<I', 0))
                mu.reg_write(UC_ARM64_REG_X19, M1_PARAM)
                run64(0x18A5C74, 0, native_id, stop=0x18A5C78)
                got_m1 = struct.unpack('<I', mu.mem_read(M1_PARAM + 0x3C, 4))[0]
                assert got_m1 == exp_id, (k, hex(native_id), hex(got_m1), hex(exp_id))
        # Negative controls on 0x18A5C74: Photo, Direct-Rec, S&Q, Timelapse, native selected=0, unrelated tile icon
        for sw, drec, exp_m, sel, native_id in (
            (0, 1, 7, 1, 0x02003A78),
            (1, 0, 7, 1, 0x02003A78),
            (1, 1, 0, 1, 0x02003A78),
            (1, 1, 12, 1, 0x02003A78),
            (1, 1, 24, 1, 0x02003A78),
            (1, 1, 7, 0, 0x02003A78),
            (1, 1, 7, 0, 0x02003A79),
            (1, 1, 7, 1, 0x02001234),
        ):
            mu.mem_write(0x08002328, struct.pack('<I', sw))
            mu.mem_write(0x07FE28D8, struct.pack('<I', drec))
            mu.mem_write(0x08002E68, struct.pack('<I', exp_m))
            mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
            mu.mem_write(M1_PARAM + 0x3C, struct.pack('<I', 0))
            mu.reg_write(UC_ARM64_REG_X19, M1_PARAM)
            run64(0x18A5C74, 0, native_id, stop=0x18A5C78)
            got_m1 = struct.unpack('<I', mu.mem_read(M1_PARAM + 0x3C, 4))[0]
            assert got_m1 == native_id, (sw, drec, exp_m, sel, hex(native_id), hex(got_m1))
    cases.append('screen749_merged_list_and_main1_tile_with_photo_sq_isolation_verified')

    # Screen 212 (scr7036_0009, Fn / Custom Key black-belt) merged File Format:
    # 0x1C09EE4 & 0x1C0C09C (list_items), 0x1C0C0B8 & 0x1C02A2C (item_index), 0x2231368 (selected_item)
    mu.mem_write(0x08002328, struct.pack('<I', 1))
    mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
    mu.mem_write(0x08002E68, struct.pack('<I', 7))
    mu.mem_write(0x08003548, struct.pack('<I', 1))
    mu.mem_write(0x07FEAF48, struct.pack('<I', 1))
    mu.mem_write(0x07FEAF98, struct.pack('<I', 1))
    mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 0))
    mu.mem_write(CUR_MENU_ID_ADDR, struct.pack('<I', 34))
    for hook_va in (0x1C09EE4, 0x1C0C09C):
        mu.mem_write(LIST_BUF, bytes(64))
        cnt = run64(hook_va, 0x0900C000, 34, LIST_BUF, 256, stop=hook_va + 4)
        assert cnt == len(ext_merged_expected), (hex(hook_va), cnt)
        assert struct.unpack(f'<{cnt}I', mu.mem_read(LIST_BUF, 4 * cnt)) == ext_merged_expected
        # Capacity clamp (max=6)
        mu.mem_write(LIST_BUF, struct.pack('<8I', *([0xDEADBEEF] * 8)))
        cnt6 = run64(hook_va, 0x0900C000, 34, LIST_BUF, 6, stop=hook_va + 4)
        assert cnt6 == 6 and struct.unpack('<8I', mu.mem_read(LIST_BUF, 32)) == (136, 137, 138, 139, 140, 5594, 0xDEADBEEF, 0xDEADBEEF)
        # Non-34 menu passes through untouched
        mu.mem_write(LIST_BUF, bytes(32))
        assert run64(hook_va, 0x0900C000, 35, LIST_BUF, 256, stop=hook_va + 4) == 2
        assert struct.unpack('<2I', mu.mem_read(LIST_BUF, 8)) == (1001, 1002)
    # Item index mapping: native 136..140 -> 0..4; extended 5594..5598 -> 5..9
    # And reverse index->item lookup in sub_2230C00 (0x2230C60): 0..9 -> 136..140, 5594..5598
    for idx_off, item_id in enumerate(ext_merged_expected):
        assert run64(0x1C0C0B8, 0x0900C000, item_id, stop=0x1C0C0BC) == idx_off, (item_id, idx_off)
        assert run64(0x1C02A2C, item_id, stop=0x1C02A30) == idx_off, (item_id, idx_off)
        assert run64(0x1C02E48, item_id, stop=0x1C02E4C) == idx_off, (item_id, idx_off)
        assert run64(0x2230C60, 34, idx_off, stop=0x2230C64) == item_id, (idx_off, item_id)
    assert run64(0x2230C60, 34, len(ext_merged_expected), stop=0x2230C64) == 11062
    assert run64(0x2230C60, 35, 1, stop=0x2230C64) == 1002
    # When current_menu != 34 (e.g. menu 1567), extended items fall back to native index (0)
    mu.mem_write(CUR_MENU_ID_ADDR, struct.pack('<I', 1567))
    assert run64(0x1C0C0B8, 0x0900C000, 5594, stop=0x1C0C0BC) == 0
    assert run64(0x1C02A2C, 5594, stop=0x1C02A30) == 0
    assert run64(0x1C02E48, 5594, stop=0x1C02E4C) == 0
    mu.mem_write(CUR_MENU_ID_ADDR, struct.pack('<I', 34))
    # Initial selected item across Screen 212 (0x2231368), shared presenter/grid icon (0x1C1551C/0x1C026D0/0x1C0330C),
    # scr0135_0002/0102/0104 Fn menu (10 sites), and mirror scr7273_0002 Fn menu (8 sites)
    fn_selected_sites = (
        0x2231368, 0x1C1551C, 0x1C026D0, 0x1C0330C,
        0x21B0108, 0x21B3200, 0x21B4AC0, 0x21B4AF4, 0x21B4B14, 0x21B4B60, 0x21B4C1C,
        0x21B64DC, 0x21BAEFC, 0x21BE744,
        0x23EB198, 0x23EBBE0, 0x23EC524, 0x23EC588, 0x23EC5A0, 0x23EC648, 0x23EC728, 0x23ED3CC,
    )
    mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
    mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 0))
    for sva in fn_selected_sites:
        assert run64(sva, 34, stop=sva + 4) == 136, hex(sva)
        assert run64(sva, 35, stop=sva + 4) == 1001, hex(sva)
    for sel, fmt in ((1, 6), (2, 6), (3, 8)) + (((4, 6), (5, 8)) if ext.get('hs58k') else ()) + (((6, 6),) if ext.get('rows', 0) >= 7 else ()) + (((7, 6),) if ext.get('rows', 0) >= 8 else ()):
        mu.mem_write(0x07FEAED0, struct.pack('<I', fmt))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
        exp_item = 5610 if sel == 7 else 5593 + sel
        for sva in fn_selected_sites:
            assert run64(sva, 34, stop=sva + 4) == exp_item, (hex(sva), sel)
    # Fn SubBelt MENU-cancel guard at 0x1C15604 (menu_cancel_revert_item_impl):
    # preserves active Extended Format by returning x0=0 so 0x1C15608 skips sub_1CD2F18 -> ext_file_format_confirm.
    CANCEL_PAGE = 0x0900E800
    mu.mem_write(CANCEL_PAGE + 0x88, struct.pack('<Q', 0x01CD2F18))
    for sel, fmt in ((1, 6), (2, 6), (3, 8), (4, 6), (5, 8), (6, 6), (7, 6)):
        mu.mem_write(0x07FEAED0, struct.pack('<I', fmt))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
        mu.reg_write(UC_ARM64_REG_X20, CANCEL_PAGE)
        mu.reg_write(UC_ARM64_REG_W21, 34)
        assert run64(0x1C15604, stop=0x1C15608) == 0, ('cancel_guard_should_skip', sel)
        mu.reg_write(UC_ARM64_REG_X20, CANCEL_PAGE)
        mu.reg_write(UC_ARM64_REG_W21, 35)
        assert run64(0x1C15604, stop=0x1C15608) == 0x01CD2F18, ('cancel_guard_non34', sel)
    # Native format active (sel=0) -> pass through [x20, #0x88] untouched
    mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
    mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 0))
    mu.reg_write(UC_ARM64_REG_X20, CANCEL_PAGE)
    mu.reg_write(UC_ARM64_REG_W21, 34)
    assert run64(0x1C15604, stop=0x1C15608) == 0x01CD2F18
    # Non-movie isolation across all 11 Photo/S&Q/Timelapse/Direct-Rec/ready=0 states
    for sw, drec, exp_m, rdy in non_movie_cases:
        mu.mem_write(0x08002328, struct.pack('<I', sw))
        mu.mem_write(0x07FE28D8, struct.pack('<I', drec))
        mu.mem_write(0x08002E68, struct.pack('<I', exp_m))
        mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
        mu.mem_write(0x08F60000, struct.pack('<4I', rdy, 0, 1, 1))
        assert run64(0x1C09EE4, 0x0900C000, 34, LIST_BUF, 256, stop=0x1C09EE8) == 5
        assert run64(0x1C0C09C, 0x0900C000, 34, LIST_BUF, 256, stop=0x1C0C0A0) == 5
        assert run64(0x1C0C0B8, 0x0900C000, 5594, stop=0x1C0C0BC) == 0
        assert run64(0x1C02A2C, 5594, stop=0x1C02A30) == 0
        assert run64(0x1C02E48, 5594, stop=0x1C02E4C) == 0
        assert run64(0x2230C60, 34, 5, stop=0x2230C64) == 11062
        mu.reg_write(UC_ARM64_REG_X20, CANCEL_PAGE)
        mu.reg_write(UC_ARM64_REG_W21, 34)
        assert run64(0x1C15604, stop=0x1C15608) == 0x01CD2F18, (sw, drec, exp_m, rdy)
        if not rdy:
            # ext_main_val_text (0x1C14748) must fall through to native when ready==0
            run64(0x1C14748, 34, 0x0900C000, stop=0x1C1474C)
            assert mu.reg_read(UC_ARM64_REG_PC) == 0x1C1474C and mu.reg_read(UC_ARM64_REG_W0) == 34
        if rdy:
            for sva in (0x2231368, 0x1C1551C, 0x21B4AC0, 0x21B64DC, 0x23EC524, 0x23ED3CC):
                assert run64(sva, 34, stop=sva + 4) == 136, (hex(sva), sw, drec, exp_m)
    cases.append('screen212_and_fn_subbelt_merged_file_format_verified')

    # 4g) RAW plugin USB SSD menu bridge hooks:
    #     - USB interlock 1113/1120/1121 (0x1C4C894/0x1C4C7B4/0x1C4C204) via bridge+88
    #     - Silent non-clickable leaf caution bypass (0x1C0EC78 -> 0x1C0EC2C) via bridge+96
    #     - Expanded plugin string range 0x0200FFD0..0x0200FFEF via ext_set_string (0x18C4C38)
    #     - Still-mode ext_display (0x1C15C18) calls bridge.on_layout without injecting 1567
    if meta.get('raw_plugin'):
        BRIDGE_VA = 0x08F60F00
        FAKE_CB_RET1 = 0x0900E900
        FAKE_CB_RET0 = 0x0900E910
        FAKE_CB_STR  = 0x0900E920
        FAKE_CB_LAY  = 0x0900E930
        FAKE_LEAF    = 0x0900EA00
        FAKE_REC_VA  = 0x0900EB00
        # mov w0, #1; ret  /  mov w0, #0; ret
        mu.mem_write(FAKE_CB_RET1, struct.pack('<2I', 0x52800020, 0xD65F03C0))
        mu.mem_write(FAKE_CB_RET0, struct.pack('<2I', 0x52800000, 0xD65F03C0))
        # on_set_str stub: store w1 to [FAKE_REC_VA] via x16 = FAKE_REC_VA? Easier: just ret and stop at FAKE_CB_STR!
        mu.mem_write(FAKE_CB_STR, struct.pack('<I', 0xD65F03C0))
        mu.mem_write(FAKE_CB_LAY, struct.pack('<I', 0xD65F03C0))
        mu.mem_write(FAKE_LEAF + 0x80, struct.pack('<Q', 0x1122334455667788))
        mu.mem_write(BRIDGE_VA, bytes(104))

        # USB interlock 1113 / 1120 / 1121
        for hva in (0x1C4C894, 0x1C4C7B4, 0x1C4C204):
            mu.mem_write(BRIDGE_VA + 88, struct.pack('<I', 1))
            assert run64(hva) == 1, ('usb_locked_should_return_1', hex(hva))
            mu.mem_write(BRIDGE_VA + 88, struct.pack('<I', 0))
            run64(hva, stop=hva + 4)
            assert mu.reg_read(UC_ARM64_REG_SP) == 0x09010000 - 0x30, ('usb_unlocked_passthrough', hex(hva))

        # Leaf caution silent bypass (0x1C0EC78)
        mu.mem_write(BRIDGE_VA + 96, struct.pack('<Q', 0))
        run64(0x1C0EC78, 0, FAKE_LEAF, stop=0x1C0EC7C)
        assert mu.reg_read(UC_ARM64_REG_X0) == 0x1122334455667788
        mu.mem_write(BRIDGE_VA + 96, struct.pack('<Q', FAKE_CB_RET0))
        run64(0x1C0EC78, 0, FAKE_LEAF, stop=0x1C0EC7C)
        assert mu.reg_read(UC_ARM64_REG_X0) == 0x1122334455667788
        assert mu.reg_read(UC_ARM64_REG_X1) == FAKE_LEAF
        mu.mem_write(BRIDGE_VA + 96, struct.pack('<Q', FAKE_CB_RET1))
        run64(0x1C0EC78, 0, FAKE_LEAF, stop=0x1C0EC2C)
        assert mu.reg_read(UC_ARM64_REG_PC) == 0x1C0EC2C
        assert mu.reg_read(UC_ARM64_REG_SP) == 0x09010000

        # Expanded plugin string ID range: 0x0200FFD0..0x0200FFEF -> on_set_str; 0x0200FFCF/0x0200FFF0 -> native set_id
        mu.mem_write(BRIDGE_VA + 24, struct.pack('<Q', FAKE_CB_STR))
        set_text_calls.clear(); set_id_calls.clear()
        for sid in (0x0200FFD0, 0x0200FFDF, 0x0200FFE0, 0x0200FFEF):
            run64(0x18C4C38, 0x5555, sid, stop=FAKE_CB_STR)
            assert mu.reg_read(UC_ARM64_REG_PC) == FAKE_CB_STR and mu.reg_read(UC_ARM64_REG_W1) == sid
        for sid in (0x0200FFCF, 0x0200FFF0):
            run64(0x18C4C38, 0x5555, sid, stop=0x18C4C3C)
        assert set_id_calls == [0x0200FFCF, 0x0200FFF0], set_id_calls

        # Still-mode ext_display invokes bridge.on_layout(ext_layout0) without injecting Extended Format 1567
        mu.mem_write(0x08002328, struct.pack('<I', 0))  # Still dial
        mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
        mu.mem_write(0x08002E68, struct.pack('<I', 0))
        mu.mem_write(0x08F60000, struct.pack('<I', 1))  # ext_state.ready = 1
        mu.mem_write(BRIDGE_VA + 16, struct.pack('<Q', FAKE_CB_LAY))
        # Stub ext_factory_display (0x1C07D70) to simply ret for this check by calling ext_display directly?
        # Even simpler: map 0x07E49C08 (already mapped in BSS) and intercept 0x1C07D70 -> ret via short trampoline?
        # Verify ext_display reaches FAKE_CB_LAY with x0 == ext_layout0 (0x7E49C08) when called with type=0.
        orig_fd = bytes(mu.mem_read(0x1C07D70, 4))
        mu.mem_write(0x1C07D70, struct.pack('<I', 0xD65F03C0))  # ret
        # 0x07E49C08 is unmapped, so reaching FAKE_CB_LAY proves BOTH:
        # (a) insert_layout was skipped in Still mode, AND (b) bridge.on_layout(out) was invoked!
        run64(0x1C15C18, 0, 0, 0x07E49C08, stop=FAKE_CB_LAY)
        assert mu.reg_read(UC_ARM64_REG_PC) == FAKE_CB_LAY and mu.reg_read(UC_ARM64_REG_X0) == 0x07E49C08
        mu.mem_write(0x1C07D70, orig_fd)
        mu.mem_write(BRIDGE_VA, bytes(160))

        # AF plugin bridge hooks: Fn 12-tile icon (0x242F2D4, +128), LiveView/EVF OSD icon
        # (0x242F454, +136), Switch 526 get (0x2E2F0F8, +144), Switch 526 set (0x2E35EE8, +152).
        AF_OUT = 0x0900EC00
        AF_ARG = 0x0900EC80
        # 1) NULL fast-path: full stock execution of sub_242F2D4 (LCD Animal -> 0x020020F6)
        mu.mem_write(AF_OUT, bytes(128))
        mu.mem_write(AF_ARG, bytes(160))
        mu.mem_write(AF_ARG + 40, struct.pack('<I', 1))  # a4[10] = Animal
        run64(0x0242F2D4, 0, AF_OUT, 0, AF_ARG)
        assert struct.unpack('<I', mu.mem_read(AF_OUT + 60, 4))[0] == 0x020020F6
        # 2) NULL fast-path: full stock execution of sub_242F454 (LCD ON Bird -> 0x02001ACE)
        mu.mem_write(AF_OUT, bytes(128))
        mu.mem_write(AF_ARG, bytes(160))
        mu.mem_write(AF_ARG + 40, struct.pack('<I', 1))  # a4[10] = ON
        mu.mem_write(AF_ARG + 72, struct.pack('<I', 2))  # a4[18] = Bird
        run64(0x0242F454, 0, AF_OUT, 0, AF_ARG)
        assert struct.unpack('<I', mu.mem_read(AF_OUT + 60, 4))[0] == 0x02001ACE
        # 3) NULL fast-path: sub_2E2F0F8 & sub_2E35EE8 execute saved prologue STP & continue
        run64(0x02E2F0F8, 2, stop=0x02E2F0FC)
        assert mu.reg_read(UC_ARM64_REG_SP) == 0x09010000 - 0x30
        run64(0x02E35EE8, 2, 1, stop=0x02E35EEC)
        assert mu.reg_read(UC_ARM64_REG_SP) == 0x09010000 - 0x90
        # 4) Bridge callback dispatch & continuation pointer register contracts
        for hva, off, orig_reg, cont_va, sp_delta in (
            (0x0242F2D4, 128, UC_ARM64_REG_X4, 0x0242F2D8, 0),
            (0x0242F454, 136, UC_ARM64_REG_X4, 0x0242F458, 0),
            (0x02E2F0F8, 144, UC_ARM64_REG_X1, 0x02E2F0FC, 0x30),
            (0x02E35EE8, 152, UC_ARM64_REG_X2, 0x02E35EEC, 0x90),
        ):
            mu.mem_write(BRIDGE_VA + off, struct.pack('<Q', FAKE_CB_LAY))
            run64(hva, 3, AF_OUT, 0, AF_ARG, stop=FAKE_CB_LAY)
            assert mu.reg_read(UC_ARM64_REG_PC) == FAKE_CB_LAY
            orig_stub = mu.reg_read(orig_reg)
            assert orig_stub != 0
            if sp_delta == 0:
                # Full end-to-end execution of orig continuation back to STOP
                mu.mem_write(AF_OUT, bytes(128))
                mu.mem_write(AF_ARG, bytes(160))
                if hva == 0x0242F2D4:
                    mu.mem_write(AF_ARG + 40, struct.pack('<I', 2))  # Bird -> 0x02002730
                    run64(orig_stub, 0, AF_OUT, 0, AF_ARG)
                    assert struct.unpack('<I', mu.mem_read(AF_OUT + 60, 4))[0] == 0x02002730
                else:
                    mu.mem_write(AF_ARG + 40, struct.pack('<I', 0))  # OFF
                    mu.mem_write(AF_ARG + 72, struct.pack('<I', 1))  # Animal -> 0x02001ACD
                    run64(orig_stub, 0, AF_OUT, 0, AF_ARG)
                    assert struct.unpack('<I', mu.mem_read(AF_OUT + 60, 4))[0] == 0x02001ACD
            else:
                run64(orig_stub, 2, 1, stop=cont_va)
                assert mu.reg_read(UC_ARM64_REG_PC) == cont_va
                assert mu.reg_read(UC_ARM64_REG_SP) == 0x09010000 - sp_delta
        mu.mem_write(BRIDGE_VA, bytes(160))
        cases.append('raw_plugin_usb_ssd_bridge_hooks_verified')
        cases.append('af_plugin_icon_and_switch526_bridge_hooks_verified')

    if ext.get('ext_menu_icons'):
        assert len([c for c in poc_icon_calls if c == ('param', 80, 40, 7)]) == 7, poc_icon_calls
        assert len([c for c in poc_icon_calls if c == ('param', 96, 32, 7)]) == 7, poc_icon_calls
        assert len([c for c in poc_icon_calls if c == ('param', 80, 60, 7)]) == 14, poc_icon_calls
        assert len([c for c in poc_icon_calls if c == ('lock', 0x22220000, 0xFFFFFFFF)]) == 28, poc_icon_calls
        assert len([c for c in poc_icon_calls if c == ('unlock', 0x22220000)]) == 28, poc_icon_calls
        assert len([c for c in poc_icon_calls if c[0] == 'create']) == 28, poc_icon_calls
        menu_fbs = [b for w, h, b in poc_icon_fbs if (w, h) == (80, 40)]
        hud_fbs = [b for w, h, b in poc_icon_fbs if (w, h) == (96, 32)]
        m1_fbs = [b for w, h, b in poc_icon_fbs if (w, h) == (80, 60)]
        assert len(menu_fbs) == 7 and len(set(menu_fbs)) == 7
        assert len(hud_fbs) == 7 and len(set(hud_fbs)) == 7
        assert len(m1_fbs) == 14 and len(set(m1_fbs)) == 14
        for k in range(7):
            row_base = 0x08F60000 + 24 + 192 + (k + 1) * 128
            row_icon = struct.unpack('<I', mu.mem_read(row_base + 12, 4))[0]
            row_m1n = struct.unpack('<I', mu.mem_read(row_base + 32, 4))[0]
            row_m1s = struct.unpack('<I', mu.mem_read(row_base + 36, 4))[0]
            assert row_icon == 0x03003201 + k * 4, (k, hex(row_icon))
            assert row_m1n == 0x03003203 + k * 4, (k, hex(row_m1n))
            assert row_m1s == 0x03003204 + k * 4, (k, hex(row_m1s))
            fb = struct.unpack('<3200H', menu_fbs[k])
            for y in range(40):
                assert fb[y * 80 + 0] == 0 and fb[y * 80 + 1] == 0 and fb[y * 80 + 78] == 0 and fb[y * 80 + 79] == 0
            assert sum(1 for px in fb if px != 0) > 500
            hfb = struct.unpack('<3072H', hud_fbs[k])
            assert sum(1 for px in hfb if px != 0) > 400
            m1n_fb = struct.unpack('<4800H', m1_fbs[2 * k])
            m1s_fb = struct.unpack('<4800H', m1_fbs[2 * k + 1])
            assert m1n_fb != m1s_fb
            for mfb in (m1n_fb, m1s_fb):
                for y in range(60):
                    for x in (0, 1, 2, 3, 4, 75, 76, 77, 78, 79):
                        assert mfb[y * 80 + x] == 0
                assert sum(1 for px in mfb if px != 0) > 600
        # LiveView HUD format icon hook at 0x18B470C (str w1, [x0, #0x3c])
        HUD_PARAM = 0x09141400
        mu.mem_write(0x08002328, struct.pack('<I', 1))
        mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
        mu.mem_write(0x08002E68, struct.pack('<I', 7))
        for k, fmt, native_id in (
            (0, 6, 0x020024DB), (1, 6, 0x020024DB), (2, 8, 0x020024C4),
            (3, 6, 0x020024DB), (4, 8, 0x020024C4), (5, 6, 0x020024DB), (6, 6, 0x020024DB),
        ):
            mu.mem_write(0x07FEAED0, struct.pack('<I', fmt))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, k + 1, k + 1))
            mu.mem_write(HUD_PARAM + 0x3C, struct.pack('<I', 0))
            run64(0x18B470C, HUD_PARAM, native_id, stop=0x18B4710)
            got_hud = struct.unpack('<I', mu.mem_read(HUD_PARAM + 0x3C, 4))[0]
            assert got_hud == 0x03003202 + k * 4, (k, hex(got_hud))
        # Negative controls: Photo dial, S&Q, native selected=0, LiveView text-only (0xFFFFFFFF),
        # and non-96x32 icon rows (e.g. 0x02003902) -> preserve native HUD icon untouched
        for sw, exp_m, sel, native_id in (
            (0, 7, 1, 0x020024DB),
            (1, 10, 1, 0x020024DB),
            (1, 7, 0, 0x020024DB),
            (1, 7, 1, 0xFFFFFFFF),
            (1, 7, 1, 0x02003902),
        ):
            mu.mem_write(0x08002328, struct.pack('<I', sw))
            mu.mem_write(0x08002E68, struct.pack('<I', exp_m))
            mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
            mu.mem_write(HUD_PARAM + 0x3C, struct.pack('<I', 0))
            run64(0x18B470C, HUD_PARAM, native_id, stop=0x18B4710)
            got_hud = struct.unpack('<I', mu.mem_read(HUD_PARAM + 0x3C, 4))[0]
            assert got_hud == native_id, (sw, exp_m, sel, hex(got_hud))
        cases.append('ext_all_28_icons_menu_hud_main1_unicorn_verified')
        # NTSC 5.8K 47.952p OSD bitmap icons (0x18B4D88), text HUD (0x18B4F4C), Main1 text (0x227A368) & Main1/Fn icons
        poc_icon_calls.clear()
        poc_icon_fbs.clear()
        mu.mem_write(0x08003548, struct.pack('<I', 0))  # NTSC
        mu.mem_write(0x07FEAF48, struct.pack('<I', 0))  # hs4k_rate = 60p
        mu.mem_write(0x07FEAF98, struct.pack('<I', 0))  # hd_rate = 60p
        mu.mem_write(0x08002328, struct.pack('<I', 1))
        mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
        mu.mem_write(0x08002E68, struct.pack('<I', 7))
        mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 4, 4))  # sel=4 (5.8K 4K 48p)
        fps48_got = []
        for native_fps_id in (0x0200293E, 0x020045E6, 0x02003520):
            mu.mem_write(HUD_PARAM + 0x3C, struct.pack('<I', 0))
            run64(0x18B4D88, HUD_PARAM, native_fps_id, stop=0x18B4D8C)
            rid = struct.unpack('<I', mu.mem_read(HUD_PARAM + 0x3C, 4))[0]
            assert rid != native_fps_id and (rid >> 16) == 0x0300, (hex(native_fps_id), hex(rid))
            fps48_got.append(rid)
        assert len([c for c in poc_icon_calls if c[0] == 'create']) == 5, poc_icon_calls
        assert [(c[1], c[2]) for c in poc_icon_calls if c[0] == 'param'] == [(40, 32), (76, 32), (30, 22), (80, 60), (80, 60)]
        assert len(poc_icon_fbs) == 5
        for fb_w, fb_h, fb_bytes in poc_icon_fbs:
            pxs = struct.unpack(f'<{fb_w * fb_h}H', fb_bytes)
            assert sum(1 for px in pxs if px != 0) > 100
        # Main1/Fn items 149 (HS4K 60p) & 170 (SHD 60p) return white/orange 48p icons + "48p" text
        m1_n48 = run64(syms['ext_k32_item_res'], 149, 1)
        m1_s48 = run64(syms['ext_k32_item_res'], 149, 2)
        assert m1_n48 and m1_s48 and m1_n48 != m1_s48 and (m1_n48 >> 16) == 0x0300
        mu.mem_write(0x07FEAED0, struct.pack('<I', 8))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 5, 5))  # sel=5 (5.8K HD 48p)
        assert run64(syms['ext_k32_item_res'], 170, 0) == 0x02010001
        assert run64(syms['ext_k32_item_res'], 170, 1) == m1_n48
        assert run64(syms['ext_k32_item_res'], 170, 2) == m1_s48
        # Text HUD hook (0x18B4F4C -> ext_hud_fps_text_hook -> 0x1856CFC): "60"->"48", "59"->"47", "94"->"95"
        TXT_IN = 0x09141580
        for s_in, s_exp in ((b'60\x00', b'48'), (b'59\x00', b'47'), (b'94\x00', b'95'), (b'24\x00', b'24')):
            mu.mem_write(TXT_IN, s_in)
            run64(0x18B4F4C, 0x09141600, TXT_IN, stop=0x1856CFC)
            assert mu.reg_read(UC_ARM64_REG_PC) == 0x1856CFC
            out_s = bytes(mu.mem_read(mu.reg_read(UC_ARM64_REG_X1), 8)).split(b'\x00', 1)[0]
            assert out_s == s_exp, (s_in, out_s)
        # Main1 FPS text hook (0x227A368): 0x0200A8D6 -> 0x02010001 ("48p"), 0x0204E85B -> 0x02010002 ("47.95p")
        M1_TXT = 0x09141500
        for in_id, exp_id, exp_str in (
            (0x0200A8D6, 0x02010001, '48p'),
            (0x0204E85B, 0x02010002, '47.95p'),
            (0x0200A901, 0x0200A901, None),
        ):
            mu.mem_write(M1_TXT + 0x30, struct.pack('<I', 0))
            mu.reg_write(UC_ARM64_REG_X22, M1_TXT)
            run64(0x227A368, in_id, stop=0x227A36C)
            got_id = struct.unpack('<I', mu.mem_read(M1_TXT + 0x30, 4))[0]
            assert got_id == exp_id, (hex(in_id), hex(got_id))
            if exp_str is not None:
                set_text_calls.clear()
                run64(0x18C4C38, 0x09000123, got_id, stop=0x18C4C3C)
                assert set_text_calls == [exp_str], set_text_calls
        # Stage 2a NTSC 4K 3:2 (sel=6) reuses 48p icons cleanly
        mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 6, 6))  # sel=6 (4K 3:2 48p)
        for idx_i, native_fps_id in enumerate((0x0200293E, 0x020045E6, 0x02003520)):
            mu.mem_write(HUD_PARAM + 0x3C, struct.pack('<I', 0))
            run64(0x18B4D88, HUD_PARAM, native_fps_id, stop=0x18B4D8C)
            assert struct.unpack('<I', mu.mem_read(HUD_PARAM + 0x3C, 4))[0] == fps48_got[idx_i]
        assert run64(syms['ext_k32_item_res'], 149, 1) == m1_n48
        # Negative control: PAL sel=4 preserves native 50p/60p OSD icons & Main1 text untouched
        mu.mem_write(0x08003548, struct.pack('<I', 1))  # PAL
        mu.mem_write(0x07FEAF48, struct.pack('<I', 1))  # hs4k_rate = 50p
        mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 4, 4))
        for native_fps_id in (0x0200293E, 0x020045E6, 0x02003520, 0x0200293C):
            mu.mem_write(HUD_PARAM + 0x3C, struct.pack('<I', 0))
            run64(0x18B4D88, HUD_PARAM, native_fps_id, stop=0x18B4D8C)
            assert struct.unpack('<I', mu.mem_read(HUD_PARAM + 0x3C, 4))[0] == native_fps_id
        mu.mem_write(M1_TXT + 0x30, struct.pack('<I', 0))
        mu.reg_write(UC_ARM64_REG_X22, M1_TXT)
        run64(0x227A368, 0x0200A8D6, stop=0x227A36C)
        assert struct.unpack('<I', mu.mem_read(M1_TXT + 0x30, 4))[0] == 0x0200A8D6
        # Restore PAL/rate defaults before next icon-registration test
        mu.mem_write(0x07FEAF48, struct.pack('<I', 1))
        mu.mem_write(0x07FEAF98, struct.pack('<I', 1))
        cases.append('ntsc_48p_osd_icons_text_and_main1_verified')
        # First-time Fn / Custom Key Screen 212 (black-belt) entry must lazily register icons
        # even if Menu / Main1 / HUD has never been opened yet (clear icon slot arrays for fresh boot sim).
        poc_icon_calls.clear()
        poc_icon_fbs.clear()
        mu.mem_write(0x08F60000 + 0x4D8, bytes(0x400))  # zero icon_img_data/ids + icons_tried
        for k in range(7):
            row_base = 0x08F60000 + 24 + 192 + (k + 1) * 128
            mu.mem_write(row_base + 12, struct.pack('<I', 0x020024D5))
        mu.mem_write(0x08002328, struct.pack('<I', 1))
        mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
        mu.mem_write(0x08002E68, struct.pack('<I', 7))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 0))
        mu.mem_write(LIST_BUF, bytes(64))
        assert run64(0x1C09EE4, 0x0900C000, 34, LIST_BUF, 256, stop=0x1C09EE8) == len(ext_merged_expected)
        assert len([c for c in poc_icon_calls if c[0] == 'create']) == 28, len(poc_icon_calls)
        assert struct.unpack('<I', mu.mem_read(0x08F60000 + 2260, 4))[0] == 0xFF
        for k in range(7):
            row_base = 0x08F60000 + 24 + 192 + (k + 1) * 128
            row_icon = struct.unpack('<I', mu.mem_read(row_base + 12, 4))[0]
            assert row_icon == 0x03003201 + k * 4, (k, hex(row_icon))
        # Second Screen 212 entry must hit the fast path (idempotent, no duplicate createImage)
        assert run64(0x1C09EE4, 0x0900C000, 34, LIST_BUF, 256, stop=0x1C09EE8) == len(ext_merged_expected)
        assert len([c for c in poc_icon_calls if c[0] == 'create']) == 28, len(poc_icon_calls)
        # P2-3: Per-slot retry without leaking already-registered slots: clear ONLY 1 HUD slot + icons_tried=0,
        # re-enter Screen 212, and assert ONLY 1 createImage call is issued (28 -> 29, NOT 28 -> 56)!
        mu.mem_write(0x08F60000 + 0x6B8, struct.pack('<I', 0))  # hud_icon_ids[0] = 0
        mu.mem_write(0x08F60000 + 2260, struct.pack('<I', 0))   # icons_tried = 0
        assert run64(0x1C09EE4, 0x0900C000, 34, LIST_BUF, 256, stop=0x1C09EE8) == len(ext_merged_expected)
        assert len([c for c in poc_icon_calls if c[0] == 'create']) == 29, len(poc_icon_calls)
        assert struct.unpack('<I', mu.mem_read(0x08F60000 + 2260, 4))[0] == 0xFF
        # 0x187B350 (view_fn_menu_item::draw_icon) must remain stock (strb w1, [x0, #0x44]) so
        # Fn SubBelt preview of native formats never gets blindly hijacked; instead 0x1C1551C
        # (menu_get_item_grid_icon_resid) lazily registers icons and resolves r[8] via ext_bb_selected_item.
        assert struct.unpack('<I', mu.mem_read(0x187B350, 4))[0] == 0x39011001
        poc_icon_calls.clear()
        mu.mem_write(0x08F60000 + 0x4D8, bytes(0x400))  # fresh-boot icon clear
        for k in range(7):
            row_base = 0x08F60000 + 24 + 192 + (k + 1) * 128
            mu.mem_write(row_base + 32, struct.pack('<I', 0x02003A78))
        mu.mem_write(0x08002328, struct.pack('<I', 1))
        mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
        mu.mem_write(0x08002E68, struct.pack('<I', 7))
        mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 2, 2))  # 3.5K OG active on cold boot
        assert run64(0x1C1551C, 34, stop=0x1C15520) == 5595
        assert len([c for c in poc_icon_calls if c[0] == 'create']) == 28, len(poc_icon_calls)
        assert struct.unpack('<I', mu.mem_read(0x08F60000 + 2260, 4))[0] == 0xFF
        for k in range(7):
            row_base = 0x08F60000 + 24 + 192 + (k + 1) * 128
            row_m1n = struct.unpack('<I', mu.mem_read(row_base + 32, 4))[0]
            assert row_m1n == 0x03003203 + k * 4, (k, hex(row_m1n))
        cases.append('ext_fn_screen212_first_open_icon_registration_verified')

        # Fault-injection regressions for P0-1/P0-2/P2-2 & partial-retry handling:
        # Clear a single slot (hud_icon_ids[0] @ +0x6B8, img @ +0x5D8) and inject failures one by one.
        HUD0_IMG = 0x08F60000 + 0x5D8
        MENU0_IMG = 0x08F60000 + 0x4D8
        M1N0_IMG = 0x08F60000 + 0x6D8
        ICONS_TRIED_VA = 0x08F60000 + 0x8D4
        mu.mem_write(0x08002328, struct.pack('<I', 1))
        mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
        mu.mem_write(0x08002E68, struct.pack('<I', 7))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 0))

        # (a) createImage returns 0 -> dtor called, no lock/unlock
        # (b) sys_get returns 0 -> dtor called, no lock/unlock
        # (c) get_internal returns 0 -> dtor called, no lock/unlock
        # (d) BMP_WriteLockBits returns 0 with pixels==NULL (P0-1) -> unlock FIRST, then dtor
        # (e) BMP_WriteLockBits returns -1 -> NO unlock, dtor called
        for fault_name, fault_cfg, exp_tail in (
            ('create_fail', {'create_ret': 0}, [('create', HUD0_IMG), ('dtor', HUD0_IMG)]),
            ('sys_get_null', {'sys_get_ret': 0}, [('create', HUD0_IMG), ('dtor', HUD0_IMG)]),
            ('get_internal_null', {'get_internal_ret': 0}, [('create', HUD0_IMG), ('dtor', HUD0_IMG)]),
            ('lock_ok_null_px', {'lock_rc': 0, 'lock_px': 0}, [
                ('create', HUD0_IMG), ('lock', 0x22220000, 0xFFFFFFFF),
                ('unlock', 0x22220000), ('dtor', HUD0_IMG),
            ]),
            ('lock_err', {'lock_rc': -1, 'lock_px': 0}, [
                ('create', HUD0_IMG), ('lock', 0x22220000, 0xFFFFFFFF), ('dtor', HUD0_IMG),
            ]),
        ):
            poc_icon_calls.clear()
            icon_fault.clear()
            icon_fault.update(fault_cfg)
            mu.mem_write(0x08F60000 + 0x6B8, struct.pack('<I', 0))  # hud_icon_ids[0] = 0
            mu.mem_write(ICONS_TRIED_VA, struct.pack('<I', 1))
            run64(0x1C09EE4, 0x0900C000, 34, LIST_BUF, 256, stop=0x1C09EE8)
            assert poc_icon_calls[2:] == exp_tail, (fault_name, poc_icon_calls)
            assert struct.unpack('<I', mu.mem_read(0x08F60000 + 0x6B8, 4))[0] == 0
            assert struct.unpack('<I', mu.mem_read(ICONS_TRIED_VA, 4))[0] == 2

        # (f) getResID returns 0 or 0xFFFFFFFF across Menu, HUD, and Main1 (ext_reg_m1_one) -> dtor called
        for slot_name, id_off, img_va, bad_rid in (
            ('menu_rid0', 0x5B8, MENU0_IMG, 0),
            ('hud_rid_ff', 0x6B8, HUD0_IMG, 0xFFFFFFFF),
            ('m1_rid_ff', 0x7B8, M1N0_IMG, 0xFFFFFFFF),
        ):
            poc_icon_calls.clear()
            icon_fault.clear()
            icon_fault['res_id'] = bad_rid
            # Restore all IDs to non-zero first, then clear only target slot
            for base_off in (0x5B8, 0x6B8, 0x7B8, 0x8B8):
                mu.mem_write(0x08F60000 + base_off, struct.pack('<7I', *range(0x03004001, 0x03004008)))
            mu.mem_write(0x08F60000 + id_off, struct.pack('<I', 0))
            mu.mem_write(ICONS_TRIED_VA, struct.pack('<I', 1))
            run64(0x1C09EE4, 0x0900C000, 34, LIST_BUF, 256, stop=0x1C09EE8)
            assert poc_icon_calls[-3:] == [
                ('unlock', 0x22220000), ('get_res_id', img_va), ('dtor', img_va),
            ], (slot_name, poc_icon_calls)
            assert struct.unpack('<I', mu.mem_read(0x08F60000 + id_off, 4))[0] == 0
            assert struct.unpack('<I', mu.mem_read(ICONS_TRIED_VA, 4))[0] == 2

        # (g) Early-bail semantics: st==0 && k==0 create fail bails after 1 attempt;
        #     retry st==1 continues past failed menu[0] and registers hud[0]!
        for base_off in (0x5B8, 0x6B8, 0x7B8, 0x8B8):
            mu.mem_write(0x08F60000 + base_off, struct.pack('<7I', *range(0x03004001, 0x03004008)))
        mu.mem_write(0x08F60000 + 0x5B8, struct.pack('<I', 0))  # icon_ids[0] = 0
        mu.mem_write(0x08F60000 + 0x6B8, struct.pack('<I', 0))  # hud_icon_ids[0] = 0
        poc_icon_calls.clear()
        icon_fault.clear()
        icon_fault['create_fn'] = lambda p: 0 if p == MENU0_IMG else 1
        mu.mem_write(ICONS_TRIED_VA, struct.pack('<I', 0))
        run64(0x1C09EE4, 0x0900C000, 34, LIST_BUF, 256, stop=0x1C09EE8)
        assert [c for c in poc_icon_calls if c[0] == 'create'] == [('create', MENU0_IMG)]
        assert struct.unpack('<I', mu.mem_read(ICONS_TRIED_VA, 4))[0] == 1
        assert struct.unpack('<I', mu.mem_read(0x08F60000 + 0x6B8, 4))[0] == 0

        poc_icon_calls.clear()
        run64(0x1C09EE4, 0x0900C000, 34, LIST_BUF, 256, stop=0x1C09EE8)
        assert [c for c in poc_icon_calls if c[0] == 'create'] == [('create', MENU0_IMG), ('create', HUD0_IMG)]
        assert ('dtor', MENU0_IMG) in poc_icon_calls
        assert struct.unpack('<I', mu.mem_read(0x08F60000 + 0x5B8, 4))[0] == 0
        assert struct.unpack('<I', mu.mem_read(0x08F60000 + 0x6B8, 4))[0] != 0
        assert struct.unpack('<I', mu.mem_read(ICONS_TRIED_VA, 4))[0] == 2
        icon_fault.clear()

        # (h) P2-2: ext_lzss_dec rejects d==0 and d>di by zero-filling remaining dst without OOB read
        LZSS_SRC, LZSS_DST = 0x0900EC00, 0x0900ED00
        for bad_name, stream, exp_prefix in (
            ('d_zero', bytes([0x02, 0x5A, 0x00, 0x00]), bytes([0x5A])),
            ('d_gt_di', bytes([0x02, 0x5A, 0x00, 0x05]), bytes([0x5A])),
        ):
            mu.mem_write(LZSS_SRC, stream)
            mu.mem_write(LZSS_DST, bytes([0xAA] * 16))
            run64(syms['ext_lzss_dec'], LZSS_SRC, LZSS_DST, 16)
            got = bytes(mu.mem_read(LZSS_DST, 16))
            assert got == exp_prefix + bytes(16 - len(exp_prefix)), (bad_name, got.hex())
        cases.append('ext_icon_fault_injection_and_lzss_bounds_verified')

    # 5. Verify static libmpr.so 3.5K OG + AV-CAM.BIN + battery soft-cert bypass Unicorn execution
    cases.extend(verify_libmpr_35k(ap_dir / 'lib/libmpr.so', meta['libmpr_35k']))
    cases.extend(verify_av_cam_35k_unicorn(av_plan))
    cases.extend(verify_battery_cert_unicorn(official_raw, raw))

    return {
        'status': 'PASS',
        'appfw_sha256': meta['files']['lib/appFw.so']['output_sha256'],
        'libmpr_sha256': meta['files']['lib/libmpr.so']['output_sha256'],
        'cases': cases,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ap-dir', type=Path, default=ROOT / 'build/dev/ap-lut-dev')
    parser.add_argument('--lut-storage', choices=('setting', 'cert', 'cert-link'), default='setting')
    parser.add_argument('--fast', action='store_true', help='Compatibility flag (all checks run in <2s)')
    args = parser.parse_args()
    print(json.dumps(verify_ap(args.ap_dir.resolve(), check_wires=not args.fast, lut_storage=args.lut_storage), indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
