"""Compile D2 and exercise linked Thumb profiles; native hardware calls are fixtures."""
import json
from pathlib import Path
import struct
import sys

from unicorn import UC_HOOK_CODE
from unicorn import arm_const as arm
from test_cp import load_cp_uc, WIRES, B, C, MODE_PLAN, DESIRED_STATE

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'tools/firmware/cp'))
from build_cp import build_cp, HS58K_BUILD


def check_tracking_frame(mu, call, publish, select):
    # Replay the LCD/EVF geometry and target from the 20261205_134453 capture.
    # Supply the ring slots at their accessors. Run the actual eligibility,
    # geometry and draw dispatch instructions up to the renderer.
    widget, layout, message, target = 0x2050000, 0x2052000, 0x2052200, 0x2052400
    draws = []

    def intercept(uc, pc, _size, result):
        if pc == 0x5AFBA8:
            draws.append(pc)
        uc.reg_write(arm.UC_ARM_REG_R0, result)
        uc.reg_write(arm.UC_ARM_REG_PC, uc.reg_read(arm.UC_ARM_REG_LR))

    hooks = [mu.hook_add(UC_HOOK_CODE, intercept, result, begin=pc, end=pc)
             for pc, result in ((0x5B4E90, layout), (0x5B0A84, message), (0x5B5040, target),
                                (0x5AFBA8, 0), (0x5AFDB8, 0))]
    for index, (width, height) in enumerate(((720, 480), (1280, 960), (720, 480))):
        mu.mem_write(layout + 40 + 8 * index, struct.pack('<4H', 0, 0, width, height))
        mu.mem_write(layout + 80 + 2 * index, struct.pack('<H', width))
        mu.mem_write(layout + 90 + 2 * index, struct.pack('<H', height))
    full_lcd = (0, 0, 720, 480)
    movie_lcd = (0, 38, 720, 404)
    mu.mem_write(layout + 8, struct.pack('<4H', 0, 120, 1280, 720))
    mu.mem_write(layout + 16, struct.pack('<4H', *full_lcd))
    msg = struct.pack('<5I', 0x612B5100, 1, 4, 0, 0)
    mu.mem_write(message, msg)
    mu.mem_write(target + 280, struct.pack('<4H', 330, 124, 48, 48))
    mu.mem_write(target + 292, b'\x01')
    mu.mem_write(target + 300, b'\x01')

    def gate(output):
        mu.mem_write(widget + 30, struct.pack('<H', output))
        return call(0x1297E8, widget)

    try:
        for tag in (0xA7, 0xA6, 0xA8, 0):
            publish(tag)
            assert select() == (0 if tag else 0x1234)
            mu.mem_write(layout, struct.pack('<4H', *full_lcd))
            assert gate(1) == int(tag == 0xA7)
            call(0x5AFB02, widget, 0)
            assert len(draws) == int(tag == 0xA7)
            draws.clear()
            assert gate(2) == 1  # native 16:9 EVF row
            mu.mem_write(layout + 8, struct.pack('<4H', 0, 53, 1280, 854))
            assert gate(2) == int(tag == 0xA7)  # 3:2 EVF row passes in OG, rejected in 16:9
            mu.mem_write(layout + 8, struct.pack('<4H', 0, 120, 1280, 720))
            assert gate(8) == 0  # HDMI with identical full rectangle must remain native
            mu.mem_write(layout, struct.pack('<4H', *movie_lcd))
            assert gate(1) == 1  # including OG during a layout transition
            mu.mem_write(layout, struct.pack('<4H', 0, 16, 720, 448))
            assert gate(1) == 0  # unrelated layout still fails
        assert bytes(mu.mem_read(message, len(msg))) == msg
    finally:
        for hook in hooks:
            mu.hook_del(hook)


def verify_image(directory):
    mu, meta, _, syms = load_cp_uc(directory)
    if meta['cp_sha256']=='2658199212270e04487a9a95d9344281b0743ca5a17525b5d4cb2ab46f6d4fbd':
        assert meta['hs58k'] and meta['protocol_build']=='0x4b3236ed'
    elif meta['cp_sha256']=='8a62c9c8db22bec2d0bf963f0d5a5b8f17d51c6b0459f524d71985819bca3e8b':
        assert meta['hs58k'] and meta['protocol_build']=='0x4b3236eb'
    elif meta['cp_sha256']=='6590543d3d89cab35728827f303e340c64a381521d967e7ac19dedb258bb2e03':
        assert meta['hs58k'] and meta['protocol_build']=='0x4b3236ea'
    elif meta['cp_sha256']=='5adde80e86fac484aa405fd747125ba397139912e5a63e110404a935e9f60805':
        assert meta['hs58k'] and meta['protocol_build']=='0x4b3236e9'
    elif meta['cp_sha256']=='83afd395fa524991dda53d71e1612bfc9fd7e506a0998638ebc01afd8f0166e6':
        assert meta['hs58k'] and meta['protocol_build']=='0x4b3236e9'
        assert mu.mem_read(0x1045880,8)==b'RXE5v001'
    elif meta['cp_sha256']=='065efea8354c68266a790c4145e931a67b6d0814cca9adaf2a5d3409d9e9a3fc':
        assert meta['hs58k'] and meta['protocol_build']=='0x4b3236e8'
        assert mu.mem_read(0x1045880,8)==b'RXE5v001'
    elif meta['cp_sha256']=='78e4ead72d93df71099e9ceac330f0c58d585db4faed11094ce8a8e3ecc49e6a':
        assert meta['hs58k'] and meta['protocol_build']=='0x4b3236e7'
        assert mu.mem_read(0x1045880,8)==b'RXE5v001'
    elif meta['cp_sha256']=='aeaaeab5656dfdb684a1970ab324b95632fe3c078ab36b9fdf5a31cd3879ddd4':
        assert meta['hs58k'] and meta['protocol_build']=='0x4b3236e6'
        assert mu.mem_read(0x1045880,8)==b'RXE5v001'
    elif meta['cp_sha256']=='7e7ac67c499352807c8e4edc68091d395b3ab712aca0debd5e73b534b1d54859':
        assert meta['matrix']['base']=='787e21bbb470c74ed874b511f1f14481b0da086ca744f89d52eae1ae4c9ddb56'
        assert meta['rx1']['base']=='2caf4af7c1829c0c16f8ba725b53a86d251ac18a7234643f587c0ca1a329f2cd'
        assert meta['hs58k'] and meta['protocol_build']=='0x4b3236e5'
        assert mu.mem_read(0xc98314,4)==struct.pack('<I',0x1045901)
        assert mu.mem_read(0x1045880,8)==b'RXE5v002' and mu.mem_read(0x1567e00,4)==bytes(4)
    elif meta['cp_sha256']=='787e21bbb470c74ed874b511f1f14481b0da086ca744f89d52eae1ae4c9ddb56':
        assert meta['rx1']['base']=='2caf4af7c1829c0c16f8ba725b53a86d251ac18a7234643f587c0ca1a329f2cd'
        assert meta['hs58k'] and meta['protocol_build']=='0x4b3236e5'
    elif meta['cp_sha256']=='2caf4af7c1829c0c16f8ba725b53a86d251ac18a7234643f587c0ca1a329f2cd':
        assert meta['hs58k'] and meta['protocol_build']=='0x4b3236e5'
    elif meta.get('pin_trace'):
        assert meta['protocol_build'] == '0x4b3236f2'
        assert meta['pin_trace']['extra_allocation_bytes'] == 36 * 1024
    elif meta.get('raw_fmt_hook') and meta.get('hs58k'):
        assert meta['protocol_build'] in ('0x4b3236ee', '0x4b3236f0')
    else:
        assert meta['protocol_build'] == hex(HS58K_BUILD)
    assert len(meta['format_profiles']) == 3
    assert int(meta['stream_va'], 16) + meta['stream_reserved_bytes'] == 0x1568000
    stop, stack, message = 0x207F000, 0x2060000, 0x2068000
    context, source, owner = B + 0xDC8, B + 0xDE8, 0x143F724
    changed, bad_q, native_63214e_calls = [False], [False], [0]
    real_446d7c = [False]
    native_629a9a_calls, native_62827e_calls = [0], [0]
    pb_rect_buf = 0x206E000
    pb_vdf_ctx, pb_vdf_vt, pb_vdf_get_rect = 0x206E100, 0x206E200, 0x206E800
    heap = [0x2010000]
    mu.mem_map(0x2C00000, 0x100000)
    mu.reg_write(arm.UC_ARM_REG_C1_C0_2, 0xF00000)
    mu.reg_write(arm.UC_ARM_REG_FPEXC, 0x40000000)

    def put(a, v):
        mu.mem_write(a, struct.pack('<I', v & 0xFFFFFFFF))

    def get(a):
        return struct.unpack('<I', mu.mem_read(a, 4))[0]

    def call(at, *args, end=None):
        at = syms[at] if isinstance(at, str) else at
        for i, v in enumerate(args[:4]):
            mu.reg_write(getattr(arm, f'UC_ARM_REG_R{i}'), v)
        if len(args) > 4:
            mu.mem_write(stack, struct.pack(f'<{len(args)-4}I', *args[4:]))
        mu.reg_write(arm.UC_ARM_REG_SP, stack)
        mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
        mu.emu_start(at | 1, end or stop, count=2000000)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == (end or stop), hex(mu.reg_read(arm.UC_ARM_REG_PC))
        assert mu.reg_read(arm.UC_ARM_REG_SP) == stack
        return mu.reg_read(arm.UC_ARM_REG_R0)

    def ret(v=0):
        mu.reg_write(arm.UC_ARM_REG_R0, v)
        mu.reg_write(arm.UC_ARM_REG_PC, mu.reg_read(arm.UC_ARM_REG_LR))

    def native(uc, pc, _size, _data):
        r0, r1, r2 = (uc.reg_read(getattr(arm, f'UC_ARM_REG_R{i}')) for i in range(3))
        if pc == 0x580498:
            p = heap[0]
            heap[0] += (r0 + 7) & ~7
            ret(p)
        elif pc == 0xA1C916:
            out = get(uc.reg_read(arm.UC_ARM_REG_SP) + 12)
            mu.mem_write(out, bytes(0xF0))
            for off, val in ((0, 0x5002), (12, 3), (20, 2), (24, 2), (0x7C, 7)):
                put(out + off, val)
            ret()
        elif pc == 0x42FEB4:
            put(MODE_PLAN, 0x5002)  # stock 5002 must remain unbound
            put(MODE_PLAN + 0x44, 0)
            ret(0x1234)
        elif pc == 0x63214E:
            assert uc.reg_read(arm.UC_ARM_REG_SP) % 8 == 0
            native_63214e_calls[0] += 1
            ret(0)
        elif pc == 0xA1E49A:
            # Native cp_AreModePlansEquivalentForReuse returns 1 when mode IDs match
            ret(1 if get(r0) == get(r1) else 0)
        elif pc == 0x629A9A:
            native_629a9a_calls[0] += 1
            ret(0)
        elif pc == 0x62827E:
            native_62827e_calls[0] += 1
            if r1 == 2:
                # Simulate sub_628004 computing EVF rect from state_obj[+0xB0] (1=3:2, 2=16:9)
                so = get(r2 + 8)
                b0 = get(so + 0xB0)
                rect = (0, 53, 1280, 854) if b0 == 1 else (0, 120, 1280, 720)
            else:
                # Simulate sub_1E4E90 computing LCD rect based on MEMORY[0x150AB78]
                p = mu.mem_read(0x150AB78, 1)[0]
                rect = (0, 0, 640, 480) if p == 1 else (0, 60, 640, 360)
            mu.mem_write(pb_rect_buf, struct.pack('<4H', *rect))
            ret(0)
        elif pc == pb_vdf_get_rect:
            ret(pb_rect_buf)
        elif pc in (0x304558, 0xA316B8, 0xA1FAE0, 0x431158):
            ret()
        elif pc == 0x4394A8:
            ret(4)
        elif pc == 0xACC4D8:
            ret(0x80020002)
        elif pc == 0x585FB8:
            mu.mem_write(r0, bytes(mu.mem_read(r1, r2)))
            if changed[0]:
                put(syms['k60_full_format_desired'], get(syms['k60_full_format_desired']) + 16)
            ret(r0)
        elif pc == 0x4455A4:
            # CPU geometry is real; hardware selection is supplied separately.
            wh = call_nested_wh(source)
            mu.mem_write(r1, bytes(80))
            put(r1, 1)
            put(r1 + 72, wh ^ (1 if bad_q[0] else 0))
            ret()
        elif pc == 0x446D7C and not real_446d7c[0]:
            mu.mem_write(r1, b'\x01' + bytes(127))
            put(context + 0xB3C, call_nested_wh(source))
            put(context + 0xB48, 2)
            ret()
        elif pc == 0x4311F0:
            mu.mem_write(owner + 0x4BC, bytes(mu.mem_read(source + 0xF0, 348)))
            for off, val in ((0, 0xD34CB4), (4, 1), (0x4B8, 0x5002), (0x11A0, 3),
                             (0x1204, 2), (0x1208, 2), (0x8F4, 1), (376, 729)):
                put(owner + off, val)
            put(context + 0xB3C, call_nested_wh(source))
            put(context + 0xB48, 2)
            ret(owner + 0x460)

    # Reading the format_token in a native fixture avoids recursive emu_start.
    def call_nested_wh(_plan):
        token = get(get(syms['k60_stream_bound']) + 24608)
        return {2: 0x08700F00, 3: 0x09000D80, 4: 0x04380780}[token & 15]

    mu.hook_add(UC_HOOK_CODE, native)
    for off, val in ((0, B), (12, context), (16, B + 0x2520), (92, B + 0x4C70)):
        put(C + off, val)
    put(B + 0x19F4, 7 << 18)
    args = (C, 11, 22, 0, 0, 0, 0, 0, 0, 0, MODE_PLAN)

    def publish(tag, copy_site=0x7D50FA, mutate=None, rate=0):
        wire = bytearray(WIRES['full60'])
        wire[19] = tag
        wire[9] = rate
        if mutate is not None:
            wire[mutate] = 0xFF
        mu.mem_write(message, bytes(wire))
        if mutate is None:
            call(0x3042E8, message)
        else:
            put(syms['k60_full_format_desired'], (get(syms['k60_full_format_desired']) & ~15) + 17)
            call('k60_full_format_commit', message)
        call(copy_site, B, DESIRED_STATE, 0xD14, end=copy_site + 4)
        put(B + 0x11A4, get(DESIRED_STATE + 0x28))

    def select():
        return call('k60_stream_select', *args)

    for vtable in (0xBF1F88, 0xBF2070, 0xBF2154):
        assert get(vtable + 0x78) == 0x6C9145
    for vtable in (0xBF2784, 0xBF2838):
        assert get(vtable + 0x78) == syms['k60_stream_query'] | 1
    lv, lv_req = 0x2040000, 0x2041000
    put(lv, 0xBF1F88)
    put(lv + 0x144, 0x2042000)
    put(lv_req + 0x20, 0x5002)
    assert call(get(get(lv) + 0x78) & ~1, lv, lv_req, 0) == 1

    # Begin preserves original STRD and NZCV for the following BHI.
    mu.reg_write(arm.UC_ARM_REG_R8, DESIRED_STATE)
    mu.reg_write(arm.UC_ARM_REG_R5, 0x1234)
    mu.reg_write(arm.UC_ARM_REG_CPSR, 0xA80F003F)
    call('k60_full_format_begin', 99, 3)
    assert get(DESIRED_STATE + 0x28) == 3 and get(DESIRED_STATE + 0x2C) == 0x1234
    assert mu.reg_read(arm.UC_ARM_REG_CPSR) & 0xF8000000 == 0xA8000000
    assert get(syms['k60_full_format_desired']) & 15 == 1
    call(0x7D50FA, B, DESIRED_STATE, 0xD14, end=0x7D50FE)
    assert get(syms['k60_full_format_snapshot']) == 0

    for tag in (0, 0xA4, 0xA9, 0xAC, 0xFF):
        publish(tag)
        assert select() == 0x1234
        assert call('k60_profile_plan_wh', MODE_PLAN) == 0
    for off in (0, 2, 3, 8, 9, 10, 12, 13, 14, 15, 16, 17, 18):
        publish(0xA7, mutate=off)
        assert select() == 0x1234
    for site in (0x7D50FA, 0xA21E3A):
        changed[0] = True
        publish(0xA6, site)
        assert get(syms['k60_full_format_snapshot']) == 0 and select() == 0x1234
    changed[0] = False
    publish(0xA6)
    put(B + 0x19F4, 1 << 18)
    assert select() == 0x1234
    put(B + 0x19F4, 7 << 18)

    policy = json.loads((ROOT / 'analysis/results/cp/video5002_stage2_actual_output_review.json').read_text('utf-8'))['cases'][0]['policy_inputs']
    request = bytearray(348)
    struct.pack_into('<I', request, 0x20, 0x5002)
    request[0x30:0x32] = bytes.fromhex(policy['source80_hex'])[52:54]
    request[0x48:0x6E] = bytes.fromhex(policy['source80_hex'])[:38]
    request[0x6E:0x94] = bytes.fromhex(policy['signal92_hex'])[:38]
    put(0x123DCF4, 100)
    put(0x123DCF8, 100)
    put(0x143C7C0, 729)
    results = []
    for tag, wh in ((0xA6, 0x08700F00), (0xA7, 0x09000D80), (0xA8, 0x04380780), (0xA6, 0x08700F00)):
        publish(tag, rate=1 if len(results) == 3 else 0)
        assert select() == 0
        st = get(syms['k60_stream_bound'])
        # Fixed offsets derived from C layout; family/diag ABI remains fixed.
        if meta.get('protocol_build') in ('0x4b3236ef', '0x4b3236f0', '0x4b3236f2'):
            assert get(st + 56) == (49880 if meta.get('k32_100p') else (47800 if meta.get('s35_35k_og') else 46344))
        elif meta.get('protocol_build') in ('0x4b3236eb', '0x4b3236ec', '0x4b3236ed'):
            assert get(st + 56) == 44888
        elif meta.get('protocol_build') == '0x4b3236ee':
            assert get(st + 56) == 44888
        elif meta.get('protocol_build') in ('0x4b3236e5', '0x4b3236e6', '0x4b3236e7', '0x4b3236e8', '0x4b3236e9', '0x4b3236ea'):
            assert get(st + 56)==44776
        else:
            assert get(st + 56) == (meta['hs58k_diag']['state_bytes'] if meta.get('hs58k') else 24712)
        assert call('k60_profile_plan_wh', MODE_PLAN) == wh
        mu.mem_write(source, bytes(mu.mem_read(MODE_PLAN, 0xF0)))
        mu.mem_write(source + 0xF0, bytes(request))
        put(context + 0x77C, 1)
        for site, reg, offset in ((0x431890, arm.UC_ARM_REG_R11, 0x80), (0x4456B4, arm.UC_ARM_REG_R6, 0x88)):
            table = 0x206A000
            put(table + offset, 0x11223344)
            for plan, expected in ((source, wh), (0x206B000, 0x11223344)):
                mu.reg_write(reg, plan)
                mu.reg_write(arm.UC_ARM_REG_CPSR, 0xA80F003F)
                assert call(site, table, end=site + 4) == expected
                assert mu.reg_read(arm.UC_ARM_REG_CPSR) & 0xF80F0000 == 0xA80F0000
        assert call('k60_full_output_selector', source) == 3
        expected_aspect = 2 if tag == 0xA7 else 7
        assert call('k60_calcrc_aspect', source) == expected_aspect
        for site, result_reg in ((0x445DE6, arm.UC_ARM_REG_R3), (0x445E72, arm.UC_ARM_REG_R0)):
            mu.reg_write(arm.UC_ARM_REG_R10, source)
            mu.reg_write(arm.UC_ARM_REG_CPSR, 0xA80F003F)
            call(site, end=site + 4)
            assert mu.reg_read(result_reg) == expected_aspect
            assert mu.reg_read(arm.UC_ARM_REG_CPSR) & 0xF80F0000 == 0xA80F0000
        put(0x206B000, 0x5002)
        put(0x206B07C, 9)
        assert call('k60_calcrc_aspect', 0x206B000) == 9
        put(0x143C7BC, 0xDEADBEEF)  # external mutable RAM cannot choose the profile
        assert call('k60_rc_prepare_bound', C, context + 0xAE4) == 0
        assert get(context + 0xAE4 + 72) == wh
        bad_q[0] = True
        assert call('k60_rc_prepare_bound', C, context + 0xAE4) != 0
        bad_q[0] = False
        assert call('k60_rc_prepare_bound', C, context + 0xAE4) == 0
        assert call('k60_preflight_channels', C, context + 0xB34) == 0
        assert call('k60_stream_prepare', owner, 0) == owner + 0x460
        assert get(st + 24076) == 1, hex(get(st + 16))
        assert get(context + 0xB3C) == wh
        sp = 0x2C80000
        config, argv, desc = sp + 40, sp - 56, owner + 0x180
        for off, val in ((0, 0), (4, C), (8, config), (12, sp + 39)):
            put(argv + off, val)
        for off, val in ((0, 1), (4, 1), (8, 729), (16, 0x1000), (24, 13271040)):
            put(desc + off, val)
        for off, val in ((20, desc), (0x44, wh), (0x4C, wh), (0x54, 2), (0x58, 1), (0x84, 1)):
            put(config + off, val)
        assert call('k60_metadata_filter', owner, 0x43A735, 0, argv) == 2
        # Same-profile re-select while active must reuse cleanly (no epoch bump, equiv == 1)
        ep_before = get(st + 20)
        publish(tag, rate=1 if len(results) == 3 else 0)
        assert select() == 0
        assert get(st + 20) == ep_before
        assert call(0x449902, source, MODE_PLAN, end=0x449906) == 1
        # Intra-Extended-Format switch while slot is still ready: must succeed, bump epoch,
        # break plan equivalence (0x449902 -> 0), and keep draining old slot's metadata valid!
        next_tag = 0xA8 if tag != 0xA8 else 0xA7
        next_wh = {0xA6: 0x08700F00, 0xA7: 0x09000D80, 0xA8: 0x04380780}[next_tag]
        publish(next_tag)
        assert select() == 0
        assert get(st + 20) == ep_before + 2
        # A-4: Working plan (MODE_PLAN=0x11D09E8) holds next_wh, while draining active plan
        # (source=0x11D06A0) MUST retain old wh until slots drain and new plan commits!
        assert call('k60_profile_plan_wh', MODE_PLAN) == next_wh
        assert call('k60_profile_plan_wh', source) == wh, f'active plan cross-read new profile: got {call("k60_profile_plan_wh", source):#x} want {wh:#x}'
        assert call(0x449902, source, MODE_PLAN, end=0x449906) == 0
        assert call('k60_metadata_filter', owner, 0x43A735, 0, argv) == 2
        put(config + 0x4C, wh ^ 1)
        assert call('k60_metadata_filter', owner, 0x43A735, 0, argv) == 1
        work = 0x206C000
        mu.mem_write(work, bytes(80))
        put(work, owner)
        # Old slot was prepared for ep_before while mode_epoch bumped -> clean finish (4)
        assert call('k60_stream_execute', work) == 4
        assert call('k60_stream_clear', owner) == 0x80009201
        put(owner + 4, 0)
        # A-4: Even while Task 135 preflight_seq (st+68) is odd (mid-update), k60_stream_clear MUST
        # unconditionally call native 0x431159 and clear slots[0].ready (never leak DMM / poison slot),
        # and k60_stream_prepare MUST unconditionally call native 0x4311F1 without binding a dirty slot!
        put(st + 68, 1)
        assert call('k60_stream_clear', owner) == 0
        assert get(st + 24076) == 0
        prep_ret = call('k60_stream_prepare', owner, 0)
        assert prep_ret == owner + 0x460
        assert get(st + 24076) == 0  # did NOT bind dirty slot during odd preflight_seq
        put(st + 68, 0)
        results.append(hex(tag))
    publish(0)
    assert select() == 0x1234
    assert call('k60_profile_plan_wh', source) == 0
    assert call('k60_metadata_filter', owner, 0x43A735, 0, argv) == 0
    # Both copy bridges reject reserved protocol codes (0, 1, 12, 14, 15) & accept 0xA5..0xAE + 0xB0 (codes 2..11, 13).
    reserved = (0, 1, 12, 14, 15) if meta.get('k32_100p') else ((0, 1, 9, 10, 15) if meta.get('s35_35k_og') else ((0, 1) if meta.get('s35_og') else ((0, 1, 7) if meta.get('hs58k') else (0, 1, 5, 6, 7))))
    for code in reserved:
        put(syms['k60_full_format_desired'], 0x100 | code)
        call('k60_full_format_copy', B, DESIRED_STATE, 0xD14)
        assert get(syms['k60_full_format_snapshot']) == 0
    if meta.get('k32_100p'):
        wire100 = bytearray(WIRES['full60'])
        wire100[9] = 6
        wire100[19] = 0xAC
        mu.mem_write(message, bytes(wire100))
        call('k60_full_format_commit', message)
        assert (get(syms['k60_full_format_desired']) & 15) == 9
        call('k60_full_format_copy', B, DESIRED_STATE, 0xD14)
        assert (get(syms['k60_full_format_snapshot']) & 15) == 9
        # Reject 0xAC on non-100p rate (message[9] != 6)
        wire100[9] = 1
        mu.mem_write(message, bytes(wire100))
        call('k60_full_format_commit', message)
        assert (get(syms['k60_full_format_desired']) & 15) == 0
        # Stage 2a NTSC 4K 3:2 47.952p (0xB0 -> code 13); 0xAF isolated to feat/ntsc-96p
        w_ntsc = bytearray(WIRES['full60'])
        w_ntsc[9] = 1
        w_ntsc[19] = 0xB0
        mu.mem_write(message, bytes(w_ntsc))
        call('k60_full_format_commit', message)
        assert (get(syms['k60_full_format_desired']) & 15) == 13
        assert get(0x010FE5FC) == 3
        call('k60_full_format_copy', B, DESIRED_STATE, 0xD14)
        assert (get(syms['k60_full_format_snapshot']) & 15) == 13
        # Restore desired/g_freq cleanly
        put(0x010FE5FC, 0)
        put(syms['k60_full_format_desired'], 0)
        put(syms['k60_full_format_snapshot'], 0)
    if meta.get('s35_35k_og'):
        put(syms['k60_full_format_desired'], 0x100 | 8)
        call('k60_full_format_copy', B, DESIRED_STATE, 0xD14)
        assert get(syms['k60_full_format_snapshot']) == (0x100 | 8)
        # 28-bit seqlock wrap-around: 0xFFFFFFF8 -> begin(0x00000001) -> commit(0xA5->0x00000008) -> copy
        put(syms['k60_full_format_desired'], 0xFFFFFFF8)
        mu.reg_write(arm.UC_ARM_REG_R8, DESIRED_STATE)
        mu.reg_write(arm.UC_ARM_REG_R5, 0x1234)
        call('k60_full_format_begin', 99, 3)
        assert get(syms['k60_full_format_desired']) == 0x00000001
        wire = bytearray(WIRES['full60'])
        wire[19] = 0xA5
        mu.mem_write(message, bytes(wire))
        call('k60_full_format_commit', message)
        assert get(syms['k60_full_format_desired']) == 0x00000008
        call('k60_full_format_copy', B, DESIRED_STATE, 0xD14)
        assert get(syms['k60_full_format_snapshot']) == 0x00000008
    # Pure-CP 0x631A90 LCD 3:2 / 16:9 auto-aspect hook tests (LV + PB + photo + malformed SSYC)
    SUB_ACC, STATE_OBJ, DESC_D, META_H = 0x206D000, 0x206D100, 0x206D200, 0x206D400
    put(SUB_ACC + 8, STATE_OBJ)
    mu.mem_write(0x150AB78, b'\x03')

    def build_ssyc(w, h, magic=b'SSYC', etry=b'ETRY', count=2, yuv_phys_hi=5, bad_off=False, yuv_phys_lo=0x12340000, buf_wh=None):
        buf = bytearray(0x200)
        buf[0:4] = magic
        struct.pack_into('<II', buf, 0x0C, count, 0x20)
        # Real Sony ETRY layout (cp_Vdf_UpsertEtry 0x5E936E):
        # +0x00 "ETRY", +0x04 type, +0x08 version (0!), +0x0C poff, +0x10 aligned plen, +0x14 next.
        # Entry 0: type 1 (non-zero, skipped) -> next at 0x40
        buf[0x20:0x24] = etry
        struct.pack_into('<IIIII', buf, 0x24, 1, 0, 0x60, 0x20, 0x40)
        # Entry 1: type 0 (ImageSizeInfo, 72 B -> 32 B aligned plen 0x60, version=0) -> payload at 0x80
        buf[0x40:0x44] = etry
        struct.pack_into('<IIIII', buf, 0x44, 0, 0, 0xFFF0 if bad_off else 0x80, 0x60, 0)
        if buf_wh is not None:
            struct.pack_into('<HH', buf, 0x80 + 0x2E, buf_wh[0], buf_wh[1])
        struct.pack_into('<HH', buf, 0x80 + 0x36, w, h)
        mu.mem_write(META_H, bytes(buf))
        # Real CXD90057 VDF descriptor: d[6..7] (+0x18..0x1F) is 64-bit YUV phys addr
        # (d[7] == 5 for 0x05_xxxx_xxxx shared DMM DDR or 8 for 0x08_xxxx_xxxx main DDR).
        desc_buf = bytearray(0x20)
        struct.pack_into('<I', desc_buf, 0x08, 0x0097E000)
        struct.pack_into('<II', desc_buf, 0x18, yuv_phys_lo, yuv_phys_hi)
        mu.mem_write(DESC_D, bytes(desc_buf))

    def run_631a90(bb_state, h_ptr=META_H, dev=1):
        put(0x00F580F8, bb_state)
        mu.mem_write(STATE_OBJ + 0xF6, b'\x00')
        put(stack + 0x70, h_ptr)
        put(stack + 0x60, dev)
        saved_in = {arm.UC_ARM_REG_R4: 0x4444, arm.UC_ARM_REG_R5: 0x5555, arm.UC_ARM_REG_R6: 0x6666,
                    arm.UC_ARM_REG_R7: 0x7777, arm.UC_ARM_REG_R8: DESC_D, arm.UC_ARM_REG_R10: SUB_ACC,
                    arm.UC_ARM_REG_R11: 0xBBBB}
        for r, v in saved_in.items():
            mu.reg_write(r, v)
        before_calls = native_63214e_calls[0]
        call(0x631A90, 0, 0xBBBB, SUB_ACC, end=0x631A94)
        assert native_63214e_calls[0] == before_calls + 1
        for r, v in saved_in.items():
            assert mu.reg_read(r) == v, (r, hex(mu.reg_read(r)), hex(v))
        return mu.mem_read(0x150AB78, 1)[0], mu.mem_read(STATE_OBJ + 0xF6, 1)[0]

    # 1) LV with 0xA7 active: MUST NOT flip panel early while stale 16:9 (1920x1080) or null SSYC drains;
    #    flips 3 -> 1 & triggers F6=1 once actual 3:2 (1728x1152) YC arrives; 2nd frame doesn't spam F6.
    publish(0xA7)
    assert select() == 0
    put(SUB_ACC, pb_vdf_vt)
    assert run_631a90(1, 0) == (3, 0)
    build_ssyc(1920, 1080)
    assert run_631a90(1, META_H) == (3, 0)
    build_ssyc(1728, 1152)
    assert run_631a90(1, META_H) == (1, 1)
    assert run_631a90(1, META_H) == (1, 0)
    # Focus Magnifier sub-crop (buf 1728x1152 at +0x2E/+0x30, valid 576x384 at +0x36/+0x38) keeps 3:2
    build_ssyc(576, 384, buf_wh=(1728, 1152))
    assert run_631a90(1, META_H) == (1, 0)
    # EVF panel subsystem instance fixture: static 0x010723F0, vtable 0x00BC4978.
    # +0xB0 image aspect, +0xCC display rect, +0xF6 force-refresh.
    EVF_OBJ = 0x010723F0

    def evf_init(rect, aspect, f6=0, vtable=0x00BC4978):
        put(EVF_OBJ, vtable)
        put(EVF_OBJ + 0xB0, aspect)
        mu.mem_write(EVF_OBJ + 0xCC, struct.pack('<4H', *rect))
        mu.mem_write(EVF_OBJ + 0xF6, bytes([f6]))

    def evf():
        return (get(EVF_OBJ + 0xB0), struct.unpack('<4H', mu.mem_read(EVF_OBJ + 0xCC, 8)),
                mu.mem_read(EVF_OBJ + 0xF6, 1)[0])

    R16, R32 = (0, 120, 1280, 720), (0, 53, 1280, 854)
    # A live-view callback for another sink must not wake or rewrite the finder.
    evf_init(R16, 2)
    build_ssyc(1728, 1152)
    for dev in (1, 2, 32, 1):
        run_631a90(1, META_H, dev=dev)
        assert evf() == (2, R16, 0)
    # 2) Exit 0xA7 -> 0xA6 (16:9): MUST hold *panel=1 while stale 1728x1152 3:2 frames drain (no squash),
    #    even with non-zero d[7]=5/8 (real CXD90057 64-bit YUV phys addr) and non-LCD dev=2/4/32 frames;
    #    then restore 1 -> 3 & F6=1 on the first actual LCD (dev=1) 1920x1080 16:9 frame.
    publish(0xA6)
    assert select() == 0
    build_ssyc(1728, 1152, yuv_phys_hi=8)
    assert run_631a90(1, META_H, dev=1) == (1, 0)
    # Non-LCD 16:9 sink (e.g. HDMI dev=4 or EVF dev=2) MUST NOT clear LCD *panel=1 or lcd_owned!
    build_ssyc(1920, 1080, yuv_phys_hi=5)
    for other_dev in (2, 4, 32):
        assert run_631a90(1, META_H, dev=other_dev) == (1, 0), other_dev
    assert run_631a90(1, META_H, dev=1) == (3, 1)
    assert run_631a90(1, META_H, dev=1) == (3, 0)
    # 3) PB with 3456x2304 SSYC (real d[7]=5/8) -> switches panel 3 -> 1 & triggers F6=1
    build_ssyc(3456, 2304, yuv_phys_hi=5)
    assert run_631a90(4, META_H) == (1, 1)
    assert run_631a90(3, META_H) == (1, 0)
    # 4) PB with stock 3840x2160 video -> restores panel 1 -> 3 & triggers F6=1
    build_ssyc(3840, 2160, yuv_phys_hi=8)
    assert run_631a90(4, META_H) == (3, 1)
    # High word 0 (legacy/internal SRAM) also works identically for both playback transitions.
    build_ssyc(3456, 2304, yuv_phys_lo=0, yuv_phys_hi=0)
    assert run_631a90(4, META_H) == (1, 1)
    build_ssyc(3840, 2160, yuv_phys_lo=0, yuv_phys_hi=0)
    assert run_631a90(4, META_H) == (3, 1)
    # 5) PB with 3:2 photo (7008x4672) when panel is already 1 -> untouched (non-interference!)
    mu.mem_write(0x150AB78, b'\x01')
    build_ssyc(7008, 4672)
    assert run_631a90(3, META_H) == (1, 0)
    # 6) Malformed SSYC / ETRY / count=0 / OOB offset -> safely ignored
    mu.mem_write(0x150AB78, b'\x03')
    for kwargs in (dict(magic=b'BAD!'), dict(etry=b'XXXX'), dict(count=0), dict(bad_off=True)):
        build_ssyc(3456, 2304, **kwargs)
        assert run_631a90(4, META_H) == (3, 0), kwargs

    # 7) Pure-CP 0x1E59A8 (sub_1E5864) Playback LCD 3:2 / 16:9 auto-aspect tests
    put(pb_vdf_ctx, pb_vdf_vt)
    put(pb_vdf_vt + 0x400, pb_vdf_get_rect | 1)
    v18_buf = 0x206E400
    mu.mem_write(0x150AB78, b'\x03')

    def run_1e59a8(bb_state, dev, src_w, src_h, init_rect=(0, 60, 640, 360), crop_wh=None):
        put(0x00F580F8, bb_state)
        v18 = bytearray(152)
        struct.pack_into('<HH', v18, 8, src_w, src_h)
        cw, ch = crop_wh if crop_wh is not None else (src_w, src_h)
        struct.pack_into('<HH', v18, 16, cw, ch)
        struct.pack_into('<4H', v18, 108, *init_rect)
        mu.mem_write(v18_buf, bytes(v18))
        b_629, b_628 = native_629a9a_calls[0], native_62827e_calls[0]
        call(0x1E59A8, dev, v18_buf, 0, 0, pb_vdf_ctx, end=0x1E59AC)
        assert native_629a9a_calls[0] == b_629 + 1
        rect = struct.unpack('<4H', mu.mem_read(v18_buf + 108, 8))
        return mu.mem_read(0x150AB78, 1)[0], native_62827e_calls[0] - b_628, rect

    # Use the stock CP rectangle calculator in Unicorn. Alternate a stale finder
    # request and other sinks; the global EVF object must remain byte-identical.
    publish(0xA7)
    assert select() == 0
    evf_init(R16, 2)
    evf_before = bytes(mu.mem_read(EVF_OBJ, 0x100))
    for bb, dev, w, h, rect, expected in (
        (1, 2, 1728, 1152, R16, R32), (2, 2, 1728, 1152, R16, R32),
        (1, 2, 1728, 1152, R32, R32), (1, 2, 1920, 1080, R16, R16),
        (4, 2, 1728, 1152, R16, R16), (1, 4, 1728, 1152, R16, R16),
        (1, 32, 1728, 1152, R16, R16),
    ):
        assert run_1e59a8(bb, dev, w, h, rect) == (3, 0, expected)
        assert bytes(mu.mem_read(EVF_OBJ, 0x100)) == evf_before
    publish(0xA6)
    assert select() == 0
    assert run_1e59a8(1, 2, 1728, 1152, R16) == (3, 0, R16)

    # PB 3.5K OG on LCD (dev=1): panel 3->1, calls sub_62827E once, reloads full 3:2 rect (0,0,640,480)
    assert run_1e59a8(4, 1, 3456, 2304) == (1, 1, (0, 0, 640, 480))
    # 2nd frame: panel already 1, no redundant sub_62827E call
    assert run_1e59a8(4, 1, 3456, 2304, (0, 0, 640, 480)) == (1, 0, (0, 0, 640, 480))
    # PB switches to 16:9 3840x2160 clip: restores panel 1->3, calls sub_62827E once, reloads letterbox rect
    assert run_1e59a8(4, 1, 3840, 2160, (0, 0, 640, 480)) == (3, 1, (0, 60, 640, 360))
    # HDMI (dev=4) or 16:9 Live View (bb=1, 0xA6): untouched
    assert run_1e59a8(4, 4, 3456, 2304) == (3, 0, (0, 60, 640, 360))
    assert run_1e59a8(1, 1, 3456, 2304) == (3, 0, (0, 60, 640, 360))

    # 8) LiveView frame-size gating + self-healing after format/rate blackout (XAVC S-I 4K / HS4K <-> 3.5K OG)
    put(pb_vdf_ctx + 8, STATE_OBJ)
    put(STATE_OBJ + 0xB0, 2)   # image_aspect_b0 = 16:9
    put(STATE_OBJ + 0xC4, 1)   # layout_mode_c4 = 1 (auto)
    put(STATE_OBJ + 0xD4, 0)   # override_aspect_d4 = 0
    mu.mem_write(STATE_OBJ + 0xF5, b'\x01')  # auto_layout_f5 = 1
    # 8a) LCD (dev=1) anti-stretch gating in 0x1E59A8:
    #     (lv_og=1, is_og_wh=0) MUST hold *panel=3; (lv_og=0, is_og_wh=1) MUST hold *panel=1.
    publish(0xA7)
    assert select() == 0
    assert run_1e59a8(1, 1, 1920, 1080, (0, 60, 640, 360)) == (3, 0, (0, 60, 640, 360))
    assert run_1e59a8(1, 1, 1728, 1152, (0, 60, 640, 360)) == (1, 1, (0, 0, 640, 480))
    publish(0xA6)
    assert select() == 0
    assert run_1e59a8(1, 1, 1728, 1152, (0, 0, 640, 480)) == (1, 0, (0, 0, 640, 480))
    assert run_1e59a8(1, 1, 1920, 1080, (0, 0, 640, 480)) == (3, 1, (0, 60, 640, 360))
    # 8b) Pure 16:9 extended codes (0xA6/0xA8) MUST leave *panel=3 & lcd_owned=0 untouched.
    for tag16 in (0xA6, 0xA8):
        publish(tag16, rate=1)
        assert select() == 0
        build_ssyc(1920, 1080)
        assert run_631a90(1, META_H) == (3, 0)
        assert run_1e59a8(1, 1, 1920, 1080, (0, 60, 640, 360)) == (3, 0, (0, 60, 640, 360))
    # 8c) Enter 3.5K OG via 0x631A90 (sets *panel=1 & lcd_owned=1, simulating blackout consuming F6)
    publish(0xA7)
    assert select() == 0
    build_ssyc(1728, 1152)
    assert run_631a90(1, META_H) == (1, 1)
    # First active LCD 3:2 frame in sub_1E5864 still carries stale letterbox (0,38,720,404) -> self-heals!
    assert run_1e59a8(1, 1, 1728, 1152, (0, 38, 720, 404)) == (1, 1, (0, 0, 640, 480))
    # Subsequent frame already full-screen -> zero redundant sub_62827E calls
    assert run_1e59a8(1, 1, 1728, 1152, (0, 0, 640, 480)) == (1, 0, (0, 0, 640, 480))
    # Exit 3.5K OG -> non-5002 (XAVC S-I 4K) via 0x631A90 (restores *panel=3 & lcd_owned=0 on 16:9 frame)
    publish(0)
    assert select() == 0x1234
    build_ssyc(1920, 1080)
    assert run_631a90(1, META_H) == (3, 1)
    # First active LCD frame still carries stale 3:2 full-screen (0,0,720,480) -> self-heals to 16:9!
    assert run_1e59a8(1, 1, 1920, 1080, (0, 0, 720, 480)) == (3, 1, (0, 60, 640, 360))
    # Subsequent frame already letterboxed -> zero redundant calls
    assert run_1e59a8(1, 1, 1920, 1080, (0, 60, 640, 360)) == (3, 0, (0, 60, 640, 360))
    # Photo mode (image_aspect_b0=1, 3:2) with full-screen rect -> untouched
    put(STATE_OBJ + 0xB0, 1)
    assert run_1e59a8(1, 1, 1920, 1080, (0, 0, 720, 480)) == (3, 0, (0, 0, 720, 480))
    # Playback with patched AV-CAM.BIN (image_aspect_b0=1, native 3:2) -> keeps *panel=3 (no pillarbox!)
    assert run_1e59a8(4, 1, 3456, 2304, (0, 0, 720, 480)) == (3, 0, (0, 0, 720, 480))
    # Custom/PiP layout (layout_mode_c4=0) -> untouched even if 3.5K OG active
    put(STATE_OBJ + 0xB0, 2)
    put(STATE_OBJ + 0xC4, 0)
    publish(0xA7)
    assert select() == 0
    build_ssyc(1728, 1152)
    assert run_631a90(1, META_H) == (1, 1)
    assert run_1e59a8(1, 1, 1728, 1152, (0, 38, 720, 404)) == (1, 0, (0, 38, 720, 404))
    # Restore lcd_owned=0 before EVF tests
    publish(0xA6)
    assert select() == 0
    build_ssyc(1920, 1080)
    assert run_631a90(1, META_H) == (3, 1)

    # EVF (dev=2) with active auto-layout state_obj: triggers 0x62827E with temporary b0=1 -> (0,53,1280,854)
    # (broadcasting PIN_DRAWINFO_LAYOUT_INFO for EVF Focus Map & Tracking Frame), restores b0=2,
    # holds 3:2 while stale 1728x1152 drains after exit, and restores (0,120,1280,720) on first 16:9 frame.
    put(STATE_OBJ + 0xB0, 2)
    put(STATE_OBJ + 0xC4, 1)
    put(STATE_OBJ + 0xD4, 0)
    mu.mem_write(STATE_OBJ + 0xF5, b'\x01')
    publish(0xA7)
    assert select() == 0
    assert run_1e59a8(1, 2, 1728, 1152, (0, 120, 1280, 720)) == (3, 1, (0, 53, 1280, 854))
    assert get(STATE_OBJ + 0xB0) == 2  # b0 restored immediately
    assert run_1e59a8(1, 2, 1728, 1152, (0, 53, 1280, 854)) == (3, 0, (0, 53, 1280, 854))  # steady state
    # VDF sub-crop (e.g. Focus Magnifier narrowing v18[8..9] while v18[4..5] stays 1728x1152) must NOT wipe crop!
    assert run_1e59a8(1, 2, 1728, 1152, (0, 53, 1280, 854), crop_wh=(576, 384)) == (3, 0, (0, 53, 1280, 854))
    publish(0xA6)
    assert select() == 0
    assert run_1e59a8(1, 2, 1728, 1152, (0, 53, 1280, 854)) == (3, 0, (0, 53, 1280, 854))  # holds 3:2 while draining
    assert run_1e59a8(1, 2, 1920, 1080, (0, 53, 1280, 854)) == (3, 1, (0, 120, 1280, 720))  # exit restores 16:9
    assert run_1e59a8(1, 2, 1920, 1080, (0, 120, 1280, 720)) == (3, 0, (0, 120, 1280, 720))
    # S35 4K 3:2 (code==7 / 0xAB) & S35 3.5K 3:2 (code==8 / 0xA5) trigger identical EVF 3:2 auto-layout refresh
    for s35_code in (7, 8):
        publish(0xA7)
        assert select() == 0
        s_va = get(syms['k60_stream_bound'])
        put(s_va + 24608, (get(s_va + 24608) & ~15) | s35_code)
        assert run_1e59a8(1, 2, 1728, 1152, (0, 120, 1280, 720)) == (3, 1, (0, 53, 1280, 854))
        assert get(STATE_OBJ + 0xB0) == 2
        publish(0xA6)
        assert select() == 0
        assert run_1e59a8(1, 2, 1920, 1080, (0, 53, 1280, 854)) == (3, 1, (0, 120, 1280, 720))
    put(STATE_OBJ + 0xB0, 1)  # Photo 3:2 untouched
    assert run_1e59a8(1, 2, 1728, 1152, (0, 53, 1280, 854)) == (3, 0, (0, 53, 1280, 854))
    put(STATE_OBJ + 0xB0, 2)
    put(STATE_OBJ + 0xC4, 0)
    publish(0xA7)
    assert select() == 0

    # 9) 3.5K OG Focus Map ZPD Table 1 65x31 (0xA3C976/0xA3CC96/0xA3CC00) + IDT/SubOut2/AF aspect
    zpd_arg = 0x206F000
    zpd_dst = 0x2070000
    af_c_buf = 0x206F100
    put(0x01100DF4, af_c_buf)
    put(af_c_buf + 0x724, 0)

    def run_zpd_t1(tidx=1):
        put(zpd_arg, tidx)
        mu.mem_write(zpd_dst, bytes(0x900))
        assert call(0xA3C976, zpd_dst, 0x900, zpd_arg) == 1
        hw_cols, hw_rows, hw_y0 = struct.unpack_from('<3H', mu.mem_read(zpd_dst + 0x50, 6), 0)
        g_ptr = call(0xA3CC96, tidx, 1)
        g_cols, g_rows = struct.unpack_from('<HH', mu.mem_read(g_ptr + 20, 4), 0)
        g_y0, g_id48 = get(g_ptr + 28), get(g_ptr + 48)
        a_ptr = call(0xA3CC00, tidx, g_id48)
        a_y0, _, a_h, a_rc, a_blk = struct.unpack_from('<5I', mu.mem_read(a_ptr + 4, 20), 0)
        return (hw_cols, hw_rows, hw_y0), (g_cols, g_rows, g_y0, g_id48), (a_y0, a_h, a_rc >> 16, a_blk)

    def run_idt_site(site, reg_name, slot_va):
        mu.reg_write(getattr(arm, f'UC_ARM_REG_{reg_name}'), slot_va)
        mu.reg_write(arm.UC_ARM_REG_R1, 0x11223344)
        mu.reg_write(arm.UC_ARM_REG_R2, 0x55667788)
        mu.reg_write(arm.UC_ARM_REG_R3, 0x99AABBCC)
        mu.reg_write(arm.UC_ARM_REG_R12, 0xDDEEFF00)
        mu.reg_write(arm.UC_ARM_REG_CPSR, 0xA80F003F)
        rc = call(site, 0xCAFEBABE, 0x11223344, 0x55667788, 0x99AABBCC, end=site + 4)
        assert mu.reg_read(arm.UC_ARM_REG_R1) == 0x11223344
        assert mu.reg_read(arm.UC_ARM_REG_R2) == 0x55667788
        assert mu.reg_read(arm.UC_ARM_REG_R3) == 0x99AABBCC
        assert mu.reg_read(arm.UC_ARM_REG_R12) == 0xDDEEFF00
        assert mu.reg_read(arm.UC_ARM_REG_CPSR) & 0xF8000000 == 0xA8000000
        return rc

    def run_af_aspect():
        mu.reg_write(arm.UC_ARM_REG_R1, 0x22334455)
        mu.reg_write(arm.UC_ARM_REG_R2, 0x66778899)
        mu.reg_write(arm.UC_ARM_REG_R3, 0xAABBCCDD)
        mu.reg_write(arm.UC_ARM_REG_R12, 0xEEFF0011)
        mu.reg_write(arm.UC_ARM_REG_CPSR, 0xA80F003F)
        rc = call(0x8AA9EA, 0xDEAD0001, 0x22334455, 0x66778899, 0xAABBCCDD)
        assert mu.reg_read(arm.UC_ARM_REG_R1) == 0x22334455
        assert mu.reg_read(arm.UC_ARM_REG_R2) == 0x66778899
        assert mu.reg_read(arm.UC_ARM_REG_R3) == 0xAABBCCDD
        assert mu.reg_read(arm.UC_ARM_REG_R12) == 0xEEFF0011
        assert mu.reg_read(arm.UC_ARM_REG_CPSR) & 0xF8000000 == 0xA8000000
        return rc

    # Active 3.5K OG (0xA7) with prepared owner slot (0x5002, asp=0)
    put(owner + 0x458, 0)
    put(owner + 0x4B8, 0x5002)
    # 0xA23D3E must NOT pulse 0x14B6CB0 when af_last_asp (0x126BE0C) == 0 (uninitialized)
    put(0x0126BE0C, 0)
    mu.mem_write(0x014B6CB0, b'\x00')
    assert run_zpd_t1(1) == ((65, 31, 0x0100), (65, 31, 1, 0), (4294, 100980, 31, 2015))
    assert run_zpd_t1(3) == ((65, 27, 0x1400), (65, 27, 20, 0), (25612, 58344, 27, 1755))
    assert run_idt_site(0x44159A, 'R9', owner) == 2
    assert run_idt_site(0x441AFC, 'R9', owner) == 2
    assert run_idt_site(0xA23D3E, 'R5', owner) == 2
    assert mu.mem_read(0x014B6CB0, 1)[0] == 0
    # Transition 16:9 (2) -> 3:2 (1) pulses 0x14B6CB0=1; steady 3:2 (1->1) leaves it 0
    put(0x0126BE0C, 2)
    assert run_idt_site(0xA23D3E, 'R5', owner) == 2
    assert mu.mem_read(0x014B6CB0, 1)[0] == 1
    mu.mem_write(0x014B6CB0, b'\x00')
    put(0x0126BE0C, 1)
    assert run_idt_site(0xA23D3E, 'R5', owner) == 2
    assert mu.mem_read(0x014B6CB0, 1)[0] == 0
    assert run_af_aspect() == 2
    assert get(af_c_buf + 0x724) == 0      # RAM *(c+0x724) stays unmutated

    # Non-zero aspect or non-5002 slot passes through untouched even during 3.5K OG
    put(owner + 0x458, 1)
    assert run_idt_site(0x44159A, 'R9', owner) == 1
    assert run_idt_site(0x441AFC, 'R9', owner) == 1
    assert run_idt_site(0xA23D3E, 'R5', owner) == 1
    put(owner + 0x458, 0)
    non5002_slot = owner + 0x1608
    put(non5002_slot + 0x458, 0)
    put(non5002_slot + 0x4B8, 0x5000)
    assert run_idt_site(0x44159A, 'R9', non5002_slot) == 0
    assert run_idt_site(0x441AFC, 'R9', non5002_slot) == 0
    assert run_idt_site(0xA23D3E, 'R5', non5002_slot) == 0
    put(af_c_buf + 0x724, 1)
    assert run_af_aspect() == 1
    put(af_c_buf + 0x724, 0)

    # 4K60 Full (0xA6), 3.5K HD (0xA8), and stock non-5002 keep native 16:9 (ZPD=1, IDT/AF=0)
    for tag, exp_sel in ((0xA6, 0), (0xA8, 0), (0, 0x1234)):
        publish(tag)
        assert select() == exp_sel
        put(0x0126BE0C, 1)
        mu.mem_write(0x014B6CB0, b'\x00')
        assert run_zpd_t1(1) == ((65, 27, 0x0700), (65, 27, 7, 0), (11026, 87516, 27, 1755))
        assert run_idt_site(0x44159A, 'R9', owner) == 0
        assert run_idt_site(0x441AFC, 'R9', owner) == 0
        assert run_idt_site(0xA23D3E, 'R5', owner) == 0
        assert mu.mem_read(0x014B6CB0, 1)[0] == 1  # 3:2 (1) -> 16:9 (2) pulses refresh!
        assert run_af_aspect() == 0

    # 10) Exit from active prepared 3.5K OG (slot[0].ready==1) directly into native 0x5002
    #     (e.g. Official FHD 60p / Active SteadyShot): mode_epoch must go EVEN immediately!
    build_ssyc(1920, 1080)
    assert run_631a90(1, META_H) == (3, 0) # LCD already 16:9 from test 8
    publish(0xA7)
    assert select() == 0
    mu.mem_write(source, bytes(mu.mem_read(MODE_PLAN, 0xF0)))
    assert call('k60_rc_prepare_bound', C, context + 0xAE4) == 0
    assert call('k60_preflight_channels', C, context + 0xB34) == 0
    assert call('k60_stream_prepare', owner, 0) == owner + 0x460
    st_ptr = get(syms['k60_stream_bound'])
    assert get(st_ptr + 24076) == 1        # slot[0].ready == 1
    build_ssyc(1728, 1152)
    assert run_631a90(1, META_H) == (1, 1)
    assert run_zpd_t1(1) == ((65, 31, 0x0100), (65, 31, 1, 0), (4294, 100980, 31, 2015))
    assert run_af_aspect() == 2
    # Switch directly to native 0x5002 while slot[0] is still ready (draining)
    publish(0)
    assert select() == 0x1234
    assert (get(st_ptr + 0x14) & 1) == 0   # mode_epoch is EVEN even though native returned 0x5002!
    assert run_zpd_t1(1) == ((65, 27, 0x0700), (65, 27, 7, 0), (11026, 87516, 27, 1755))
    assert run_af_aspect() == 0            # AF aspect immediately reverts to 16:9
    assert run_631a90(1, META_H) == (1, 0) # holds 3:2 while draining 1728x1152 frame
    build_ssyc(1920, 1080)
    assert run_631a90(1, META_H) == (3, 1) # LCD restores to 16:9 on first 16:9 frame
    # Draining old 3.5K OG slot[0] keeps its own 3:2 until cleared; new native 0x5002 slot[1] gets 16:9
    put(owner + 0x458, 0)
    assert run_idt_site(0x44159A, 'R9', owner) == 2
    put(non5002_slot + 0x458, 0)
    put(non5002_slot + 0x4B8, 0x5002)
    put(0x0126BE0C, 1)
    mu.mem_write(0x014B6CB0, b'\x00')
    assert run_idt_site(0x44159A, 'R9', non5002_slot) == 0
    assert run_idt_site(0x441AFC, 'R9', non5002_slot) == 0
    assert run_idt_site(0xA23D3E, 'R5', non5002_slot) == 0
    assert mu.mem_read(0x014B6CB0, 1)[0] == 1
    # Clear draining slot[0]: format_token clears to 0 and slot[0] reverts to 16:9
    put(owner + 4, 0)
    assert call('k60_stream_clear', owner) == 0
    assert run_idt_site(0x44159A, 'R9', owner) == 0
    assert run_idt_site(0x441AFC, 'R9', owner) == 0
    assert run_idt_site(0xA23D3E, 'R5', owner) == 0

    # 11) 3.5K OG (0xA7) multi-output sub-pin unification (Pin 1/2 1920x1080 -> 1728x1152)
    #     through REAL ROM 0x446D7C (cp_BuildSelectedSourceChannelGeometry) + RAM restoration,
    #     plus 3:2 Proxy (1728x1152 / 1152x768) playback LCD auto-aspect verification.
    real_446d7c[0] = True
    try:
        mu.mem_write(0x0206F800, bytes(0x80))
        put(C + 0x18, 0x0206F800)
        publish(0xA7)
        assert select() == 0
        mu.mem_write(source, bytes(mu.mem_read(MODE_PLAN, 0xF0)))
        mu.mem_write(source + 0xF0, bytes(request))
        put(context + 0x77C, 1)
        put(source + 0x1C, 0)
        assert call('k60_rc_prepare_bound', C, context + 0xAE4) == 0
        mu.mem_write(context + 0xB2C, struct.pack('<2H', 3456, 2304))
        put(0x0143C77C, 0)
        mu.mem_write(0x0143C9C9, b'\x00')
        # Pin indices identify requested channels. The attached consumer varies by configuration.
        mu.mem_write(context + 0xBF0, struct.pack('<4I', 1, 1920, 1080, 0))
        mu.mem_write(context + 0xC00, struct.pack('<4I', 1, 1920, 1080, 0))
        mu.mem_write(context + 0xC10, struct.pack('<4I', 0, 0, 0, 0))
        ch_buf = context + 0xB34
        mu.mem_write(ch_buf, bytes(128))
        call(0x44A5AE, C, ch_buf, end=0x44A5B2)
        # Pin 0 (+ disabled Pin 3) = 3456x2304 (refcnt=2); Pin 1 & Pin 2 unified into ch1 = 1728x1152 (refcnt=2)
        assert struct.unpack('<HH', mu.mem_read(ch_buf + 0x0C, 4)) == (3456, 2304)
        assert struct.unpack('<HH', mu.mem_read(ch_buf + 0x24, 4)) == (1728, 1152)
        assert get(ch_buf + 0x04) == 2 and get(ch_buf + 0x1C) == 2
        assert struct.unpack('<4I', mu.mem_read(ch_buf + 0x6C, 16)) == (0, 1, 1, 0)
        # PinManager RAM MUST be restored immediately to 1920x1080
        assert struct.unpack('<3I', mu.mem_read(context + 0xBF0, 12)) == (1, 1920, 1080)
        assert struct.unpack('<3I', mu.mem_read(context + 0xC00, 12)) == (1, 1920, 1080)

        # Pin 3 may already carry the 3:2 AVC proxy size. Preserve its independent request.
        mu.mem_write(context + 0xC10, struct.pack('<4I', 1, 1152, 768, 0))
        mu.mem_write(ch_buf, bytes(128))
        call(0x44A5AE, C, ch_buf, end=0x44A5B2)
        assert struct.unpack('<HH', mu.mem_read(ch_buf + 0x54, 4)) == (1152, 768)
        assert struct.unpack('<4I', mu.mem_read(ch_buf + 0x6C, 16)) == (0, 1, 1, 3)
        mu.mem_write(context + 0xC10, bytes(16))

        # During a transition, the old main geometry can still be 16:9.
        mu.mem_write(context + 0xB2C, struct.pack('<2H', 3840, 2160))
        mu.mem_write(ch_buf, bytes(128))
        call(0x44A5AE, C, ch_buf, end=0x44A5B2)
        assert struct.unpack('<HH', mu.mem_read(ch_buf + 0x24, 4)) == (1920, 1080)

        # Switch to 4K Full (0xA6): Pin 1 & Pin 2 stay 1920x1080
        publish(0xA6)
        assert select() == 0
        mu.mem_write(source, bytes(mu.mem_read(MODE_PLAN, 0xF0)))
        assert call('k60_rc_prepare_bound', C, context + 0xAE4) == 0
        mu.mem_write(context + 0xB2C, struct.pack('<2H', 3840, 2160))
        mu.mem_write(ch_buf, bytes(128))
        call(0x44A5AE, C, ch_buf, end=0x44A5B2)
        assert struct.unpack('<HH', mu.mem_read(ch_buf + 0x0C, 4)) == (3840, 2160)
        assert struct.unpack('<HH', mu.mem_read(ch_buf + 0x24, 4)) == (1920, 1080)
        assert get(ch_buf + 0x1C) == 2
    finally:
        real_446d7c[0] = False

    # Playback LCD auto-aspect for 3:2 Proxy clips (1728x1152 HEVC & 1152x768 AVC)
    put(STATE_OBJ + 0xB0, 2)
    put(STATE_OBJ + 0xC4, 1)
    mu.mem_write(0x150AB78, b'\x03')
    for pw, ph in ((1728, 1152), (1152, 768)):
        build_ssyc(pw, ph)
        assert run_631a90(4, META_H) == (1, 1), (pw, ph)
        build_ssyc(1920, 1080)
        assert run_631a90(4, META_H) == (3, 1)
        assert run_1e59a8(4, 1, pw, ph) == (1, 1, (0, 0, 640, 480)), (pw, ph)
        assert run_1e59a8(4, 1, 1920, 1080, (0, 0, 640, 480)) == (3, 1, (0, 60, 640, 360))

    check_tracking_frame(mu, call, publish, select)
    return {'status': 'PASS_OFFLINE', 'profiles': results, 'lcd_auto_aspect': 'PASS',
            'tracking_frame_lcd': 'PASS',
            'pb_lcd_auto_aspect': 'PASS', 'lv_self_heal': 'PASS',
            'focusmap_af_aspect': 'PASS', 'og_32_subpin_unification': 'PASS',
            'cp_sha256': meta['cp_sha256'],
            'text_bytes': meta['text_bytes'], 'stream_bytes': meta['stream_bytes']}


def verify(directory):
    build_cp(directory, overwrite=True)
    return verify_image(directory)


if __name__ == '__main__':
    print(json.dumps(verify(ROOT / 'build/dev/cp-hs58k'), indent=2))
