"""Standalone Unicorn offline regression for lean 4K HS FULL (+ optional Custom LUT) CP firmware.

Zero dependency on legacy tools/probes/cp_native/. Exercises:
  1. All 14 format-dispatch & 0xA6 FULL selection cases (NTSC 60p, PAL 50p, photo, exit, reentry, rejection).
  2. Compact 64-byte hs4k_diag header at *k60_stream_bound (0x015643FC) for memdbg.
  3. Functional 5002 hooks: k60_full_output_selector, k60_pfr_read_group_row, k60_stream_subout2.
  4. All 8 VFX MLUT cases when vfx_mlut_custom_lut is enabled (incl. zero OOB write to VFX_SH1120_TBL).
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4,
    UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R10,
    UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R12, UC_ARM_REG_CPSR,
)

ROOT = Path(__file__).resolve().parents[4]
BASE = 0x108000
B = 0x11CF8B8
C = 0x11DE450
MODE_PLAN = B + 0x1130
DESIRED_STATE = 0x10FE5D0
REGS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)

# Frozen canonical 20-byte 0x4000 format wires (matching v147 AP output)
WIRES = {
    'fhd60':           bytes.fromhex('050000401b000000050000000000000000000100'),
    'super35_60':      bytes.fromhex('050000401b000000030000000000000000000000'),
    'ff4k30':          bytes.fromhex('050000401b000000030400000000000000000000'),
    'full60':          bytes.fromhex('050000401b0000000300000000000000000000a6'),
    'full50':          bytes.fromhex('050000401b0000000301000000000000000000a6'),
    'untagged_full60': bytes.fromhex('050000401b000000030000000000000000000000'),
    'wrong_full_tag':  bytes.fromhex('050000401b0000000300000000000000000000a5'),
}


def load_cp_uc(cp_dir: Path):
    meta = json.loads((cp_dir / 'manifest.json').read_text('utf-8'))
    cp_bin = (cp_dir / meta['output']).read_bytes()
    assert sha256(cp_bin).hexdigest() == meta['cp_sha256']
    syms = meta['parts']['resident']['symbols']

    mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    mu.mem_map(0x00108000, 0x01000000)  # CP ROM + low RAM (incl. 0x10FE5D0)
    mu.mem_write(BASE, cp_bin)
    mu.mem_map(0x01108000, 0x00600000)  # CP BSS/RAM (0x11CF8B8..0x1700000)
    mu.mem_map(0x01C50000, 0x00020000)  # VFX Last Job 0x1C5AB28
    mu.mem_map(0x01FF0000, 0x00010000)  # MLUT_LOOKS_TBL 0x01FFCC28
    mu.mem_map(0x02000000, 0x00080000)  # Heap + Stack + UIPC fixtures
    mu.mem_map(0xF4000000, 0x00700000)  # VFX/MLUT MMIO

    stream_va = int(meta['stream_va'], 16)
    stream_st = int(meta['stream_storage'], 16)
    stream_sz = meta['stream_reserved_bytes']
    mu.mem_write(stream_va, cp_bin[stream_st - BASE:stream_st - BASE + stream_sz])
    return mu, meta, cp_bin, syms


def verify_hs4k_core(cp_dir: Path) -> dict:
    mu, meta, _, syms = load_cp_uc(cp_dir)
    STOP = 0x0207F000
    SP = 0x02060000
    HEAP = [0x02010000]
    mu.mem_write(STOP, b'\x00\xbf\x00\xbf')

    def put32(a, v): mu.mem_write(a, struct.pack('<I', v & 0xFFFFFFFF))
    def get32(a): return struct.unpack('<I', mu.mem_read(a, 4))[0]

    def qualify(kind=7):
        put32(C, B); put32(C + 12, B + 0xDC8); put32(C + 16, B + 0x2520); put32(C + 92, B + 0x4C70)
        put32(B + 0x19F4, kind << 18)
        for off in (0x254, 0x1198, 0x1214, 0x2554):
            put32(B + off, 0)
        put32(B + 0x11A4, 3)
        mu.mem_write(0x143C8AB, b'\x00')
        mu.mem_write(B + 0x4CB1, b'\x00')
        mu.mem_write(0x143CA32, b'\x00\x00')

    desired = syms['k60_full_format_desired']
    snapshot = syms['k60_full_format_snapshot']
    bound = syms['k60_stream_bound']
    assert bound == 0x015643FC

    args = [C, 11, 22, 0, 0, 0, 0, 0, 0, 0, MODE_PLAN]
    stock_calls, accepted, copy_changed = [], [], [False]
    trace_checks = meta.get('cp_event_trace')
    trace_clock = [0]
    trace_calls = []

    def ret(val=None):
        if val is not None:
            mu.reg_write(UC_ARM_REG_R0, val & 0xFFFFFFFF)
        mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))

    def on_code(uc, addr, size, _):
        if addr == 0x580498:  # k60_native_alloc
            sz = (uc.reg_read(UC_ARM_REG_R0) + 7) & ~7
            p = HEAP[0]
            HEAP[0] += sz
            ret(p)
        elif addr == 0x580538:  # k60_native_free
            ret(0)
        elif addr == 0xA1C916:  # native plan builder
            mode = uc.reg_read(UC_ARM_REG_R0)
            out_p = struct.unpack('<I', uc.mem_read(uc.reg_read(UC_ARM_REG_SP) + 12, 4))[0]
            put32(out_p, mode)
            ret(0)
        elif addr == 0x42FEB4:  # stock select
            regs = [uc.reg_read(r) for r in REGS]
            sp = uc.reg_read(UC_ARM_REG_SP)
            assert regs + list(struct.unpack('<7I', uc.mem_read(sp, 28))) == args
            put32(MODE_PLAN, 0x0B20)
            stock_calls.append(1)
            ret(0x1234)
        elif addr == 0x304558:
            accepted.append(1)
            ret()
        elif addr == 0xA316B8:
            ret()
        elif addr == 0xACC4D8:
            ret(0x80020002)
        elif addr == 0x585FB8:
            dst, src, cnt = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)
            assert src == DESIRED_STATE and cnt == 0xD14
            uc.mem_write(dst, bytes(uc.mem_read(src, cnt)))
            if copy_changed[0]:
                put32(desired, get32(desired) + 4)
            ret(dst)
        elif addr == 0xAFC57E:  # native PFR row reader stub
            ret(0)
        elif trace_checks and addr == 0xACDFEE:  # substitute only the counter source
            trace_clock[0] += 1
            uc.reg_write(UC_ARM_REG_R1, 1)
            ret(trace_clock[0])
        elif trace_checks and addr in (0xA89C22, 0xA89B92):
            regs = (*REGS, UC_ARM_REG_R4, UC_ARM_REG_R8, UC_ARM_REG_R12)
            trace_calls.append((addr, [uc.reg_read(reg) for reg in regs], uc.reg_read(UC_ARM_REG_SP),
                                uc.reg_read(UC_ARM_REG_LR), uc.reg_read(UC_ARM_REG_CPSR) & 0xF80F0000))
            ret(0x11223344 if addr == 0xA89C22 else uc.reg_read(UC_ARM_REG_R0) + 8)

    mu.hook_add(UC_HOOK_CODE, on_code)

    def call(va, call_args=(), end=STOP):
        sp = SP
        if len(call_args) > 4:
            sp -= 4 * (len(call_args) - 4)
            sp &= ~7
            mu.mem_write(sp, struct.pack(f'<{len(call_args) - 4}I', *call_args[4:]))
        for r, v in zip(REGS, call_args[:4]):
            mu.reg_write(r, v & 0xFFFFFFFF)
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.reg_write(UC_ARM_REG_LR, STOP | 1)
        mu.emu_start(va | 1, end, timeout=2_000_000)
        return mu.reg_read(UC_ARM_REG_R0)

    qualify()
    msg_buf = 0x02068000

    def handler(wire):
        mu.mem_write(msg_buf, wire)
        call(0x3042E8, [msg_buf])

    def do_copy(at=0x7D50FA):
        call(at, [B, DESIRED_STATE, 0xD14], at + 4)
        put32(B + 0x11A4, get32(DESIRED_STATE + 0x28))

    def select():
        return call(0xA1E48E, args, 0xA1E492)

    cases = []
    for label in ('fhd60', 'super35_60', 'ff4k30'):
        handler(WIRES[label]); do_copy()
        assert not (get32(snapshot) & 3)
        assert select() == 0x1234 and get32(bound) == 0
        cases.append(f'{label}_original_dispatch')

    for label, at in (('full60', 0x7D50FA), ('full60_reentry', 0xA21E3A)):
        handler(WIRES['full60'])
        assert (get32(desired) & 3) == 2
        assert select() == 0x1234
        do_copy(at)
        assert get32(snapshot) == get32(desired)
        select()
        assert get32(MODE_PLAN) == 0x5002
        for off, nm in ((0x2C, 'execute'), (0x44, 'prepare'), (0x58, 'clear')):
            assert get32(MODE_PLAN + off) == syms['k60_stream_' + nm] | 1
        cases.append(f'{label}_5002_dispatch')
        qualify(1); assert select() == 0x1234
        cases.append(f'{label}_photo_uses_original_dispatch')
        qualify()
        handler(WIRES['fhd60']); assert select() == 0x1234
        do_copy(); assert select() == 0x1234
        cases.append(f'{label}_return_to_native_fhd')

    wrong_rate = bytearray(WIRES['full60']); wrong_rate[9] = 4
    handler(bytes(wrong_rate)); do_copy()
    assert select() == 0x1234 and not (get32(desired) & 3)
    cases.append('tagged_non_60p_original_dispatch')

    handler(WIRES['full60']); copy_changed[0] = True; do_copy()
    assert get32(snapshot) == 0 and select() == 0x1234
    cases.append('generation_changed_during_copy_original_dispatch')

    copy_changed[0] = False
    handler(WIRES['full50']); assert (get32(desired) & 3) == 2
    do_copy(); select(); assert get32(MODE_PLAN) == 0x5002
    cases.append('full50_5002_dispatch')
    handler(WIRES['fhd60']); do_copy(); assert select() == 0x1234

    handler(WIRES['untagged_full60']); do_copy()
    assert not (get32(snapshot) & 3) and select() == 0x1234
    cases.append('untagged_4k60_full_stays_on_native_dispatch')

    handler(WIRES['wrong_full_tag']); do_copy()
    assert not (get32(snapshot) & 3) and select() == 0x1234
    cases.append('old_full_tag_uses_original_dispatch')

    # Verify compact 64-byte hs4k_diag header at *k60_stream_bound
    st_ptr = get32(bound)
    assert st_ptr != 0
    diag = struct.unpack('<16I', mu.mem_read(st_ptr, 64))
    assert diag[0] == 0x4B345348, hex(diag[0])  # 'HS4K'
    assert diag[1] == meta['protocol_abi'] and diag[2] == int(meta['protocol_build'], 16)
    assert diag[3] == 3 and diag[4] == 0        # 3 selections, 0 errors
    assert (diag[5] & 1) == 0                   # exited cleanly to FHD
    assert diag[14] < 26000, diag[14]           # lean state_bytes (24,560 B vs old 63,976 B!)
    cases.append('hs4k_diag_header_verified')

    if trace_checks:
        sys.path.insert(0, str(ROOT / 'tools/memdbg'))
        from event_trace import CP_MARKER, RING_BYTES, cp_snapshot_ring, decode_ring
        job = 0x01A6D678
        mu.mem_map(job & ~0xFFF, 0x7000)
        ring_addr = (st_ptr + diag[14] + 63) & ~63
        marker_addr = ring_addr + ((RING_BYTES + 63) & ~63)
        assert ring_addr + 0x1880 <= st_ptr + diag[14] + trace_checks['extra_allocation_bytes']
        assert HEAP[0] >= ring_addr + 0x1880
        assert trace_clock[0] == 1

        def read_ring():
            marker = bytes(mu.mem_read(marker_addr, CP_MARKER.size))
            ring = bytes(mu.mem_read(ring_addr, RING_BYTES))
            return decode_ring(cp_snapshot_ring(marker + ring + marker))

        initial = read_ring()
        assert initial['session'] == 0x100000001 and initial['producer'] == 2
        assert initial['newest_sequence'] == 0
        flags = 0xA80F0000

        def trace_call(at, target, pointer, owner, status):
            args = [pointer, 0x1234, 0x5678, 0x9ABC]
            mu.reg_write(UC_ARM_REG_R4, owner)
            mu.reg_write(UC_ARM_REG_R8, status)
            mu.reg_write(UC_ARM_REG_R12, 0xDEADBEEF)
            mu.reg_write(UC_ARM_REG_CPSR, flags | 0x3F)
            expected_result = 0x11223344 if target == 0xA89C22 else pointer + 8
            assert call(at, args, at + 4) == expected_result
            assert trace_calls[-1] == (target, args + [owner, status, 0xDEADBEEF], SP, (at + 4) | 1, flags)

        owner = 0x11E6040
        put32(job + 0x1D8, 9)
        trace_call(0xA86D32, 0xA89C22, job, owner, 0)  # inactive epoch
        put32(st_ptr + 0x14, 3)
        trace_call(0xA86D32, 0xA89C22, job, owner + 4, 0)
        trace_call(0xA86D32, 0xA89C22, job + 4, owner, 0)
        assert trace_clock[0] == 1 and read_ring()['newest_sequence'] == 0
        trace_call(0xA86D32, 0xA89C22, job, owner, 0)
        trace_call(0xA86D7A, 0xA89B92, job, owner, 8)
        ring = read_ring()
        assert ring['trigger_sequence'] == 2 and ring['newest_sequence'] == 2
        assert [(e['kind'], e['status'], e['correlation'], e['arg0'], e['arg1'])
                for e in ring['events']] == [(6, 0, 0x100000009, job, 9), (7, 8, 0x100000009, job, 9)]
        put32(st_ptr + 0x14, diag[5])
        cases.append('cp_event_ring_and_native_call_passthrough_verified')

    # Verify k60_full_output_selector (UHD selector=3 for 5002, stock pass-through otherwise)
    src_buf = 0x02069000
    put32(src_buf, 0x5002)
    put32(src_buf + 0x2C, syms['k60_stream_execute'] | 1)
    put32(src_buf + 0x44, syms['k60_stream_prepare'] | 1)
    put32(src_buf + 0x74, 5)
    assert call(syms['k60_full_output_selector'], [src_buf]) == 3
    put32(src_buf, 0x0880)
    assert call(syms['k60_full_output_selector'], [src_buf]) == 5
    cases.append('full_output_selector_uhd_verified')

    # Verify k60_pfr_read_group_row (patches 0x25B480 -> 0x303600 for 0x3F0C)
    put32(0x1472ADC, 0x3F0C)
    pfr_tbl = 0x0206A000
    mu.mem_write(pfr_tbl, struct.pack('<10I', 0, 7, 1578, 0x25B480, 271, 0, 7, 1578, 0x25B480, 271))
    assert call(syms['k60_pfr_read_group_row'], [pfr_tbl + 20]) == 0
    assert get32(pfr_tbl + 12) == 0x303600 and get32(pfr_tbl + 32) == 0x303600
    cases.append('pfr_extent_sizing_verified')

    # Verify k60_calcrc_aspect_r3 (0x445DE6) & k60_calcrc_aspect_r0 (0x445E72)
    v7_buf = 0x0206B000
    mu.mem_write(v7_buf, bytes(0x100))
    put32(v7_buf, 0x5002)
    put32(v7_buf + 0x7C, 0)  # stock 16:9
    put32(0x0143C7BC, 0x08700F00)  # default 3840x2160
    put32(st_ptr + 0x3C, 0)        # diag.reserved = 0 (Route 1 auto)
    mu.reg_write(UC_ARM_REG_R10, v7_buf)
    mu.reg_write(UC_ARM_REG_R0, 0x11111111)
    mu.reg_write(UC_ARM_REG_R1, 0x22222222)
    mu.reg_write(UC_ARM_REG_R2, 0x33333333)
    mu.reg_write(UC_ARM_REG_R3, 0xDEAD)
    mu.reg_write(UC_ARM_REG_SP, SP)
    mu.reg_write(UC_ARM_REG_LR, STOP | 1)
    mu.emu_start(0x445DE6 | 1, 0x445DEA, timeout=1_000_000)
    assert mu.reg_read(UC_ARM_REG_R3) == 0
    assert mu.reg_read(UC_ARM_REG_R0) == 0x11111111 and mu.reg_read(UC_ARM_REG_R1) == 0x22222222

    # Open Gate 3840x2560 -> Route 1 native 3:2 (asp=2) on BOTH 0x445DE6 (R3) & 0x445E72 (R0)
    put32(0x0143C7BC, 0x0A000F00)
    mu.reg_write(UC_ARM_REG_R10, v7_buf)
    mu.reg_write(UC_ARM_REG_R3, 0xDEAD)
    mu.reg_write(UC_ARM_REG_SP, SP)
    mu.emu_start(0x445DE6 | 1, 0x445DEA, timeout=1_000_000)
    assert mu.reg_read(UC_ARM_REG_R3) == 2
    mu.reg_write(UC_ARM_REG_R10, v7_buf)
    mu.reg_write(UC_ARM_REG_R0, 0xDEAD)
    mu.reg_write(UC_ARM_REG_SP, SP)
    mu.emu_start(0x445E72 | 1, 0x445E76, timeout=1_000_000)
    assert mu.reg_read(UC_ARM_REG_R0) == 2

    # Route 2 override (diag.reserved == 2) -> keeps stock 16:9 (asp=0) even at 3840x2560
    put32(st_ptr + 0x3C, 2)
    mu.reg_write(UC_ARM_REG_R10, v7_buf)
    mu.reg_write(UC_ARM_REG_SP, SP)
    mu.emu_start(0x445DE6 | 1, 0x445DEA, timeout=1_000_000)
    assert mu.reg_read(UC_ARM_REG_R3) == 0

    # Non-0x5002 mode (0x0880) stays stock even when 0x0143C7BC == 0x0A000F00 and reserved == 0
    put32(st_ptr + 0x3C, 0)
    put32(v7_buf, 0x0880)
    mu.reg_write(UC_ARM_REG_R10, v7_buf)
    mu.reg_write(UC_ARM_REG_SP, SP)
    mu.emu_start(0x445DE6 | 1, 0x445DEA, timeout=1_000_000)
    assert mu.reg_read(UC_ARM_REG_R3) == 0
    put32(0x0143C7BC, 0x08700F00)
    cases.append('calcrc_opengate_aspect_verified')

    # Verify k60_metadata_filter accepts 3840x2160, Open Gate 3840x2560, and 3:2 preview sizes
    mu.mem_map(0x02C00000, 0x00100000)  # Native task stack range [0x2C00000, 0x2D00000)
    o_slot = 0x0143F724
    mu.mem_write(o_slot, bytes(0x1608))
    put32(o_slot + 0x4B8, 0x5002)
    put32(o_slot + 0x11A0, 3)
    put32(o_slot + 0x1204, 2)
    put32(o_slot + 0x1208, 2)
    # Publish a matching family record so k60_family_matches returns 1
    fam_off = 64 + 12  # after hs4k_diag(64) + build_lock/preflight_lock/source(12)
    put32(st_ptr + fam_off, 0x46355031)  # K60_FAMILY_READY ('F5P1')
    put32(o_slot + 0x320, 0)  # mapped[0] = 0
    put32(o_slot + 0x324, 1)  # mapped[1] = 1
    # Pin 0 descriptor at o + 0x180
    d0 = o_slot + 0x180
    put32(d0 + 0, 1); put32(d0 + 4, 1); put32(d0 + 8, 729); put32(d0 + 16, 0x1000); put32(d0 + 24, 13271040)
    # Pin 1 descriptor at o + 0x180 + 112
    d1 = o_slot + 0x180 + 112
    put32(d1 + 0, 1); put32(d1 + 4, 1); put32(d1 + 8, 661); put32(d1 + 16, 0x2000); put32(d1 + 24, 3317760)
    fake_sp = 0x02C80000
    fake_args = fake_sp - 56
    fake_cfg = fake_sp + 40
    mu.mem_write(fake_cfg, bytes(0x100))
    put32(fake_args + 0, 0)          # index=0
    put32(fake_args + 4, 0x11DE450)  # context
    put32(fake_args + 8, fake_cfg)   # config
    put32(fake_args + 12, fake_sp + 39)
    put32(fake_cfg + 20, d0); put32(fake_cfg + 0x54, 2); put32(fake_cfg + 0x58, 1); put32(fake_cfg + 0x84, 1)
    # Default 3840x2160 accepted, 3840x2560 rejected when 0x0143C7BC == 3840x2160
    put32(0x0143C7BC, 0x08700F00)
    put32(fake_cfg + 0x44, 0x08700F00); put32(fake_cfg + 0x4C, 0x08700F00)
    assert call(syms['k60_metadata_filter'], [o_slot, 0x43A735, 0, fake_args]) == 2
    put32(fake_cfg + 0x44, 0x0A000F00); put32(fake_cfg + 0x4C, 0x0A000F00)
    assert call(syms['k60_metadata_filter'], [o_slot, 0x43A735, 0, fake_args]) == 1
    # Open Gate 3840x2560 accepted when 0x0143C7BC == 3840x2560
    put32(0x0143C7BC, 0x0A000F00)
    assert call(syms['k60_metadata_filter'], [o_slot, 0x43A735, 0, fake_args]) == 2
    # Pin 1 preview: 1920x1080, 1920x1280, 1620x1080, 1440x960 accepted; 2560x1440 rejected on unit 661
    put32(fake_args + 0, 1)
    put32(fake_cfg + 20, d1)
    for wh, exp in ((0x04380780, 2), (0x05000780, 2), (0x04380654, 2), (0x03C005A0, 2), (0x05A00A00, 1)):
        put32(fake_cfg + 0x44, wh); put32(fake_cfg + 0x4C, wh)
        assert call(syms['k60_metadata_filter'], [o_slot, 0x43A735, 1, fake_args]) == exp, hex(wh)
    put32(0x0143C7BC, 0x08700F00)
    cases.append('metadata_filter_opengate_and_32_preview_verified')

    # Multi-output Pin 2/3 (4K HDMI shared mapped=0, dedicated mapped=2/3, Proxy 720p/1080p, UVC, split-pool 1219/1220)
    d2 = o_slot + 0x180 + 224
    d3 = o_slot + 0x180 + 336
    put32(o_slot + 0x328, 0)  # Pin 2 -> mapped=0 (shared 4K HDMI on unit 729)
    put32(fake_args + 0, 2); put32(fake_cfg + 20, d0)
    put32(fake_cfg + 0x54, 2); put32(fake_cfg + 0x58, 1)
    put32(fake_cfg + 0x44, 0x08700F00); put32(fake_cfg + 0x4C, 0x08700F00)  # 3840x2160 comp2 -> 10.37M <= 13.27M
    assert call(syms['k60_metadata_filter'], [o_slot, 0x43A735, 1, fake_args]) == 2
    put32(fake_cfg + 0x44, 0x0A000F00); put32(fake_cfg + 0x4C, 0x0A000F00)  # Open Gate 3840x2560 comp2 -> 12.29M <= 13.27M
    assert call(syms['k60_metadata_filter'], [o_slot, 0x43A735, 1, fake_args]) == 2

    # Pin 2 -> mapped=2 uncompressed 4K HDMI (unit 1087, 27,864,320 B, comp=0, bd=1 -> 20.74M <= 27.86M)
    put32(o_slot + 0x328, 2)
    put32(d2 + 0, 2); put32(d2 + 4, 1); put32(d2 + 8, 1087); put32(d2 + 16, 0x3000); put32(d2 + 24, 27864320)
    put32(fake_cfg + 20, d2); put32(fake_cfg + 0x54, 0); put32(fake_cfg + 0x58, 1)
    put32(fake_cfg + 0x44, 0x08700F00); put32(fake_cfg + 0x4C, 0x08700F00)
    assert call(syms['k60_metadata_filter'], [o_slot, 0x43A735, 1, fake_args]) == 2
    # Undersized buffer for uncompressed 4K (13.27M < 20.74M) -> MUST reject (1)
    put32(d2 + 24, 13271040)
    assert call(syms['k60_metadata_filter'], [o_slot, 0x43A735, 1, fake_args]) == 1

    # Pin 3 -> mapped=3 Proxy 1280x720 (unit 1219/662/1274) & USB UVC 8-bit uncompressed 1280x720
    put32(o_slot + 0x32C, 3)
    put32(fake_args + 0, 3); put32(fake_cfg + 20, d3)
    for unit, cap, comp, bd, wh, exp in (
        (1219, 3317760,  2, 1, 0x02D00500, 2),  # 1280x720 comp2 split-pool 1219
        (662,  2793472,  0, 0, 0x02D00500, 2),  # 1280x720 uncompressed 8-bit UVC (1.84M <= 2.79M)
        (1274, 3317760,  2, 1, 0x04380780, 2),  # 1920x1080 Proxy comp2 ring 1274
        (1220, 13271040, 2, 1, 0x08700F00, 2),  # 3840x2160 split-pool 1220
        (811,  2793472,  2, 1, 0x02D00500, 1),  # skipped unit 811 MUST reject
        (999,  3317760,  2, 1, 0x02D00500, 1),  # unknown unit MUST reject
        (661,  3317760,  5, 1, 0x02D00500, 1),  # invalid comp=5 MUST reject
        (661,  3317760,  2, 2, 0x02D00500, 1),  # invalid bitdepth=2 MUST reject
    ):
        put32(d3 + 0, 3); put32(d3 + 4, 1); put32(d3 + 8, unit); put32(d3 + 16, 0x4000); put32(d3 + 24, cap)
        put32(fake_cfg + 0x54, comp); put32(fake_cfg + 0x58, bd)
        put32(fake_cfg + 0x44, wh); put32(fake_cfg + 0x4C, wh)
        assert call(syms['k60_metadata_filter'], [o_slot, 0x43A735, 1, fake_args]) == exp, (unit, comp, bd, hex(wh))
    cases.append('metadata_filter_multi_output_pin2_pin3_verified')

    # Verify k60_native_preview_yc_writer: Pin 1/2/3 routing, inactive short-circuit, and first-active master timing
    sync_calls, timing_calls = [], []

    def on_writer_hook(uc, addr, size, _):
        if addr == 0x13CA78:
            pin = uc.reg_read(UC_ARM_REG_R0)
            copy_flag_ptr = uc.reg_read(UC_ARM_REG_R3)
            sync_calls.append((pin, uc.mem_read(copy_flag_ptr, 1)[0]))
            put32(0x1451710 + 4 * pin, 2)
            meta_p = 0x11DE7D0 + 72 * pin
            put32(meta_p, 729 if pin == 2 else 661)
            put32(meta_p + 4, 0x10 + pin)
            uc.mem_write(meta_p + 28, b'\x01')
            ret(0)
        elif addr == 0x13CFE8:
            timing_calls.append(uc.reg_read(UC_ARM_REG_R4))
            # k60_preview_master_timing pushed {r4-r7, lr}, {r8-r11}, sub sp,#4 -> jump to 0x13D36C epilogue!
            uc.reg_write(UC_ARM_REG_PC, 0x13D36D)

    h_wr = mu.hook_add(UC_HOOK_CODE, on_writer_hook)
    try:
        # Scenario A: Pin 0 active -> Pin 1/2/3 publish but NEVER call master_timing; inactive Pin 3 skips 0x13CA78
        mu.mem_write(0x1451710, struct.pack('<4I', 2, 1, 1, 0))
        mu.mem_write(0x11DE7D0, bytes(4 * 72))
        put32(0x11DE7D0, 729); put32(0x11DE7D4, 1); mu.mem_write(0x11DE7D0 + 28, b'\x01')
        prev_before = get32(st_ptr + 0x30)
        for p in (1, 2, 3):
            assert call(syms['k60_native_preview_yc_writer'], [p, C, fake_cfg]) == 0
        assert sync_calls == [(1, 0), (2, 0)] and timing_calls == []
        assert get32(st_ptr + 0x30) == prev_before + 2

        # Scenario B: Standby (Pin 0 off), LCD (Pin 1) + EVF (Pin 2) + Proxy (Pin 3) all armed -> timing fires ONCE on Pin 1
        sync_calls.clear(); timing_calls.clear()
        mu.mem_write(0x1451710, struct.pack('<4I', 0, 1, 1, 1))
        mu.mem_write(0x11DE7D0, bytes(4 * 72))
        for p in (1, 2, 3):
            assert call(syms['k60_native_preview_yc_writer'], [p, C, fake_cfg]) == 0
        assert sync_calls == [(1, 0), (2, 0), (3, 0)] and timing_calls == [fake_cfg]

        # Scenario C: HDMI-only standby (Pin 0/1 off, Pin 2 4K HDMI unit 729 active, Pin 3 active) -> timing fires ONCE on Pin 2
        sync_calls.clear(); timing_calls.clear()
        mu.mem_write(0x1451710, struct.pack('<4I', 0, 0, 1, 1))
        mu.mem_write(0x11DE7D0, bytes(4 * 72))
        for p in (1, 2, 3):
            assert call(syms['k60_native_preview_yc_writer'], [p, C, fake_cfg]) == 0
        assert sync_calls == [(2, 0), (3, 0)] and timing_calls == [fake_cfg]

        # Scenario D: Pin-3-only standby (UVC headless) -> timing fires ONCE on Pin 3
        sync_calls.clear(); timing_calls.clear()
        mu.mem_write(0x1451710, struct.pack('<4I', 0, 0, 0, 1))
        mu.mem_write(0x11DE7D0, bytes(4 * 72))
        for p in (1, 2, 3):
            assert call(syms['k60_native_preview_yc_writer'], [p, C, fake_cfg]) == 0
        assert sync_calls == [(3, 0)] and timing_calls == [fake_cfg]
    finally:
        mu.hook_del(h_wr)
    cases.append('native_preview_yc_writer_multi_pin_timing_verified')

    # Verify UpdateFdtFlow 0x454952 -> k60_stream_bridge_geometry & CalcSdevOutSize (0x25B064) for Focus Map / PRC
    geom_hits = []

    def on_geom_hook(uc, addr, size, _):
        if addr == 0x6C6226:
            geom_hits.append('native_6c6226')
            ret(0x5A)
        elif addr == 0x6C9A80:
            geom_hits.append('timing_6c9a81')
            ret(1)
        elif addr == 0x6C6022:
            # Project left/right SplitEE config halves into 10x u16 (width=1760, height=2344)
            dst = uc.reg_read(UC_ARM_REG_R0)
            uc.mem_write(dst, struct.pack('<10H', 1760, 2344, 0, 0, 3520, 2344, 0, 0, 1760, 2344))
            ret()
        elif addr == 0x6C5F08:
            # Merge left+right into out (3520x2344)
            dst = uc.reg_read(UC_ARM_REG_R0)
            uc.mem_write(dst, struct.pack('<10H', 3520, 2344, 0, 0, 3520, 2344, 0, 0, 3520, 2344))
            ret()
        elif addr == 0x6F781C:
            ret(0)

    h_gm = mu.hook_add(UC_HOOK_CODE, on_geom_hook)
    try:
        # Mark slot 0 live & ready in hs4k_state so family(o_slot + 0x4bc) matches
        # hs4k_state: diag(64) + locks/src(12) + family(publication@+0, aspect@+4(8B), input@+12(592B), pair@+604(ready@+0, request@+4))
        put32(o_slot, 0xD34CB4)
        put32(o_slot + 4, 1)
        put32(o_slot + 0x4BC + 0x20, 0x5002)
        put32(st_ptr + fam_off + 604 + 4 + 0x20, 0x5002)  # pair.request + 0x20
        # slots[0].ready is at offset 24076 (sizeof(hs4k_state)=24648 = 24076 + 12*40 + 4B pad + 88B ddx)
        slots_base = st_ptr + diag[14] - 88 - 4 - 12 * 40
        assert slots_base == st_ptr + 24076
        put32(slots_base, 1)  # slots[0].ready = 1

        g_out, g_l, g_r, g_tim = 0x0206D000, 0x0206D040, 0x0206D080, 0x0206D0C0
        for a in (g_out, g_l, g_r, g_tim):
            mu.mem_write(a, bytes(32))
        assert call(0x454952, [o_slot + 0x4BC, 1, 0, 0, 1, g_out, g_l, g_r, g_tim], 0x454956) == 0
        assert 'native_6c6226' not in geom_hits and 'timing_6c9a81' in geom_hits
        assert struct.unpack('<2H', mu.mem_read(g_out, 4)) == (3520, 2344)
        assert struct.unpack('<2H', mu.mem_read(g_l, 4)) == (1760, 2344)
        assert struct.unpack('<2H', mu.mem_read(g_r, 4)) == (1760, 2344)
        assert get32(g_tim) == 1

        # Non-5002 slot at 0x454952 must pass through to native 0x6C6226
        geom_hits.clear()
        put32(slots_base, 0)
        assert call(0x454952, [o_slot + 0x4BC, 1, 0, 0, 1, g_out, g_l, g_r, g_tim], 0x454956) == 0x5A
        assert geom_hits == ['native_6c6226']

        # Verify CalcSdevOutSize (0x25B064) fails (rc=3) on unhooked 1760x2344/0x0 and passes (rc=0) on SplitEE 3520x2344
        sdev_buf = 0x0206E000
        mu.mem_write(sdev_buf, bytes(0x100))
        mu.mem_write(sdev_buf + 0x00, struct.pack('<4H', 3504, 1971, 6, 187))  # live prc_crop_raw
        mu.mem_write(sdev_buf + 0x20, struct.pack('<2H', 640, 360))            # target Sdev
        # Unhooked bug case
        mu.mem_write(sdev_buf + 0x10, struct.pack('<2H', 1760, 2344))
        mu.mem_write(sdev_buf + 0x30, struct.pack('<2H', 0, 0))
        mu.mem_write(sdev_buf + 0x40, struct.pack('<2H', 0, 0))
        assert call(0x0025B064, [sdev_buf, sdev_buf + 0x10, sdev_buf + 0x20, sdev_buf + 0x30,
                                 sdev_buf + 0x40, 1, 0, sdev_buf + 0x60, sdev_buf + 0x80]) == 3
        # Hooked SplitEE fix case
        mu.mem_write(sdev_buf + 0x10, struct.pack('<2H', 3520, 2344))
        mu.mem_write(sdev_buf + 0x30, struct.pack('<2H', 1760, 2344))
        mu.mem_write(sdev_buf + 0x40, struct.pack('<2H', 1760, 2344))
        assert call(0x0025B064, [sdev_buf, sdev_buf + 0x10, sdev_buf + 0x20, sdev_buf + 0x30,
                                 sdev_buf + 0x40, 1, 1, sdev_buf + 0x60, sdev_buf + 0x80]) == 0
        assert struct.unpack('<4H', mu.mem_read(sdev_buf + 0x60, 8)) == (3504, 1970, 6, 188)
    finally:
        mu.hook_del(h_gm)
    cases.append('update_fdt_flow_geometry_hook_and_sdev_verified')

    return {
        'protocol_abi': meta['protocol_abi'],
        'protocol_build': meta['protocol_build'],
        'cp_sha256': meta['cp_sha256'],
        'text_bytes': meta['text_bytes'],
        'stream_bytes': meta['stream_bytes'],
        'state_bytes': diag[14],
        'core_cases_passed': len(cases),
        'cases': cases,
    }


def verify_mlut_unicorn(cp_dir: Path) -> list[str]:
    mu, meta, cp_bin, syms = load_cp_uc(cp_dir)
    if not meta.get('vfx_mlut_custom_lut'):
        return ['mlut_skipped_no_lut_profile']

    # Seed ON descriptor table for ids 3, 4, 5, 11, 12, 13
    for idx, (did, rom_ea) in enumerate(((3, 0xBA6938), (4, 0xBA69C8), (5, 0xBA6A58),
                                         (11, 0xBA6DB8), (12, 0xBA6E48), (13, 0xBA6ED8))):
        slot = 0x0145EDC8 + idx * 0x90
        mu.mem_write(slot, struct.pack('<I', did))
        mu.mem_write(slot + 4, cp_bin[rom_ea - BASE:rom_ea - BASE + 12])

    STOP = 0x0203F000
    mu.mem_write(STOP, b'\x00\xbf\x00\xbf')
    calls, uipc_msgs, uipc_next = [], [], [0x02010000]
    lock_result = 0
    config_dma_rc = 0
    INTERCEPTS = {
        0x00AD71A6: 'sub_AD71A6', 0x005567D8: 'act_tsk', 0x00576EFC: 'clr_int',
        0x0054C984: 'ena_int', 0x00AD71FC: 'dmac_open', 0x004B56A0: 'vfx_handle_ch',
        0x00A64A3A: 'mlut_apply_desc', 0x004CC3AC: 'uipc_alloc', 0x00ACC4D2: 'uipc_set_src',
        0x004CBCE0: 'uipc_send', 0x004CC4A8: 'uipc_free', 0x00549F50: 'lock_mtx',
        0x00549908: 'unlock_mtx', 0x00A64B04: 'sub_A64B04', 0x00458D68: 'get_lookname',
        0x00A93DEE: 'sub_A93DEE', 0x00A929FE: 'sub_A929FE', 0x00A939E0: 'sub_A939E0',
        0x0049BE94: 'build_config_chain', 0x00A64CA8: 'run_config_chain', 0x00458CFC: 'lut_callback',
        0x0064A3F6: 'vef_lut_callback', 0x0056DED8: 'cache_clean',
    }

    def hook(uc, addr, size, _):
        nm = INTERCEPTS.get(addr)
        if not nm:
            return
        r0, r1, r2, r3 = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2), uc.reg_read(UC_ARM_REG_R3)
        calls.append((nm, r0, r1, r2, r3))
        ret = 0
        if nm == 'vfx_handle_ch':
            uc.mem_write(r2, struct.pack('<I', 5))
        elif nm == 'mlut_apply_desc':
            offs_p, vals_p, cnt = struct.unpack('<3I', uc.mem_read(r1, 12))
            for i in range(cnt):
                off = struct.unpack('<I', uc.mem_read(offs_p + 4 * i, 4))[0]
                val = struct.unpack('<I', uc.mem_read(vals_p + 4 * i, 4))[0]
                uc.mem_write(0xF4009000 + (r0 << 20) + off, struct.pack('<I', val))
        elif nm == 'build_config_chain':
            ch, count, desc = struct.unpack('<3I', uc.mem_read(r0, 12))
            source, offset, words = struct.unpack('<3I', uc.mem_read(desc, 12))
            assert (ch, count, r1) == (5, 1, 0x01FFCC44)
            assert (source, offset, words) == (0x20CC0B80, 0x400, 31)
            return  # execute the original Sony DMA descriptor builder
        elif nm == 'run_config_chain':
            assert (r0, r1) == (0x01FFCC44, 0)
            src, dst, next_desc, flags = struct.unpack('<4I', uc.mem_read(r0, 16))
            assert (src, dst, next_desc, flags & 0xFFF) == (0x20CC0B80, 0xF4509400, 0, 31), (src, dst, next_desc, flags)
            assert flags & 0x80000000
            ret = config_dma_rc & 0xFFFFFFFF
        elif nm == 'sub_A64B04':
            cmd, look, ch = struct.unpack('<3I', uc.mem_read(r0, 12))
            if cmd == 0:
                # Simulate real ROM sub_A64BA0: writes MLUT_LOOKS_TBL[ch]=look & MLUT regs,
                # and leaves R0 = 1 (void function leftover) even on 100% DMAC success!
                uc.mem_write(0x01FFCC28 + 4 * ch, struct.pack('<I', look))
                base = 0xF4009000 + (ch << 20)
                uc.mem_write(base + 0x010, struct.pack('<I', 0x4))
                uc.mem_write(base + 0x080, struct.pack('<I', 0x1))
                uc.mem_write(base + 0x480, struct.pack('<I', 0x1))
                ret = 1
            elif cmd == 2:
                uc.mem_write(0xF4009000 + (ch << 20) + 0x400, struct.pack('<I', 0x1))
                ret = 0
        elif nm == 'uipc_alloc':
            buf = uipc_next[0]; uipc_next[0] += 0x40
            uc.mem_write(r1, struct.pack('<I', buf))
        elif nm == 'uipc_send':
            uipc_msgs.append(struct.unpack('<14I', uc.mem_read(r1, 56)))
        elif nm == 'get_lookname':
            ret = 0 if r1 == 11 else (1 if r1 == 0 else (6 if (r1 == 10 and r0 == 1) else 8))
        elif nm == 'lock_mtx':
            ret = lock_result & 0xFFFFFFFF
        uc.reg_write(UC_ARM_REG_R0, ret)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    mu.hook_add(UC_HOOK_CODE, hook)

    def run_t(va, r0=0, r1=0, r2=0, r3=0, r5=0):
        mu.reg_write(UC_ARM_REG_SP, 0x02030000)
        mu.reg_write(UC_ARM_REG_R0, r0); mu.reg_write(UC_ARM_REG_R1, r1)
        mu.reg_write(UC_ARM_REG_R2, r2); mu.reg_write(UC_ARM_REG_R3, r3)
        mu.reg_write(UC_ARM_REG_R5, r5); mu.reg_write(UC_ARM_REG_LR, STOP | 1)
        mu.emu_start(va | 1, STOP, timeout=2_000_000)
        return mu.reg_read(UC_ARM_REG_R0)

    # 1. Boot init (must also clear A7M4 factory 0x0143C9F5 = 0xFF kill-switch -> 0x00!)
    mu.mem_write(0x0143C9F5, b'\xff')
    run_t(syms['k60_mlut_boot_bridge'])
    assert mu.mem_read(0x0143C9F5, 1) == b'\x00'
    assert [(c[0], c[1]) for c in calls] == [
        ('sub_AD71A6', 0), ('act_tsk', 160), ('clr_int', 0x17F), ('ena_int', 0x17F), ('dmac_open', 5)
    ]

    # 2. Pre (ch=5 -> VFX0+1; MUST NOT touch VFX_SH1120_TBL at 0x01464614!)
    H_PTR = 0x02020000
    mu.mem_write(H_PTR, struct.pack('<I', 0x80050001))
    for i in (0, 1):
        mu.mem_write(0x01464600 + 4 * i, struct.pack('<I', 0x13C00019))
        mu.mem_write(0xF4001100 + (i << 20), struct.pack('<I', 0x13C00019))
    mu.mem_write(0x01464614, struct.pack('<I', 0xCAFEBABE))
    assert run_t(0xA94A0C, r0=H_PTR) == 0
    for i in (0, 1):
        sh = struct.unpack('<I', mu.mem_read(0x01464600 + 4 * i, 4))[0]
        assert ((sh >> 21) & 1) == 1 and ((sh >> 28) & 1) == 0
    assert struct.unpack('<I', mu.mem_read(0x01464614, 4))[0] == 0xCAFEBABE

    # 3. User LUT: SRAM, stock Look, then the file's 31 configuration words before enable.
    LUT_INFO = 0x02020100
    mu.mem_write(LUT_INFO, struct.pack('<QI', 0x820CB5000, 0xBB80))
    uipc_msgs.clear()
    assert run_t(0xA94A7E, r0=LUT_INFO, r1=8, r2=0x00458CFD, r3=H_PTR) == 0
    assert len(uipc_msgs) == 3 and uipc_msgs[0][:7] == (1, 0, 5, 0, 0x02AE085A, 0x20CB5000, 0x2EE0)
    assert uipc_msgs[1][:4] == (0, 8, 5, 0)
    config_msg = struct.pack('<14I', *uipc_msgs[2])
    assert uipc_msgs[2][:7] == (0x4C334443, 0, 5, 0x00458CFD, 0x02AE085A, 0x20CC0B80, 31)
    for config_dma_rc in (-7, 0):
        packet = 0x02020C00
        mu.mem_write(packet, config_msg)
        calls.clear()
        run_t(syms['k60_mlut_uipc_bridge'], r0=packet)
        assert [c[0] for c in calls] == ['build_config_chain', 'cache_clean', 'run_config_chain',
                                           'lut_callback' if config_dma_rc else 'sub_A64B04']
        if config_dma_rc:
            assert calls[-1][1] == config_dma_rc & 0xFFFFFFFF
        else:
            assert struct.unpack('<I', mu.mem_read(packet, 4))[0] == 2
    mu.mem_write(LUT_INFO, struct.pack('<QI', 0, 0xBB80))
    uipc_msgs.clear()
    assert run_t(0xA94A7E, r0=LUT_INFO, r1=8, r2=0x00458CFD, r3=H_PTR) != 0
    assert not uipc_msgs

    # 4. EI Gain (including ISO 102400 regression and +0x31C upper clip 0x7FFF per MLUT_EIGAIN_REG_THRU 0xFD849C)
    for ei, base, exp_g, exp_s in (
        (800, 800, 0x200, 3),
        (3200, 800, 0x800, 3),
        (12800, 800, 0x1000, 4),
        (102400, 800, 0x1000, 7),
    ):
        assert run_t(0xA94A58, r0=ei, r1=base, r2=H_PTR) == 0
        assert struct.unpack('<I', mu.mem_read(0xF4509300, 4))[0] == 1
        assert struct.unpack('<I', mu.mem_read(0xF4509304, 4))[0] == (exp_s | (exp_s << 8) | (exp_s << 16))
        assert struct.unpack('<I', mu.mem_read(0xF4509314, 4))[0] == (exp_g | (exp_g << 16))
        assert struct.unpack('<3I', mu.mem_read(0xF4509318, 12)) == (exp_g, 0x7FFF, 0)

    # 5. Preserve bits (sub_A97E74 AND sub_A97E8E)
    A1 = 0x02020300
    mu.mem_write(A1, bytes(0x320))
    run_t(syms['k60_mlut_preserve_bridge'], r0=A1, r1=0)
    assert struct.unpack('<I', mu.mem_read(A1 + 0x2B8, 4))[0] == 1
    assert struct.unpack('<I', mu.mem_read(A1 + 0x2CC, 4))[0] == 1
    S612 = 0x02020700
    mu.mem_write(S612, bytes(0x100))
    run_t(syms['k60_mlut_preserve_e8e_bridge'], r0=S612, r1=0)
    assert struct.unpack('<I', mu.mem_read(S612 + 0x54, 4))[0] == 1
    assert struct.unpack('<I', mu.mem_read(S612 + 0x68, 4))[0] == 1

    # 6. AP->CP 'LUT1' UIPC receiver + VSYNC-synchronized k60_mlut_frame_apply gating!
    G = 0x010FE5D0
    mu.mem_write(G, bytes(0xC00))
    MSG = 0x02020400
    # 6a. Exact UXC SelectLUT mapping: sel=0 (S-Log3) -> 11, sel=1 (s709) -> 7, sel=2 (709 800%) -> 8, sel=3 (User1) -> 10
    for sel, exp_look in ((0, 11), (1, 7), (2, 8), (3, 10)):
        mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 1, sel, 1, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0))
        run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
        assert struct.unpack('<I', mu.mem_read(G + 0xB94, 4))[0] == exp_look, (sel, exp_look)
        assert struct.unpack('<I', mu.mem_read(G + 0x60, 4))[0] == 0x01010100  # out0=0 (S-Log3 Rec), out1..3=1 (Monitor)
    # Boot/Wake replay for PPLUT1 (pp=12, log_mode=0, is_pp=0, en=1, user_gamut=0/SG3, rec_gamut=0/SG3.Cine)
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 1, 3, 1, 0, 12, 0, 0, 0, 0, 0, 1, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(G + 0xB94, 4))[0] == 10
    assert struct.unpack('<3I', mu.mem_read(G + 0xB9C, 12)) == (0, 1, 0)  # arg3=0 (User SG3), arg2=1 (Rec SG3.Cine), arg5=0
    assert struct.unpack('<I', mu.mem_read(G + 0x60, 4))[0] == 0x01010101
    # S-Gamut3 recording (a1[7]=1) + built-in s709 (sel=1, a1[6]=1) -> arg2=0 (Rec SG3), arg3=1, arg5=0 (NOT BT.2020!)
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 1, 1, 0, 0, 0, 1, 0, 1, 1, 0, 1, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(G + 0xB94, 4))[0] == 7
    assert struct.unpack('<3I', mu.mem_read(G + 0xB9C, 12)) == (1, 0, 0)
    # Log Shooting ON + Select LUT = S-Log3 (sel=0 -> look=11) + Display LUT OFF (op=2, mode=2) MUST keep FHD split 0x01010100!
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 1, 0, 0, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(G + 0x60, 4))[0] == 0x01010100
    # Restore Log Shooting User1 (log_mode=1) for 6b/6c below
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 1, 3, 1, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)

    # 6b. SetUserLut (op=3) sets DMM phys + size + increments tag
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 3, 0x20CB5000, 8, 0xBB80, 0, 0, 0, 0, 0, 0, 0, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<II', mu.mem_read(G + 0x68, 8)) == (0x20CB5000, 8)
    assert struct.unpack('<I', mu.mem_read(G + 0x70, 4))[0] == 0xBB80
    g_tag = struct.unpack('<I', mu.mem_read(G + 0x94, 4))[0]

    # 6c. VSYNC frame_apply MUST:
    #   - Keep bypass when DMA_PENDING==1 (NO flicker/bad blocks!)
    #   - Mode 1 (Log Shooting + Display LUT ON): out0 stays BYPASSED (1 = pure S-Log3 Rec!), out1 cleared (0 = Monitor LUT!)
    #   - Mode 2 (Display LUT OFF): BOTH out0 & out1 stay BYPASSED (1, 1)!
    #   - Mode 0 (PPLUT1..4): BOTH out0 & out1 cleared (0, 0 = Bake LUT into Rec + Monitor)!
    V13 = 0x02020500
    A1_JOB = 0x02020600
    mu.mem_write(A1_JOB, bytes(0x320))
    mu.mem_write(A1_JOB + 0x20, struct.pack('<II', 1952, 2160))
    mu.mem_write(A1_JOB + 0x150, struct.pack('<I', 0x10000))
    mu.mem_write(A1_JOB + 0x1C0, struct.pack('<I', 0x10000))
    mu.mem_write(0xF40010FC, struct.pack('<I', 0x00031111))
    mu.mem_write(0x01464600, struct.pack('<I', 0x13E00019))
    mu.mem_write(0x01451B0C, struct.pack('<I', 2))      # FW_STATE=2
    mu.mem_write(0x01451B20, struct.pack('<I', g_tag))  # FW_TAG=g_tag

    # Mode 1: Log Shooting ON + Display LUT ON -> lookname=6, out0 bypassed (S-Log3 Rec), out1 MLUT ON (Monitor)!
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 2, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(G + 0xB98, 4))[0] == 1
    assert struct.unpack('<I', mu.mem_read(G + 0x60, 4))[0] == 0x01010100
    mu.mem_write(0x01451B10, struct.pack('<I', 6))      # FW_LOOK=6 (SL3SG3C_TO_USER_CINEEI)
    # While DMA_PENDING == 1 -> MUST stay bypassed (v13 == [1, 1, 1, 1])!
    mu.mem_write(0x014F727E, b'\x01')
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 1, 1, 1)
    # Once DMA_PENDING == 0 -> ONLY Monitor out1 cleared (v13 == [1, 0, 1, 1]), Main Rec out0 stays pure S-Log3!
    mu.mem_write(0x014F727E, b'\x00')
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 0, 1, 1)
    assert struct.unpack('<II', mu.mem_read(0xF4009050, 8)) == (1952, 2160)

    # Mode 2: Display LUT OFF -> ALL outputs bypassed (v13 == [1, 1, 1, 1]), out0/out1 split kept at 0x01010100!
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(G + 0xB98, 4))[0] == 2
    assert struct.unpack('<I', mu.mem_read(G + 0x60, 4))[0] == 0x01010100
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 1, 1, 1)

    # Mode 0: PPLUT1..4 -> lookname=8, out0+out1 BOTH cleared (v13 == [0, 0, 1, 1] = Bake LUT into Rec + Monitor)!
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(G + 0xB98, 4))[0] == 0
    assert struct.unpack('<I', mu.mem_read(G + 0x60, 4))[0] == 0x01010101
    mu.mem_write(0x01451B10, struct.pack('<I', 8))      # FW_LOOK=8 (SL3SG3C_TO_USER_CUSTOM709)
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (0, 0, 1, 1)

    # 6d. Direct Rec stop / Movie -> Still in-flight S-Log3 tail-frame drain regression:
    # When enter_rec_still_mode_proc sends 0x4063 (G+0x200 pp_enable=0) + LUT1 op=2 (mode=2) +
    # op=1 (en=0 -> look=11), in-flight S-Log3 frames still carry per-frame a9[0..3] = {0,1,1,1}
    # at a1+0x1BC/0x22C/0x29C/0x30C while VFX+0x10FC is actively routing MLUT (out1 not bypassed).
    # k60_mlut_frame_apply MUST hold Monitor MLUT on those draining S-Log3 frames and bypass on
    # the first non-S-Log3 frame (a9 == {0,0,0,0}), WITHOUT breaking live Display LUT OFF toggle.
    mu.mem_write(0x01451B10, struct.pack('<I', 6))      # FW_LOOK=6 (active Log Shooting LUT)
    mu.mem_write(0x014F727E, b'\x00')                   # DMA_PENDING=0
    mu.mem_write(0xF40010FC, struct.pack('<I', 0x00031101))  # out0 bypassed, out1 actively routed through MLUT
    mu.mem_write(A1_JOB + 0x1BC, struct.pack('<I', 0))  # a9[0]=0 (Rec out0 stays S-Log3)
    mu.mem_write(A1_JOB + 0x22C, struct.pack('<I', 1))  # a9[1]=1 (Monitor out1 S-Log3 tail frame)
    # (i) Between 0x4063 (pp_enable=0) + op=2 (mode=2) and op=1 (en=0 -> look=11): MUST hold Monitor MLUT!
    mu.mem_write(G + 0x200, struct.pack('<I', 0))       # 0x4063 set Photo PP=OFF
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 0, 1, 1), 'tail S-Log3 frame must hold Monitor MLUT after 0x4063+op=2'
    # (ii) After op=1 (en=0 -> look=11): MUST still hold Monitor MLUT while a9[1]==1 (even if Photo has PP ON!)
    mu.mem_write(G + 0x200, struct.pack('<I', 1))       # Photo PP1..11 ON
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 1, 3, 1, 0, 0, 1, 0, 1, 0, 0, 0, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(G + 0xB94, 4))[0] == 11
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 0, 1, 1), 'tail S-Log3 frame must hold Monitor MLUT after op=1 en=0'
    # (iii) Debug force-OFF (0xFF) MUST still bypass immediately during drain
    mu.mem_write(0x0143C9F5, b'\xFF')
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 1, 1, 1)
    mu.mem_write(0x0143C9F5, b'\x00')
    # (iv) First non-S-Log3 frame (sub_A1FD38 zeroed a9[0..3]=0): MUST bypass ALL outputs cleanly!
    mu.mem_write(A1_JOB + 0x22C, struct.pack('<I', 0))
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 1, 1, 1), 'first non-S-Log3 frame (a9==0) must bypass MLUT'
    # (v) Contrast: Display LUT was ALREADY OFF during Direct Rec (10FC all bypassed) -> NEVER newly enable during drain!
    mu.mem_write(A1_JOB + 0x22C, struct.pack('<I', 1))
    mu.mem_write(0xF40010FC, struct.pack('<I', 0x00031111))  # all outputs already bypassed
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 1, 1, 1), 'must not turn MLUT on during drain if Display LUT was OFF'
    # (vi) Contrast: live Movie Display LUT OFF toggle (pp_enable=1, look=10, mode=2, 10FC active, a9[1]=1) -> MUST bypass immediately!
    mu.mem_write(0xF40010FC, struct.pack('<I', 0x00031101))
    mu.mem_write(G + 0x200, struct.pack('<I', 1))       # S-Log3 ISP still active
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 1, 3, 1, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)         # look=10
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)         # mode=2 (Display LUT OFF)
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 1, 1, 1), 'live Display LUT OFF toggle must bypass immediately'

    before = bytes(mu.mem_read(G, 0xD14))
    lock_result = -25
    for op in (1, 2, 3):
        calls.clear()
        mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, op, *([0] * 12)))
        run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
        assert bytes(mu.mem_read(G, len(before))) == before
        assert [c[0:2] for c in calls if c[0] in ('lock_mtx', 'unlock_mtx')] == [('lock_mtx', 30)]
    lock_result = 0

    # 6e. Playback VEF MLUT coexistence (A7C II alignment):
    # VEF calls ddl_VfxSetMlutLookname / ddl_VfxSetMlutUserLut with cb=0x0064A3F7 (sub_64A3F6 Thumb).
    VEF_MASK_VA = 0x01567FC0
    VEF_CB = 0x0064A3F7
    assert struct.unpack('<I', mu.mem_read(VEF_MASK_VA, 4))[0] == 0
    # Cold-boot / Shooting-OFF state: MLUT_FW_STATE=0, CP_DESIRED_STATE_G Display LUT OFF (mode=2, look=11)
    mu.mem_write(0x01451B0C, struct.pack('<I', 2))  # pretend shooting previously cached state=2
    mu.mem_write(G + 0xB94, struct.pack('<I', 11))
    mu.mem_write(G + 0xB98, struct.pack('<I', 2))
    mu.mem_write(0x01464600, struct.pack('<2I', 0x13E00019, 0x13E00019))
    mu.mem_write(0x014F727E, b'\x00')  # VEF never writes shooting MLUT_DMA_PENDING!
    uipc_msgs.clear()
    assert run_t(0xA94A32, r0=3, r1=VEF_CB, r2=H_PTR) == 0  # VEF lookname=3 (s709) on ch=5 (VFX0+1)
    assert struct.unpack('<I', mu.mem_read(VEF_MASK_VA, 4))[0] == 0x00030003  # active + DMA-busy!
    assert struct.unpack('<I', mu.mem_read(0x01451B0C, 4))[0] == 0  # shooting SRAM cache invalidated!
    assert len(uipc_msgs) == 1 and uipc_msgs[0][:3] == (0, 3, 5)
    vef_done_cb = uipc_msgs[0][3]
    assert vef_done_cb != 0 and vef_done_cb != VEF_CB

    # While VEF DMA is in progress (busy bits set, 0x014F727E==0), frame_apply MUST stay bypassed!
    mu.mem_write(0xF40010FC, struct.pack('<I', 0x00031111))
    mu.mem_write(A1_JOB + 0x1BC, struct.pack('<I', 0))       # out0=0
    mu.mem_write(A1_JOB + 0x22C, struct.pack('<I', 1))       # out1 (PanelEvf)=1
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 1, 1, 1)

    # DMAC completion invokes vef_done_cb(0) -> clears busy bits, forwards to VEF_CB(0), unblocks frame_apply!
    calls.clear()
    run_t(vef_done_cb & ~1, r0=0)
    assert struct.unpack('<I', mu.mem_read(VEF_MASK_VA, 4))[0] == 0x00000003
    assert [c[:2] for c in calls if c[0] == 'vef_lut_callback'] == [('vef_lut_callback', 0)]
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 0, 1, 1)

    # Toggling Display LUT in Playback triggers AP 'LUT1' op=2 right after 0x0162: MUST NOT wipe MLUT_VEF_MASK!
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 2, 1, *([0] * 11)))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(VEF_MASK_VA, 4))[0] == 0x00000003
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 0, 1, 1)

    # Display LUT OFF in VEF sets a1[active_off[i]+27]=0 -> all outputs bypassed!
    mu.mem_write(A1_JOB + 0x22C, struct.pack('<I', 0))
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 1, 1, 1)

    # VEF HQ User LUT (size=48124 = 0xBBFC) MUST run MLUT_CONFIG_ENABLE 124B DMA + vef_done_cb
    mu.mem_write(VEF_MASK_VA, struct.pack('<I', 0))
    mu.mem_write(0x01451B0C, struct.pack('<I', 2))
    mu.mem_write(LUT_INFO, struct.pack('<QI', 0x820CB5000, 48124))
    uipc_msgs.clear()
    assert run_t(0xA94A7E, r0=LUT_INFO, r1=6, r2=VEF_CB, r3=H_PTR) == 0
    assert struct.unpack('<I', mu.mem_read(VEF_MASK_VA, 4))[0] == 0x00030003
    assert struct.unpack('<I', mu.mem_read(0x01451B0C, 4))[0] == 0
    assert len(uipc_msgs) == 3 and uipc_msgs[2][:7] == (0x4C334443, 0, 5, vef_done_cb, 0x02AE085A, 0x20CC0B80, 31)
    # DMA error rc=-7 MUST drop both busy & active bits so broken LUT is never routed!
    calls.clear()
    run_t(vef_done_cb & ~1, r0=0xFFFFFFF9)
    assert struct.unpack('<I', mu.mem_read(VEF_MASK_VA, 4))[0] == 0
    assert [c[:2] for c in calls if c[0] == 'vef_lut_callback'] == [('vef_lut_callback', 0xFFFFFFF9)]

    # VEF non-HQ SD-card .cube (size=48000 = 0xBB80) MUST skip 124B config DMA and post stock cmd=2!
    mu.mem_write(LUT_INFO, struct.pack('<QI', 0x820CB5000, 48000))
    uipc_msgs.clear()
    assert run_t(0xA94A7E, r0=LUT_INFO, r1=6, r2=VEF_CB, r3=H_PTR) == 0
    assert len(uipc_msgs) == 3 and uipc_msgs[2][:7] == (2, 0, 5, vef_done_cb, 0x02AE085A, 0, 0)
    run_t(vef_done_cb & ~1, r0=0)
    assert struct.unpack('<I', mu.mem_read(VEF_MASK_VA, 4))[0] == 0x00000003

    # VEF ddl_VfxSetMlutOff MUST succeed even if shooting CP_DESIRED_STATE_G still wants a LUT!
    mu.mem_write(G + 0xB94, struct.pack('<I', 10))
    mu.mem_write(G + 0xB98, struct.pack('<I', 1))
    mu.mem_write(G + 0x70, struct.pack('<I', 0xBB80))
    mu.mem_write(0xF40010FC, struct.pack('<I', 0x00031101))  # active pixel path -> busy (8)
    assert run_t(0xA94AA4, r0=H_PTR) == 8
    assert struct.unpack('<I', mu.mem_read(VEF_MASK_VA, 4))[0] == 0x3
    mu.mem_write(0xF40010FC, struct.pack('<I', 0x00031111))  # all bypassed
    mu.mem_write(0xF41010FC, struct.pack('<I', 0x00031111))
    assert run_t(0xA94AA4, r0=H_PTR) == 0
    assert struct.unpack('<I', mu.mem_read(VEF_MASK_VA, 4))[0] == 0

    # Shooting load (cb != VEF_CB) MUST clear any stale VEF active/busy mask on its channels
    mu.mem_write(VEF_MASK_VA, struct.pack('<I', 0x00030003))
    uipc_msgs.clear()
    assert run_t(0xA94A32, r0=3, r1=0x00458CFD, r2=H_PTR) == 0
    assert struct.unpack('<I', mu.mem_read(VEF_MASK_VA, 4))[0] == 0
    assert len(uipc_msgs) == 1 and uipc_msgs[0][:4] == (0, 3, 5, 0x00458CFD)

    return ['mlut_mutex_failure', 'mlut_boot', 'mlut_pre_no_oob', 'mlut_user_lut_3cmd', 'mlut_ei_gain',
            'mlut_preserve', 'mlut_preserve_e8e', 'mlut_select_lut_map', 'mlut_per_output_display_lut_gate',
            'mlut_slog3_tail_drain', 'mlut_vef_playback_coexistence']


def verify_splitee_rect_reconfig(cp_dir: Path) -> list:
    """Regression: Focus Breathing Compensation / Zoom / Active SS dynamic SplitEE L2 rect reconfig.

    Exercises native cp_BuildSplitEELayer2RectConfig (0x6CE7A2) on real k60_family_build output
    for 0x5002 across breathing zoom ratios (1.00x..1.20x) and verifies k60_preview_ipl0_source
    still matches both pre-rect (kind=1) and post-rect (kind=2) inline configs.
    """
    from unicorn import arm_const as arm
    mu, meta, _, syms = load_cp_uc(cp_dir)
    mu.reg_write(arm.UC_ARM_REG_C1_C0_2, 0xF00000)
    mu.reg_write(arm.UC_ARM_REG_FPEXC, 0x40000000)
    stop, stack = 0x0207F000, 0x02060000
    mu.mem_write(stop, b'\x00\xbf\x00\xbf')

    def put32(a, v): mu.mem_write(a, struct.pack('<I', v & 0xFFFFFFFF))
    def get32(a): return struct.unpack('<I', mu.mem_read(a, 4))[0]

    def on_code(uc, pc, _size, _data):
        if pc == 0xA32386:
            uc.reg_write(arm.UC_ARM_REG_R0, 0)
            uc.reg_write(arm.UC_ARM_REG_PC, uc.reg_read(arm.UC_ARM_REG_LR))

    h = mu.hook_add(UC_HOOK_CODE, on_code)
    try:
        def call(va, args=()):
            sp = stack
            if len(args) > 4:
                sp -= 4 * (len(args) - 4)
                sp &= ~7
                mu.mem_write(sp, struct.pack(f'<{len(args) - 4}I', *args[4:]))
            for i, v in enumerate(args[:4]):
                mu.reg_write(getattr(arm, f'UC_ARM_REG_R{i}'), v & 0xFFFFFFFF)
            mu.reg_write(arm.UC_ARM_REG_SP, sp)
            mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
            mu.emu_start(va | 1, stop, count=5_000_000)
            assert mu.reg_read(arm.UC_ARM_REG_PC) == stop, hex(mu.reg_read(arm.UC_ARM_REG_PC))
            return mu.reg_read(arm.UC_ARM_REG_R0)

        policy = json.loads(
            (ROOT / 'analysis/results/cp/video5002_stage2_actual_output_review.json').read_text('utf-8')
        )['cases'][0]['policy_inputs']
        request = bytearray(348)
        struct.pack_into('<I', request, 0x20, 0x5002)
        request[0x30:0x32] = bytes.fromhex(policy['source80_hex'])[52:54]
        request[0x48:0x6E] = bytes.fromhex(policy['source80_hex'])[:38]
        request[0x6E:0x94] = bytes.fromhex(policy['signal92_hex'])[:38]
        put32(0x123DCF4, 100)
        put32(0x123DCF8, 100)

        st = 0x02010000
        mu.mem_write(st, bytes(0x7000))
        put32(syms['k60_stream_bound'], st)
        fam = st + 76
        put32(fam, 1)
        req_addr = 0x02069000
        mu.mem_write(req_addr, bytes(request))
        assert call(syms['k60_family_build'], [fam, req_addr]) == 0

        pair = fam + (6956 - 6352)
        cfg0, cfg1 = pair + 352, pair + 352 + 3000
        # 1. Both halves must carry stock 0x0880 cam14/cam26 descriptor pointers (+0x250 = 0xBF6118 control36)
        assert get32(cfg0) == 1 and get32(cfg1) == 1
        assert get32(cfg0 + 4) == 0xBF5EC8 and get32(cfg1 + 4) == 0xBF6A80

        # Wire a live owner slot matching family(o + 0x4BC) so k60_preview_ipl0_source is active
        o_slot = 0x0143F724
        mu.mem_write(o_slot, bytes(0x1608))
        put32(o_slot, 0xD34CB4)
        put32(o_slot + 4, 1)
        put32(o_slot + 0x4B8, 0x5002)
        mu.mem_write(o_slot + 0x4BC, bytes(request))
        slots_off = 64 + 12 + 6956 + 16384 + 113 * 4 + 52 * 4
        put32(st + slots_off, 1)  # slots[0].ready = 1

        orig0 = bytes(mu.mem_read(cfg0, 3000))
        orig1 = bytes(mu.mem_read(cfg1, 3000))
        v26, v29 = 0x01442000, 0x01443000
        src12, rect8, v151, out_wh = 0x02072000, 0x02072020, 0x02072060, 0x02072080
        v159, v158 = 0x020720A0, 0x020720C0
        mu.mem_write(src12, struct.pack('<12H', 0, 0, 3520, 2344, 0, 0, 3516, 2344, 6, 4, 3504, 2336))

        # 2. Run native cp_BuildSplitEELayer2RectConfig (0x6CE7A2) across breathing/zoom ratios
        for cw, ch, ow, oh in (
            (3504, 2336, 4352, 2904),
            (3336, 2224, 4144, 2768),
            (3184, 2124, 3952, 2640),
            (3048, 2032, 3792, 2528),
            (2920, 1946, 3632, 2416),
        ):
            mu.mem_write(v26, orig0)
            mu.mem_write(v29, orig1)
            cx = 6 + (3504 - cw) // 2
            cy = 4 + (2336 - ch) // 2
            mu.mem_write(rect8, struct.pack('<8I', cx, 0, cy, 0, cw, 0, ch, 0))
            mu.mem_write(v151, struct.pack('<IHHIIHH', 0, 2, 2, 0x3F800000, 0x3F800000, ow, oh))
            mu.mem_write(out_wh, struct.pack('<2H', ow, oh))
            mu.mem_write(v159, bytes(mu.mem_read(v26 + 549 * 4 + 106 * 4, 24)))
            mu.mem_write(v158, bytes(mu.mem_read(v29 + 549 * 4 + 106 * 4, 24)))
            rc = call(0x6CE7A2, [v26, src12, rect8, v151, out_wh, v159, v158, v29])
            assert rc == 0, f'0x6CE7A2 failed rc={rc:#x} for {cw}x{ch}->{ow}x{oh}'
            assert get32(v26) == 2 and get32(v29) == 2
            assert get32(v26 + 4) == 0xBF5EC8 and get32(v29 + 4) == 0xBF6A80
            # Layer 0 / IPL0 / Layer 1 prefix [+4..+0x5E0) must remain untouched (L2 packers start at +0x5E0)
            assert bytes(mu.mem_read(v26 + 4, 0x5DC)) == orig0[4:0x5E0]
            assert bytes(mu.mem_read(v29 + 4, 0x5DC)) == orig1[4:0x5E0]
            lg = struct.unpack('<4H', mu.mem_read(v26 + 0xA24, 8))
            rg = struct.unpack('<4H', mu.mem_read(v29 + 0xA24, 8))
            assert lg[0] == 0 and lg[1] == 0 and rg[1] == 0 and lg[2] == rg[0]
            assert lg[2] + rg[2] == ow and lg[3] == oh and rg[3] == oh

        # 3. k60_preview_ipl0_source must match BOTH pre-rect (kind=1) and post-rect (kind=2),
        #    and reject stock kind=0 or mutated IPL0 prefix.
        assert call(syms['k60_preview_ipl0_source'], [v26, o_slot + 0x4BC]) == cfg0 + 0x314
        assert call(syms['k60_preview_ipl0_source'], [v29, o_slot + 0x4BC]) == cfg1 + 0x314
        mu.mem_write(v26, orig0)
        assert call(syms['k60_preview_ipl0_source'], [v26, o_slot + 0x4BC]) == cfg0 + 0x314
        put32(v26, 0)
        assert call(syms['k60_preview_ipl0_source'], [v26, o_slot + 0x4BC]) == 0
        put32(v26, 2)
        put32(v26 + 4, 0)
        assert call(syms['k60_preview_ipl0_source'], [v26, o_slot + 0x4BC]) == 0
        # The K58 build must retain the 5002 2x2 tail/coefficients.
        for live, original in ((v26, orig0), (v29, orig1)):
            mu.mem_write(live, original)
            mu.reg_write(arm.UC_ARM_REG_R8, o_slot + 0x4BC)
            mu.reg_write(arm.UC_ARM_REG_R0, live)
            mu.reg_write(arm.UC_ARM_REG_R1, 0x02070000)
            mu.reg_write(arm.UC_ARM_REG_SP, stack)
            mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
            mu.emu_start(syms['k60_preview_ipl0_words'] | 1, 0x6D81AA, count=200000)
            assert mu.reg_read(arm.UC_ARM_REG_PC) == 0x6D81AA
            assert mu.reg_read(arm.UC_ARM_REG_R0) == 0xC023A4
            mu.reg_write(arm.UC_ARM_REG_R4, live)
            mu.reg_write(arm.UC_ARM_REG_SP, stack)
            mu.reg_write(arm.UC_ARM_REG_LR, 0x12DEBB)
            flags = (mu.reg_read(arm.UC_ARM_REG_CPSR) & ~0xF8000000) | 0x98000000
            mu.reg_write(arm.UC_ARM_REG_CPSR, flags)
            mu.emu_start(syms['k60_preview_ipl0_coefficients'] | 1, 0x6D86AE, count=200000)
            assert mu.reg_read(arm.UC_ARM_REG_PC) == 0x6D86AE
            assert mu.reg_read(arm.UC_ARM_REG_R6) == 0xC01A48
            assert mu.reg_read(arm.UC_ARM_REG_SP) == stack
            assert mu.reg_read(arm.UC_ARM_REG_CPSR) & 0xF8000000 == flags & 0xF8000000
    finally:
        mu.hook_del(h)
    return ['splitee_l2_rect_reconfig_breathing_verified', 'preview_ipl0_source_kind2_verified']


def verify_raw_fmt_hook(cp_dir: Path) -> list[str]:
    from unicorn import arm_const as arm

    mu, meta, _, syms = load_cp_uc(cp_dir)
    if not meta.get('raw_fmt_hook'):
        return ['raw_fmt_hook_disabled']

    ctl_va = int(meta['raw_fmt_hook']['ctl_va'], 16)
    assert ctl_va == 0x01567FF0
    assert int(meta['stream_va'], 16) + int(meta['stream_bytes']) <= 0x01567FC0
    assert 'k60_stream_bridge_rawfmt' in syms and 'k60_raw_fmt_select' in syms
    assert meta['text_bytes'] < meta['text_reserved_bytes'] * 0.90, (meta['text_bytes'], meta['text_reserved_bytes'])
    if meta.get('hs58k'):
        assert meta['hook_count'] == 66, meta['hook_count']
    # Cold-boot zero-initialized control block
    assert bytes(mu.mem_read(ctl_va, 12)) == bytes(12)

    o_addr = 0x02010000
    stack = 0x02060000

    def run_site(req: int, mode_key: int, cap_bytes: int, raw_flag: int = 0) -> tuple[int, tuple]:
        mu.mem_write(o_addr, bytes(0x1608))
        mu.mem_write(o_addr + 0x4B8, struct.pack('<I', mode_key))
        mu.mem_write(o_addr + 0x1428, struct.pack('<I', cap_bytes))
        mu.mem_write(o_addr + 0x15F8, struct.pack('<I', raw_flag))
        mu.mem_write(ctl_va, bytes([req]))
        mu.reg_write(arm.UC_ARM_REG_R11, o_addr)
        mu.reg_write(arm.UC_ARM_REG_R2, o_addr)
        mu.reg_write(arm.UC_ARM_REG_R4, 0xCAFEBABE)
        mu.reg_write(arm.UC_ARM_REG_R12, 0x12345678)
        mu.reg_write(arm.UC_ARM_REG_SP, stack)
        flags = (mu.reg_read(arm.UC_ARM_REG_CPSR) & ~0xF8000000) | 0x90000000
        mu.reg_write(arm.UC_ARM_REG_CPSR, flags)
        # Execute real ROM 0x43AF3A..0x43AF54 (including our BL hook at 0x43AF50)
        mu.emu_start(0x43AF3A | 1, 0x43AF54, count=10000)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == 0x43AF54
        assert mu.reg_read(arm.UC_ARM_REG_SP) == stack
        assert mu.reg_read(arm.UC_ARM_REG_R0) == 0x1470
        assert mu.reg_read(arm.UC_ARM_REG_R2) == o_addr
        assert mu.reg_read(arm.UC_ARM_REG_R3) == 0
        assert mu.reg_read(arm.UC_ARM_REG_R4) == 0xCAFEBABE
        assert mu.reg_read(arm.UC_ARM_REG_R12) == 0x12345678
        written = struct.unpack('<I', mu.mem_read(o_addr + 0x1470, 4))[0]
        assert mu.reg_read(arm.UC_ARM_REG_R1) == written
        ctl = struct.unpack('<BBBBII', mu.mem_read(ctl_va, 12))
        return written, ctl

    slot_cap = 27864320
    # 1. req=0 -> stock passthrough (6 for video, 15 for raw_flag==2)
    w, ctl = run_site(0, 0x0B20, slot_cap, 0)
    assert w == 6 and ctl == (0, 6, 0, 1, 0x0B20, slot_cap), (w, ctl)
    w, ctl = run_site(0, 0x0B20, slot_cap, 2)
    assert w == 15 and ctl == (0, 15, 0, 2, 0x0B20, slot_cap), (w, ctl)
    # 2. req=15 and req=16 on FHD (0x0B20), 3.5K OG (0x5002), S35 4.7K (0x0821)
    for req_fmt in (15, 16, 13, 14, 6):
        for mk in (0x0B20, 0x5002, 0x0821):
            w, ctl = run_site(req_fmt, mk, slot_cap, 0)
            assert w == req_fmt and ctl[1] == req_fmt and ctl[2] == 0 and ctl[4] == mk, (req_fmt, mk, w, ctl)
    # 3. Invalid format 7 (hardware-unsupported on video Port 7) -> clamped to stock 6
    w, ctl = run_site(7, 0x0B20, slot_cap, 0)
    assert w == 6 and ctl[1] == 6 and ctl[2] == 1, (w, ctl)
    # 4. 2 B/px on 5.8K (0x0882) and 7K (0x0880, 0x0820) with 26.57 MiB slot -> clamped to stock 6
    w, ctl = run_site(15, 0x0882, slot_cap, 0)
    assert w == 6 and ctl[1] == 6 and ctl[2] == 2, (w, ctl)
    w, ctl = run_site(16, 0x0880, slot_cap, 0)
    assert w == 6 and ctl[1] == 6 and ctl[2] == 3, (w, ctl)
    w, ctl = run_site(16, 0x0820, slot_cap, 0)
    assert w == 6 and ctl[1] == 6 and ctl[2] == 4, (w, ctl)
    # 5. Undersized slot on FHD -> clamped to stock 6
    w, ctl = run_site(15, 0x0B20, 4000000, 0)
    assert w == 6 and ctl[1] == 6 and ctl[2] == 5, (w, ctl)
    # 6. Return to req=0 -> cleanly back to stock 6
    w, ctl = run_site(0, 0x5002, slot_cap, 0)
    assert w == 6 and ctl[1] == 6 and ctl[2] == 5, (w, ctl)
    return ['raw_fmt_hook_passthrough_15_16_clamp_verified']


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cp-dir', type=Path, default=ROOT / 'build/dev/cp-hs58k')
    parser.add_argument('--mlut-only', action='store_true', help='Run only the MLUT firmware regression')
    args = parser.parse_args()
    cp_dir = args.cp_dir.resolve()
    core = None
    rect = None
    raw_fmt = None
    if not args.mlut_only:
        meta = json.loads((cp_dir / 'manifest.json').read_text('utf-8'))
        if meta.get('format_profiles'):
            from test_cp_profiles import verify_image
            core = verify_image(cp_dir)
            if meta.get('hs58k') and meta['protocol_build'] in ('0x4b3236e9', '0x4b3236ea', '0x4b3236eb', '0x4b3236ec', '0x4b3236ed', '0x4b3236ef'):
                from test_cp_hs58k_full import run_full_suite as verify_619
                from test_cp_hs58k_upm_profile import upm_replay,lookup_replay
                core['hs58k']=verify_619(cp_dir)
                upm = upm_replay(cp_dir)
                assert upm[0x882] == upm[0x880] and all(not s['assertions'] for s in upm[0x882])
                lk_res, lk_cap, _, _ = lookup_replay(cp_dir)
                assert lk_res[0x882]['range'] == lk_res[0x880]['range'] == lk_cap
            elif meta.get('hs58k') and meta['protocol_build'] in ('0x4b3236ee', '0x4b3236f0'):
                from test_cp_hs58k_upm_profile import upm_replay, lookup_replay
                upm = upm_replay(cp_dir)
                assert upm[0x882] == upm[0x880] and all(not s['assertions'] for s in upm[0x882])
                lk_res, lk_cap, _, _ = lookup_replay(cp_dir)
                assert lk_res[0x882]['range'] == lk_res[0x880]['range'] == lk_cap
                core['hs58k'] = {'protocol_build': meta['protocol_build'], 'upm_verified': True, 'lookup_verified': True}
            elif meta.get('hs58k') and meta['protocol_build']=='0x4b3236e5':
                from test_cp_hs58k_zaf_sgc import verify
                from test_cp_hs58k_upm_profile import upm_replay,lookup_replay
                e3=ROOT/'build/dev/cp-hs58k-r10-upm-profile'
                core['hs58k']=verify(cp_dir,'0x4b3236e5',ROOT/'build/analysis/r10-n635-z73')
                assert upm_replay(cp_dir)==upm_replay(e3)
                assert lookup_replay(cp_dir)==lookup_replay(e3)
            elif meta.get('hs58k'):
                from test_cp_hs58k import verify_image as verify_hs58k
                core['hs58k'] = verify_hs58k(cp_dir)
        else:
            core = verify_hs4k_core(cp_dir)
        rect = verify_splitee_rect_reconfig(cp_dir)
        raw_fmt = verify_raw_fmt_hook(cp_dir)
    mlut = verify_mlut_unicorn(cp_dir)
    print(json.dumps({'status': 'PASS', 'cp': core, 'rect': rect, 'raw_fmt': raw_fmt, 'mlut': mlut}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
