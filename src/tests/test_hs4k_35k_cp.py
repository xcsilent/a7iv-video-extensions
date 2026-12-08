"""Linked CP opt-in output whitelist/aspect/metadata regression.

This qualifies narrow CP helpers only, not an AP/AV 3.5K recording pipeline.
"""
import argparse
import json
from pathlib import Path
import struct

from unicorn import arm_const as arm, UC_HOOK_CODE
from test_hs4k_cp import load_cp_uc


def verify(cp_dir):
    mu, meta, _, syms = load_cp_uc(cp_dir)
    enabled = '3456x2304' in meta.get('experimental_output_profiles', [])
    state, stop, stack, params = 0x02010000, 0x0207F000, 0x02060000, 0x0206B000
    mu.mem_write(syms['k60_stream_bound'], struct.pack('<I', state))

    def put(addr, value):
        mu.mem_write(addr, struct.pack('<I', value))

    def call(name, *args):
        for i, value in enumerate(args):
            mu.reg_write(getattr(arm, f'UC_ARM_REG_R{i}'), value)
        mu.reg_write(arm.UC_ARM_REG_SP, stack)
        mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
        mu.emu_start(syms[name] | 1, stop, count=50000)
        assert mu.reg_read(arm.UC_ARM_REG_PC) == stop
        assert mu.reg_read(arm.UC_ARM_REG_SP) == stack
        return mu.reg_read(arm.UC_ARM_REG_R0)

    target_cases = []
    for packed in (0x08700F00, 0x0A000F00, 0x09000D80, 0x09000F00, 0x0A000D80, 0, 0xFFFFFFFF):
        put(0x0143C7BC, packed)
        expected = packed if packed in (0x08700F00,0x0A000F00) or enabled and packed == 0x09000D80 else 0x08700F00
        assert call('k60_target_wh') == expected
        for mode in (0x5002, 0x880):
            for override in (0, 2):
                put(params, mode)
                put(params + 0x7C, 0)
                put(state + 0x3C, override)
                aspect = 2 if mode == 0x5002 and override != 2 and expected in (0x0A000F00, 0x09000D80) else 0
                assert call('k60_calcrc_aspect', params) == aspect
        target_cases.append(dict(input=hex(packed), selected=hex(expected)))

    # Fixed native stack/descriptor and a recipe-matching published family.
    mu.mem_map(0x02C00000, 0x100000)
    owner = 0x143F724
    for off, value in ((0x4B8,0x5002),(0x11A0,3),(0x1204,2),(0x1208,2),(0x320,0)):
        put(owner + off, value)
    put(state + 76, 0x46355031)
    descriptor = owner + 0x180
    for off, value in ((0,1),(4,1),(8,729),(16,0x1000),(24,13271040)):
        put(descriptor + off, value)
    sp = 0x02C80000
    args, config = sp - 56, sp + 40
    for off, value in ((0,0),(4,0x11DE450),(8,config),(12,sp+39)):
        put(args + off, value)
    for off, value in ((20,descriptor),(0x54,2),(0x58,1),(0x84,1)):
        put(config + off, value)
    put(0x143C7BC,0x09000D80)
    for packed in (0x09000D80,0x08700F00,0x0A000F00):
        put(config + 0x44, packed)
        put(config + 0x4C, packed)
        expected = 2 if packed == (0x09000D80 if enabled else 0x08700F00) else 1
        assert call('k60_metadata_filter', owner,0x43A735,0,args) == expected

    # Exercise the linked RC wrapper and original geometry projections using a
    # real linked family. Only native_q's current runtime selection is supplied
    # as a fixture; lens calibration, crop policy and hardware are not modeled.
    mu, _, _, syms = load_cp_uc(cp_dir)
    put(syms['k60_stream_bound'],state)
    put(state + 0x14,1)
    mu.reg_write(arm.UC_ARM_REG_C1_C0_2,0xF00000)
    mu.reg_write(arm.UC_ARM_REG_FPEXC,0x40000000)
    policy = json.loads((Path(__file__).resolve().parents[3] /
        'analysis/results/cp/video5002_stage2_actual_output_review.json').read_text(encoding='utf-8'))['cases'][0]['policy_inputs']
    request = bytearray(348)
    struct.pack_into('<I',request,0x20,0x5002)
    request[0x30:0x32]=bytes.fromhex(policy['source80_hex'])[52:54]
    request[0x48:0x6e]=bytes.fromhex(policy['source80_hex'])[:38]
    request[0x6e:0x94]=bytes.fromhex(policy['signal92_hex'])[:38]
    request_address = 0x02070000
    mu.mem_write(request_address,bytes(request))
    put(0x123DCF4,100)
    put(0x123DCF8,100)
    family = state + 76
    put(family,1)
    assert call('k60_family_build',family,request_address)==0
    bundle,context = 0x11DE450,0x11CF8B8+0xDC8
    put(bundle+12,context)
    put(context+0x77C,1)
    source = context+0x20
    put(source,0x5002)
    put(source+0x14,2)
    put(source+0x18,2)
    mu.mem_write(source+0xF0,bytes(request))
    native_target=[3840,2160]

    def native_q(uc,pc,_size,_data):
        if pc != 0x4455A4:
            return
        output=uc.reg_read(arm.UC_ARM_REG_R1)
        selected=bytearray(80)
        struct.pack_into('<I',selected,0,1)
        struct.pack_into('<2H',selected,72,*native_target)
        uc.mem_write(output,bytes(selected))
        uc.reg_write(arm.UC_ARM_REG_R0,0)
        uc.reg_write(arm.UC_ARM_REG_PC,uc.reg_read(arm.UC_ARM_REG_LR))

    hook=mu.hook_add(UC_HOOK_CODE,native_q)
    rc_cases=[]
    try:
        for width,height in ((3840,2160),(3840,2560),(3456,2304),(3456,2560),(4800,3200)):
            native_target[:]=[width,height]
            put(state+0x10,0)
            result=call('k60_rc_prepare_bound',bundle,context+0xAE4)
            supported=(width,height) in ((3840,2160),(3840,2560)) or enabled and (width,height)==(3456,2304)
            assert (result==0)==supported,(width,height,hex(result))
            if supported:
                assert bytes(mu.mem_read(context+0xAE4+72,4))==struct.pack('<2H',width,height)
                assert struct.unpack('<I',mu.mem_read(state+0x18,4))[0]==1
            rc_cases.append(dict(target=[width,height],return_code=hex(result)))
    finally:
        mu.hook_del(hook)
    return dict(status='PASS_OFFLINE_ONLY', enabled=enabled, cp_sha256=meta['cp_sha256'],
                cases=dict(target_selection=7, aspect=28, metadata_binding=3,rc_wrapper=5), targets=target_cases,rc_cases=rc_cases,
                scope='Linked family/RC wrapper and original CPU geometry projections; native_q selection is a fixture. Lens crop, pixels, AP/AV and hardware remain unverified')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cp-dir', type=Path, required=True)
    print(json.dumps(verify(parser.parse_args().cp_dir), indent=2))
