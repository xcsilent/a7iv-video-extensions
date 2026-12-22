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
from pathlib import Path
import struct

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_INTR
from unicorn.arm64_const import (
    UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3, UC_ARM64_REG_X4,
    UC_ARM64_REG_X5, UC_ARM64_REG_X8, UC_ARM64_REG_X19, UC_ARM64_REG_X20, UC_ARM64_REG_X21,
    UC_ARM64_REG_X26, UC_ARM64_REG_X27, UC_ARM64_REG_X29, UC_ARM64_REG_SP, UC_ARM64_REG_X30, UC_ARM64_REG_PC,
    UC_ARM64_REG_W0, UC_ARM64_REG_W1, UC_ARM64_REG_W2, UC_ARM64_REG_W3, UC_ARM64_REG_W5,
    UC_ARM64_REG_W6, UC_ARM64_REG_W7, UC_ARM64_REG_W8, UC_ARM64_REG_W11, UC_ARM64_REG_W12,
    UC_ARM64_REG_W14, UC_ARM64_REG_W15, UC_ARM64_REG_W17, UC_ARM64_REG_W19, UC_ARM64_REG_W21,
    UC_ARM64_REG_W24, UC_ARM64_REG_W25, UC_ARM64_REG_S0,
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
    assert loads[1]['p_vaddr'] == 0x2FA448 and loads[1]['p_memsz'] == 0x164A40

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
        (0, 5, 3840, 2160, 3840, 2160), (1, 5, 3840, 2160, 3456, 2304),
        (0, 7, 3840, 2160, 3840, 2160), (1, 7, 3840, 2160, 3456, 2304),
        (0, 6, 1920, 1080, 1920, 1080), (1, 6, 1920, 1080, 1728, 1152),
        (0, 11, 1280, 720, 1280, 720),  (1, 11, 1280, 720, 1152, 768),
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

    return ['libmpr_35k_elf_memsz_and_proxy_patches_verified', 'libmpr_35k_rec_proxy_pb_and_nrt_xml_unicorn_verified']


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

    # 5) get_aspect_ratio fallthrough (0x2354E4): accepts all four 3:2 sizes, rejects others to 0x27274C
    for w, h in ((3456, 2304), (3840, 2560), (1728, 1152), (1152, 768)):
        run_av(0x2354E4, 0x23552C, {UC_ARM64_REG_W19: w, UC_ARM64_REG_W21: h, UC_ARM64_REG_W0: 6})
        assert mu.reg_read(UC_ARM64_REG_W0) == 1, (w, h)
    run_av(0x2354E4, 0x27274C, {UC_ARM64_REG_W19: 1728, UC_ARM64_REG_W21: 1080, UC_ARM64_REG_W0: 6})
    assert mu.reg_read(UC_ARM64_REG_PC) == 0x27274C

    return ['av_cam_35k_main_and_proxy_unicorn_verified']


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
    bb_reply_err = [0]
    load_handle = 0x8454
    load_size = 48128
    dmm_opens = []
    mpr_rec_calls = []
    resync_calls = []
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
            assert (uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF) == 0x92AE085A
            sent_uipc.append(struct.unpack('<14I', uc.mem_read(uc.reg_read(UC_ARM64_REG_X1), 56)))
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
            sent_infra.append(bytes(uc.mem_read(uc.reg_read(UC_ARM64_REG_X1), sz)))
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr == 0x35ED960:
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        elif addr in (0x24EF9BC, 0x24F1014):
            resync_calls.append(addr)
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
        mu.emu_start(va, stop, timeout=1_000_000)
        return mu.reg_read(UC_ARM64_REG_W0)

    for limit in (2, 3, 19):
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

    # Verify Custom Key/Dial Set col19 unlocks (DisplayLUTSwitch 0x59c + SelectLUT 0x1f5)
    # both statically against *item_ea/col0 reference and by running native sub_1C17B78 in Unicorn.
    ck_rows = {row['name']: row for row in lut['custom_key_col19']}
    assert set(ck_rows) == {'DisplayLUTSwitch_0x59c', 'SelectLUT_0x1f5'}
    # Fake util_instance object & vtable for sub_1C17B78:
    #   +1248 (0x4E0): get_model_col -> returns 19
    #   +2808 (0xAF8): is_menu_enabled -> returns 1
    CK_OBJ, CK_VT, CK_STUBS = 0x0900C000, 0x0900C100, 0x0900D000
    mu.mem_write(CK_OBJ, struct.pack('<Q', CK_VT))
    mu.mem_write(CK_STUBS, struct.pack('<6I', 0x52800260, 0xD65F03C0, 0x52800020, 0xD65F03C0, 0x2A0003E0, 0xD65F03C0))
    mu.mem_write(CK_VT + 1248, struct.pack('<Q', CK_STUBS))
    mu.mem_write(CK_VT + 2808, struct.pack('<Q', CK_STUBS + 8))
    # Intercept sub_1C17824 (menu_id -> logical_id) inside sub_1C17B78 without needing C++ rb_tree init.
    ck_mid_to_lid = {0x59C: 0x586, 0x1F5: 0x1E9}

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
        ):
            assert int(ck_rows[name]['item_va'], 16) == item_va
            assert int(ck_rows[name]['va'], 16) == col19_va
            assert struct.unpack_from('<I', official_raw, item_va)[0] == exp_mid
            assert official_raw[col19_va:col19_va + 14] == b'\x00' * 14
            assert raw[col19_va:col19_va + 14] == exp_flags
            assert raw[item_va + 4:item_va + 18] == exp_flags  # matches col 0 reference
            for mtype in range(8, 22):
                got = run64(0x1C17B78, CK_OBJ, mtype, item_va)
                exp = 1 if mtype in exp_mtypes else 0
                assert got == exp, (name, mtype, got, exp)
    finally:
        mu.hook_del(h_ck)
    cases.append('lut_custom_key_col19_verified')

    A1, A2 = 0x09009000, 0x09009100
    def set_model(shoot_mode=3, log_sh=1, gamut=0, pp=0, iso=14, iso_min=5, iso_max=26, display_lut=0,
                  still_movie_sw=None, direct_rec=1):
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

    # Verify 33 option-row gates + User1 index 3
    assert len(lut['menu_opt_col19']) == 33
    enabled_sel = [
        struct.unpack_from('<I', raw, 0x3FD6170 + i * 0x80 + 4)[0]
        for i in range(19)
        if struct.unpack_from('<H', raw, 0x3FD6170 + i * 0x80 + 0x6A)[0] == 1
    ]
    assert len(enabled_sel) == 19 and enabled_sel.index(0x87A) == 3
    cases.append('lut_33_option_rows_and_user1_idx3')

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
    # Subsequent calls verify the new dual-core sentinel hook in a single page.
    av_syscalls.clear()
    assert run64(syms['ext_ensure_av_cam_35k']) == 1
    assert [c for c in av_syscalls if c[0] == 'mmap'] == [('mmap', '0x40121b000', '0x1000')]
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
    # 4b) Patched libmpr (S35-4K-OG enc_h hook + expanded PH1.p_memsz=0x164A40):
    #     First confirm stale 6.03 libmpr word (0x94085CC6 at +0xD2B7C) is rejected!
    mu.mem_write(FAKE_MPR + 0x78, struct.pack('<II', 1, 6))       # PT_LOAD, RW
    mu.mem_write(FAKE_MPR + 0x88, struct.pack('<Q', 0x2FA448))    # p_vaddr
    mu.mem_write(FAKE_MPR + 0xA0, struct.pack('<Q', 0x164A40))    # p_memsz
    mu.mem_write(FAKE_MPR + 0xD2B7C, struct.pack('<I', 0x94085CC6))
    run64(0x361E568, REC, stop=0x361E56C)
    assert struct.unpack('<I', mu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0, 'Guard failed on stale 6.03 libmpr!'
    mu.mem_write(FAKE_MPR + 0xD2B7C, struct.pack('<I', 0x94085CC9))
    for pal_val, rate_val, fmt_val, sel, comb_in, qual_in, exp_flag in (
        (0, 0, 6, 2, 5, 35, 1), (0, 0, 6, 2, 7, 22, 1),
        (1, 1, 6, 6, 5, 35, 2), (1, 1, 6, 6, 7, 22, 2),
        (0, 0, 6, 6, 5, 35, 0),  # S35 4K OG requires PAL -> inactive in NTSC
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
    cases.append('zero_8k_format6_wire_and_s35_lock_verified')

    # 4e) VDT Proxy output pin hook (0x35BD250 -> ext_vdt_proxy_pin_fmt)
    VDT_ARG, VDT_FP = 0x0900E400, 0x0900E800
    for pal_val, rate_val, exp_mode, fmt_val, sel, proxy_idx, exp_w, exp_h in (
        (0, 0, 5, 6, 2, 0, 1728, 1152),  # 3.5K OG + HEVC Proxy -> 1728x1152
        (0, 0, 5, 6, 2, 1, 1152, 768),   # 3.5K OG + AVC Proxy  -> 1152x768
        (1, 1, 5, 6, 6, 0, 1728, 1152),  # S35 4K OG (PAL) + HEVC Proxy -> 1728x1152
        (1, 1, 5, 6, 6, 1, 1152, 768),   # S35 4K OG (PAL) + AVC Proxy  -> 1152x768
        (0, 0, 5, 6, 6, 0, 1920, 1080),  # S35 4K OG (NTSC) -> inactive, stock 1920x1080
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
    cases.append('vdt_proxy_pin_format_32_hook_verified')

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

        # Frame-rate restriction: sel=5 blocks XAVC S HD non-50p (131..135), NOT HS4K 24p (117);
        # sel=4 blocks HS4K 24p (117), NOT XAVC S HD (131..135)
        mu.mem_write(0x08002E68, struct.pack('<I', 5))
        mu.mem_write(0x08F60008, struct.pack('<II', 5, 5))
        for idx in range(131, 136):
            assert run64(0x1C9F054, idx) == syms['ext_always_blocked'], ('58k_hd_block', idx)
        assert run64(0x1C9F054, 117) == 0x1C9F058
        mu.mem_write(0x08F60008, struct.pack('<II', 4, 4))
        assert run64(0x1C9F054, 117) == syms['ext_always_blocked']
        for idx in range(131, 136):
            assert run64(0x1C9F054, idx) == 0x1C9F058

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
        # NTSC negative guard: neither sel=4 nor sel=5 may activate in NTSC
        mu.mem_write(0x08003548, struct.pack('<I', 0))
        mu.mem_write(0x07FEAF48, struct.pack('<I', 0))
        mu.mem_write(0x07FEAF98, struct.pack('<I', 0))
        for sel, base_fmt in ((4, 6), (5, 8)):
            mu.mem_write(0x07FEAED0, struct.pack('<I', base_fmt))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
            mu.mem_write(REQ, struct.pack('<8I', 55, 1, 1, 1, 0, 0, 0, 0))
            run64(0x359F2CC, REQ, stop=0x359F2D0)
            assert struct.unpack('<8I', mu.mem_read(REQ, 32)) == (55, 1, 1, 1, 0, 0, 0, 0)
        cases.append('hs58k_4k_and_xavc_s_hd_profiles_verified')

    # 4g) Scheme A: Screen 749 merged File Format list (0x221F658/0x2221878/0x2221054/0x2221214/0x2221A00)
    #     + Main1 File Format tile display (0x18A5AFC) with strict tab & Photo/S&Q/Timelapse/Direct-Rec isolation
    mu.mem_map(0x07E59000, 0x2000)  # ext_layout1 tab_types array at 0x7E59878
    mu.mem_write(0x07E59878, struct.pack('<8I', 0, 1, 2, 3, 4, 5, 6, 7))  # 0=MyMenu, 1=Main, 2=Shooting
    mu.mem_write(0x07FE6258, struct.pack('<I', 1))  # Main tab active (主 -> 主1)
    ext_items_expected = (
        (5594, 5595, 5596, 5597, 5598, 5599) if ext.get('rows', 0) >= 7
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
        for sel, fmt in ((1, 6), (2, 6), (3, 8)) + (((4, 6), (5, 8)) if ext.get('hs58k') else ()) + (((6, 6),) if ext.get('rows', 0) >= 7 else ()):
            mu.mem_write(0x07FEAED0, struct.pack('<I', fmt))
            mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
            assert run64(hook_va, 34, stop=hook_va + 4) == 5593 + sel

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
    ) + (((0x0200FFFD, '5.8K>4K\n1.2x'), (0x0200FFFE, '5.8K>HD\n1.2x')) if ext.get('hs58k') else ()) + (((0x0200FFFF, '5K>4K\nS35 3:2'),) if ext.get('rows', 0) >= 7 else ())
    set_text_calls.clear(); set_id_calls.clear()
    for sid, _ in m1_sids:
        run64(0x18C4C38, 0, sid, stop=0x18C4C3C)
    assert set_text_calls == [s for _, s in m1_sids], set_text_calls
    assert set_id_calls == []

    # Active Movie mode: File Format icon 0x02003A78 (HS4K) & 0x02003A7F (SHD) render via a1+157800
    mu.mem_write(0x08002328, struct.pack('<I', 1))
    mu.mem_write(0x07FE28D8, struct.pack('<I', 1))
    mu.mem_write(0x08002E68, struct.pack('<I', 7))
    for sel, fmt, icon_id, orient, exp_font in (
        (1, 6, 0x02003A78, 0, 0x0207A01A),
        (2, 6, 0x02003A78, 2, 0x0207A00D),
        (3, 8, 0x02003A7F, 0, 0x0207A01A),
    ) + (((4, 6, 0x02003A78, 0, 0x0207A01A), (5, 8, 0x02003A7F, 2, 0x0207A00D)) if ext.get('hs58k') else ()) + (((6, 6, 0x02003A78, 0, 0x0207A01A),) if ext.get('rows', 0) >= 7 else ()):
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
        assert run64(0x2230C60, 34, idx_off, stop=0x2230C64) == item_id, (idx_off, item_id)
    assert run64(0x2230C60, 34, len(ext_merged_expected), stop=0x2230C64) == 11062
    assert run64(0x2230C60, 35, 1, stop=0x2230C64) == 1002
    # When current_menu != 34 (e.g. menu 1567), extended items fall back to native index (0)
    mu.mem_write(CUR_MENU_ID_ADDR, struct.pack('<I', 1567))
    assert run64(0x1C0C0B8, 0x0900C000, 5594, stop=0x1C0C0BC) == 0
    assert run64(0x1C02A2C, 5594, stop=0x1C02A30) == 0
    mu.mem_write(CUR_MENU_ID_ADDR, struct.pack('<I', 34))
    # Initial selected item on Screen 212 open (0x2231368)
    mu.mem_write(0x07FEAED0, struct.pack('<I', 6))
    mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, 0, 0))
    assert run64(0x2231368, 34, stop=0x223136C) == 136
    assert run64(0x2231368, 35, stop=0x223136C) == 1001
    for sel, fmt in ((1, 6), (2, 6), (3, 8)) + (((4, 6), (5, 8)) if ext.get('hs58k') else ()) + (((6, 6),) if ext.get('rows', 0) >= 7 else ()):
        mu.mem_write(0x07FEAED0, struct.pack('<I', fmt))
        mu.mem_write(0x08F60000, struct.pack('<4I', 1, 0, sel, sel))
        assert run64(0x2231368, 34, stop=0x223136C) == 5593 + sel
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
        assert run64(0x2230C60, 34, 5, stop=0x2230C64) == 11062
        if rdy:
            assert run64(0x2231368, 34, stop=0x223136C) == 136
    cases.append('screen212_black_belt_merged_file_format_verified')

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
        mu.mem_write(BRIDGE_VA, bytes(104))
        cases.append('raw_plugin_usb_ssd_bridge_hooks_verified')

    # 5. Verify static libmpr.so 3.5K OG + AV-CAM.BIN Unicorn execution
    cases.extend(verify_libmpr_35k(ap_dir / 'lib/libmpr.so', meta['libmpr_35k']))
    cases.extend(verify_av_cam_35k_unicorn(av_plan))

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
