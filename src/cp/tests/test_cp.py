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
    mu.mem_map(0xF5410000, 0x00010000)  # CRG VFX clock/reset enable register (0xF5410828)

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
    dmm_stream = {'buf': None}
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
        elif addr == 0xAFC57E:  # native PFR/DMM row reader stub (supports file-backed DMMCFG stream)
            assert (uc.reg_read(UC_ARM_REG_SP) & 7) == 0, f'P1-1: SP must be 8-byte aligned at 0xAFC57E, got {uc.reg_read(UC_ARM_REG_SP):#x}'
            if dmm_stream['buf'] is not None:
                off = get32(0x1472ADC)
                n = uc.reg_read(UC_ARM_REG_R1)
                dst = uc.reg_read(UC_ARM_REG_R0)
                uc.mem_write(dst, dmm_stream['buf'][off:off + n])
                put32(0x1472ADC, off + n)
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
    # Verify Group 0x2e (unit 1274 / ext 0x689) resize: 22 x 0x32A000 -> 14 x 0x700000 + exact stream sync
    dmm_path = ROOT / 'build/official/extracted/nflasha8/DMMCFG.BIN'
    if dmm_path.exists():
        dmm_stream['buf'] = dmm_path.read_bytes()
        # Seed Group 0x2e header in RAM so mode[0] 1 -> 2 bump is also verified
        put32(0x01D9C428 + 12, 0x2E)
        mu.mem_write(0x01D9C428 + 16, b'\x01')
        put32(0x1472ADC, 0x431C)
        rows_out = []
        dst_cur = pfr_tbl
        while True:
            assert call(syms['k60_pfr_read_group_row'], [dst_cur, 20]) == 0
            row = struct.unpack('<5I', mu.mem_read(dst_cur, 20))
            rows_out.append(row)
            dst_cur += 20
            if row[2] == 0xFFFFFFFF:
                break
            assert len(rows_out) <= 24
        assert len(rows_out) == 15, len(rows_out)  # 14 entries + 1 terminator
        assert all(r == (0, 7, 0x689, 0x700000, 0x10F) for r in rows_out[:14]), rows_out[:14]
        assert rows_out[14] == (0, 4, 0xFFFFFFFF, 0xFFFFFFFF, 0x10F), rows_out[14]
        assert get32(0x1472ADC) == 0x44E8, hex(get32(0x1472ADC))  # exact start of Group 0x2f
        assert mu.mem_read(0x01D9C428 + 16, 1)[0] == 2  # Group 0x2e bumped to 2 slabs (28 slots)
        # Verify Group 0x32 (0x46DC) 3.16 MiB ext 0x689 fallback is skipped to terminator (0x4704)
        put32(0x1472ADC, 0x46DC)
        assert call(syms['k60_pfr_read_group_row'], [pfr_tbl, 20]) == 0
        row32 = struct.unpack('<5I', mu.mem_read(pfr_tbl, 20))
        assert row32 == (0, 4, 0xFFFFFFFF, 0xFFFFFFFF, 0x10F), row32
        assert get32(0x1472ADC) == 0x4704, hex(get32(0x1472ADC))
        dmm_stream['buf'] = None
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
        0x00A97D2C: 'sub_A97D2C', 0x00A93996: 'sub_A93996',
        0x0049BE94: 'build_config_chain', 0x00A64CA8: 'run_config_chain', 0x00458CFC: 'lut_callback',
        0x0064A3F6: 'vef_lut_callback', 0x0056DED8: 'cache_clean',
    }
    sub_a939e0_bits = []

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
        elif nm == 'sub_A939E0':
            b21 = struct.unpack('<I', uc.mem_read(r0 + 0x54, 4))[0]
            b28 = struct.unpack('<I', uc.mem_read(r0 + 0x68, 4))[0]
            sub_a939e0_bits.append((r1, b21, b28))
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

    # 4. EI Gain (including ISO 102400 regression, nearest rounding 320/800->205, and +0x31C=0x7FFF)
    for ei, base, exp_g, exp_s in (
        (320, 800, 205, 3),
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
    # 5b. 0x4B604E VEF warm-off hook preserves active bit21/bit28 on ch=0 without touching cold ch=2
    sub_a939e0_bits.clear()
    run_t(syms['k60_mlut_vef_off_bridge'], r0=0)
    run_t(syms['k60_mlut_vef_off_bridge'], r0=2)
    assert sub_a939e0_bits == [(0, 1, 1), (2, 0, 0)], f'unexpected VEF warm-off bits: {sub_a939e0_bits}'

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

    # 6f. Per-channel MLUT tile (W, H) MMIO write cache at 0x01567FB0..0x01567FBF:
    # steady-state frames with unchanged (W, H) must skip 2x per-frame MMIO write + readback + dsb sy.
    WH_CACHE_VA = 0x01567FB0
    mu.mem_write(WH_CACHE_VA, bytes(16))
    mu.mem_write(0x01451B0C, struct.pack('<I', 2))      # MLUT_FW_STATE = 2 (ready)
    mu.mem_write(0x01451B10, struct.pack('<I', 8))      # MLUT_FW_LOOK = 8 (SL3SG3C_TO_USER_CUSTOM709)
    mu.mem_write(0x01451B20, struct.pack('<I', g_tag))  # MLUT_FW_TAG = g_tag
    mu.mem_write(0x01464600, struct.pack('<I', 0x13E00019))
    mu.mem_write(0x014F727E, b'\x00')
    mu.mem_write(G + 0xB94, struct.pack('<I', 10))      # User LUT
    mu.mem_write(G + 0xB98, struct.pack('<I', 0))       # Mode 0: PPLUT bake all outputs
    mu.mem_write(G + 0x70, struct.pack('<I', 0xBB80))
    mu.mem_write(G + 0x94, struct.pack('<I', g_tag))
    mu.mem_write(G + 0xB9C, struct.pack('<I', 1))       # SG3.Cine
    mu.mem_write(G + 0xBA0, struct.pack('<I', 1))
    mu.mem_write(G + 0xBA4, struct.pack('<I', 0))
    mu.mem_write(0xF40010FC, struct.pack('<I', 0x00031101))  # already active (not all_bypassed)
    mu.mem_write(A1_JOB + 0x20, struct.pack('<2I', 3840, 2160))
    mu.mem_write(A1_JOB + 0x150, struct.pack('<I', 0x10000)) # out0 active
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<2I', mu.mem_read(0xF4009050, 8)) == (3840, 2160)
    assert struct.unpack('<I', mu.mem_read(WH_CACHE_VA, 4))[0] == ((2160 << 16) | 3840)
    # Steady-state second frame with identical (3840, 2160) MUST skip MMIO writes:
    mu.mem_write(0xF4009050, struct.pack('<2I', 0xDEAD, 0xBEEF))
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<2I', mu.mem_read(0xF4009050, 8)) == (0xDEAD, 0xBEEF)
    # Geometry change (1920x1080) MUST reprogram MMIO and update cache:
    mu.mem_write(A1_JOB + 0x20, struct.pack('<2I', 1920, 1080))
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<2I', mu.mem_read(0xF4009050, 8)) == (1920, 1080)
    assert struct.unpack('<I', mu.mem_read(WH_CACHE_VA, 4))[0] == ((1080 << 16) | 1920)
    # Re-entering from all_bypassed (clk/rst kick) MUST invalidate cache and reprogram:
    mu.mem_write(0xF4009050, struct.pack('<2I', 0xCAFE, 0xBABE))
    mu.mem_write(0xF40010FC, struct.pack('<I', 0x00031111))
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<2I', mu.mem_read(0xF4009050, 8)) == (1920, 1080)
    # ddl_VfxSetMlutPre MUST clear cache for its channel mask:
    assert run_t(0xA94A0C, r0=H_PTR) == 0
    assert struct.unpack('<I', mu.mem_read(WH_CACHE_VA, 4))[0] == 0

    # 6g. Cine EI Task 160 direct-drive ('LUT1' op=4), Look/L3DC post-reapply, VEF 1.0x isolation,
    #     P0 bake-out0 isolation, P1 ddl_VfxClose handle/clock-gate guards & S-Log3 THRU:
    EI_STATE_VA = 0x01567FA0
    mu.mem_write(EI_STATE_VA, bytes(16))
    mu.mem_write(VEF_MASK_VA, struct.pack('<I', 0x8))  # pretend VFX3 is owned by VEF playback
    mu.mem_write(G + 0xB98, struct.pack('<I', 1))      # Monitor-only mode (out0 bypassed!)
    mu.mem_write(G + 0x60, struct.pack('<I', 0x01010100))
    # VFX0 & VFX1 open+clocked (handle state=1, clk bit 8..11=1, bit21=1); VFX2 unclocked; VFX3 VEF
    mu.mem_write(0x01464640, struct.pack('<8I', 1, 1, 2, 1, 3, 1, 4, 1))
    mu.mem_write(0xF5410828, struct.pack('<I', 0x00000F00))
    mu.mem_write(0x01464600, struct.pack('<4I', 0x13E00019, 0x13E00019, 0x13C00019, 0x13E00019))
    for c in range(4):
        mu.mem_write(0xF4009300 + (c << 20), bytes(40))
    # (i) op=4 (active=1, ei=1600, base=800): writes VFX0 & VFX1 (+1 EV = 0x400), skips VFX2 (unclocked) & VFX3 (VEF)
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 4, 1, 1600, 800, *([0] * 9)))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<4I', mu.mem_read(EI_STATE_VA, 16)) == (1, 1600, 800, 1)
    for c in (0, 1):
        base = 0xF4009300 + (c << 20)
        assert struct.unpack('<I', mu.mem_read(base + 0x00, 4))[0] == 1
        assert struct.unpack('<I', mu.mem_read(base + 0x04, 4))[0] == 0x00030303
        assert struct.unpack('<I', mu.mem_read(base + 0x14, 4))[0] == 0x04000400
        assert struct.unpack('<2I', mu.mem_read(base + 0x18, 8)) == (0x00000400, 0x7FFF)
    for c in (2, 3):
        assert struct.unpack('<I', mu.mem_read(0xF4009300 + (c << 20), 4))[0] == 0
    # (i-b) P1-3 ddl_VfxClose TOCTOU guard: closing handle state=0 OR clk bit=0 MUST skip MMIO even if bit21=1!
    mu.mem_write(0xF4009300, bytes(40))
    mu.mem_write(0xF4109300, bytes(40))
    mu.mem_write(0x01464644, struct.pack('<I', 0))        # VFX0 handle state cleared first by sub_4B57F0
    mu.mem_write(0xF5410828, struct.pack('<I', 0x00000D00))  # VFX1 clk bit9 cleared by sub_49F588
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 4, 1, 3200, 800, *([0] * 9)))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(0xF4009314, 4))[0] == 0  # VFX0 skipped (handle closing)
    assert struct.unpack('<I', mu.mem_read(0xF4109314, 4))[0] == 0  # VFX1 skipped (clk gate cleared)
    # Restore open+clocked handles for remaining checks
    mu.mem_write(0x01464644, struct.pack('<I', 1))
    mu.mem_write(0xF5410828, struct.pack('<I', 0x00000F00))
    # (ii) op=4 (active=1, ei=12800, base=3200): +2 EV = 0x800
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 4, 1, 12800, 3200, *([0] * 9)))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<4I', mu.mem_read(EI_STATE_VA, 16)) == (1, 12800, 3200, 3)
    assert struct.unpack('<I', mu.mem_read(0xF4009314, 4))[0] == 0x08000800
    assert struct.unpack('<2I', mu.mem_read(0xF4009318, 8)) == (0x00000800, 0x7FFF)
    # (iii) Task 160 Look DMA (cmd=0) & L3DC on SplitEE ch=5:
    #       Shooting reapplies (12800, 3200) -> 0x08000800; VEF forces unity (800, 800) -> 0x02000200!
    mu.mem_write(0xF4509300, bytes(40))
    mu.mem_write(MSG, struct.pack('<14I', 0, 3, 5, 0x00458CFD, 0x02AE085A, *([0] * 9)))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(0xF4509314, 4))[0] == 0x08000800
    assert struct.unpack('<I', mu.mem_read(0xF450931C, 4))[0] == 0x7FFF
    mu.mem_write(0xF4509300, bytes(40))
    mu.mem_write(MSG, struct.pack('<14I', 0, 3, 5, VEF_CB, 0x02AE085A, *([0] * 9)))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(0xF4509314, 4))[0] == 0x02000200  # VEF forced 1.0x!
    assert struct.unpack('<I', mu.mem_read(0xF450931C, 4))[0] == 0x7FFF
    # Also verify L3DC ('L3DC' = 0x4C334443) shooting vs VEF EIGAIN reapply
    config_dma_rc = 0
    for cb_val, exp_rg in ((0x00458CFD, 0x08000800), (VEF_CB, 0x02000200)):
        mu.mem_write(0xF4509300, bytes(40))
        mu.mem_write(MSG, struct.pack('<14I', 0x4C334443, 0, 5, cb_val, 0x02AE085A, 0x20CC0B80, 31, *([0] * 7)))
        run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
        assert struct.unpack('<I', mu.mem_read(0xF4509314, 4))[0] == exp_rg
        assert struct.unpack('<I', mu.mem_read(0xF450931C, 4))[0] == 0x7FFF
    # (iii-b) P0-1 Rec-out0 bake isolation:
    #         1) Entering PPLUT bake via op=2(mode=0) while Cine EI active MUST restore unity 1.0x & active=0!
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 2, 0, *([0] * 11)))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<3I', mu.mem_read(EI_STATE_VA, 12)) == (0, 800, 800)
    assert struct.unpack('<I', mu.mem_read(0xF4009314, 4))[0] == 0x02000200
    assert struct.unpack('<I', mu.mem_read(0xF4109314, 4))[0] == 0x02000200
    #         2) op=4 while gb[1]==0 (bake mode) MUST be rejected and stay unity 1.0x!
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 4, 1, 3200, 800, *([0] * 9)))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<3I', mu.mem_read(EI_STATE_VA, 12)) == (0, 800, 800)
    assert struct.unpack('<I', mu.mem_read(0xF4009314, 4))[0] == 0x02000200
    #         3) Even if MLUT_EI_STATE->active is artificially 1 while g_apply==0, Look cmd=0 writes unity
    #            AND k60_mlut_frame_apply MUST keep v13[0]==1 (Rec out0 NEVER baked)!
    mu.mem_write(EI_STATE_VA, struct.pack('<4I', 1, 3200, 800, 99))
    mu.mem_write(0xF4509300, bytes(40))
    mu.mem_write(MSG, struct.pack('<14I', 0, 3, 5, 0x00458CFD, 0x02AE085A, *([0] * 9)))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(0xF4509314, 4))[0] == 0x02000200  # forced unity in bake mode!
    mu.mem_write(VEF_MASK_VA, bytes(4))
    mu.mem_write(0x01451B0C, struct.pack('<I', 2))
    mu.mem_write(0x01451B10, struct.pack('<I', 8))
    mu.mem_write(0x014F727E, b'\x00')
    mu.mem_write(G + 0xB94, struct.pack('<I', 7))
    mu.mem_write(G + 0xB98, struct.pack('<I', 0))  # bake mode
    mu.mem_write(A1_JOB + 0x150, struct.pack('<I', 0x10000))
    mu.mem_write(A1_JOB + 0x1C0, struct.pack('<I', 0x10000))
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 0, 1, 1)  # Rec out0 hard-blocked!
    # Restore Cine EI Monitor-only state for (iv)/(v)
    mu.mem_write(VEF_MASK_VA, struct.pack('<I', 0x8))
    mu.mem_write(G + 0xB98, struct.pack('<I', 1))
    mu.mem_write(G + 0x60, struct.pack('<I', 0x01010100))
    # (iv) Cine EI Select LUT = S-Log3 (sel=0) AND empty User LUT slot (sel=3, exist=0) -> G+0xB94 = 9 (THRU)
    for sel_v, ex_v in ((0, 0), (3, 0)):
        mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 1, sel_v, ex_v, 0, 0, 3, 0, 1, 0, 0, 1, 0, 0))
        run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
        assert struct.unpack('<I', mu.mem_read(G + 0xB94, 4))[0] == 9
        assert struct.unpack('<I', mu.mem_read(G + 0x60, 4))[0] == 0x01010100
        assert struct.unpack('<I', mu.mem_read(EI_STATE_VA, 4))[0] == 1  # Cine EI stays active
    # Verify k60_mlut_frame_apply with g_look==9 (THRU) under Display LUT ON (g_apply=1) vs OFF (g_apply=2)
    mu.mem_write(VEF_MASK_VA, bytes(4))
    mu.mem_write(0x01451B0C, struct.pack('<I', 2))   # MLUT_FW_STATE = 2
    mu.mem_write(0x01451B10, struct.pack('<I', 8))   # mock get_lookname returns 8 for r1=9
    mu.mem_write(0x014F727E, b'\x00')
    mu.mem_write(0xF40010FC, struct.pack('<I', 0x00031111))
    mu.mem_write(A1_JOB + 0x150, struct.pack('<I', 0x10000))
    mu.mem_write(A1_JOB + 0x1C0, struct.pack('<I', 0x10000))
    mu.mem_write(G + 0xB98, struct.pack('<I', 1))    # Display LUT ON (Monitor-only)
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 0, 1, 1)  # Rec bypassed, Monitor THRU+EIGAIN
    mu.mem_write(G + 0xB98, struct.pack('<I', 2))    # Display LUT OFF (all bypass)
    mu.mem_write(V13, struct.pack('<4I', 1, 1, 1, 1))
    run_t(syms['k60_mlut_frame_bridge'], r0=V13, r1=0, r5=A1_JOB)
    assert struct.unpack('<4I', mu.mem_read(V13, 16)) == (1, 1, 1, 1)  # All bypassed
    mu.mem_write(VEF_MASK_VA, struct.pack('<I', 0x8))
    # (v) Invalid base_iso (1234) or exit to Flexible ISO (log_mode=1) neutralizes to unity (800, 800)
    mu.mem_write(G + 0xB98, struct.pack('<I', 1))
    mu.mem_write(G + 0x60, struct.pack('<I', 0x01010100))
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 4, 1, 1600, 1234, *([0] * 9)))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<3I', mu.mem_read(EI_STATE_VA, 12)) == (0, 800, 800)
    assert struct.unpack('<I', mu.mem_read(0xF4009314, 4))[0] == 0x02000200
    assert struct.unpack('<I', mu.mem_read(0xF400931C, 4))[0] == 0x7FFF
    # Re-activate then exit via op=1 (log_mode=1 Flexible ISO) safety net:
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 4, 1, 400, 800, *([0] * 9)))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(0xF4009314, 4))[0] == 0x01000100  # -1 EV
    mu.mem_write(MSG, struct.pack('<14I', 0x4C555431, 1, 0, 0, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0))
    run_t(syms['k60_mlut_uipc_bridge'], r0=MSG)
    assert struct.unpack('<I', mu.mem_read(G + 0xB94, 4))[0] == 11  # Flexible ISO S-Log3 -> bypass
    assert struct.unpack('<3I', mu.mem_read(EI_STATE_VA, 12)) == (0, 800, 800)
    assert struct.unpack('<I', mu.mem_read(0xF4009314, 4))[0] == 0x02000200  # unity 1.0x restored!
    mu.mem_write(VEF_MASK_VA, bytes(4))

    return ['mlut_mutex_failure', 'mlut_boot', 'mlut_pre_no_oob', 'mlut_user_lut_3cmd', 'mlut_ei_gain',
            'mlut_preserve', 'mlut_preserve_e8e', 'mlut_select_lut_map', 'mlut_per_output_display_lut_gate',
            'mlut_slog3_tail_drain', 'mlut_vef_playback_coexistence', 'mlut_wh_cache',
            'mlut_cine_ei_task160_thru_and_vef_isolation']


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
    assert int(meta['stream_va'], 16) + int(meta['stream_bytes']) <= 0x01567FA0
    assert 'k60_stream_bridge_rawfmt' in syms and 'k60_raw_fmt_select' in syms
    assert meta['text_bytes'] < meta['text_reserved_bytes'] * 0.90, (meta['text_bytes'], meta['text_reserved_bytes'])
    if meta.get('hs58k'):
        assert meta['hook_count'] == 75, meta['hook_count']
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


def verify_splitee_pfr_guard(cp_dir: Path) -> list[str]:
    from unicorn import arm_const as arm

    mu, meta, _, syms = load_cp_uc(cp_dir)
    assert 'k60_splitee_pfr_guard' in syms
    get32 = lambda a: struct.unpack('<I', mu.mem_read(a, 4))[0]
    put32 = lambda a, v: mu.mem_write(a, struct.pack('<I', v & 0xFFFFFFFF))
    get8 = lambda a: mu.mem_read(a, 1)[0]
    put8 = lambda a, v: mu.mem_write(a, bytes([v & 0xFF]))

    parent = 0x01440000
    child = 0x01442000
    st = 0x02010000
    stack = 0x02060000
    mu.mem_write(st, bytes(0x100))
    put32(syms['k60_stream_bound'], st)

    def init_ctrl(c: int, vt: int) -> None:
        mu.mem_write(c, bytes(0x11CC))
        put32(c, vt)
        put32(c + 0x144, c + 0x6A8)
        put32(c + 0x2A4, 0xFFFFFFFF)

    def set_stock(c: int, desc_va: int) -> None:
        put32(c + 0x6A8, 0)
        put32(c + 0x6AC, desc_va)

    def set_inline_pfr(c: int, w: int, h: int, x_off: int = 0) -> None:
        cfg = c + 0x6A8
        put32(cfg, 1)
        put32(cfg + 4, 0xBF5EC8)
        g = cfg + 0x894
        mu.mem_write(g + 424, struct.pack('<12H', x_off, 0, w, h, w, h, 0, 0, w, h, 0, 0))

    def seed_stale_pfr() -> None:
        put8(parent + 0x205, 1)
        put8(parent + 0x29D, 1)
        put32(parent + 0x2AC, parent + 0x170)
        put32(parent + 0x2B0, parent + 0x208)

    def pfr_state() -> tuple[int, int, int, int, int]:
        return (
            get8(parent + 0x205),
            get8(parent + 0x29D),
            get32(parent + 0x2AC),
            get32(parent + 0x2B0),
            get32(parent + 0x2A4),
        )

    def run_rom_bl(bl_va: int, ctrl: int, cfg_state: int) -> int:
        # Execute the real patched ROM 4-byte BL at 0x6CE020 or 0x246CC6
        mu.reg_write(arm.UC_ARM_REG_R0, ctrl)
        mu.reg_write(arm.UC_ARM_REG_R1, cfg_state)
        mu.reg_write(arm.UC_ARM_REG_SP, stack)
        mu.reg_write(arm.UC_ARM_REG_LR, 0xDEADBEEF)
        mu.emu_start(bl_va | 1, bl_va + 4, count=100000)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == bl_va + 4
        assert mu.reg_read(arm.UC_ARM_REG_SP) == stack
        return mu.reg_read(arm.UC_ARM_REG_R0)

    init_ctrl(parent, 0xBF2784)
    init_ctrl(child, 0xBF2838)
    put32(parent + 0x2CC, child)
    put32(parent + 0x168, 2)  # force native 0x6C943A state transition on state=0

    # 1. Cold boot Stock 0x0880 (0xBF5EC8 / 0xBF6A80, 1084x609) via normal site 0x6CE020
    put32(st + 0x14, 0)  # mode_epoch = 0
    set_stock(parent, 0xBF5EC8)
    set_stock(child, 0xBF6A80)
    assert run_rom_bl(0x06CE020, parent, 0) == parent
    assert get32(parent + 0xF4) == 0xFFFFFFFF and get32(parent + 0x168) == 0
    v0, v1, pr, pw, sig_stock = pfr_state()
    assert (v0, v1, pr, pw) == (0, 0, 0, 0) and sig_stock != 0xFFFFFFFF

    # 2. Steady-state Stock 0x0880 AND Stock 0x0880 -> Stock 0x0821 (0xBF4758 / 0xBF5310, identical 1084x609 PFR)
    seed_stale_pfr()
    assert run_rom_bl(0x06CE020, parent, 0) == parent
    assert pfr_state() == (1, 1, parent + 0x170, parent + 0x208, sig_stock)
    set_stock(parent, 0xBF4758)
    set_stock(child, 0xBF5310)
    assert run_rom_bl(0x06CE020, parent, 0) == parent
    assert pfr_state() == (1, 1, parent + 0x170, parent + 0x208, sig_stock)

    # 3. Large -> Small: Stock 0x0821 (1084x609) -> Custom 0x5220 (3.2K 100p, 400x448 + 400x448, epoch=3)
    put32(st + 0x14, 3)
    set_inline_pfr(parent, 400, 448, 0)
    set_inline_pfr(child, 400, 448, 400)
    assert run_rom_bl(0x06CE020, parent, 0) == parent
    v0, v1, pr, pw, sig_5220 = pfr_state()
    assert (v0, v1, pr, pw) == (0, 0, 0, 0) and sig_5220 != sig_stock

    # 4. Steady-state Frame 2 of Custom 0x5220 preserves valid PFR
    seed_stale_pfr()
    assert run_rom_bl(0x06CE020, parent, 0) == parent
    assert pfr_state() == (1, 1, parent + 0x170, parent + 0x208, sig_5220)

    # 5. Small -> Large via Rect site 0x246CC6 (state=1): 0x5220 (800x448) -> 0x5002 (544x726 + 544x726, epoch=5)
    put32(st + 0x14, 5)
    set_inline_pfr(parent, 544, 726, 0)
    set_inline_pfr(child, 544, 726, 544)
    put32(parent + 0xF4, 0x1234)
    assert run_rom_bl(0x0246CC6, parent, 1) == parent
    assert get32(parent + 0xF4) == 0xFFFFFFFF and get32(parent + 0x168) == 1
    v0, v1, pr, pw, sig_5002_e5 = pfr_state()
    assert (v0, v1, pr, pw) == (0, 0, 0, 0) and sig_5002_e5 != sig_5220

    # 6. Same-PFR Custom -> Custom (0x5002 4K epoch=5 -> 0x5002 3.5K OG epoch=7) via Rect site 0x246CC6
    seed_stale_pfr()
    put32(st + 0x14, 7)
    assert run_rom_bl(0x0246CC6, parent, 1) == parent
    v0, v1, pr, pw, sig_5002_e7 = pfr_state()
    assert (v0, v1, pr, pw) == (0, 0, 0, 0) and sig_5002_e7 != sig_5002_e5

    # 7. Custom -> Stock (0x5002 epoch=7 -> Stock 0x0880 epoch=8) via normal site 0x6CE020
    seed_stale_pfr()
    put32(st + 0x14, 8)
    set_stock(parent, 0xBF5EC8)
    set_stock(child, 0xBF6A80)
    assert run_rom_bl(0x06CE020, parent, 0) == parent
    v0, v1, pr, pw, sig_stock_e8 = pfr_state()
    assert (v0, v1, pr, pw) == (0, 0, 0, 0) and sig_stock_e8 != sig_5002_e7

    # 8. Non-SplitEE vtable passthrough safety
    seed_stale_pfr()
    put32(parent, 0x11223344)
    put32(parent + 0xF4, 0x5566)
    assert run_rom_bl(0x0246CC6, parent, 1) == parent
    assert get32(parent + 0xF4) == 0xFFFFFFFF and get32(parent + 0x168) == 1
    assert pfr_state() == (1, 1, parent + 0x170, parent + 0x208, sig_stock_e8)

    # 9. P1-1: Verify k60_pfr_read_group_row maintains 8-byte SP alignment across BLX 0xAFC57E
    sp_seen = []
    sp_stop = 0x0203F000
    mu.mem_write(sp_stop, b'\x00\xbf\x00\xbf')
    def on_afc57e(uc, addr, _sz, _ud):
        if addr == 0xAFC57E:
            sp_seen.append(uc.reg_read(UC_ARM_REG_SP))
            uc.reg_write(UC_ARM_REG_R0, 1)  # error path triggers immediate return
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
    h_sp = mu.hook_add(UC_HOOK_CODE, on_afc57e, begin=0xAFC57E, end=0xAFC580)
    try:
        mu.reg_write(UC_ARM_REG_SP, stack)
        mu.reg_write(UC_ARM_REG_LR, sp_stop | 1)
        mu.reg_write(UC_ARM_REG_R0, 0x02020000)
        mu.reg_write(UC_ARM_REG_R1, 20)
        mu.emu_start(syms['k60_pfr_read_group_row'] | 1, sp_stop, timeout=1_000_000)
        assert len(sp_seen) == 1 and (sp_seen[0] & 7) == 0, f'P1-1 SP misaligned: {sp_seen}'
    finally:
        mu.hook_del(h_sp)

    return ['splitee_pfr_guard_normal_and_rect_verified', 'pfr_read_group_row_sp8_verified']


def verify_esram_core_guard(cp_dir: Path) -> list[str]:
    """Real-ROM Unicorn proof for Bug 1 (3.2K 100p 1-frame Type A flash):
    1. Official stock ROM: sub_A24BC2 (sync=7 then sync=8) self-evicts GRP03_DST0..3
       when switching ISP stream/core_pref (50p core=4 -> 3.2K 100p core=6) within <5 VSYNCs,
       returning 1 while leaving entry[14..17].acquired==0 -> cp_TestPreparedCamResourceGate
       fails (returns 0, latches prepared+0x11F6=1) after ev=37 already sent unwritten YC pins!
    2. Patched CP ROM: k60_acquire_esram_guard at 0xA24C02 (DST) & 0xA249E0 (MBL) pre-releases
       stale-core DST_MOV_ESRAM (57) / MBL_MOV_ESRAM (58) with exact sub_A1AB20 + sub_A1ABDA
       guards -> entry[14..17] & entry[57] stay acquired on core=6, handle_out stays live,
       cp_TestPreparedCamResourceGate returns 1 with prepared+0x11F6==0!"""
    from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_THUMB, Uc
    from unicorn import arm_const as arm

    official_raw = (ROOT / 'build/official/extracted/nflasha8/CPAPP-B.BIN').read_bytes()
    meta = json.loads((cp_dir / 'manifest.json').read_text('utf-8'))
    patched_raw = (cp_dir / meta['output']).read_bytes()
    assert len(official_raw) == len(patched_raw)

    def run_case(raw: bytes, scenario: str):
        mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        mu.mem_map(0x00108000, 0x01000000)
        mu.mem_write(0x00108000, raw)
        mu.mem_map(0x01108000, 0x00600000)
        mu.mem_map(0x02C00000, 0x00100000)

        stack_top = 0x02C80000
        prepared = 0x02C10000
        bitmap = prepared + 4527
        handle_out = prepared + 4020
        sentinel = 0x02CF0000
        mu.mem_write(sentinel, struct.pack('<I', 0x47704770))

        # Initialize the 71-entry SyncResMgr table at 0x143CFEC using REAL ROM sub_A1A9CA!
        mu.reg_write(arm.UC_ARM_REG_SP, stack_top)
        mu.reg_write(arm.UC_ARM_REG_LR, sentinel | 1)
        mu.emu_start(0x00A1A9CA | 1, sentinel, count=200000)

        next_handle = [0x7100]
        dst_acquires = []
        dst_releases = []
        mbl_acquires = []
        mbl_releases = []

        def stub_hook(uc, address, size, _ud):
            if address == 0x00455D20:  # cp_AcquireDstResources(flag, core_pref, &h, &out_core, &v157)
                core = uc.reg_read(arm.UC_ARM_REG_R1)
                h_ptr = uc.reg_read(arm.UC_ARM_REG_R2)
                h = next_handle[0]
                next_handle[0] += 1
                uc.mem_write(h_ptr, struct.pack('<I', h))
                dst_acquires.append((core, h))
                uc.reg_write(arm.UC_ARM_REG_R0, 0)
                uc.reg_write(arm.UC_ARM_REG_PC, uc.reg_read(arm.UC_ARM_REG_LR))
            elif address == 0x004AE9E4:  # cp_RcRelease(handle)
                dst_releases.append(uc.reg_read(arm.UC_ARM_REG_R0))
                uc.reg_write(arm.UC_ARM_REG_R0, 0)
                uc.reg_write(arm.UC_ARM_REG_PC, uc.reg_read(arm.UC_ARM_REG_LR))
            elif address == 0x004554E0:  # sub_4554E0(core_pref, &out_core, &h) -> MBL acquire
                core = uc.reg_read(arm.UC_ARM_REG_R0)
                h_ptr = uc.reg_read(arm.UC_ARM_REG_R2)
                h = next_handle[0]
                next_handle[0] += 1
                uc.mem_write(h_ptr, struct.pack('<I', h))
                mbl_acquires.append((core, h))
                uc.reg_write(arm.UC_ARM_REG_R0, 0)
                uc.reg_write(arm.UC_ARM_REG_PC, uc.reg_read(arm.UC_ARM_REG_LR))
            elif address == 0x009BF3C4:  # MBL release(handle)
                mbl_releases.append(uc.reg_read(arm.UC_ARM_REG_R0))
                uc.reg_write(arm.UC_ARM_REG_R0, 0)
                uc.reg_write(arm.UC_ARM_REG_PC, uc.reg_read(arm.UC_ARM_REG_LR))
            elif address == 0x00A4C616:  # clock/port enable: returns r0 on success
                uc.reg_write(arm.UC_ARM_REG_PC, uc.reg_read(arm.UC_ARM_REG_LR))
            elif address in (0x00A1BC8E, 0x00A1BEA4, 0x00A4C6C4):
                uc.reg_write(arm.UC_ARM_REG_R0, 0)
                uc.reg_write(arm.UC_ARM_REG_PC, uc.reg_read(arm.UC_ARM_REG_LR))

        for addr in (0x00455D20, 0x004AE9E4, 0x004554E0, 0x009BF3C4, 0x00A4C616, 0x00A1BC8E, 0x00A1BEA4, 0x00A4C6C4):
            mu.hook_add(UC_HOOK_CODE, stub_hook, begin=addr, end=addr)

        def call_a24bc2(stream_id, frame, subframe, rel_beg, beg_sub, rel_end, end_sub, bm, h_out):
            sp = stack_top - 32
            mu.mem_write(sp, struct.pack('<5I', beg_sub, rel_end, end_sub, bm, h_out))
            mu.reg_write(arm.UC_ARM_REG_R0, stream_id)
            mu.reg_write(arm.UC_ARM_REG_R1, frame)
            mu.reg_write(arm.UC_ARM_REG_R2, subframe)
            mu.reg_write(arm.UC_ARM_REG_R3, rel_beg)
            mu.reg_write(arm.UC_ARM_REG_SP, sp)
            mu.reg_write(arm.UC_ARM_REG_LR, sentinel | 1)
            mu.emu_start(0x00A24BC2 | 1, sentinel, count=500000)
            return mu.reg_read(arm.UC_ARM_REG_R0)

        def call_gate(prep_va):
            mu.reg_write(arm.UC_ARM_REG_R0, prep_va)
            mu.reg_write(arm.UC_ARM_REG_SP, stack_top)
            mu.reg_write(arm.UC_ARM_REG_LR, sentinel | 1)
            mu.emu_start(0x00A1F8A8 | 1, sentinel, count=200000)
            return mu.reg_read(arm.UC_ARM_REG_R0)

        def entry_state(rid):
            base = 0x0143CFEC + (rid << 6)
            acq = mu.mem_read(base + 5, 1)[0]
            core = struct.unpack('<I', mu.mem_read(base + 56, 4))[0]
            h = struct.unpack('<I', mu.mem_read(base + 12, 4))[0]
            return acq, core, h

        def call_bl_sync_get(bl_va, stream_id, sync_id, frame, subframe, rel_beg, beg_sub, rel_end, end_sub, bm, h_out):
            sp = stack_top - 32
            mu.mem_write(sp, struct.pack('<7I', rel_beg, beg_sub, rel_end, end_sub, bm, h_out, 0))
            mu.reg_write(arm.UC_ARM_REG_R0, stream_id)
            mu.reg_write(arm.UC_ARM_REG_R1, sync_id)
            mu.reg_write(arm.UC_ARM_REG_R2, frame)
            mu.reg_write(arm.UC_ARM_REG_R3, subframe)
            mu.reg_write(arm.UC_ARM_REG_SP, sp)
            mu.reg_write(arm.UC_ARM_REG_LR, bl_va + 4 | 1)
            mu.emu_start(bl_va | 1, bl_va + 4, count=500000)
            return mu.reg_read(arm.UC_ARM_REG_R0)

        if scenario in ('0822_to_5220', '0821_to_0ae0', '0ae0_to_5220', 'busy_57', 'steady_5220'):
            prev_stream, next_stream, next_frame = {
                '0822_to_5220': (5, 7, 0xE50),
                '0821_to_0ae0': (5, 1, 0x481),
                '0ae0_to_5220': (1, 7, 0x48B),
                'busy_57':      (5, 7, 0xE4D),  # same frame as prev -> 57 still active!
                'steady_5220':  (7, 7, 0xE50),
            }[scenario]
            prev_frame = next_frame if scenario == 'busy_57' else (next_frame - 3)
            # Step 1: previous format acquires DST + DST_MOV_ESRAM
            mu.mem_write(prepared, bytes(5000))
            assert call_a24bc2(prev_stream, prev_frame, 0, 0, 1, 0, 2, bitmap, handle_out) == 1
            assert call_gate(prepared) == 1
            dst_acquires.clear()
            dst_releases.clear()
            # Step 2: new format switches within <5 VSYNCs (57 still acquired with old core_pref!)
            mu.mem_write(prepared, bytes(5000))
            rc = call_a24bc2(next_stream, next_frame, 0, 0, 1, 0, 2, bitmap, handle_out)
            gate = call_gate(prepared)
            latched = mu.mem_read(prepared + 4598, 1)[0]
            h_val = struct.unpack('<I', mu.mem_read(handle_out, 4))[0]
            return {
                'rc': rc, 'gate': gate, 'latched': latched, 'handle': h_val,
                'e14': entry_state(14), 'e15': entry_state(15),
                'e16': entry_state(16), 'e17': entry_state(17),
                'e57': entry_state(57),
                'dst_acquires': dst_acquires, 'dst_releases': dst_releases,
            }
        elif scenario == 'mbl_6_to_4':
            # Step 1: 0x5220 (stream 7, core=6) acquires MBL (sync=9) + MBL_MOV_ESRAM (sync=10)
            mu.mem_write(prepared, bytes(5000))
            assert call_bl_sync_get(0x00A249E0, 7, 9, 0x100, 0, 0, 1, 0, 2, bitmap, handle_out) == 1
            assert call_bl_sync_get(0x00A24A0A, 7, 10, 0x100, 0, 0, 1, 0, 2, bitmap, 0) == 1
            assert call_gate(prepared) == 1
            mbl_acquires.clear()
            mbl_releases.clear()
            # Step 2: 0x0822 (stream 5, core=4) acquires MBL (sync=9) then MBL_MOV_ESRAM (sync=10)
            mu.mem_write(prepared, bytes(5000))
            r9 = call_bl_sync_get(0x00A249E0, 5, 9, 0x103, 0, 0, 1, 0, 2, bitmap, handle_out)
            r10 = call_bl_sync_get(0x00A24A0A, 5, 10, 0x103, 0, 0, 1, 0, 2, bitmap, 0)
            gate = call_gate(prepared)
            latched = mu.mem_read(prepared + 4598, 1)[0]
            return {
                'r9': r9, 'r10': r10, 'gate': gate, 'latched': latched,
                'e20': entry_state(20), 'e27': entry_state(27), 'e58': entry_state(58),
                'mbl_acquires': mbl_acquires, 'mbl_releases': mbl_releases,
            }

    # 1. Prove official stock ROM reproduces Bug 1 identically to live ULOG!
    stock_bug = run_case(official_raw, '0822_to_5220')
    assert stock_bug['rc'] == 1, 'stock sub_A24BC2 falsely returns 1'
    assert stock_bug['e14'][0] == 0 and stock_bug['e57'] == (1, 6, 0), 'stock sync=8 evicted freshly-acquired DST0..3!'
    assert stock_bug['gate'] == 0 and stock_bug['latched'] == 1, 'stock cp_TestPreparedCamResourceGate aborts ISP/L2!'
    assert stock_bug['handle'] in stock_bug['dst_releases'], 'stock handle_out was already released!'

    # 2. Patched CP ROM fixes 0x0822/0x0882/0x5002 -> 0x5220 (core 4 -> 6)
    p_5220 = run_case(patched_raw, '0822_to_5220')
    assert p_5220['rc'] == 1 and p_5220['gate'] == 1 and p_5220['latched'] == 0
    assert all(p_5220[k][0] == 1 and p_5220[k][1] == 6 for k in ('e14', 'e15', 'e16', 'e17', 'e57'))
    assert p_5220['handle'] not in p_5220['dst_releases']

    # 3. Patched CP ROM fixes 0x0821 -> 0x0AE0 (core 4 -> 0) and 0x0AE0 -> 0x5220 (core 0 -> 6)
    p_ae0 = run_case(patched_raw, '0821_to_0ae0')
    assert p_ae0['rc'] == 1 and p_ae0['gate'] == 1 and p_ae0['latched'] == 0
    assert p_ae0['e14'][0] == 1 and p_ae0['e14'][1] == 0 and p_ae0['e57'] == (1, 0, 0)
    p_ae0_5220 = run_case(patched_raw, '0ae0_to_5220')
    assert p_ae0_5220['rc'] == 1 and p_ae0_5220['gate'] == 1 and p_ae0_5220['latched'] == 0
    assert all(p_ae0_5220[k][0] == 1 and p_ae0_5220[k][1] == 6 for k in ('e14', 'e15', 'e16', 'e17', 'e57'))

    # 4. Busy guard: when 57 is still in use on prev frame, return 0 cleanly without releasing old DST0..1
    p_busy = run_case(patched_raw, 'busy_57')
    assert p_busy['rc'] == 0 and p_busy['dst_releases'] == [] and p_busy['dst_acquires'] == []
    assert p_busy['e14'][0] == 1 and p_busy['e14'][1] == 4 and p_busy['e57'] == (1, 4, 0)

    # 5. Steady state (core 6 -> 6): fast path reuse, zero releases/acquires
    p_steady = run_case(patched_raw, 'steady_5220')
    assert p_steady['rc'] == 1 and p_steady['gate'] == 1 and p_steady['latched'] == 0
    assert p_steady['dst_releases'] == [] and p_steady['dst_acquires'] == []

    # 6. MBL ESRAM inversion (0xA249E0, core 6 -> 4): stock self-evicts MBL, patched keeps MBL live!
    stock_mbl = run_case(official_raw, 'mbl_6_to_4')
    assert stock_mbl['r9'] == 1 and stock_mbl['r10'] == 1 and stock_mbl['e20'][0] == 0 and stock_mbl['gate'] == 0
    p_mbl = run_case(patched_raw, 'mbl_6_to_4')
    assert p_mbl['r9'] == 1 and p_mbl['r10'] == 1 and p_mbl['gate'] == 1 and p_mbl['latched'] == 0
    assert p_mbl['e20'][0] == 1 and p_mbl['e20'][1] == 4 and p_mbl['e27'][0] == 1 and p_mbl['e58'] == (1, 4, 0)

    return ['esram_core_guard_dst_and_mbl_verified']


def verify_lmb_100p_bridge(cp_dir: Path) -> list[str]:
    """Verify k58_lmb_100p_bridge (@ 0x476066 in cp_UpdateLmbEnableFlags) unlocks LMB strictly for 0x5220."""
    from unicorn import arm_const as arm

    mu, meta, cp_bin, syms = load_cp_uc(cp_dir)
    if not meta.get('hs58k'):
        return ['lmb_100p_bridge_not_hs58k']

    assert 'k58_lmb_100p_bridge' in syms
    assert cp_bin[0x476066 - BASE:0x47606A - BASE] != bytes.fromhex('8cf80110')

    STOP = 0x0207F000
    SP = 0x02060000
    A6 = 0x014536A8
    ACTIVE1 = 0x011D0D28
    mu.mem_write(STOP, b'\x00\xbf\x00\xbf')

    def call_update(a1: int, a2: int, active1: int, dbg_flag: int = 0, r2: int = 0) -> bytes:
        mu.mem_write(A6, bytes(16))
        mu.mem_write(0x01452488, bytes([0, 0, 0, dbg_flag]))
        mu.mem_write(0x014F73EB, b'\x00')
        mu.mem_write(0x014532B4, struct.pack('<I', 0x55555555))
        mu.mem_write(ACTIVE1, struct.pack('<I', active1))
        # a5=0 at [SP+0], a6=A6 at [SP+4]
        mu.mem_write(SP, struct.pack('<II', 0, A6))
        mu.reg_write(arm.UC_ARM_REG_R0, a1)
        mu.reg_write(arm.UC_ARM_REG_R1, a2)
        mu.reg_write(arm.UC_ARM_REG_R2, r2)
        mu.reg_write(arm.UC_ARM_REG_R3, 0)
        mu.reg_write(arm.UC_ARM_REG_R4, 0xCAFEBABE)
        mu.reg_write(arm.UC_ARM_REG_SP, SP)
        mu.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
        mu.emu_start(0x475FDC | 1, STOP, count=20000)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == STOP
        assert mu.reg_read(arm.UC_ARM_REG_SP) == SP
        assert mu.reg_read(arm.UC_ARM_REG_R4) == 0xCAFEBABE
        return bytes(mu.mem_read(A6, 16))

    # 1. 3.2K 100p (0x5220), a1=0x507 (normal movie, LR=v7=0 must survive!) & a1=0x509 (movie rec, a6[8]=1):
    #    a6[1] MUST be cleared to 0 so cp_IsLmbMetadataActive() returns 1!
    for a1, exp_a6_4, exp_a6_8 in ((0x507, 0, 1), (0x509, 0x55555555, 1)):
        f = call_update(a1, 5, 0x5220)
        assert f[1] == 0, ('5220_should_clear_a6_1', hex(a1), f.hex())
        assert struct.unpack_from('<I', f, 4)[0] == exp_a6_4, ('lr_clobber_check', hex(a1), f.hex())
        assert f[8] == exp_a6_8 and f[10] == 0 and f[11] == 0, (hex(a1), f.hex())
    # Verify R2 (a3, live until 0x47612A -> sets a6[11]=1) is preserved across PUSH/POP {r2, r4}
    f_r2 = call_update(0x509, 5, 0x5220, r2=1)
    assert f_r2[1] == 0 and f_r2[11] == 1, ('r2_clobber_check', f_r2.hex())

    # 2. Stock FHD 100p (0x0AE0) and 120p (a2=6): a6[1] MUST remain 1 (stock behavior untouched)
    for mode_key, a2 in ((0x0AE0, 5), (0x0AE0, 6), (0x5002, 5)):
        f = call_update(0x509, a2, mode_key)
        assert f[1] == 1, ('stock_100p_must_stay_disabled', hex(mode_key), a2, f.hex())

    # 3. Normal 50p/60p (a2=4) on 0x5220 or 0x5002: a6[1] == 0
    for mode_key in (0x5220, 0x5002):
        f = call_update(0x509, 4, mode_key)
        assert f[1] == 0, (hex(mode_key), f.hex())

    # 4. Special mode a1=0x508 (1288): bypasses 0x476066 entirely, sets a6[1]=1, a6[4]=2
    f = call_update(0x508, 5, 0x5220)
    assert f[1] == 1 and struct.unpack_from('<I', f, 4)[0] == 2, f.hex()

    # 5. Execute real cp_GetLmbEnableFlagsPtr (0xA2FD28) & cp_IsLmbMetadataActive (0xA2E010)
    #    to prove end-to-end CP LMB gate flips 0 -> 1 for 0x5220 while staying 0 for stock 0x0AE0!
    mu.reg_write(arm.UC_ARM_REG_SP, SP)
    mu.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
    mu.emu_start(0xA2FD28 | 1, STOP, count=1000)
    assert mu.reg_read(arm.UC_ARM_REG_R0) == A6

    def check_lmb_active(a6_bytes: bytes) -> int:
        mu.mem_write(A6, a6_bytes)
        mu.mem_write(0x014F73E7, b'\x00')
        mu.reg_write(arm.UC_ARM_REG_SP, SP)
        mu.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
        mu.emu_start(0xA2E010 | 1, STOP, count=20000)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == STOP
        return mu.reg_read(arm.UC_ARM_REG_R0)

    assert check_lmb_active(call_update(0x509, 5, 0x5220)) == 1
    assert check_lmb_active(call_update(0x509, 5, 0x0AE0)) == 0
    assert check_lmb_active(call_update(0x508, 5, 0x5220)) == 0

    return ['cp_lmb_100p_bridge_5220_unlock_and_lr_preserve_verified']


def verify_ntsc_48p_cp(cp_dir: Path) -> list[str]:
    """Verify Stage 1 NTSC 5.8K 47.952p CP chain:
       1. Stock cp_ResolveSysVMode (@ 0xA1B8D8) is unhooked and natively returns 2 for r0==3.
       2. k60_full_format_begin + k60_full_format_end set G.internal_frequency (G+0x2C) = 3 for
          0xAD/0xAE (driving native 47.952 Hz MTG handoff via sub_38C25C/sub_42F000/sub_A1BA84)
          and keep 0 for PAL 0xA9/0xAA & untagged messages; k60_full_format_copy preserves codes 10..11.
       3. k58_clamp_divisor_freq_bridge (@ 0xA1E6E2 in cp_ClampAndCommitFrameDivisor) overrides
          R3=3 -> 0 ONLY for custom 0x0882/0x5220 plans (1V full-rate 47.952p) while keeping
          stock 23.976p plans (0x0880, 0x0821) at R3=3 (2V half-rate)."""
    from unicorn import arm_const as arm

    mu, meta, cp_bin, syms = load_cp_uc(cp_dir)
    assert 'k58_clamp_divisor_freq_bridge' in syms
    assert cp_bin[0xA1B8D8 - BASE:0xA1B8DC - BASE] == bytes.fromhex('032803d0')
    assert cp_bin[0xA1E6E2 - BASE:0xA1E6E6 - BASE] != bytes.fromhex('136819b1')

    STOP = 0x0207F000
    SP = 0x02060000
    mu.mem_write(STOP, b'\x00\xbf\x00\xbf')
    desired = syms['k60_full_format_desired']
    snapshot = syms['k60_full_format_snapshot']

    def put32(a, v): mu.mem_write(a, struct.pack('<I', v & 0xFFFFFFFF))
    def get32(a): return struct.unpack('<I', mu.mem_read(a, 4))[0]

    # 1. Verify stock cp_ResolveSysVMode(3, 0) == 2 natively
    mu.reg_write(arm.UC_ARM_REG_R0, 3)
    mu.reg_write(arm.UC_ARM_REG_R1, 0)
    mu.reg_write(arm.UC_ARM_REG_SP, SP)
    mu.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
    mu.emu_start(0xA1B8D8 | 1, STOP, count=200)
    assert mu.reg_read(arm.UC_ARM_REG_R0) == 2

    # 2. Verify k58_clamp_divisor_freq_bridge (@ 0xA1E6E2) preserves regs and clears R3=3->0 ONLY for 0x0882/0x5220
    plan_buf = 0x02069000
    freq_ptr = 0x02069100
    def run_clamp_hook(mode: int, freq_in: int, r1_flag: int) -> tuple[int, int]:
        put32(plan_buf, mode)
        put32(freq_ptr, freq_in)
        mu.reg_write(arm.UC_ARM_REG_R0, 0xCAFEBABE)
        mu.reg_write(arm.UC_ARM_REG_R1, r1_flag)
        mu.reg_write(arm.UC_ARM_REG_R2, freq_ptr)
        mu.reg_write(arm.UC_ARM_REG_R3, 0xDEAD)
        mu.reg_write(arm.UC_ARM_REG_R11, plan_buf)
        mu.reg_write(arm.UC_ARM_REG_SP, SP)
        end_va = 0xA1E6E6 if r1_flag else 0xA1E6EE
        mu.emu_start(0xA1E6E2 | 1, end_va, count=200)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == end_va
        assert mu.reg_read(arm.UC_ARM_REG_R0) == 0xCAFEBABE
        assert mu.reg_read(arm.UC_ARM_REG_R2) == freq_ptr
        assert mu.reg_read(arm.UC_ARM_REG_SP) == SP
        return mu.reg_read(arm.UC_ARM_REG_R3), end_va

    for r1_flag in (0, 1):
        assert run_clamp_hook(0x0882, 3, r1_flag)[0] == 0   # 5.8K 47.952p -> 1V full-rate
        assert run_clamp_hook(0x0822, 3, r1_flag)[0] == 0   # 4K 3:2 47.952p -> 1V full-rate
        assert run_clamp_hook(0x5220, 3, r1_flag)[0] == 0   # 3.2K 95.904p -> 1V full-rate
        assert run_clamp_hook(0x0880, 3, r1_flag)[0] == 3   # stock 23.976p FF -> stays 2V half-rate
        assert run_clamp_hook(0x0821, 3, r1_flag)[0] == 3   # stock 23.976p S35 -> stays 2V half-rate
        assert run_clamp_hook(0x0882, 0, r1_flag)[0] == 0   # PAL 50p -> stays 0
        assert run_clamp_hook(0x0882, 5, r1_flag)[0] == 5   # 100p -> stays 5

    # 2b. Verify AE/EC 1V 48p hooks:
    #     - k58_ec_ae_23d_bridge (@ 0x2E0F86) & k58_ec_vd_23d_bridge (@ 0x7A655E):
    #       clear state12[+0x23D] ONLY for active_mode 0x0882/0x5220; preserve stock 24p (0x0880/0x0821).
    #     - k58_ec_ae_floor_bridge (@ 0x2E1E4A): skip -256 floor drop when [+0x23D]==0 (48p/96p)
    #       while preserving -256 for stock 24p ([+0x238]=1, [+0x23D]=1).
    #     - k58_ec_fps_238_bridge (@ 0x7B123E): report 4795 (0x0882) / 9590 (0x5220) when [+0x23D]==0
    #       and preserve stock 2398 when [+0x23D]==1.
    for sym_name in ('k58_ec_ae_23d_bridge', 'k58_ec_vd_23d_bridge',
                     'k58_ec_ae_floor_bridge', 'k58_ec_fps_238_bridge'):
        assert sym_name in syms, sym_name

    st12 = 0x0206A000
    mu.mem_write(st12, bytes(0x300))

    def run_23d_hook(site_va: int, ret_va: int, base_reg: int, mode: int, r0_in: int) -> int:
        put32(0x011D09E8, mode)
        mu.mem_write(st12 + 0x23D, b'\xAA')
        mu.reg_write(arm.UC_ARM_REG_R0, r0_in)
        mu.reg_write(arm.UC_ARM_REG_R1, 0x11223344)
        mu.reg_write(arm.UC_ARM_REG_R2, 0x55667788)
        mu.reg_write(base_reg, st12)
        mu.reg_write(arm.UC_ARM_REG_SP, SP)
        mu.emu_start(site_va | 1, ret_va, count=200)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == ret_va
        assert mu.reg_read(arm.UC_ARM_REG_R1) == 0x11223344
        assert mu.reg_read(arm.UC_ARM_REG_R2) == 0x55667788
        assert mu.reg_read(arm.UC_ARM_REG_SP) == SP
        return mu.mem_read(st12 + 0x23D, 1)[0]

    for site_va, ret_va, base_reg in (
        (0x2E0F86, 0x2E0F8A, arm.UC_ARM_REG_R9),
        (0x7A655E, 0x7A6562, arm.UC_ARM_REG_R11),
    ):
        assert run_23d_hook(site_va, ret_va, base_reg, 0x0882, 1) == 0
        assert run_23d_hook(site_va, ret_va, base_reg, 0x0822, 1) == 0
        assert run_23d_hook(site_va, ret_va, base_reg, 0x5220, 1) == 0
        assert run_23d_hook(site_va, ret_va, base_reg, 0x0880, 1) == 1
        assert run_23d_hook(site_va, ret_va, base_reg, 0x0821, 1) == 1
        assert run_23d_hook(site_va, ret_va, base_reg, 0x0880, 0) == 0
        assert run_23d_hook(site_va, ret_va, base_reg, 0x0882, 0) == 0

    def run_floor_hook(b238: int, b23d: int, tv_in: int = 5526) -> int:
        mu.mem_write(st12 + 0x238, bytes([b238]))
        mu.mem_write(st12 + 0x23D, bytes([b23d]))
        mu.mem_write(st12 + 0x1B4, struct.pack('<H', tv_in))
        mu.reg_write(arm.UC_ARM_REG_R0, tv_in)
        mu.reg_write(arm.UC_ARM_REG_R1, 0xDEAD)
        mu.reg_write(arm.UC_ARM_REG_R9, st12)
        mu.reg_write(arm.UC_ARM_REG_SP, SP)
        mu.emu_start(0x2E1E4A | 1, 0x2E1E5A, count=200)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == 0x2E1E5A
        assert mu.reg_read(arm.UC_ARM_REG_SP) == SP
        return struct.unpack('<H', mu.mem_read(st12 + 0x1B4, 2))[0]

    assert run_floor_hook(1, 0, 5526) == 5526  # 48p/96p: keep 1/48s (1V)
    assert run_floor_hook(1, 1, 5526) == 5270  # stock 24p: drop to 1/24s (2V)
    assert run_floor_hook(0, 0, 5541) == 5541  # stock 50p/60p: untouched
    assert run_floor_hook(0, 1, 5285) == 5285  # stock 25p/30p: untouched

    def run_fps_hook(mode: int, b23d: int) -> int:
        put32(0x011D09E8, mode)
        mu.mem_write(st12 + 0x23D, bytes([b23d]))
        mu.reg_write(arm.UC_ARM_REG_R0, 0)
        mu.reg_write(arm.UC_ARM_REG_R1, 0x64)
        mu.reg_write(arm.UC_ARM_REG_R3, 0xABCD1234)
        mu.reg_write(arm.UC_ARM_REG_R4, st12)
        mu.reg_write(arm.UC_ARM_REG_SP, SP)
        mu.emu_start(0x7B123E | 1, 0x7B1242, count=200)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == 0x7B1242
        assert mu.reg_read(arm.UC_ARM_REG_R1) == 0x64
        assert mu.reg_read(arm.UC_ARM_REG_R3) == 0xABCD1234
        assert mu.reg_read(arm.UC_ARM_REG_SP) == SP
        return mu.reg_read(arm.UC_ARM_REG_R0)

    assert run_fps_hook(0x0882, 0) == 4795     # 5.8K 47.952p
    assert run_fps_hook(0x0822, 0) == 4795     # 4K 3:2 47.952p
    assert run_fps_hook(0x5220, 0) == 9590     # 3.2K 95.904p
    assert run_fps_hook(0x0880, 1) == 2398     # stock 23.976p
    assert run_fps_hook(0x0821, 1) == 2398     # stock S35 23.976p
    # Whitelist guard: non-custom modes MUST stay 2398 even if [+0x23D] == 0
    assert run_fps_hook(0x0880, 0) == 2398
    assert run_fps_hook(0x0821, 0) == 2398
    assert run_fps_hook(0x5002, 0) == 2398

    # 2c. Verify k58_prepared_freq_bridge (@ 0x431324 in cp_BuildPreparedIspFrameConfig):
    #     maps prepared+0x448 from 3->0 (0x0882 1V 47.952p) and 3->5 (0x5220 HFR 95.904p)
    #     so downstream ISP/YC frame-flow does not apply 2:1 odd/even VFC frame drops,
    #     while keeping all stock modes (0x0880, 0x0821, PAL 50p/100p) untouched.
    assert 'k58_prepared_freq_bridge' in syms
    prep_buf = 0x0206B000
    mu.mem_write(prep_buf, bytes(0x600))

    def run_prepared_freq_hook(mode: int, freq_in: int) -> int:
        put32(plan_buf, mode)
        put32(prep_buf + 0x448, 0xDEADBEEF)
        mu.reg_write(arm.UC_ARM_REG_R0, freq_in)
        mu.reg_write(arm.UC_ARM_REG_R2, 0x13579BDF)
        mu.reg_write(arm.UC_ARM_REG_R4, 0xCAFEBABE)
        mu.reg_write(arm.UC_ARM_REG_R10, prep_buf)
        mu.reg_write(arm.UC_ARM_REG_R11, plan_buf)
        mu.reg_write(arm.UC_ARM_REG_SP, SP)
        mu.emu_start(0x431324 | 1, 0x431328, count=200)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == 0x431328
        assert mu.reg_read(arm.UC_ARM_REG_R2) == 0x13579BDF
        assert mu.reg_read(arm.UC_ARM_REG_R10) == prep_buf
        assert mu.reg_read(arm.UC_ARM_REG_R11) == plan_buf
        assert mu.reg_read(arm.UC_ARM_REG_SP) == SP
        return get32(prep_buf + 0x448)

    assert run_prepared_freq_hook(0x0882, 3) == 0  # NTSC 5.8K 47.952p -> 1V full-rate
    assert run_prepared_freq_hook(0x0822, 3) == 0  # NTSC 4K 3:2 47.952p -> 1V full-rate
    assert run_prepared_freq_hook(0x5220, 3) == 5  # NTSC 3.2K 95.904p -> HFR 2x-rate
    assert run_prepared_freq_hook(0x0880, 3) == 3  # stock 23.976p FF -> untouched
    assert run_prepared_freq_hook(0x0821, 3) == 3  # stock 23.976p S35 -> untouched
    assert run_prepared_freq_hook(0x0882, 0) == 0  # PAL 5.8K 50p -> untouched
    assert run_prepared_freq_hook(0x5220, 5) == 5  # PAL 3.2K 100p -> untouched

    # 3. Wire begin + commit + G.internal_frequency=3 + k60_full_format_copy (0x7D50FA) survival
    def copy_stub(uc, addr, _sz, _ud):
        if addr == 0x585FB8:
            uc.reg_write(arm.UC_ARM_REG_PC, uc.reg_read(arm.UC_ARM_REG_LR))
    h_cp = mu.hook_add(UC_HOOK_CODE, copy_stub, begin=0x585FB8, end=0x585FB8)
    try:
        msg_buf = 0x02068000
        def begin_commit_copy(rate_byte: int, tag: int, ilmode_in: int = 0) -> tuple[int, int, int]:
            wire = bytearray(bytes.fromhex('050000401b000000030000000000000000000000'))
            wire[9] = rate_byte
            wire[19] = tag
            mu.mem_write(msg_buf, bytes(wire))
            put32(DESIRED_STATE + 0x2C, 0x99)
            mu.reg_write(arm.UC_ARM_REG_R1, 3)
            mu.reg_write(arm.UC_ARM_REG_R5, ilmode_in)
            mu.reg_write(arm.UC_ARM_REG_R6, msg_buf)
            mu.reg_write(arm.UC_ARM_REG_R8, DESIRED_STATE)
            mu.reg_write(arm.UC_ARM_REG_SP, SP)
            mu.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
            mu.emu_start(syms['k60_full_format_begin'] | 1, STOP, count=5000)
            mu.reg_write(arm.UC_ARM_REG_R0, 0)
            mu.reg_write(arm.UC_ARM_REG_R6, msg_buf)
            mu.reg_write(arm.UC_ARM_REG_R8, DESIRED_STATE)
            mu.reg_write(arm.UC_ARM_REG_SP, SP)
            mu.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
            mu.emu_start(syms['k60_full_format_end'] | 1, STOP, count=5000)
            des_code = get32(desired) & 15
            g_freq = get32(DESIRED_STATE + 0x2C)
            put32(snapshot, 0)
            mu.reg_write(arm.UC_ARM_REG_R0, B)
            mu.reg_write(arm.UC_ARM_REG_R1, DESIRED_STATE)
            mu.reg_write(arm.UC_ARM_REG_R2, 0xD14)
            mu.reg_write(arm.UC_ARM_REG_SP, SP)
            mu.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
            mu.emu_start(0x7D50FA | 1, 0x7D50FE, count=5000)
            return des_code, get32(snapshot) & 15, g_freq

        assert begin_commit_copy(1, 0xAD, 0) == (10, 10, 3)  # NTSC 5.8K 4K -> G+0x2C = 3 (47.952 Hz MTG)
        assert begin_commit_copy(1, 0xAE, 0) == (11, 11, 3)  # NTSC 5.8K HD -> G+0x2C = 3 (47.952 Hz MTG)
        assert begin_commit_copy(1, 0xAF, 0) == (0, 0, 0)    # 96p isolated to feat/ntsc-96p -> rejected here
        assert begin_commit_copy(1, 0xB0, 0) == (13, 13, 3)  # NTSC 4K 3:2 48p -> G+0x2C = 3 (47.952 Hz MTG)
        assert begin_commit_copy(0, 0xAD, 0) == (0, 0, 0)    # untagged/wrong rate -> restores G+0x2C = 0
        assert begin_commit_copy(0, 0xAE, 0) == (0, 0, 0)
        assert begin_commit_copy(0, 0xB0, 0) == (0, 0, 0)
        assert begin_commit_copy(2, 0x00, 3) == (0, 0, 3)    # native 24p (rate=2, ilmode=3) -> stays 3
        assert begin_commit_copy(1, 0xA9, 0) == (5, 5, 0)    # PAL 5.8K 4K -> stays 0
        assert begin_commit_copy(1, 0xAA, 0) == (6, 6, 0)    # PAL 5.8K HD -> stays 0
    finally:
        mu.hook_del(h_cp)

    return ['cp_ntsc_48p_native_mtg_handoff_and_1v_divisor_verified']


def verify_eshutter_12800_hook(cp_dir: Path) -> list[str]:
    """Unicorn verification of pure electronic shutter Phase 2 dynamic unlock hook.

    Verifies:
      1. Exact patched BL encoding at 0x2CC412 -> k60_eshutter_max_tv_bridge.
      2. Real ROM flow 0x2CC3C0..0x2CC43E for 14-bit (1/12800 & 1/12000) vs 12-bit
         (1/25600 & 1/16000) across FF/APS-C, Silent vs Mech/EFCS, Still vs Movie/S&Q,
         1/3 EV vs 1/2 EV step modes, stock 0->0x1C00 fallback, and non-lowering invariant.
      3. Direct bridge ABI hygiene (all regs except R4/APSR & SP preserved, unsigned LO boundary
         0x1DA9/0x1DAA/0x1DAB/0x8000, R4==0 fast-exit, silent_mode==2, shoot_mode==4).
      4. Native 1/3 EV (0x2C54F4) & 1/2 EV (0x7B1AFA) fraction tables + real P-mode dial
         stepping via cp_Ec_StepDialShutterTv (0x7818FA) through 1/12800 and 1/25600.
    """
    from unicorn import arm_const as arm

    mu, meta, cp_bin, syms = load_cp_uc(cp_dir)
    if not meta.get('eshutter_12800'):
        return ['eshutter_12800_disabled']

    assert 'k60_eshutter_max_tv_bridge' in syms
    bridge_va = syms['k60_eshutter_max_tv_bridge'] & ~1
    # 1. Verify exact patched 4-byte Thumb-2 BL at 0x2CC412 -> bridge_va
    patched = cp_bin[0x2CC412 - BASE:0x2CC412 - BASE + 4]
    assert patched != bytes.fromhex('b4f8b840'), '0x2CC412 still unpatched'
    hw1, hw2 = struct.unpack('<HH', patched)
    assert (hw1 & 0xF800) == 0xF000 and (hw2 & 0xD000) == 0xD000, patched.hex()
    s = (hw1 >> 10) & 1
    j1, j2 = (hw2 >> 13) & 1, (hw2 >> 11) & 1
    i1, i2 = 1 ^ j1 ^ s, 1 ^ j2 ^ s
    imm25 = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
    if s:
        imm25 -= 1 << 25
    assert (0x2CC412 + 4 + imm25) == bridge_va, (hex(0x2CC412 + 4 + imm25), hex(bridge_va))

    state12 = 0x02020000
    out_a6 = 0x02024000
    sp_base = 0x02060000
    frame_r7 = 0x02060200
    stop = 0x0207F000
    mu.mem_write(stop, b'\x00\xbf\x00\xbf')

    def run_range_slice(
        mech_tv: int, silent_mode: int, shoot_mode: int, efcs: int = 0, step_mode: int = 1,
        fmt_mask: int = 2, raw_type: int = 1, cap_mode: int = 0, apsc: int = 0, hw_cap: int = 3,
    ) -> tuple[int, int, int]:
        mu.mem_write(0x0148A4CE, bytes(0xC0))
        mu.mem_write(0x0148A586, struct.pack('<H', mech_tv))
        mu.mem_write(0x0143C738, struct.pack('<I', hw_cap))
        mu.mem_write(0x011CF970, struct.pack('<II', fmt_mask, raw_type))
        mu.mem_write(0x011CF9B4, struct.pack('<I', cap_mode))
        mu.mem_write(state12, bytes(0xE00))
        mu.mem_write(state12 + 0x274, struct.pack('<I', apsc))
        mu.mem_write(state12 + 0x314, struct.pack('<I', shoot_mode))
        mu.mem_write(state12 + 0x350, struct.pack('<I', step_mode))
        mu.mem_write(state12 + 0x4A8, struct.pack('<I', silent_mode))
        mu.mem_write(state12 + 0x4B0, struct.pack('<I', 1))
        mu.mem_write(state12 + 0x4D4, struct.pack('<I', efcs))
        mu.mem_write(state12 + 0x804, struct.pack('<I', 2))
        mu.mem_write(state12 + 0xD6A, b'\x00')
        mu.mem_write(out_a6, bytes(0x100))
        # 0x2CC422: f868 = LDR R0, [R7, #0x0C] loads a6
        mu.mem_write(frame_r7 + 0x0C, struct.pack('<I', out_a6))

        mu.reg_write(arm.UC_ARM_REG_R11, state12)
        mu.reg_write(arm.UC_ARM_REG_R7, frame_r7)
        mu.reg_write(arm.UC_ARM_REG_SP, sp_base)
        mu.reg_write(arm.UC_ARM_REG_R1, 0x11112222)
        mu.reg_write(arm.UC_ARM_REG_R2, 0x33334444)
        mu.reg_write(arm.UC_ARM_REG_R3, 0x55556666)
        mu.reg_write(arm.UC_ARM_REG_R5, 0x77778888)
        mu.reg_write(arm.UC_ARM_REG_R6, 0x9999AAAA)
        mu.reg_write(arm.UC_ARM_REG_R8, 0xBBBBCCCC)
        mu.reg_write(arm.UC_ARM_REG_R12, 0xDDDDEEEE)
        mu.emu_start(0x2CC3C0 | 1, 0x2CC43E, count=200)
        assert mu.reg_read(arm.UC_ARM_REG_SP) == sp_base
        assert mu.reg_read(arm.UC_ARM_REG_R2) == 0x33334444
        assert mu.reg_read(arm.UC_ARM_REG_R3) == 0x55556666
        assert mu.reg_read(arm.UC_ARM_REG_R6) == 0x9999AAAA
        assert mu.reg_read(arm.UC_ARM_REG_R8) == 0xBBBBCCCC
        assert mu.reg_read(arm.UC_ARM_REG_R11) == state12
        assert mu.reg_read(arm.UC_ARM_REG_R12) == 0xDDDDEEEE
        r4_tv = mu.reg_read(arm.UC_ARM_REG_R4)
        a6_84, a6_86, a6_88 = struct.unpack('<3H', mu.mem_read(out_a6 + 0x84, 6))
        assert a6_84 == r4_tv and a6_88 == r4_tv and a6_86 == 0x0B00
        return r4_tv, a6_84, a6_88

    # 2. Pure electronic shutter (Silent ON) in 14-bit Still mode: 1/3 EV -> 0x1DAA, 1/2 EV -> 0x1D80
    assert run_range_slice(0x1D00, silent_mode=1, shoot_mode=0, efcs=1, step_mode=1)[0] == 0x1DAA
    assert run_range_slice(0x1D00, silent_mode=1, shoot_mode=0, efcs=0, step_mode=1)[0] == 0x1DAA
    assert run_range_slice(0x1D00, silent_mode=1, shoot_mode=0, efcs=1, step_mode=2)[0] == 0x1D80

    # 2b. Phase 2: 12-bit Still (0xA100/0xA130) -> 1/3 EV 0x1EAA (1/25600), 1/2 EV 0x1E00 (1/16000)
    for fmt_mask, raw_type in ((1, 3), (4, 3), (2, 0), (3, 0), (6, 0)):
        for cap_mode in (1, 2, 25, 26, 27):
            assert run_range_slice(0x1D00, 1, 0, step_mode=1, fmt_mask=fmt_mask, raw_type=raw_type, cap_mode=cap_mode, apsc=0)[0] == 0x1EAA
            assert run_range_slice(0x1D00, 1, 0, step_mode=1, fmt_mask=fmt_mask, raw_type=raw_type, cap_mode=cap_mode, apsc=1)[0] == 0x1EAA
            assert run_range_slice(0x1D00, 1, 0, step_mode=2, fmt_mask=fmt_mask, raw_type=raw_type, cap_mode=cap_mode, apsc=0)[0] == 0x1E00
            assert run_range_slice(0x1D00, 1, 0, step_mode=2, fmt_mask=fmt_mask, raw_type=raw_type, cap_mode=cap_mode, apsc=1)[0] == 0x1E00
    # 2c. Phase 2 fail-safe to 14-bit: Single/Single-Brk/WB-Brk, out-of-range cap_mode, Lossless/Uncomp RAW, JPEG+HEIF(5), or missing hw_cap bit
    for kw in (
        dict(fmt_mask=3, raw_type=1, cap_mode=1),          # Lossless/Uncompressed RAW in Cont -> 14-bit
        dict(fmt_mask=2, raw_type=1, cap_mode=26),         # Lossless/Uncompressed RAW in Hi+ -> 14-bit
        dict(fmt_mask=3, raw_type=0, cap_mode=0),          # Single shot Compressed RAW -> 14-bit
        dict(fmt_mask=1, raw_type=3, cap_mode=3),          # WB/DRO Bracket JPEG -> 14-bit
        dict(fmt_mask=1, raw_type=3, cap_mode=23),         # Single/Focus Bracket JPEG -> 14-bit
        dict(fmt_mask=1, raw_type=3, cap_mode=28),         # cap_mode - 1 = 27 > 0x1A -> 14-bit
        dict(fmt_mask=1, raw_type=3, cap_mode=0xFFFFFFFF), # Unsigned wrap guard -> 14-bit
        dict(fmt_mask=5, raw_type=3, cap_mode=26),         # Dual JPEG+HEIF -> 14-bit (matches sub_A2A91E)
        dict(fmt_mask=0, raw_type=0, cap_mode=26),         # Uninitialized snapshot -> 14-bit
        dict(fmt_mask=3, raw_type=0, cap_mode=26, apsc=0, hw_cap=2),  # FF bit0 missing -> 14-bit
        dict(fmt_mask=3, raw_type=0, cap_mode=26, apsc=1, hw_cap=1),  # APS-C bit1 missing -> 14-bit
    ):
        assert run_range_slice(0x1D00, 1, 0, step_mode=1, **kw)[0] == 0x1DAA, kw
        assert run_range_slice(0x1D00, 1, 0, step_mode=2, **kw)[0] == 0x1D80, kw

    # 3. Mechanical shutter & EFCS (Silent OFF) -> strictly locked at 1/8000 (0x1D00) EVEN in 12-bit Cont Hi+
    assert run_range_slice(0x1D00, silent_mode=0, shoot_mode=0, efcs=0, step_mode=1, fmt_mask=3, raw_type=0, cap_mode=26)[0] == 0x1D00
    assert run_range_slice(0x1D00, silent_mode=0, shoot_mode=0, efcs=1, step_mode=1, fmt_mask=3, raw_type=0, cap_mode=26)[0] == 0x1D00
    assert run_range_slice(0x1D00, silent_mode=0, shoot_mode=0, efcs=1, step_mode=2, fmt_mask=3, raw_type=0, cap_mode=26)[0] == 0x1D00
    assert run_range_slice(0x1D00, silent_mode=2, shoot_mode=0, efcs=0, step_mode=1, fmt_mask=3, raw_type=0, cap_mode=26)[0] == 0x1D00

    # 4. Movie / S&Q non-still modes {1, 2, 3} -> stay 1/8000 even if silent_mode==1 & 12-bit Cont; mode 4 allowed
    for non_still in (1, 2, 3):
        assert run_range_slice(0x1D00, silent_mode=1, shoot_mode=non_still, step_mode=1, fmt_mask=3, raw_type=0, cap_mode=26)[0] == 0x1D00
    assert run_range_slice(0x1D00, silent_mode=1, shoot_mode=4, step_mode=1)[0] == 0x1DAA

    # 5. Stock 0 -> 0x1C00 fallback preserved when NVRAM baseline is 0
    assert run_range_slice(0x0000, silent_mode=1, shoot_mode=0, fmt_mask=3, raw_type=0, cap_mode=26)[0] == 0x1C00
    assert run_range_slice(0x0000, silent_mode=0, shoot_mode=0)[0] == 0x1C00

    # 6. Direct bridge register-hygiene & boundary checks (incl. R4==0 fast exit & 0x8000 unsigned LO)
    sentinels = {
        arm.UC_ARM_REG_R0: 0xCAFEBABE, arm.UC_ARM_REG_R1: 0x11223344,
        arm.UC_ARM_REG_R2: 0x22334455, arm.UC_ARM_REG_R3: 0x33445566,
        arm.UC_ARM_REG_R5: 0x55667788, arm.UC_ARM_REG_R6: 0x66778899,
        arm.UC_ARM_REG_R7: 0x778899AA, arm.UC_ARM_REG_R8: 0x8899AABB,
        arm.UC_ARM_REG_R10: 0xAABBCCDD, arm.UC_ARM_REG_R12: 0xCCDDEEFF,
    }
    for mech_tv, step_mode, cap_mode, raw_type, exp_r4 in (
        (0x0000, 1, 26, 0, 0x0000),
        (0x1DA9, 1, 0,  1, 0x1DAA),
        (0x1DAA, 1, 0,  1, 0x1DAA),
        (0x1DAB, 1, 0,  1, 0x1DAB),
        (0x8000, 1, 26, 0, 0x8000),
        (0x1D7F, 2, 0,  1, 0x1D80),
        (0x1D80, 2, 0,  1, 0x1D80),
        (0x1D81, 2, 0,  1, 0x1D81),
        (0x1EA9, 1, 26, 0, 0x1EAA),
        (0x1EAA, 1, 26, 0, 0x1EAA),
        (0x1EAB, 1, 26, 0, 0x1EAB),
        (0x1DFF, 2, 26, 0, 0x1E00),
        (0x1E00, 2, 26, 0, 0x1E00),
        (0x1E01, 2, 26, 0, 0x1E01),
    ):
        mu.mem_write(0x0148A586, struct.pack('<H', mech_tv))
        mu.mem_write(0x0143C738, struct.pack('<I', 3))
        mu.mem_write(0x011CF970, struct.pack('<II', 3, raw_type))
        mu.mem_write(0x011CF9B4, struct.pack('<I', cap_mode))
        mu.mem_write(state12 + 0x274, struct.pack('<I', 0))
        mu.mem_write(state12 + 0x4A8, struct.pack('<I', 1))
        mu.mem_write(state12 + 0x314, struct.pack('<I', 0))
        mu.mem_write(state12 + 0x350, struct.pack('<I', step_mode))
        for reg, val in sentinels.items():
            mu.reg_write(reg, val)
        mu.reg_write(arm.UC_ARM_REG_R4, 0x0148A4CE)
        mu.reg_write(arm.UC_ARM_REG_R11, state12)
        mu.reg_write(arm.UC_ARM_REG_SP, sp_base)
        mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
        mu.emu_start(bridge_va | 1, stop, count=96)
        for reg, val in sentinels.items():
            assert mu.reg_read(reg) == val, (hex(mech_tv), reg)
        assert mu.reg_read(arm.UC_ARM_REG_R4) == exp_r4, (hex(mech_tv), step_mode, cap_mode, hex(mu.reg_read(arm.UC_ARM_REG_R4)))
        assert mu.reg_read(arm.UC_ARM_REG_SP) == sp_base

    # 7. Native 1/3 EV (0x2C54F4) and 1/2 EV (0x7B1AFA) fraction lookup (1/8000..1/25600)
    num_p, den_p = 0x02025000, 0x02025004
    for tv, exp_den in ((0x1D00, 8000), (0x1D55, 10000), (0x1DAA, 12800), (0x1E00, 16000), (0x1E55, 20000), (0x1EAA, 25600)):
        mu.reg_write(arm.UC_ARM_REG_R0, tv)
        mu.reg_write(arm.UC_ARM_REG_R1, num_p)
        mu.reg_write(arm.UC_ARM_REG_R2, den_p)
        mu.reg_write(arm.UC_ARM_REG_SP, sp_base)
        mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
        mu.emu_start(0x2C54F4 | 1, stop, count=200)
        assert (struct.unpack('<H', mu.mem_read(num_p, 2))[0], struct.unpack('<I', mu.mem_read(den_p, 4))[0]) == (1, exp_den)
    for tv, exp_den in ((0x1D00, 8000), (0x1D80, 12000), (0x1E00, 16000)):
        mu.reg_write(arm.UC_ARM_REG_R0, state12)
        mu.reg_write(arm.UC_ARM_REG_R1, tv)
        mu.reg_write(arm.UC_ARM_REG_R2, num_p)
        mu.reg_write(arm.UC_ARM_REG_R3, den_p)
        mu.reg_write(arm.UC_ARM_REG_SP, sp_base)
        mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
        mu.emu_start(0x7B1AFA | 1, stop, count=200)
        assert (struct.unpack('<H', mu.mem_read(num_p, 2))[0], struct.unpack('<I', mu.mem_read(den_p, 4))[0]) == (1, exp_den)

    # 8. Real P-mode Program Shift via cp_Ec_StepDialShutterTv (0x7818FA):
    #    14-bit (1/12800 & 1/12000) and 12-bit (1/25600 & 1/16000) round-trip cleanly with zero off-grid drift.
    a3_pair = 0x02026000
    def step_dial(step_mode: int, max_tv: int, start_av: int, start_tv: int, clicks: int) -> tuple[int, int]:
        mu.mem_write(state12, bytes(0xE00))
        mu.mem_write(state12 + 0x350, struct.pack('<I', step_mode))
        mu.mem_write(state12 + 0x494, struct.pack('<b', clicks))
        mu.mem_write(out_a6, bytes(0x100))
        mu.mem_write(out_a6 + 78, struct.pack('<H', 0x1000))   # min Av
        mu.mem_write(out_a6 + 80, struct.pack('<H', 0x1C00))   # max Av
        mu.mem_write(out_a6 + 90, struct.pack('<H', 0x0B00))   # min Tv
        mu.mem_write(out_a6 + 92, struct.pack('<H', max_tv))   # max Tv
        mu.mem_write(a3_pair, struct.pack('<HHH', start_av, 0, start_tv))
        mu.reg_write(arm.UC_ARM_REG_R0, state12)
        mu.reg_write(arm.UC_ARM_REG_R1, out_a6)
        mu.reg_write(arm.UC_ARM_REG_R2, a3_pair)
        mu.reg_write(arm.UC_ARM_REG_R3, 0)
        mu.reg_write(arm.UC_ARM_REG_SP, sp_base)
        mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
        mu.emu_start(0x7818FA | 1, stop, count=2000)
        av, _, tv = struct.unpack('<HHH', mu.mem_read(a3_pair, 6))
        return av, tv

    # 14-bit 1/3 EV: 0x1D00 -> +1 = 0x1D55 -> +1 = 0x1DAA -> clamp -> -2 = 0x1D00
    av, tv = step_dial(1, 0x1DAA, 0x1600, 0x1D00, +1)
    assert (av, tv) == (0x1600 - 0x55, 0x1D55), (hex(av), hex(tv))
    av, tv = step_dial(1, 0x1DAA, av, tv, +1)
    assert (av, tv) == (0x1600 - 0xAA, 0x1DAA), (hex(av), hex(tv))
    av_c, tv_c = step_dial(1, 0x1DAA, av, tv, +1)
    assert (av_c, tv_c) == (av, 0x1DAA), (hex(av_c), hex(tv_c))
    av_b, tv_b = step_dial(1, 0x1DAA, av, tv, -2)
    assert (av_b, tv_b) == (0x1600, 0x1D00), (hex(av_b), hex(tv_b))

    # 12-bit 1/3 EV: 0x1D00 -> 5 clicks (stock 0x55 = 256//3 stride) -> 0x1EA9 (1/25600),
    # +1 more click clamps at 0x1EAA (1/25600), and every stepped value maps cleanly via 0x2C54F4.
    av, tv = 0x1600, 0x1D00
    for exp_tv, exp_den in (
        (0x1D55, 10000),
        (0x1DAA, 12800),
        (0x1DFF, 16000),
        (0x1E54, 20000),
        (0x1EA9, 25600),
    ):
        av, tv = step_dial(1, 0x1EAA, av, tv, +1)
        assert tv == exp_tv, (hex(av), hex(tv), hex(exp_tv))
        mu.reg_write(arm.UC_ARM_REG_R0, tv)
        mu.reg_write(arm.UC_ARM_REG_R1, num_p)
        mu.reg_write(arm.UC_ARM_REG_R2, den_p)
        mu.reg_write(arm.UC_ARM_REG_SP, sp_base)
        mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
        mu.emu_start(0x2C54F4 | 1, stop, count=200)
        assert (struct.unpack('<H', mu.mem_read(num_p, 2))[0], struct.unpack('<I', mu.mem_read(den_p, 4))[0]) == (1, exp_den)
    av_c, tv_c = step_dial(1, 0x1EAA, av, tv, +1)
    assert tv_c == 0x1EAA, (hex(av_c), hex(tv_c))
    av_c2, tv_c2 = step_dial(1, 0x1EAA, av_c, tv_c, +1)
    assert (av_c2, tv_c2) == (av_c, 0x1EAA), (hex(av_c2), hex(tv_c2))
    av_b, tv_b = step_dial(1, 0x1EAA, av, tv, -5)
    assert (av_b, tv_b) == (0x1600, 0x1D00), (hex(av_b), hex(tv_b))

    # 14-bit & 12-bit 1/2 EV: 0x1D00 -> 0x1D80 (1/12000) -> 0x1E00 (1/16000) -> clamp -> -2 = 0x1D00
    av, tv = step_dial(2, 0x1D80, 0x1600, 0x1D00, +1)
    assert (av, tv) == (0x1580, 0x1D80), (hex(av), hex(tv))
    av_b, tv_b = step_dial(2, 0x1D80, av, tv, -1)
    assert (av_b, tv_b) == (0x1600, 0x1D00), (hex(av_b), hex(tv_b))
    av, tv = step_dial(2, 0x1E00, 0x1600, 0x1D00, +2)
    assert (av, tv) == (0x1500, 0x1E00), (hex(av), hex(tv))
    av_c, tv_c = step_dial(2, 0x1E00, av, tv, +1)
    assert (av_c, tv_c) == (0x1500, 0x1E00), (hex(av_c), hex(tv_c))
    av_b, tv_b = step_dial(2, 0x1E00, av, tv, -2)
    assert (av_b, tv_b) == (0x1600, 0x1D00), (hex(av_b), hex(tv_b))

    return ['cp_eshutter_phase2_14bit_12800_12bit_25600_isolation_and_dial_verified']


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cp-dir', type=Path, default=ROOT / 'build/dev/cp-hs58k')
    parser.add_argument('--mlut-only', action='store_true', help='Run only the MLUT firmware regression')
    args = parser.parse_args()
    cp_dir = args.cp_dir.resolve()
    core = None
    rect = None
    raw_fmt = None
    pfr_guard = None
    esram_guard = None
    lmb_100p = None
    if not args.mlut_only:
        meta = json.loads((cp_dir / 'manifest.json').read_text('utf-8'))
        if meta.get('format_profiles'):
            from test_cp_profiles import verify_image
            core = verify_image(cp_dir)
            if meta.get('hs58k') and meta['protocol_build'] in ('0x4b3236e9', '0x4b3236ea', '0x4b3236eb', '0x4b3236ec', '0x4b3236ed', '0x4b3236ef', '0x4b3236f2'):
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
        pfr_guard = verify_splitee_pfr_guard(cp_dir)
        esram_guard = verify_esram_core_guard(cp_dir)
        lmb_100p = verify_lmb_100p_bridge(cp_dir)
        ntsc_48p = verify_ntsc_48p_cp(cp_dir)
        eshutter_12800 = verify_eshutter_12800_hook(cp_dir)
    else:
        ntsc_48p = None
        eshutter_12800 = None
    mlut = verify_mlut_unicorn(cp_dir)
    print(json.dumps({'status': 'PASS', 'cp': core, 'rect': rect, 'raw_fmt': raw_fmt, 'pfr_guard': pfr_guard, 'esram_guard': esram_guard, 'lmb_100p': lmb_100p, 'ntsc_48p': ntsc_48p, 'eshutter_12800': eshutter_12800, 'mlut': mlut}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
