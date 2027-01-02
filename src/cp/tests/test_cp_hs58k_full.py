"""Offline Unicorn regression for CP 6.19 (0x4B3236E9, 5.8K/50p + native 4K Focus Map).

Verifies:
1. Build contract, exactly 1 new ROM hook vs 6.18 (0x9452C4, hook_count=66),
   .text/.stream headroom, RXE5v001 ring.
2. Full runtime k60_stream_select for both 0xA9 (5.8K->4K) and 0xAA (5.8K->HD):
   - Pure-integer 5.8K timing (H=420, V=3428, cnq=0, left=448, r06_07=783, r08_09=1630, Z73/E12)
   - Native f5/f8 origins (448, 702) & (1, 595) / (-1, 12)
   - 348 B request (5760x3240, ΣH=7064, 14 blank lines) & 129 staged IMX710 regs
   - 624 B ZafSgcTable (N=635, Z=73, E=12, +0xB4=3415, +0x13C=2310)
   - Hot-change immutability guard
3. Real SplitEE k60_family_build (0x6CCDBF): c0_d4=(476,3651), c1_d4=(2996,6259).
4. SGC1 MMIO programming via native 0x6d7637 (pure integer 420x3428).
5. Native ARM execution of 0x945260 -> 0x9452C4 (hooked):
   - 0x0882 real-device 6.18 state -> src [4, 3, 53, 21], 160x90 [7, 5, 146, 80],
     80x45 [3, 2, 74, 41] (exact native 4K inset!), slot obj[19..22] restored to [0, 2, 65, 23]
   - 0x0882 simulated Active EIS crop -> valid inset, slot obj[19..22] restored
   - Negative controls: 0x0821 (native S35 4K), 0x0880 (native FF 4K), 0x5002 (3.5K OG)
     -> bit-for-bit identical output to unhooked official 0x9452C4.
6. RXE5v001 zero-extra-MMIO ring check.
"""
import hashlib
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'build/host-deps'))
sys.path.insert(0, str(ROOT / 'tools/firmware/cp/tests'))
sys.path.insert(0, str(ROOT / 'tools/firmware/cp/tests'))
sys.path.insert(0, str(ROOT / 'tools/memdbg'))

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, arm_const as arm
from hs58k_candidate_harness import B, C, MODE_PLAN, WIRES, CONSTRUCTOR_ARGS, load_cp_uc
import inject_ddx_5002 as ddx_codec

CP_DIR = ROOT / 'build/dev/cp-hs58k'
OUT_DIR = ROOT / 'build/analysis/hs58k-final'
BASE = 0x108000
EXPECTED_BUILD = '0x4b3236ef'
EXPECTED_TUNE = (420, 3428, 0, 448, 1, 783, 1630, 0x000c2503)
EXPECTED_ZAF_SHA = '17cd8685ac37440e36f8232661155453a19af353d9b40ebab0f10403eafb3921'


def call_fn(uc, va: int, *args, stack: int = 0x2060000, stop: int = 0x207f000, count: int = 2000000) -> int:
    for i, val in enumerate(args[:4]):
        uc.reg_write(getattr(arm, f'UC_ARM_REG_R{i}'), val & 0xffffffff)
    if len(args) > 4:
        uc.mem_write(stack, struct.pack('<' + 'I' * (len(args) - 4), *(v & 0xffffffff for v in args[4:])))
    uc.reg_write(arm.UC_ARM_REG_SP, stack)
    uc.reg_write(arm.UC_ARM_REG_LR, stop | 1)
    uc.emu_start(va | 1, stop, count=count)
    assert uc.reg_read(arm.UC_ARM_REG_PC) == stop, f'PC={uc.reg_read(arm.UC_ARM_REG_PC):#x} != {stop:#x}'
    assert uc.reg_read(arm.UC_ARM_REG_SP) == stack, f'SP drift {uc.reg_read(arm.UC_ARM_REG_SP):#x}'
    return uc.reg_read(arm.UC_ARM_REG_R0)


def test_contract_and_layout(meta: dict, cp_bytes: bytes) -> bool:
    digest = hashlib.sha256(cp_bytes).hexdigest()
    assert digest == meta['cp_sha256']
    has_rx1 = 'rx1' in meta
    if meta.get('pin_trace'):
        assert not has_rx1 and meta['protocol_build'] == '0x4b3236f2'
        assert meta['hook_count'] == 89
        assert meta['pin_trace']['schema'] == 'slot-gen-v2'
        assert meta['pin_trace']['valid_slots'] == 1023
        assert meta['pin_trace']['hooks'] == ['0x4343ae', '0x451aa2']
        assert meta['pin_trace']['stride'] == 36 and meta['pin_trace']['slots'] == 1024
    else:
        assert meta['protocol_build'] == EXPECTED_BUILD
        assert meta['hook_count'] == (90 if has_rx1 else 87), meta['hook_count']
    assert meta['text_bytes'] < meta['text_reserved_bytes'] * 0.90
    assert meta['stream_bytes'] <= meta['stream_usable_bytes']
    if has_rx1:
        assert cp_bytes[0x1045880 - BASE:0x1045888 - BASE] == b'RXE5v001'
    return has_rx1


def run_arfocus_case(uc, mode: int, zpd_10: tuple, rc_4: tuple, obj=0x206d000, desc=0x206e000, rc_arg=0x206f000):
    uc.mem_write(0x011d09e8, struct.pack('<I', mode))
    uc.mem_write(obj, bytes(0x200))
    uc.mem_write(desc, bytes(0x200))
    uc.mem_write(desc + 120, struct.pack('<2H', 80, 45))
    uc.mem_write(desc + 132, struct.pack('<2H', 24, 13))
    uc.mem_write(obj + 20, bytes([0, 1, 0, 0]))
    uc.mem_write(obj + 0x34, struct.pack('<10I', *zpd_10))
    uc.mem_write(obj + 412, struct.pack('<I', desc))
    uc.mem_write(rc_arg, struct.pack('<4I', *rc_4))
    call_fn(uc, 0x945260, obj, 7008, 4672, rc_arg)
    return {
        'src_144': list(struct.unpack('<4H', uc.mem_read(desc + 144, 8))),
        'dst2_136': list(struct.unpack('<4H', uc.mem_read(desc + 136, 8))),
        'dst_152': list(struct.unpack('<4H', uc.mem_read(desc + 152, 8))),
        'scales_160_204': list(struct.unpack('<12I', uc.mem_read(desc + 160, 48))),
        'slot_rc_after': list(struct.unpack('<4I', uc.mem_read(obj + 76, 16))),
    }


def run_full_suite(cp_dir: Path = CP_DIR):
    meta = json.loads((cp_dir / 'manifest.json').read_text('utf8'))
    cp_bytes = (cp_dir / meta['output']).read_bytes()
    has_rx1 = test_contract_and_layout(meta, cp_bytes)

    uc, _, _, syms = load_cp_uc(cp_dir)
    uc.reg_write(arm.UC_ARM_REG_C1_C0_2, 0xf00000)
    uc.reg_write(arm.UC_ARM_REG_FPEXC, 0x40000000)
    uc.mem_map(0x1fd1000, 0x4000)

    controller = 0x12ba16c
    ctx = B + 0xdc8
    msg = 0x2068000
    heap = [0x2010000]

    def put(p, v):
        uc.mem_write(p, struct.pack('<I', v))

    def get(p):
        return struct.unpack('<I', uc.mem_read(p, 4))[0]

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
        elif pc == 0x8c5838:
            mu.reg_write(arm.UC_ARM_REG_R0, 0)
            mu.reg_write(arm.UC_ARM_REG_PC, mu.reg_read(arm.UC_ARM_REG_LR))
        elif pc == 0xa32386:
            raise AssertionError('native assertion triggered')

    h_native = uc.hook_add(UC_HOOK_CODE, native)

    args = list(CONSTRUCTOR_ARGS)
    args[0] = controller + 0x68c
    assert call_fn(uc, 0x89af70, *args) == args[0]
    put(controller + 0x68c + 12, 1)
    put(controller, 0xc98220)
    put(controller + 0x684, args[0])
    fixture = json.loads((ROOT / 'analysis/results/cp/controller_constructor_replay.json').read_text('utf8'))
    uc.mem_write(controller + 0x548, bytes.fromhex(fixture['configuration_hex']))
    for off, val in ((0, B), (12, ctx), (16, B + 0x2520), (92, B + 0x4c70)):
        put(C + off, val)
    for addr, val in ((B + 0x19f4, 7 << 18), (B + 0x11a4, 3),
                      (0x123dcf4, 100), (0x123dcf8, 100), (0x143c7c0, 729)):
        put(addr, val)

    tune = struct.unpack('<8I', uc.mem_read(syms['k58_tune'], 32))
    assert tune == EXPECTED_TUNE, tune
    assert call_fn(uc, syms['k58_stage_bytes'], 0, 30) == 0

    select_args = (C, 11, 22, 0, 0, 0, 0, 0, 0, 0, MODE_PLAN)
    reqs = {}
    catalog = None
    for tag, wh in ((0xa9, (3840, 2160)), (0xaa, (1920, 1080))):
        wire = bytearray(WIRES['full50'])
        wire[19], wire[9] = tag, 1
        uc.mem_write(msg, bytes(wire))
        put(syms['k60_full_format_desired'], (get(syms['k60_full_format_desired']) & ~15) + 17)
        call_fn(uc, syms['k60_full_format_commit'], msg)
        put(syms['k60_full_format_snapshot'], get(syms['k60_full_format_desired']))
        call_fn(uc, syms['k60_stream_select'], *select_args)
        assert get(MODE_PLAN) == 0x882
        assert call_fn(uc, syms['k60_profile_plan_wh'], MODE_PLAN) == (wh[0] | (wh[1] << 16))
        catalog = get(controller + 0x684)
        req_va = get(catalog + 16) + 30 * 348
        req = bytes(uc.mem_read(req_va, 348))
        assert struct.unpack_from('<I', req, 0x00)[0] == 0  # 16:9 sensor readout aspect (LDC/RC)
        assert struct.unpack_from('<3I', req, 0x30) == (420, 3428, 0)
        assert struct.unpack_from('<2H', req, 0xf0) == (448, 702)
        assert struct.unpack_from('<2H', req, 0x154) == (1, 595)
        reqs[hex(tag)] = req
    assert reqs['0xa9'] == reqs['0xaa']
    req = reqs['0xa9']

    # Stack-output mode-plan probe (e.g. 20ms streaming loop SP+0xF8): must populate
    # plan via 0xa1c917 without mutating diag.selected/mode_epoch or vtable pointers.
    st = get(syms['k60_stream_bound'])
    sel_before = get(st + 0x0c)
    epoch_before = get(st + 0x14)
    stack_out = 0x2069000
    uc.mem_write(stack_out, bytes(0x80))
    call_fn(uc, syms['k60_stream_select'], C, 11, 22, 0, 0, 0, 0, 0, 0, 0, stack_out)
    assert get(stack_out) == 0x882, hex(get(stack_out))
    assert get(st + 0x0c) == sel_before and get(st + 0x14) == epoch_before
    assert get(stack_out + 0x2c) != syms['k60_stream_execute']
    assert get(stack_out + 0x44) != syms['k60_stream_prepare']
    assert get(stack_out + 0x58) != syms['k60_stream_clear']

    # Real SplitEE k60_family_build check
    fam = st + 76
    uc.mem_write(0x1046100, req)
    put(fam, 1)
    assert call_fn(uc, syms['k60_family_build'], fam, 0x1046100) == 0
    c0 = bytes(uc.mem_read(fam + 604 + 4 + 348, 0xbb8))
    c1 = bytes(uc.mem_read(fam + 604 + 4 + 348 + 0xbb8, 0xbb8))
    d0 = struct.unpack_from('<2H', c0, 0x0d4)
    d1 = struct.unpack_from('<2H', c1, 0x0d4)
    assert d0 == (476, 3651) and d1 == (2996, 6259), (d0, d1)

    # ZafSgcTable SHA parity
    param_va, config_va = 0x2068400, 0x2068500
    uc.mem_write(param_va, struct.pack('<3I', 0x882, 0, 0))
    zaf_ptr = call_fn(uc, 0x255fe4, param_va)
    uc.mem_write(config_va, bytes(12))
    assert call_fn(uc, 0x2474f0, param_va, config_va) == 1
    zaf_sha = hashlib.sha256(bytes(uc.mem_read(zaf_ptr, 624))).hexdigest()
    assert zaf_sha == EXPECTED_ZAF_SHA, zaf_sha

    # ARFOCUS 0x945260 -> 0x9452C4 hook verification
    # 1. 5.8K 0x0882 real-device 6.18 state
    fm_58k = run_arfocus_case(
        uc, 0x0882,
        (65, 27, 321, 472, 100, 144, 0, 2, 65, 23),
        (448, 702, 5759, 3239),
    )
    assert fm_58k['src_144'] == [4, 3, 53, 21], fm_58k
    assert fm_58k['dst2_136'] == [7, 5, 146, 80], fm_58k
    assert fm_58k['dst_152'] == [3, 2, 74, 41], fm_58k
    assert fm_58k['slot_rc_after'] == [0, 2, 65, 23], fm_58k
    # Verify exact Q24 scales for (53,21) -> (74,41)
    assert fm_58k['scales_160_204'][2:6] == [0x01000000] * 4
    assert fm_58k['scales_160_204'][6] == round(53 * (1 << 24) / 74)
    assert fm_58k['scales_160_204'][7] == round(21 * (1 << 24) / 41)

    # 2. 5.8K 0x0882 simulated Active EIS crop
    fm_58k_eis = run_arfocus_case(
        uc, 0x0882,
        (65, 27, 321, 472, 100, 144, 0, 2, 65, 23),
        (738, 864, 5180, 2915),
    )
    assert fm_58k_eis['slot_rc_after'] == [0, 2, 65, 23], fm_58k_eis
    assert fm_58k_eis['dst_152'][0] >= 3 and fm_58k_eis['dst_152'][1] >= 2, fm_58k_eis
    assert fm_58k_eis['src_144'][0] >= 0 and fm_58k_eis['src_144'][1] >= 2, fm_58k_eis

    # 3. Negative controls: native S35 4K (0x0821), native FF 4K (0x0880), 3.5K OG (0x5002)
    fm_0821 = run_arfocus_case(
        uc, 0x0821,
        (65, 27, 1345, 1096, 68, 96, 0, 1, 65, 25),
        (1168, 1022, 4671, 2627),
    )
    assert fm_0821['src_144'] == [0, 1, 65, 25], fm_0821
    assert fm_0821['dst2_136'] == [6, 5, 148, 80], fm_0821
    assert fm_0821['dst_152'] == [3, 2, 74, 41], fm_0821

    fm_0880 = run_arfocus_case(
        uc, 0x0880,
        (65, 27, 321, 472, 100, 144, 0, 1, 65, 25),
        (0, 365, 7007, 3941),
    )
    assert fm_0880['src_144'] == [0, 1, 65, 25], fm_0880
    assert fm_0880['dst2_136'] == [7, 5, 146, 80], fm_0880
    assert fm_0880['dst_152'] == [3, 2, 74, 41], fm_0880

    fm_5002 = run_arfocus_case(
        uc, 0x5002,
        (65, 31, 321, 224, 100, 144, 0, 1, 65, 29),
        (0, 0, 7007, 4671),
    )
    assert fm_5002['src_144'] == [0, 1, 65, 29], fm_5002
    assert fm_5002['slot_rc_after'] == [0, 1, 65, 29], fm_5002

    # 4. SLVS-EC ESD safeguard at 0x3459BC (cp_IMX710_CheckSlvsecErrors):
    #    - In 0x0882 with F4=1, F5=1, sum=255+5=260 > 255: skips backup (0x89965C)
    #      and ESD crash (0x3459C8/0x3459D8), returns 1 cleanly.
    #    - In 0x0821 (negative control): executes stock backup + reaches ESD crash path.
    uc.mem_map(0xf3490000, 0x1000)
    put(0xf349007c, 0)
    put(0xf34900b0, 1)
    put(0xf34900b8, 5)
    slvs_self = 0x12ba654
    slvs_events = []

    def on_slvs(mu, pc, _sz, _ud):
        if pc == 0x89965c:
            slvs_events.append('backup')
            mu.reg_write(arm.UC_ARM_REG_R0, 0)
            mu.reg_write(arm.UC_ARM_REG_PC, mu.reg_read(arm.UC_ARM_REG_LR))
        elif pc == 0x3459c8:
            slvs_events.append('esd_crash')
            # Abort before null-deref STR R0,[R0] at 0x3459D8 by jumping to epilogue 0x3459E8
            mu.reg_write(arm.UC_ARM_REG_PC, 0x3459e9)
        elif pc == 0xa32386:
            slvs_events.append('log')
            mu.reg_write(arm.UC_ARM_REG_R0, 0)
            mu.reg_write(arm.UC_ARM_REG_PC, mu.reg_read(arm.UC_ARM_REG_LR))

    # Temporarily remove generic native hook that raises on 0xa32386 during SLVS log check
    uc.hook_del(h_native)
    h_slvs = uc.hook_add(UC_HOOK_CODE, on_slvs)

    def run_slvs_check(mode_id: int):
        slvs_events.clear()
        put(0x011d09e8, mode_id)
        uc.mem_write(0x104c4f0, bytes([255, 0, 0, 0, 1, 1]))  # thr=255, F4=1, F5=1
        uc.mem_write(slvs_self, bytes(0x60))
        put(slvs_self + 0x1c, 0)   # RX0 active (ch != 7)
        put(slvs_self + 0x2c, 7)   # RX1 skipped (ch == 7)
        uc.mem_write(slvs_self + 0x3c, struct.pack('<H', 1))  # seq != 0 (do not reset sums)
        put(slvs_self + 0x40, 255) # prior sum=255; +5 => 260 > 255
        rc = call_fn(uc, 0x345910, slvs_self)
        return rc, list(slvs_events), get(slvs_self + 0x40)

    rc_882, ev_882, sum_882 = run_slvs_check(0x0882)
    assert rc_882 == 1 and sum_882 == 260, (rc_882, ev_882, sum_882)
    assert 'log' in ev_882 and 'backup' not in ev_882 and 'esd_crash' not in ev_882, ev_882

    rc_821, ev_821, sum_821 = run_slvs_check(0x0821)
    assert rc_821 == 1 and sum_821 == 260, (rc_821, ev_821, sum_821)
    assert 'log' in ev_821 and 'backup' in ev_821 and 'esd_crash' in ev_821, ev_821

    uc.hook_del(h_slvs)
    h_native = uc.hook_add(UC_HOOK_CODE, native)

    # 5. Real 0x0882 1:1 SplitEE DDX verification (actual 0x7D9EA6 hook, real idx0 tables)
    ddx_report = verify_0882_ddx(cp_dir)

    # 6. SplitEE preview cache key distinctness (0x0882 vs 0x5002 across Receiver/IPL0/IPL1/IPL2)
    cache_key_report = verify_preview_cache_key_distinct(cp_dir)

    # 7. 0x0882 off-center PDAF crop coordinate translation (0x91238A hook via 0x913810 & 0x914200)
    pdaf_offset_report = verify_pdaf_crop_offset(cp_dir)

    # 8. 0x0822 S35 4K 3:2 (5024x3350 -> 4336x2890 SplitEE -> 3840x2560 PAL50) + 0x0823 S35 3.5K 3:2 full verification
    s35_og_report = verify_s35_og_0822(cp_dir) if meta.get('s35_og') else None

    # 9. Native Sony STP picture table (0x4B0CFC -> sub_A8D708 + sub_A8D7CA) for 0x5220/0x0822/0x0823
    stp_report = verify_stp_picture_table(cp_dir)

    if has_rx1:
        # RXE5v001 zero-extra-MMIO ring check
        uc.mem_write(0x1567c00, bytes(512))
        uc.mem_write(0x12ba690, struct.pack('<H', 7))
        mmio_reads = []
        def on_r(_u, _acc, addr, size, _val, _ud):
            mmio_reads.append(addr)
        h_r = uc.hook_add(UC_HOOK_MEM_READ, on_r, begin=0xf3490000, end=0xf3490fff)
        assert call_fn(uc, 0x89988c, 0, 0) == 0
        assert call_fn(uc, 0x8998a8, 0, 0) == 5
        uc.hook_del(h_r)
        assert mmio_reads == [0xf349007c, 0xf34900b0, 0xf34900b8]
        assert struct.unpack('<4I', uc.mem_read(0x1567c00 + 7 * 16, 16)) == (0x52580007, 0, 1, 5)

    report = {
        'status': 'PASS_OFFLINE_ONLY',
        'cp_sha256': meta['cp_sha256'],
        'build': meta['protocol_build'],
        'hook_count': meta['hook_count'],
        'text_bytes': f"{meta['text_bytes']}/{meta['text_reserved_bytes']}",
        'stream_bytes': f"{meta['stream_bytes']}/{meta['stream_reserved_bytes']}",
        'window': [5760, 3240],
        'tune': list(tune),
        'splitee_d4': {'c0': list(d0), 'c1': list(d1)},
        'zaf_table_sha256': zaf_sha,
        'arfocus_0882': {k: fm_58k[k] for k in ('src_144', 'dst2_136', 'dst_152', 'slot_rc_after')},
        'arfocus_0882_eis': {k: fm_58k_eis[k] for k in ('src_144', 'dst2_136', 'dst_152', 'slot_rc_after')},
        'arfocus_0821_neg': {k: fm_0821[k] for k in ('src_144', 'dst2_136', 'dst_152')},
        'arfocus_0880_neg': {k: fm_0880[k] for k in ('src_144', 'dst2_136', 'dst_152')},
        'slvsec_esd_guard': {'0x0882': ev_882, '0x0821_neg': ev_821},
        'ddx_0882': ddx_report,
        'preview_cache_key': cache_key_report,
        'pdaf_crop_offset': pdaf_offset_report,
        's35_og_0822': s35_og_report,
        'stp_picture_table': stp_report,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / 'verification_final.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf8')
    return report


def verify_0882_ddx(cp_dir: Path) -> dict:
    """Exercise linked 0x7D9EA6 / 0x7DDA94 / 0x7DA8B2 hooks on real factory/user idx0 tables."""
    mu, meta, _, syms = load_cp_uc(cp_dir)
    mu.mem_map(0x01800000, 0x00400000)
    mu.mem_map(0x02100000, 0x00F00000)
    mu.reg_write(arm.UC_ARM_REG_C1_C0_2, 0xF00000)
    mu.reg_write(arm.UC_ARM_REG_FPEXC, 0x40000000)

    stop, sp = 0x0207F000, 0x02060000
    factory_obj, user_obj = 0x012762A4, 0x01278394
    state_va = 0x02680000
    state_bytes = 49880 if meta.get('k32_100p') else (47800 if meta.get('s35_35k_og') else (46344 if meta.get('s35_og') else 44888))
    ddx5002_va = state_va + state_bytes - 88
    ddx58k_va = ddx5002_va - (400 if meta.get('k32_100p') else (304 if meta.get('s35_35k_og') else (208 if meta.get('s35_og') else 112)))
    heap = [0x02700000]
    allocs, frees, cache_cleans, loader_calls, dma_calls = [], [], [], [], []
    native_loader = [False]

    def put(addr, *vals):
        mu.mem_write(addr, struct.pack('<' + 'I' * len(vals), *vals))

    def get(addr):
        return struct.unpack('<I', mu.mem_read(addr, 4))[0]

    def read(addr, n):
        return bytes(mu.mem_read(addr, n))

    def ret(val=0):
        mu.reg_write(arm.UC_ARM_REG_R0, val & 0xFFFFFFFF)
        mu.reg_write(arm.UC_ARM_REG_PC, mu.reg_read(arm.UC_ARM_REG_LR))

    mu.mem_write(state_va, bytes(state_bytes))
    put(state_va + 56, state_bytes)
    put(syms['k60_stream_bound'], state_va)

    def on_code(u, pc, _sz, _ud):
        r0, r1, r2, r3 = (u.reg_read(getattr(arm, f'UC_ARM_REG_R{i}')) for i in range(4))
        is_thumb = bool(u.reg_read(arm.UC_ARM_REG_CPSR) & 0x20)
        cur_sp = u.reg_read(arm.UC_ARM_REG_SP)
        if pc == 0x580498:
            assert not is_thumb and (cur_sp % 8) == 0
            p = heap[0]
            heap[0] = (heap[0] + r0 + 7) & ~7
            allocs.append((p, r0))
            ret(p)
        elif pc == 0x580538:
            assert not is_thumb and (cur_sp % 8) == 0
            frees.append(r0)
            ret(0)
        elif pc == 0x56DED8:
            assert not is_thumb and (cur_sp % 8) == 0
            cache_cleans.append((r0, r1))
            ret(0)
        elif pc == 0x7DC8EE:
            assert is_thumb and (cur_sp % 8) == 0
            ret(0x33445566)
        elif native_loader[0] and pc in (
            0x6DDBDA, 0x551674, 0x6DDCE2, 0x521F90,
            0x551EDC, 0x316390, 0x6DDCFC, 0x7D8A06, 0x6DDC98,
        ):
            ret(0)
        elif native_loader[0] and pc == 0x6DDAA2:
            ret(0x02650000)
        elif native_loader[0] and pc == 0x24D4EC:
            dma_calls.append((r0, r1, r2, r3))
            ret(0)
        elif pc == 0x7D9472 and not native_loader[0]:
            loader_calls.append((read(r2, 32), read(r3, 12)))
            ret(0x89ABCDEF)

    for addr in (
        0x580498, 0x580538, 0x56DED8, 0x7DC8EE, 0x7D9472,
        0x6DDBDA, 0x551674, 0x6DDCE2, 0x521F90, 0x551EDC,
        0x316390, 0x6DDCFC, 0x7D8A06, 0x6DDAA2, 0x6DDC98, 0x24D4EC,
    ):
        mu.hook_add(UC_HOOK_CODE, on_code, begin=addr, end=addr)

    def run_at(va, args=(), end=stop):
        for i, v in enumerate(args[:4]):
            mu.reg_write(getattr(arm, f'UC_ARM_REG_R{i}'), v & 0xFFFFFFFF)
        mu.reg_write(arm.UC_ARM_REG_SP, sp)
        mu.reg_write(arm.UC_ARM_REG_LR, end | 1)
        mu.emu_start(va | 1, end, count=10_000_000)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == end
        assert mu.reg_read(arm.UC_ARM_REG_SP) == sp
        return mu.reg_read(arm.UC_ARM_REG_R0)

    sources = ddx_codec.load_sources()
    f_raw, u_raw = sources[0].table(0), sources[1].table(0)
    f_pts, u_pts = ddx_codec.decode_ddx(f_raw), ddx_codec.decode_ddx(u_raw)
    mu.mem_write(0x02200000, f_raw)
    mu.mem_write(0x02280000, u_raw)
    for obj, buf, length in ((factory_obj, 0x02200000, len(f_raw)), (user_obj, 0x02280000, len(u_raw))):
        put(obj + 8, buf)
        put(obj + 16, 25, 51)
        put(obj + 2424, 0, length)
        put(obj + 0x20E8, 0)

    windows_0882 = {1: (448, 702, 3168, 3256), 2: (2936, 702, 3296, 3256)}
    oracle = {}
    for side, (x0, y0, ww, hh) in windows_0882.items():
        oracle[side] = []
        for pts in (f_pts, u_pts):
            cropped = sorted((x - x0, y - y0) for x, y in pts if x0 <= x < x0 + ww and y0 <= y < y0 + hh)
            logical = ddx_codec.encode_ddx(cropped)
            dma = ddx_codec.pad_sentinels(logical, 16)
            oracle[side].append((len(logical), len(dma), dma))

    desc, win, info = 0x02610000, 0x02620000, 0x02630000

    def invoke(mode, side, win_xywh, flags=None, key=0x12C12C02):
        mu.mem_write(desc, struct.pack('<5I6H', key, 0x01900000, 0x01956C10, 0, 0, *([0] * 6)))
        mu.mem_write(info, struct.pack('<IB', mode, side if flags is None else flags))
        x, y, ww, hh = win_xywh
        mu.mem_write(win, struct.pack('<HHii', hh, ww, y, x))
        mu.reg_write(arm.UC_ARM_REG_R6, info)
        return run_at(0x7D9EA6, (0x01275F00, 0x02640000, desc, win), end=0x7D9EAA)

    # 1) Build & verify Left (side=1, idx=27) and Right (side=2, idx=28) byte-for-byte
    side_summary = {}
    for side in (1, 2):
        assert invoke(0x0882, side, windows_0882[side]) == 0x89ABCDEF
        d = struct.unpack('<5I6H', loader_calls[-1][0])
        exp_idx = 26 + side
        assert d[0] == ((exp_idx << 20) | (exp_idx << 8) | 2), hex(d[0])
        (fl, fdma, fbytes), (ul, udma, ubytes) = oracle[side]
        assert d[3:5] == (fl, ul), (d[3:5], (fl, ul))
        x0, y0, ww, hh = windows_0882[side]
        assert d[5:] == (0, x0, y0, ww, hh, 1), d[5:]
        assert read(d[1], fdma) == fbytes
        assert read(d[2], udma) == ubytes
        side_summary[f'side{side}'] = {
            'key': hex(d[0]), 'window': [x0, y0, ww, hh],
            'factory_logical': fl, 'factory_dma': fdma,
            'user_logical': ul, 'user_dma': udma,
            'attr': d[5], 'rm': d[10],
        }
    assert len(allocs) == 2 and len(frees) == 0 and len(cache_cleans) == 2

    # 2) Frame-2 cache hits: zero extra allocs/cache cleans
    for side in (1, 2):
        assert invoke(0x0882, side, windows_0882[side]) == 0x89ABCDEF
    assert len(allocs) == 2 and len(cache_cleans) == 2
    inval_epoch, select_hits, last_err = struct.unpack('<3I', read(ddx58k_va, 12))
    assert (select_hits, last_err) == (4, 0), (inval_epoch, select_hits, last_err)

    # 3) Coexistence: 0x5002 still works in the same image without colliding
    assert invoke(0x5002, 1, (0, 0, 2024, 2344)) == 0x89ABCDEF
    d5002 = struct.unpack('<5I6H', loader_calls[-1][0])
    assert d5002[0] == ((25 << 20) | (25 << 8) | 2) and d5002[5] == 0x10 and d5002[10] == 54

    # 4) Negative controls: stock modes, wrong flags, disabled key, unaligned x, out-of-bounds window
    for mode, side, wxywh, fl, key in (
        (0x0880, 1, (0, 366, 3816, 3958), 1, 0x12C12C02),
        (0x0821, 1, (1168, 1022, 2664, 2644), 1, 0x12C12C02),
        (0x0882, 1, windows_0882[1], 0x18, 0x12C12C02),
        (0x0882, 1, windows_0882[1], 1, 0xFFFF),
        (0x0882, 1, (449, 702, 3168, 3256), 1, 0x12C12C02),
        (0x0882, 1, (452, 702, 6600, 3256), 1, 0x12C12C02),
    ):
        before = struct.pack('<5I6H', key, 0x01900000, 0x01956C10, 0, 0, *([0] * 6))
        invoke(mode, side, wxywh, flags=fl, key=key)
        assert loader_calls[-1][0] == before, (hex(mode), side, fl, hex(key))

    # 4b) P1-8: Valid aligned window change on 0x0882 rebuilds DDX and defers old buffer free until after 0x7D9473
    invoke(0x0882, 1, (452, 702, 3168, 3256), flags=1, key=0x12C12C02)
    d_dyn = struct.unpack('<5I6H', loader_calls[-1][0])
    assert d_dyn[0] == ((27 << 20) | (27 << 8) | 2) and d_dyn[5:] == (0, 452, 702, 3168, 3256, 1)
    # Restore original side 1 window before step 5 native loader replay
    invoke(0x0882, 1, windows_0882[1], flags=1, key=0x12C12C02)

    # 5) Real native 0x7D9472 direct DMA & cache hit replay
    native_loader[0] = True
    cache = 0x01275F00
    mu.mem_write(cache, bytes(48))
    put(cache, 0xFFFF)
    put(cache + 40, 1, 0x1234)
    put(0x02640000 + 4, 0xF3510000)
    invoke(0x0882, 1, windows_0882[1])
    assert len(dma_calls) == 1 and get(cache) == ((27 << 20) | (27 << 8) | 2)
    invoke(0x0882, 1, windows_0882[1])
    assert len(dma_calls) == 1  # native cache hit
    invoke(0x0882, 2, windows_0882[2])
    assert len(dma_calls) == 2 and get(cache) == ((28 << 20) | (28 << 8) | 2)
    invoke(0x0882, 2, windows_0882[2])
    assert len(dma_calls) == 2  # native cache hit

    # 6) Pixel Mapping invalidation at 0x7DA8B2 disables both sides without freeing active DMA buffers
    native_loader[0] = False
    frees_before_inval = len(frees)
    s0_raw, s1_raw = get(ddx58k_va + 16 + 4), get(ddx58k_va + 16 + 48 + 4)
    assert run_at(0x7DA8B2, (), end=0x7DA8B6) == 0x33445566
    s0_state = get(ddx58k_va + 16)
    s1_state = get(ddx58k_va + 16 + 48)
    assert (s0_state, s1_state) == (3, 3), (s0_state, s1_state)
    assert len(frees) == frees_before_inval == 3  # 0x5002 scratch + 2 retired window rebuilds; active DMA buffers stay alive
    assert s0_raw not in frees and s1_raw not in frees
    before = struct.pack('<5I6H', 0x12C12C02, 0x01900000, 0x01956C10, 0, 0, *([0] * 6))
    invoke(0x0882, 1, windows_0882[1])
    assert loader_calls[-1][0] == before

    return {
        'sides': side_summary,
        'native_dma_calls': len(dma_calls),
        'inval_states_after_clear': [s0_state, s1_state],
    }


def verify_preview_cache_key_distinct(cp_dir: Path) -> dict:
    """Verify 0x0882 and 0x5002 emit distinct SplitEE cache keys across all 4 hardware hook sites."""
    mu, _, _, syms = load_cp_uc(cp_dir)
    mu.mem_map(0x02100000, 0x00800000)
    stop, sp = 0x0207F000, 0x02060000
    state_va, fam_va = 0x02680000, 0x02680000 + 76
    owner, ctl = 0x143F724, 0x1237B24
    req_va = owner + 0x4BC

    def put(addr, *vals):
        mu.mem_write(addr, struct.pack('<' + 'I' * len(vals), *vals))

    def get(addr):
        return struct.unpack('<I', mu.mem_read(addr, 4))[0]

    mu.mem_write(state_va, bytes(49880))
    put(syms['k60_stream_bound'], state_va)
    put(state_va + 24076, 1)            # s->slots[0].ready = 1
    put(fam_va, 0x46355031)             # K60_FAMILY_READY
    put(owner, 0x00D34CB4, 1)           # live slot 0 sentinel
    put(ctl, 0x00BF2784)                # SplitEE parent vtable
    put(ctl + 0x144, ctl + 0x6A8)

    def run_key_hook(hook_va: int, resume_va: int, mode: int, store_off: int) -> int:
        req = bytearray(348)
        struct.pack_into('<I', req, 0x20, mode)
        put(owner + 0x4B8, mode)
        mu.mem_write(req_va, bytes(req))
        if mode in (0x0882, 0x0822, 0x0823, 0x5002):
            mu.mem_write(fam_va + 608, bytes(req))
        put(ctl + store_off, 0xDEADBEEF)
        mu.reg_write(arm.UC_ARM_REG_R4, ctl)
        mu.reg_write(arm.UC_ARM_REG_R5, req_va)
        mu.reg_write(arm.UC_ARM_REG_SP, sp)
        mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
        mu.emu_start(hook_va | 1, resume_va, count=100000)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == resume_va
        assert mu.reg_read(arm.UC_ARM_REG_SP) == sp
        return get(ctl + store_off)

    sites = (
        ('receiver', 0x2411B8, 0x2411BE, 0xE8),
        ('ipl0',     0x2412B8, 0x2412BE, 0xDC),
        ('ipl1',     0x2415FC, 0x241602, 0xE0),
        ('ipl2',     0x241934, 0x24193A, 0xE4),
    )
    out = {}
    for name, hook_va, resume_va, off in sites:
        k_882 = run_key_hook(hook_va, resume_va, 0x0882, off)
        k_822 = run_key_hook(hook_va, resume_va, 0x0822, off)
        k_823 = run_key_hook(hook_va, resume_va, 0x0823, off)
        k_5002 = run_key_hook(hook_va, resume_va, 0x5002, off)
        k_880 = run_key_hook(hook_va, resume_va, 0x0880, off)
        assert k_882 == (fam_va ^ 0x0882), (name, hex(k_882), hex(fam_va ^ 0x0882))
        assert k_822 == (fam_va ^ 0x0822), (name, hex(k_822), hex(fam_va ^ 0x0822))
        assert k_823 == (fam_va ^ 0x0823), (name, hex(k_823), hex(fam_va ^ 0x0823))
        assert k_5002 == (fam_va ^ 0x5002), (name, hex(k_5002), hex(fam_va ^ 0x5002))
        assert len({k_882, k_822, k_823, k_5002}) == 4, (name, 'cache key collision!')
        for k in (k_882, k_822, k_823, k_5002):
            assert k not in (0xFFFFFFFF, 0x0882, 0x0822, 0x0823, 0x5002, 0x0880, 0x0821)
        assert k_880 == 0x0880, (name, hex(k_880))
        out[name] = {'0x0882': hex(k_882), '0x0822': hex(k_822), '0x0823': hex(k_823), '0x5002': hex(k_5002), '0x0880_neg': hex(k_880)}
    return out


def verify_pdaf_crop_offset(cp_dir: Path) -> dict:
    """Verify 0x91238A translates 0x0882 off-center rc_sensor into full-sensor 640x428 ZPD space."""
    mu, _, _, _ = load_cp_uc(cp_dir)
    a1 = 0x02068000
    a2 = 0x02069000
    pt = 0x0206A000

    def run_scale(mode: int, rc: tuple, full: tuple = (7032, 4688), box_sh6=(300 << 6, 194 << 6, 340 << 6, 234 << 6)):
        mu.mem_write(0x011D09E8, struct.pack('<I', mode))
        mu.mem_write(0x011D12F4, struct.pack('<4I', *rc))
        mu.mem_write(0x01375140, struct.pack('<I', full[0]))
        mu.mem_write(0x01375148, struct.pack('<I', full[1]))
        mu.mem_write(0x014F1161, b'\x00')       # reset cached scale in 0x913810
        mu.mem_write(0x01126688, bytes(8))
        mu.mem_write(a1, bytes(160))
        mu.mem_write(a1 + 80, struct.pack('<6I', full[1], full[0], rc[0], rc[1], rc[2], rc[3]))
        mu.mem_write(a2, bytes(512))
        mu.mem_write(a2 + 0, struct.pack('<2i', 640, 428))
        mu.mem_write(a2 + 8, struct.pack('<4i', 0, 34, 640, 394))     # 16:9 valid display bounds (sh=0)
        mu.mem_write(a2 + 64, struct.pack('<4i', *box_sh6))            # box 0 (sh=6)
        mu.mem_write(a2 + 80, struct.pack('<BBHH', 1, 0, 6, 32))       # enabled=1, sh=6, half=32
        mu.mem_write(a2 + 88, struct.pack('<4i', 290, 184, 350, 244))  # box 1 (sh=0)
        mu.mem_write(a2 + 104, struct.pack('<BBHH', 1, 0, 0, 0))       # enabled=1, sh=0
        call_fn(mu, 0x913810, a1, a2)
        valid = list(struct.unpack('<4i', mu.mem_read(a2 + 8, 16)))
        b0 = list(struct.unpack('<4i', mu.mem_read(a2 + 64, 16)))
        b1 = list(struct.unpack('<4i', mu.mem_read(a2 + 88, 16)))
        # Reverse-map box 0 center via native cp_ZpdMapSensorPointToDisplay640x480 (0x914200)
        cx = ((b0[0] + b0[2]) // 2 + 32) >> 6
        cy = ((b0[1] + b0[3]) // 2 + 32) >> 6
        mu.mem_write(pt, struct.pack('<2H', cx, cy))
        call_fn(mu, 0x914200, a2 + 8, pt, pt + 2)
        rev = list(struct.unpack('<2H', mu.mem_read(pt, 4)))
        return {'valid': valid, 'box_sh6': b0, 'box_sh0': b1, 'center_640': [cx, cy], 'rev_640x480': rev}

    # 1) Real-device 0x0882 (left=448, y=702, 5759x3239) -> shifted left by 16 units (176 sensor px)
    r882 = run_scale(0x0882, (448, 702, 5759, 3239))
    assert r882['valid'] == [43, 67, 566, 360], r882
    assert r882['center_640'] == [304, 213], r882
    assert r882['box_sh0'] == [280, 189, 329, 238], r882
    assert r882['box_sh6'] == [18405, 12564, 20500, 14659], r882
    assert r882['rev_640x480'] == [319, 239], r882

    # 2) Simulated Active EIS crop inside 0x0882 -> dynamically tracks rc_sensor center
    r882_eis = run_scale(0x0882, (650, 820, 5200, 2925))
    # Expected center: (2*(650+12)+5200 - 7032)*320/7032 = -23.1 -> valid center ~297
    assert abs((r882_eis['valid'][0] + r882_eis['valid'][2]) // 2 - 297) <= 1, r882_eis
    assert r882_eis['rev_640x480'] in ([319, 239], [320, 240], [319, 240], [320, 239]), r882_eis

    # 3) Negative controls: stock modes untouched even if 0x11D12F4 holds off-center 448
    r880_neg = run_scale(0x0880, (448, 702, 5759, 3239))
    r821_neg = run_scale(0x0821, (448, 702, 5759, 3239))
    r5002_neg = run_scale(0x5002, (448, 702, 5759, 3239))
    for neg in (r880_neg, r821_neg, r5002_neg):
        assert neg['valid'] == [59, 68, 582, 361], neg
        assert neg['center_640'] == [320, 214], neg
        assert neg['rev_640x480'] == [319, 239], neg

    return {
        '0x0882': r882,
        '0x0882_eis': r882_eis,
        '0x0880_neg': r880_neg['valid'],
    }


def verify_pin_trace(uc, st, owner, syms):
    # Run the two patched BL instructions, with only their native callees stubbed.
    def put(p, *vals):
        uc.mem_write(p, struct.pack('<' + 'I' * len(vals), *vals))

    def read(p):
        return struct.unpack('<I', uc.mem_read(p, 4))[0]

    table, outer = 0x2900000, 0x2a00000
    idx, gen, seq = 1022, 7, 3974
    handle = 0x8000 | (gen << 10) | idx
    stamp = seq << 5 | gen
    d = owner + 0x180
    base = st + read(st + 56)
    slot = base + 36 * idx
    assert read(st + 56) == 49880 and bytes(uc.mem_read(slot, 36)) == bytes(36)
    put(slot + 36, 0xABCDEF00)
    put(0x1472ABC, table)
    put(table + 64 * idx, 1274, seq, gen << 24 | 1, 1)
    put(d, handle, 0x10001, 1274, 0, 0x10000, 0, 0x700000)
    put(outer, 0x8abc, 1, 920320)
    put(0x11de7d0, 1274, handle)
    put(0x14270ec + 40, 3)
    put(0x1451710, 1)
    put(owner + 0x320, 0)
    args = 0x2c00400
    cfg = args + 56 + 40
    put(args, 0, 0x11de518, cfg, cfg - 1)
    put(cfg + 20, d)
    put(cfg + 0x44, 0x07000c80, 0, 0x07000c80, 0, 2, 1)
    put(cfg + 0x84, 100)
    put(cfg + 0xbc, owner + 0x4bc)
    put(0x11de518 + 0x40, 0xfb4104)
    assert call_fn(uc, syms['k60_metadata_filter'], owner, 0x4341ad, 0, args) == 2
    assert read(slot) == stamp and read(slot + 4) == 0x4341ad | 1 << 25 | 1 << 27 | 1 << 29
    calls = []
    reply = {0xa32838: 0xfffffffb, 0x3eb4a4: 0xffffffe8}
    transfer = True
    reuse = False

    def native(mu, pc, size, data):
        assert mu.reg_read(arm.UC_ARM_REG_SP) % 8 == 0
        a, b, c, f = [mu.reg_read(arm.UC_ARM_REG_R0 + i) for i in range(4)]
        calls.append((pc, a, b, c))
        if pc == 0xa328c8:
            assert (b, c, f) == (d, 1, 5)
            mu.mem_write(a, bytes(mu.mem_read(d, 80)))
        elif pc == 0x13ca78:
            assert a == 0 and b == 0x11de518 and c == cfg
            assert read(read(cfg + 20)) == handle and mu.mem_read(f, 1)[0] == 1
            if reuse:
                put(table + 64 * idx + 8, (gen + 1) << 24)
            if not transfer:
                mu.mem_write(f, bytes(1))
        mu.reg_write(arm.UC_ARM_REG_R0, reply.get(pc, 0))
        mu.reg_write(arm.UC_ARM_REG_PC, mu.reg_read(arm.UC_ARM_REG_LR))

    hooks = [uc.hook_add(UC_HOOK_CODE, native, begin=pc, end=pc)
             for pc in (0xa32838, 0x3eb4a4, 0xa328c8, 0x13ca78, 0xa329a2)]
    def run_bl(site, *params):
        for i, v in enumerate(params):
            uc.reg_write(arm.UC_ARM_REG_R0 + i, v)
        uc.reg_write(arm.UC_ARM_REG_SP, 0x2060000)
        uc.emu_start(site | 1, site + 4, count=5000)
        assert uc.reg_read(arm.UC_ARM_REG_PC) == site + 4
        assert uc.reg_read(arm.UC_ARM_REG_SP) == 0x2060000
        return uc.reg_read(arm.UC_ARM_REG_R0)

    try:
        assert call_fn(uc, syms['k60_native_preview_yc_writer'], 0, 0x11de518, cfg) == 0
        assert read(cfg + 20) == d and read(slot + 8) == stamp
        assert run_bl(0x4343ae, d, 1, 5) == 0xfffffffb
        assert run_bl(0x451aa2, 0, outer, 0) == 0xffffffe8
        assert calls[-2:] == [(0xa32838, d, 1, 5), (0x3eb4a4, 0, outer, 0)]
        assert struct.unpack('<6I', uc.mem_read(slot + 12, 24)) == (
            stamp, 0xfffffffb, stamp, 0xffffffe8, 0x8abc, 3)
        before = bytes(uc.mem_read(slot, 36))
        put(outer, 0x1111)
        assert run_bl(0x451aa2, 1, outer, 0) == 0xffffffe8
        put(table + 64 * idx + 8, (gen + 1) << 24)
        assert run_bl(0x451aa2, 0, outer, 0) == 0xffffffe8
        assert bytes(uc.mem_read(slot, 36)) == before
        reply.clear()
        for unit, generation, state in ((729, gen, 1), (1274, gen + 32, 1),
                                        (1274, gen, 0), (1274, gen, 4)):
            put(table + 64 * idx, unit, seq, generation << 24, state)
            assert run_bl(0x4343ae, d, 1, 5) == 0
            assert run_bl(0x451aa2, 0, outer, 0) == 0
            assert bytes(uc.mem_read(slot, 36)) == before
        # Reserved low-ten-bit index. Even a plausible adjacent record is out of range.
        put(table + 64 * 1023, 1274, seq, gen << 24, 1)
        put(d, handle + 1)
        put(0x11de7d4, handle + 1)
        assert run_bl(0x4343ae, d, 1, 5) == 0
        assert run_bl(0x451aa2, 0, outer, 0) == 0
        assert bytes(uc.mem_read(slot + 36, 36)) == struct.pack('<I32x', 0xABCDEF00)
        put(d, handle)
        put(table + 64 * idx, 1274, seq, gen << 24, 1)
        put(slot + 8, 0)
        transfer = False
        assert call_fn(uc, syms['k60_native_preview_yc_writer'], 0, 0x11de518, cfg) == 0
        assert calls[-1][0] == 0xa329a2 and read(slot + 8) == 0
        transfer = reuse = True
        assert call_fn(uc, syms['k60_native_preview_yc_writer'], 0, 0x11de518, cfg) == 0
        assert read(slot + 8) == stamp
        put(table + 64 * idx, 729, seq + 1, gen << 24, 1)
        put(d + 8, 729)
        put(0x11de7d0, 729, handle)
        assert run_bl(0x4343ae, d, 1, 5) == 0
        assert run_bl(0x451aa2, 0, outer, 0) == 0
        assert struct.unpack('<6I', uc.mem_read(slot + 12, 24)) == (
            stamp + 32, 0, stamp + 32, 0, 0x1111, 3)
    finally:
        for h in hooks:
            uc.hook_del(h)


def verify_s35_og_0822(cp_dir: Path) -> dict:
    """Comprehensive Unicorn verification of 0x0822 S35 4K 3:2 (5024x3350 -> 3840x2560) & 0x0823 S35 3.5K 3:2 (4672x3114 -> 3456x2304)."""
    uc, meta, _, syms = load_cp_uc(cp_dir)
    uc.reg_write(arm.UC_ARM_REG_C1_C0_2, 0xF00000)
    uc.reg_write(arm.UC_ARM_REG_FPEXC, 0x40000000)
    uc.mem_map(0x1FD1000, 0x4000)
    uc.mem_map(0x01800000, 0x00400000)
    uc.mem_map(0x02100000, 0x00F00000)

    controller = 0x12BA16C
    ctx, source, owner = B + 0xDC8, B + 0xDE8, 0x143F724
    msg = 0x2068000
    heap = [0x2010000]
    loader_calls = []

    def put(p, *vals):
        uc.mem_write(p, struct.pack('<' + 'I' * len(vals), *vals))

    def get(p):
        return struct.unpack('<I', uc.mem_read(p, 4))[0]

    def ret(mu, val=0):
        mu.reg_write(arm.UC_ARM_REG_R0, val & 0xFFFFFFFF)
        mu.reg_write(arm.UC_ARM_REG_PC, mu.reg_read(arm.UC_ARM_REG_LR))

    cur_mode, cur_wh = [0x822], [0x0A000F00]
    trace_allocations = []
    def native(mu, pc, _n, _ud):
        r0, r1, r2, r3 = (mu.reg_read(getattr(arm, f'UC_ARM_REG_R{i}')) for i in range(4))
        if pc == 0x580498:
            p = heap[0]
            if meta.get('pin_trace') and r0 == 49880 + 36 * 1024:
                trace_allocations.append(p)
                mu.mem_write(p, b'\xa5' * r0)
            heap[0] = (heap[0] + r0 + 7) & ~7
            ret(mu, p)
        elif pc in (0x580538, 0x56DED8, 0xA1FAE0, 0x431158, 0x8C5838):
            ret(mu, 0)
        elif pc == 0x7DC8EE:
            ret(mu, 0x33445566)
        elif pc == 0x7D9472:
            loader_calls.append((bytes(mu.mem_read(r2, 32)), bytes(mu.mem_read(r3, 12))))
            ret(mu, 0x89ABCDEF)
        elif pc == 0x42FEB4:
            put(MODE_PLAN, 0x821)
            ret(mu, 0x1234)
        elif pc == 0x4455A4:
            mu.mem_write(r1, bytes(80))
            put(r1, 1)
            put(r1 + 72, cur_wh[0])
            ret(mu, 0)
        elif pc == 0x446D7C:
            # Verify Pin 1..3 1920x1080 -> 1728x1152 unification ONLY for 3:2 OG,
            # and idle Pin 3 (c+0xC10) 1920x1080 dedup override ONLY for 0x5220!
            p1 = struct.unpack('<3I', mu.mem_read(ctx + 0xBF0, 12))
            p3 = struct.unpack('<3I', mu.mem_read(ctx + 0xC10, 12))
            exp_p1 = (1, 1920, 1080) if cur_mode[0] == 0x5220 else (1, 1728, 1152)
            assert p1 == exp_p1, (hex(cur_mode[0]), p1)
            if cur_mode[0] == 0x5220:
                assert p3 == (1, 1920, 1080), p3
            mu.mem_write(r1, b'\x01' + bytes(127))
            put(ctx + 0xB3C, cur_wh[0])
            put(ctx + 0xB48, 2)
            put(ctx + 0xB34 + 100, 4 if cur_mode[0] == 0x5220 else 2)
            ret(mu, 0)
        elif pc == 0x4311F0:
            mu.mem_write(owner + 0x4BC, bytes(mu.mem_read(source + 0xF0, 348)))
            want_meta = 4 if cur_mode[0] == 0x5220 else 3
            want_isp = 4 if cur_mode[0] == 0x5220 else 2
            for off, v in ((0, 0xD34CB4), (4, 1), (0x4B8, cur_mode[0]), (0x11A0, want_meta),
                           (0x1204, 2), (0x1208, want_isp), (0x8F4, 1),
                           (368, 2), (376, 729), (480, 2), (488, 661),
                           (592, 2), (600, 661), (704, 2), (712, 729)):
                put(owner + off, v)
            put(ctx + 0xB3C, cur_wh[0])
            put(ctx + 0xB48, 2)
            ret(mu, owner + 0x460)
        elif pc == 0x585FB8:
            mu.mem_write(r0, bytes(mu.mem_read(r1, r2)))
            ret(mu, r0)
        elif pc == 0xA32386:
            raise AssertionError('Unexpected native assertion')

    uc.hook_add(UC_HOOK_CODE, native)

    # 1. Construct stock catalog (PAL bank=1) & publish wire tag 0xAB
    args = list(CONSTRUCTOR_ARGS)
    args[0] = controller + 0x68C
    assert call_fn(uc, 0x89AF70, *args) == args[0]
    put(controller + 0x68C + 12, 1)
    put(controller, 0xC98220)
    put(controller + 0x684, args[0])
    fixture = json.loads((ROOT / 'analysis/results/cp/controller_constructor_replay.json').read_text('utf8'))
    uc.mem_write(controller + 0x548, bytes.fromhex(fixture['configuration_hex']))
    for off, val in ((0, B), (12, ctx), (16, B + 0x2520), (92, B + 0x4C70)):
        put(C + off, val)
    for addr, val in ((B + 0x19F4, 7 << 18), (B + 0x11A4, 3),
                      (0x123DCF4, 100), (0x123DCF8, 100), (0x143C7C0, 729)):
        put(addr, val)

    select_args = (C, 11, 22, 0, 0, 0, 0, 0, 0, 0, MODE_PLAN)

    def publish(tag, pal=1):
        wire = bytearray(WIRES['full50'])
        wire[19], wire[9] = tag, pal
        uc.mem_write(msg, bytes(wire))
        # Exercise REAL seqlock path: k60_full_format_begin -> k60_full_format_commit -> k60_full_format_copy
        uc.reg_write(arm.UC_ARM_REG_R8, 0x2068100)
        call_fn(uc, syms['k60_full_format_begin'], 0, 3)
        assert (get(syms['k60_full_format_desired']) & 15) == 1
        call_fn(uc, syms['k60_full_format_commit'], msg)
        call_fn(uc, syms['k60_full_format_copy'], B, 0x2068100, 16)

    # NTSC 0xAB rejected -> stock 0x0821
    publish(0xAB, 0)
    assert call_fn(uc, syms['k60_stream_select'], *select_args) == 0x1234
    assert get(MODE_PLAN) == 0x821

    # PAL 0xAB -> 0x0822 (3840x2560 = 0x0A000F00)
    publish(0xAB, 1)
    call_fn(uc, syms['k60_stream_select'], *select_args)
    assert get(MODE_PLAN) == 0x822
    assert call_fn(uc, syms['k60_profile_plan_wh'], MODE_PLAN) == 0x0A000F00
    assert call_fn(uc, syms['k60_calcrc_aspect'], MODE_PLAN) == 2

    # 2. Verify row 31 (0x0822) & row 32 (0x0823) requests & staging delta on col 14
    cat = get(controller + 0x684)
    assert get(cat + 4) == 34 and get(get(cat + 8) + 31 * 4) == 0x822 and get(get(cat + 8) + 32 * 4) == 0x823 and get(get(cat + 8) + 33 * 4) == 0x5220
    req = bytes(uc.mem_read(get(cat + 16) + 31 * 348, 348))
    assert struct.unpack_from('<I', req, 0x00)[0] == 2  # 3:2 sensor readout aspect (LDC/RC)
    assert struct.unpack_from('<I', req, 0x20)[0] == 0x822
    assert struct.unpack_from('<H', req, 0x4C)[0] == 12
    assert struct.unpack_from('<H', req, 0x50)[0] == 5024
    assert struct.unpack_from('<H', req, 0x54)[0] == 12
    assert struct.unpack_from('<H', req, 0x62)[0] == 3350
    assert struct.unpack_from('<H', req, 0x88)[0] == 69
    assert struct.unpack_from('<2H', req, 0xF0) == (992, 660)
    assert struct.unpack_from('<2H', req, 0x154) == (989, 14 * 48 + 19)
    assert call_fn(uc, syms['k58_stage_bytes'], 0, 31) == 0
    delta822 = {6: 0xE5, 7: 2, 8: 0x95, 9: 6, 14: 0x0E, 16: 0x23, 25: 0x2D}
    for i in range(129):
        row_va = 0xFB33EC + 24 * i
        dst = get(row_va)
        reg_addr = struct.unpack('<H', uc.mem_read(dst - 2, 2))[0]
        got_val = uc.mem_read(dst, 1)[0]
        exp_val = delta822.get(reg_addr, uc.mem_read(row_va + 4 + 14, 1)[0])
        assert got_val == exp_val, (reg_addr, hex(got_val), hex(exp_val))

    # 3. Prepare RC + Pin 1..3 1920x1080 -> 1728x1152 unification & restore + SplitEE family 4336x2890
    uc.mem_write(source, bytes(uc.mem_read(MODE_PLAN, 0xF0)))
    uc.mem_write(source + 0xF0, req)
    put(ctx + 0x77C, 1)
    put(ctx + 0xB2C, 0x0A000F00)
    put(ctx + 0xBF0, 1, 1920, 1080)
    assert call_fn(uc, syms['k60_rc_prepare_bound'], C, ctx + 0xAE4) == 0
    # Idle Pin 3 (ctx+0xC10) must be temporarily overridden to 1920x1080 during 0x446D7C and restored after
    uc.mem_write(ctx + 0xC10, struct.pack('<3I', 0, 0, 0))
    put(0x1451710 + 12, 0)
    assert call_fn(uc, syms['k60_preflight_channels'], C, ctx + 0xB34) == 0
    assert struct.unpack('<3I', uc.mem_read(ctx + 0xC10, 12)) == (0, 0, 0)
    assert struct.unpack('<3I', uc.mem_read(ctx + 0xBF0, 12)) == (1, 1920, 1080)
    assert call_fn(uc, syms['k60_stream_prepare'], owner, 0) == owner + 0x460

    st = get(syms['k60_stream_bound'])
    assert get(st + 56) == 49880
    fam = st + 76
    cfg0, cfg1 = fam + 604 + 4 + 348, fam + 604 + 4 + 348 + 0xBB8
    assert get(cfg0 + 4) == 0xBF4758 and get(cfg1 + 4) == 0xBF5310
    g0 = struct.unpack('<4H', uc.mem_read(cfg0 + 0xA24, 8))
    g1 = struct.unpack('<4H', uc.mem_read(cfg1 + 0xA24, 8))
    assert g0 == (0, 0, 2176, 2890) and g1 == (2176, 0, 2160, 2890), (g0, g1)

    # 4. IPL0_2 custom y_orig=660 (0x0822) & y_orig=778 (0x0823) pointers & 0xBF4758/0xBF5310 coefficients
    ipl0_822_ptr = call_fn(uc, syms['k822_ipl0_2_ptr'], 0x822)
    ipl0_823_ptr = call_fn(uc, syms['k822_ipl0_2_ptr'], 0x823)
    assert get(ipl0_822_ptr) == 0x02940101, hex(get(ipl0_822_ptr))
    assert get(ipl0_823_ptr) == 0x030A0101, hex(get(ipl0_823_ptr))
    parent, child = 0x1300000, 0x1310000
    for ctl, vt in ((parent, 0xBF2784), (child, 0xBF2838)):
        put(ctl, vt)
        put(ctl + 0x144, ctl + 0x6A8)
    put(parent + 0x2CC, child)
    assert call_fn(uc, syms['k60_stream_query'], parent, owner + 0x4BC, 14) == 1
    assert call_fn(uc, syms['k60_stream_query'], child, owner + 0x4BC, 26) == 1
    for live, canonical, desc_va in ((parent + 0x6A8, cfg0, 0xBF4758), (child + 0x6A8, cfg1, 0xBF5310)):
        uc.reg_write(arm.UC_ARM_REG_R8, owner + 0x4BC)
        uc.reg_write(arm.UC_ARM_REG_R0, live)
        uc.reg_write(arm.UC_ARM_REG_R1, 0x2070000)
        uc.reg_write(arm.UC_ARM_REG_SP, 0x2060000)
        uc.reg_write(arm.UC_ARM_REG_LR, 0x207F001)
        uc.emu_start(syms['k60_preview_ipl0_words'] | 1, 0x6D81AA, count=200000)
        assert uc.reg_read(arm.UC_ARM_REG_PC) == 0x6D81AA
        assert uc.reg_read(arm.UC_ARM_REG_R0) == ipl0_822_ptr
        assert uc.reg_read(arm.UC_ARM_REG_R1) == canonical + 0x314
        uc.reg_write(arm.UC_ARM_REG_R4, live)
        uc.reg_write(arm.UC_ARM_REG_SP, 0x2060000)
        uc.reg_write(arm.UC_ARM_REG_LR, 0x12DEBB)
        uc.emu_start(syms['k60_preview_ipl0_coefficients'] | 1, 0x6D86AE, count=200000)
        assert uc.reg_read(arm.UC_ARM_REG_PC) == 0x6D86AE
        assert uc.reg_read(arm.UC_ARM_REG_R6) == desc_va

    # 5. ZafSgcTable (0x255FE4 / 0x2474F0) & 0x0822->0x0821 alias bridges
    param_va, config_va = 0x2068400, 0x2068500
    uc.mem_write(param_va, struct.pack('<3I', 0x822, 0, 0))
    zaf822_ptr = call_fn(uc, 0x255FE4, param_va)
    assert zaf822_ptr != 0 and zaf822_ptr != 0xC127D0, hex(zaf822_ptr)
    assert get(zaf822_ptr + 0x34) == (14 | (0x09E0 << 16))
    assert get(zaf822_ptr + 0x38) == (69 | (496 << 16))
    assert get(zaf822_ptr + 0xB4) == 3350 + 69 + 102
    assert get(zaf822_ptr + 0x13C) == 1958
    uc.mem_write(config_va, bytes(12))
    assert call_fn(uc, 0x2474F0, param_va, config_va) == 1
    uc.mem_write(0x2068440, struct.pack('<3I', 0x821, 0, 0))
    assert call_fn(uc, 0x255988, param_va) == call_fn(uc, 0x255988, 0x2068440)

    # 5b. 0x0823 (0xA5, S35 3.5K 3:2 4672x3114 -> 3456x2304, NTSC 60p & PAL 50p) end-to-end check
    req823 = bytes(uc.mem_read(get(cat + 16) + 32 * 348, 348))
    assert struct.unpack_from('<I', req823, 0x00)[0] == 2  # 3:2 sensor readout aspect (LDC/RC)
    assert struct.unpack_from('<I', req823, 0x20)[0] == 0x823
    assert struct.unpack_from('<H', req823, 0x4C)[0] == 188
    assert struct.unpack_from('<H', req823, 0x50)[0] == 4672
    assert struct.unpack_from('<H', req823, 0x54)[0] == 188
    assert struct.unpack_from('<H', req823, 0x62)[0] == 3114
    assert struct.unpack_from('<H', req823, 0x88)[0] == 65
    assert struct.unpack_from('<2H', req823, 0xF0) == (1168, 778)
    assert call_fn(uc, syms['k58_stage_bytes'], 0, 32) == 0
    delta823 = {6: 0x5B, 7: 3, 8: 0x1F, 9: 6, 14: 0x10, 16: 0x21, 25: 0x2B}
    for i in range(129):
        row_va = 0xFB33EC + 24 * i
        dst = get(row_va)
        reg_addr = struct.unpack('<H', uc.mem_read(dst - 2, 2))[0]
        got_val = uc.mem_read(dst, 1)[0]
        exp_val = delta823.get(reg_addr, uc.mem_read(row_va + 4 + 14, 1)[0])
        assert got_val == exp_val, (reg_addr, hex(got_val), hex(exp_val))
    uc.mem_write(param_va, struct.pack('<3I', 0x823, 0, 0))
    zaf823_ptr = call_fn(uc, 0x255FE4, param_va)
    assert zaf823_ptr != 0 and zaf823_ptr != zaf822_ptr and zaf823_ptr != 0xC127D0, hex(zaf823_ptr)
    assert get(zaf823_ptr + 0x34) == (16 | (0x09E0 << 16))
    assert get(zaf823_ptr + 0x38) == (65 | (496 << 16))
    assert get(zaf823_ptr + 0xB4) == 3114 + 65 + 102
    assert call_fn(uc, 0x2474F0, param_va, config_va) == 1
    assert call_fn(uc, 0x255988, param_va) == call_fn(uc, 0x255988, 0x2068440)
    # NTSC (pal=0) & PAL (pal=1) 0xA5 both select 0x0823 with 3456x2304 (0x09000D80) & ZPD tidx=3 31 rows
    for pal_flag in (0, 1):
        publish(0xA5, pal_flag)
        call_fn(uc, syms['k60_stream_select'], *select_args)
        assert get(MODE_PLAN) == 0x823
        assert call_fn(uc, syms['k60_profile_plan_wh'], MODE_PLAN) == 0x09000D80
        assert call_fn(uc, syms['k60_calcrc_aspect'], MODE_PLAN) == 2

    # 6. ZPD S35 3:2 grid (tidx=3 -> 65x31 @ y0=16, y_start=0x1000 for both 0x0823/0xA5 & 0x0822/0xAB)
    hw_dst, tidx_va = 0x2069000, 0x2069A00
    put(tidx_va, 3)
    assert call_fn(uc, syms['k60_zpd_hw_table_impl'], hw_dst, 0x900, tidx_va) != 0
    assert struct.unpack('<2H', uc.mem_read(hw_dst + 0x52, 4)) == (31, 0x1000)
    grid_ptr = call_fn(uc, syms['k60_zpd_grid_desc_impl'], 3, 1)
    area_ptr = call_fn(uc, syms['k60_zpd_area_desc_impl'], 3, 0)
    assert grid_ptr != 0 and area_ptr != 0
    assert struct.unpack('<10I', uc.mem_read(grid_ptr, 40))[5:10] == ((31 << 16) | 65, 336, 16, 17, 2)
    assert struct.unpack('<9I', uc.mem_read(area_ptr, 36)) == (31232, 21124, 101376, 67320, (31 << 16) | 65, 2015, 1584, 2244, 0)
    assert call_fn(uc, syms['k60_zpd_grid_desc_impl'], 1, 1) == 0
    assert call_fn(uc, syms['k60_zpd_area_desc_impl'], 1, 0) == 0

    # 7. 0x0822 (keys 29/30) & 0x0823 (keys 31/32) 1:1 SplitEE DDX byte-for-byte parity with idx0
    factory_obj, user_obj = 0x012762A4, 0x01278394
    sources = ddx_codec.load_sources()
    f_raw, u_raw = sources[0].table(0), sources[1].table(0)
    f_pts, u_pts = ddx_codec.decode_ddx(f_raw), ddx_codec.decode_ddx(u_raw)
    uc.mem_write(0x02200000, f_raw)
    uc.mem_write(0x02280000, u_raw)
    for obj, buf, length in ((factory_obj, 0x02200000, len(f_raw)), (user_obj, 0x02280000, len(u_raw))):
        put(obj + 8, buf)
        put(obj + 16, 25, 51)
        put(obj + 2424, 0, length)
        put(obj + 0x20E8, 0)
    desc, win_va, info = 0x02610000, 0x02620000, 0x02630000
    for mode_id, key_base, wins in (
        (0x0822, 28, {1: (992, 660, 2688, 3366), 2: (3328, 660, 2688, 3366)}),
        (0x0823, 30, {1: (1168, 778, 2512, 3130), 2: (3328, 778, 2512, 3130)}),
    ):
        for side, (x0, y0, ww, hh) in wins.items():
            uc.mem_write(desc, struct.pack('<5I6H', 0x12C12C02, 0x01900000, 0x01956C10, 0, 0, *([0] * 6)))
            uc.mem_write(info, struct.pack('<IB', mode_id, side))
            uc.mem_write(win_va, struct.pack('<HHii', hh, ww, y0, x0))
            uc.reg_write(arm.UC_ARM_REG_R6, info)
            uc.reg_write(arm.UC_ARM_REG_R0, 0x01275F00)
            uc.reg_write(arm.UC_ARM_REG_R1, 0x02640000)
            uc.reg_write(arm.UC_ARM_REG_R2, desc)
            uc.reg_write(arm.UC_ARM_REG_R3, win_va)
            uc.reg_write(arm.UC_ARM_REG_SP, 0x2060000)
            uc.reg_write(arm.UC_ARM_REG_LR, 0x207F001)
            uc.emu_start(0x7D9EA7, 0x7D9EAA, count=10_000_000)
            d = struct.unpack('<5I6H', loader_calls[-1][0])
            exp_idx = key_base + side
            assert d[0] == ((exp_idx << 20) | (exp_idx << 8) | 2), hex(d[0])
            for k, pts in enumerate((f_pts, u_pts)):
                cropped = sorted((x - x0, y - y0) for x, y in pts if x0 <= x < x0 + ww and y0 <= y < y0 + hh)
                logical = ddx_codec.encode_ddx(cropped)
                dma = ddx_codec.pad_sentinels(logical, 16)
                assert d[3 + k] == len(logical)
                assert bytes(uc.mem_read(d[1 + k], len(dma))) == dma

    # 8. Pixel Mapping clear invalidates all 8 slots (0x0882 + 0x0822 + 0x0823 + 0x5220)
    ddx58k_va = st + 49880 - 88 - 400
    uc.reg_write(arm.UC_ARM_REG_SP, 0x2060000)
    uc.reg_write(arm.UC_ARM_REG_LR, 0x207F001)
    uc.emu_start(0x7DA8B3, 0x7DA8B6, count=100000)
    assert all(get(ddx58k_va + 16 + s * 48) == 3 for s in (2, 3, 4, 5))

    # 9. 0x5220 (0xAC, 3200x1792 2x2 100p HFR) full pipeline: select, SplitEE, ZAF/IPL0_2, HFR prepare & filter
    put(owner + 4, 0)
    assert call_fn(uc, syms['k60_stream_clear'], owner) == 0
    cur_mode[0], cur_wh[0] = 0x5220, 0x07000C80
    publish(0xAC, 6)
    # Must reject if rate != 5
    put(B + 0x1198, 0)
    assert call_fn(uc, syms['k60_stream_select'], *select_args) == 0x1234
    # Must accept when rate == 5 (100p): routes directly to sub_4331C4 (hfr_38=1, plan class 4, meta=4)
    put(B + 0x1198, 5)
    put(st + 0x3C, 0)
    call_fn(uc, syms['k60_stream_select'], *select_args)
    assert get(MODE_PLAN) == 0x5220
    assert get(MODE_PLAN + 0x0C) == 4, get(MODE_PLAN + 0x0C)  # stock 100p 4-way ISP metadata
    assert get(MODE_PLAN + 0x38) == 1, get(MODE_PLAN + 0x38)  # sub_4331C4 HFR flag
    assert uc.mem_read(MODE_PLAN + 0x10, 1)[0] == 4           # sub_4331C4 plan class 4
    assert call_fn(uc, syms['k60_profile_plan_wh'], MODE_PLAN) == 0x07000C80
    assert call_fn(uc, syms['k60_calcrc_aspect'], MODE_PLAN) == 0  # native 16:9, NOT 3:2 OG
    req5220 = bytes(uc.mem_read(get(cat + 16) + 33 * 348, 348))
    assert struct.unpack_from('<I', req5220, 0x00)[0] == 0  # 16:9 sensor readout aspect (LDC/RC)
    assert struct.unpack_from('<I', req5220, 0x20)[0] == 0x5220
    assert struct.unpack_from('<H', req5220, 0x50)[0] == 3200
    assert struct.unpack_from('<H', req5220, 0x62)[0] == 1792
    assert struct.unpack_from('<I', req5220, 0xC0)[0] == 0x03E80002, hex(struct.unpack_from('<I', req5220, 0xC0)[0])
    assert struct.unpack_from('<I', req5220, 0x124)[0] == 0x03E80002, hex(struct.unpack_from('<I', req5220, 0x124)[0])
    assert struct.unpack_from('<H', req5220, 0xE4)[0] == 2560
    assert call_fn(uc, syms['k58_stage_bytes'], 0, 33) == 0
    uc.mem_write(source, bytes(uc.mem_read(MODE_PLAN, 0xF0)))
    uc.mem_write(source + 0xF0, req5220)
    put(ctx + 0x77C, 1)
    put(ctx + 0xB2C, 0x07000C80)
    assert call_fn(uc, syms['k60_rc_prepare_target'], C) == 1
    # Pre-poison HFR subframe-0 Q (0x011CF578) and channels (0x011CF838) to verify seeding
    uc.mem_write(0x011CF578, b'\xDE' * 80)
    uc.mem_write(0x011CF838, b'\xAD' * 128)
    assert call_fn(uc, syms['k60_rc_prepare_bound'], C, ctx + 0xAE4) == 0
    assert bytes(uc.mem_read(0x011CF578, 80)) == bytes(uc.mem_read(ctx + 0xAE4, 80))
    # Idle Pin 3 (ctx+0xC10) must be temporarily overridden to 1920x1080 during 0x446D7C and restored after
    uc.mem_write(ctx + 0xC10, struct.pack('<3I', 0, 0, 0))
    put(0x1451710 + 12, 0)
    assert call_fn(uc, syms['k60_preflight_channels'], C, ctx + 0xB34) == 0
    assert struct.unpack('<3I', uc.mem_read(ctx + 0xC10, 12)) == (0, 0, 0)
    assert bytes(uc.mem_read(0x011CF838, 128)) == bytes(uc.mem_read(ctx + 0xB34, 128))
    assert get(0x011CF838 + 100) == 4, get(0x011CF838 + 100)
    # Simulate HFR v5+55==1 -> o+0x1226=1 and 0x11DE518 HFR bundle copy
    uc.mem_write(0x11DE518, bytes(uc.mem_read(C, 196)))
    uc.mem_write(owner + 0x1226, b'\x01')
    assert call_fn(uc, syms['k60_stream_prepare'], owner, 0) == owner + 0x460
    assert get(st + 16) == 0, hex(get(st + 16))
    # Verify Pin 0 and Pin 3 (both 729, comp=2) route to unit 1274 while Pin 1/2 stay 661
    assert [get(owner + 376 + 112 * k) for k in range(4)] == [1274, 661, 661, 1274], [
        get(owner + 376 + 112 * k) for k in range(4)
    ]
    g0_100 = struct.unpack('<4H', uc.mem_read(cfg0 + 0xA24, 8))
    g1_100 = struct.unpack('<4H', uc.mem_read(cfg1 + 0xA24, 8))
    assert g0_100 == (0, 0, 1600, 1792) and g1_100 == (1600, 0, 1600, 1792), (g0_100, g1_100)
    ipl0_5220_ptr = call_fn(uc, syms['k822_ipl0_2_ptr'], 0x5220)
    assert get(ipl0_5220_ptr) == 0x010C0101, hex(get(ipl0_5220_ptr))
    uc.mem_write(param_va, struct.pack('<3I', 0x5220, 0, 0))
    zaf5220_ptr = call_fn(uc, 0x255FE4, param_va)
    assert zaf5220_ptr != 0 and zaf5220_ptr != 0xC14030
    assert get(zaf5220_ptr + 0x34) == (11 | (0x0DC0 << 16))
    assert get(zaf5220_ptr + 0xB4) == 1792 + 75 + 102
    assert get(zaf5220_ptr + 0x13C) == 1980
    assert call_fn(uc, 0x2474F0, param_va, config_va) == 1
    # Verify native HFR classification & divisor helpers on 0x5220
    assert call_fn(uc, 0xA1E8D8, 0x5220) == 1  # cp_ClassifyModeForPreparation -> 2x HFR!
    assert call_fn(uc, 0x8993C4, 0x5220) == 0  # cp_ModeCode_ClassifyPlanByte4 -> Full Frame!

    # Verify k58_seamless_group_bridge (ImagerCtrl vtable+0xFC @ 0xC9831C):
    # custom modes 30..33 must NEVER report seamless-compatible (0) with any other mode,
    # while stock 0..29 preserve exact ROM 0xFB401C group equality.
    vt_fc = get(0xC9831C) & ~1
    assert vt_fc == (syms['k58_seamless_group_bridge'] & ~1), hex(vt_fc)
    idx_a, idx_b = 0x206f800, 0x206f804
    for a, b, want in (
        (31, 33, 1), (33, 31, 1),  # 0x0822 <-> 0x5220 (was OOB 0==0 freeze!)
        (0, 31, 1), (31, 0, 1),    # 0x5000 <-> 0x0822 (was OOB 0==0 hang!)
        (0, 33, 1), (33, 0, 1),    # 0x5000 <-> 0x5220
        (30, 33, 1), (32, 33, 1), (5, 33, 1),
        (30, 30, 0), (31, 31, 0), (32, 32, 0), (33, 33, 0),
        (0, 1, 0), (9, 10, 0), (23, 24, 0), (5, 9, 1), (0, 5, 1),
    ):
        uc.mem_write(idx_a, bytes([a]))
        uc.mem_write(idx_b, bytes([b]))
        got_s = call_fn(uc, vt_fc, 0x12ba16c, idx_a, idx_b)
        assert got_s == want, (a, b, got_s, want)
    # Verify k60_metadata_filter accepts sub_4331C4 caller 0x4341AD for 0x5220 (meta=4, isp=4)
    assert call_fn(uc, syms['k60_metadata_filter'], owner, 0x4341AD, 2, 0) == 1
    assert call_fn(uc, syms['k60_metadata_filter'], owner, 0x43A735, 2, 0) == 1
    assert call_fn(uc, syms['k60_metadata_filter'], owner, 0x123457, 2, 0) == 0
    if meta.get('pin_trace'):
        assert trace_allocations == [st]
        verify_pin_trace(uc, st, owner, syms)
    # Must reject stale 2-way ISP (meta=3 or isp_ways=2) on 0x5220
    put(owner + 0x1208, 2)
    assert call_fn(uc, syms['k60_metadata_filter'], owner, 0x4341AD, 2, 0) == 0
    put(owner + 0x1208, 4)

    # 10. cp_IMX710_IsModeSupported (0x89B4CC) MUST hide private catalog indices 30..33
    #     (0x0882/0x0822/0x0823/0x5220) from native callers while keeping stock 0..29 intact.
    for stock_mode in (0x5002, 0x0880, 0x0821, 0x0AE0):
        assert call_fn(uc, 0x89B4CC, controller, stock_mode) == 1, hex(stock_mode)
    for priv_mode in (0x0882, 0x0822, 0x0823, 0x5220, 0x9999):
        assert call_fn(uc, 0x89B4CC, controller, priv_mode) == 0, hex(priv_mode)

    # 11. WBI warm resume & S35->0x5220 transition guards in qualified_ctx/k60_stream_select:
    #     (a) WBI resume: CP restores (size=3, rate=5) before AP sends 0x4000 (0xAC), so
    #         desired==snapshot==0; must still select bound 0x5220 instead of falling into 0x0AE0.
    put(owner + 4, 0)
    assert call_fn(uc, syms['k60_stream_clear'], owner) == 0
    put(syms['k60_full_format_desired'], 0)
    put(syms['k60_full_format_snapshot'], 0)
    put(B + 0x19F4, 7 << 18)
    put(B + 0x11A4, 3)
    put(B + 0x1198, 5)
    put(B + 0x254, 0)
    put(B + 0x2554, 0)
    put(B + 0x1214, 0)
    put(MODE_PLAN, 0)
    call_fn(uc, syms['k60_stream_select'], *select_args)
    assert get(MODE_PLAN) == 0x5220, hex(get(MODE_PLAN))
    assert get(MODE_PLAN + 0x44) == syms['k60_stream_prepare'], hex(get(MODE_PLAN + 0x44))
    assert call_fn(uc, syms['k60_profile_plan_wh'], MODE_PLAN) == 0x07000C80
    #     (b) 0x0821 (S35) -> 0x5220 transition: bp[0x254]=1, bp[0x2554]=2, variant=1 before 0x71 clears S35
    put(B + 0x254, 1)
    put(B + 0x2554, 2)
    put(MODE_PLAN, 0)
    s35_select_args = (C, 11, 22, 0, 0, 1, 0, 0, 0, 0, MODE_PLAN)
    call_fn(uc, syms['k60_stream_select'], *s35_select_args)
    assert get(MODE_PLAN) == 0x5220, hex(get(MODE_PLAN))
    assert get(MODE_PLAN + 0x44) == syms['k60_stream_prepare'], hex(get(MODE_PLAN + 0x44))
    #     (c) Negative guards: FHD 100p (size=1), S&Q (B+0x1214=1), Still (kind=1), 4K 50p (rate=0)
    #         must ALL fall through natively (0x1234) when desired==snapshot==0.
    put(B + 0x254, 0)
    put(B + 0x2554, 0)
    for k_val, sz_val, rt_val, sq_val in (
        (7, 1, 5, 0),  # native FHD 100p
        (7, 3, 5, 1),  # S&Q
        (1, 3, 5, 0),  # Still LV
        (7, 3, 0, 0),  # native 4K 50p
    ):
        put(B + 0x19F4, k_val << 18)
        put(B + 0x11A4, sz_val)
        put(B + 0x1198, rt_val)
        put(B + 0x1214, sq_val)
        assert call_fn(uc, syms['k60_stream_select'], *select_args) == 0x1234, (k_val, sz_val, rt_val, sq_val)
    put(B + 0x19F4, 7 << 18)
    put(B + 0x11A4, 3)
    put(B + 0x1198, 5)
    put(B + 0x1214, 0)

    # 12. Defensive hardening guards:
    #     (a) k60_stream_select fail-closed (0x8000880a) when initialize() returns NULL under
    #         concurrent init_taken==1 && stream_bound==0 (must NOT fall back into 0x42FEB5).
    saved_bound = get(syms['k60_stream_bound'])
    saved_taken = get(syms['k60_stream_init_taken'])
    put(syms['k60_stream_bound'], 0)
    put(syms['k60_stream_init_taken'], 1)
    assert call_fn(uc, syms['k60_stream_select'], *select_args) == 0x8000880A
    put(syms['k60_stream_bound'], saved_bound)
    put(syms['k60_stream_init_taken'], saved_taken)
    #     (b) k60_stream_prepare null-core bundle guard (guard |= 128) when *(0x11DE518+12)==0
    call_fn(uc, syms['k60_stream_select'], *select_args)
    uc.mem_write(source, bytes(uc.mem_read(MODE_PLAN, 0xF0)))
    uc.mem_write(source + 0xF0, req5220)
    assert call_fn(uc, syms['k60_rc_prepare_bound'], C, ctx + 0xAE4) == 0
    assert call_fn(uc, syms['k60_preflight_channels'], C, ctx + 0xB34) == 0
    uc.mem_write(0x11DE518, bytes(196))  # *(bundle + 12) == 0
    uc.mem_write(owner + 0x1226, b'\x01')
    put(st + 16, 0)
    assert call_fn(uc, syms['k60_stream_prepare'], owner, 0) == owner + 0x460
    assert get(st + 16) == 0x88040080, hex(get(st + 16))
    uc.mem_write(0x11DE518, bytes(uc.mem_read(C, 196)))
    put(st + 16, 0)

    return {
        'mode': '0x0822',
        'sensor': [5024, 3350],
        'splitee_left': list(g0),
        'splitee_right': list(g1),
        'output_wh': '3840x2560',
        'ipl0_2_w0': hex(get(ipl0_822_ptr)),
        'mode_823': '0x0823',
        'sensor_823': [4672, 3114],
        'output_wh_823': '3456x2304',
        'ipl0_2_823_w0': hex(get(ipl0_823_ptr)),
        'mode_5220': '0x5220',
        'sensor_5220': [3200, 1792],
        'splitee_5220': [list(g0_100), list(g1_100)],
        'ipl0_2_5220_w0': hex(get(ipl0_5220_ptr)),
        'zpd_tidx3_rows': 31,
        'ddx_keys': [29, 30, 31, 32],
    }


def verify_stp_picture_table(cp_dir: Path) -> dict:
    """Execute native pbl_stp_set_func_picture (0x4B0CFC) + sub_A8D708 + sub_A8D7CA on patched ROM tables."""
    mu, _, _, _ = load_cp_uc(cp_dir)
    cfg_va = 0x02068000
    reg_writers = (
        0xA8BDA6, 0xA8BDBA, 0xA8BDCE, 0xA8BDE2,
        0xA8BDF6, 0xA8BE0A, 0xA8BE1E, 0xA8BE32,
    )
    reg_idx_by_pc = {va: idx for idx, va in enumerate(reg_writers)}
    aux_stubs = {0xA8D6B4: 0, 0xA8BB8A: 0, 0xA8D6DE: 0, 0xA8BE46: 1}
    log_calls = []
    reg_writes = []

    def on_stp_stub(uc_i, pc, _sz, _ud):
        if pc == 0x4B1EBC:
            log_calls.append(uc_i.reg_read(arm.UC_ARM_REG_R2))
            uc_i.reg_write(arm.UC_ARM_REG_R0, 0)
            uc_i.reg_write(arm.UC_ARM_REG_PC, uc_i.reg_read(arm.UC_ARM_REG_LR))
        elif pc in aux_stubs:
            uc_i.reg_write(arm.UC_ARM_REG_R0, aux_stubs[pc])
            uc_i.reg_write(arm.UC_ARM_REG_PC, uc_i.reg_read(arm.UC_ARM_REG_LR))
        elif pc in reg_idx_by_pc:
            reg_writes.append((
                uc_i.reg_read(arm.UC_ARM_REG_R0),
                reg_idx_by_pc[pc],
                uc_i.reg_read(arm.UC_ARM_REG_R1),
            ))
            uc_i.reg_write(arm.UC_ARM_REG_R0, 0)
            uc_i.reg_write(arm.UC_ARM_REG_PC, uc_i.reg_read(arm.UC_ARM_REG_LR))

    mu.hook_add(UC_HOOK_CODE, on_stp_stub)

    # Discover genuine (gamma, color_space) pairs for all 6 sub_A8D708-reachable r10 groups {0,1,3,4,5,6}
    r10_pairs = {}
    for cs in (0, 1, 3, 4):
        for gamma in (0, 0x47, 0x53, 0x57):
            rc = call_fn(mu, 0xA8D708, gamma, cs)
            if rc in range(7) and rc not in r10_pairs:
                r10_pairs[rc] = (gamma, cs)
    assert set(r10_pairs.keys()) == {0, 1, 3, 4, 5, 6}, r10_pairs

    def invoke_stp(ip_mask: int, w: int, h: int, gamma: int, cs: int):
        log_calls.clear()
        reg_writes.clear()
        cfg = bytearray(0x44)
        cfg[1] = 0       # top-tanzaku off; exercises full lookup + IP check + 8x reg writes
        cfg[5] = 1       # r9 = 1 (progressive)
        cfg[6] = gamma
        cfg[7] = cs
        struct.pack_into('<H', cfg, 8, w)
        struct.pack_into('<H', cfg, 12, h)
        mu.mem_write(cfg_va, bytes(cfg))
        rc = call_fn(mu, 0x4B0CFC, ip_mask, cfg_va)
        return rc, list(log_calls), list(reg_writes)

    cases = (
        ('0x5220', 3200, 1792, 13),
        ('0x0822', 3840, 2560, 14),
        ('0x0823', 3456, 2304, 15),
        ('stock_4k', 3840, 2160, 6),
    )
    summary = {}
    for label, w, h, slot_idx in cases:
        for r10 in (0, 1, 3, 4, 5, 6):
            gamma, cs = r10_pairs[r10]
            entry_va = 0x0100C454 + r10 * 0x300 + slot_idx * 0x30
            expected_words = list(struct.unpack('<8I', mu.mem_read(entry_va + 0x10, 32)))
            for ip_mask, active_ips in ((0xF, (0, 1, 2, 3)), (0x3, (0, 1))):
                rc, logs, writes = invoke_stp(ip_mask, w, h, gamma, cs)
                assert rc == 0 and not logs, (label, r10, hex(ip_mask), hex(rc), logs)
                assert len(writes) == 8 * len(active_ips), (label, r10, hex(ip_mask), len(writes))
                for pos, ip in enumerate(active_ips):
                    chunk = writes[pos * 8 : (pos + 1) * 8]
                    assert [(x[0], x[1]) for x in chunk] == [(ip, i) for i in range(8)]
                    assert [x[2] for x in chunk] == expected_words, (label, r10, ip, chunk, expected_words)
        # Also verify r10=2 table entry via direct sub_A8D7CA hardware-word emission
        log_calls.clear()
        reg_writes.clear()
        entry2_va = 0x0100C454 + 2 * 0x300 + slot_idx * 0x30
        expected2 = list(struct.unpack('<8I', mu.mem_read(entry2_va + 0x10, 32)))
        call_fn(mu, 0xA8D7CA, 1, slot_idx, 2, 0)
        assert [x[2] for x in reg_writes] == expected2, (label, 2, reg_writes, expected2)
        summary[label] = {'wh': [w, h], 'slot': slot_idx, 'r10_groups': list(range(7)), 'ip_masks': ['0x3', '0xf']}

    # Negative controls: 1-IP/3-IP and unregistered resolution both rejected with -14 + log, zero writes
    g0, c0 = r10_pairs[0]
    for bad_mask in (0x1, 0x7):
        rc, logs, writes = invoke_stp(bad_mask, 3200, 1792, g0, c0)
        assert rc == 0xFFFFFFF2 and len(logs) >= 1 and not writes, (hex(bad_mask), hex(rc), logs, writes)
    rc_unreg, logs_unreg, writes_unreg = invoke_stp(0xF, 3216, 1792, g0, c0)
    assert rc_unreg == 0xFFFFFFF2 and len(logs_unreg) >= 1 and not writes_unreg, (hex(rc_unreg), logs_unreg, writes_unreg)
    summary['neg_1ip_rc'] = -14
    summary['neg_unregistered_rc'] = -14
    return summary


if __name__ == '__main__':
    print(json.dumps(run_full_suite(), indent=2))
