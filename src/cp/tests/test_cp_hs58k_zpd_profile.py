"""E2 native correlator profile lookup and unchanged E1 request regression."""
import hashlib
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_cp import load_cp_uc
from test_cp_hs58k_zaf_sgc import verify
from unicorn import UC_HOOK_CODE
from unicorn import arm_const as a

BASE = ROOT / 'build/dev/cp-hs58k'
CP = ROOT / 'build/dev/cp-hs58k'
OUT = ROOT / 'build/analysis/r10-zpd-profile'


def lookup_replay(directory):
    u, meta, raw, _ = load_cp_uc(directory)
    assert hashlib.sha256(raw).hexdigest() == meta['cp_sha256']
    stop, stack, dest, owner = 0x207f000, 0x2060000, 0x2010000, 0x2011000
    expected_regs = [0x41000000+i for i in range(8)]
    captured = []
    def hooks(mu, pc, size, user):
        if pc == 0x6ea0a2:
            captured.append(list(struct.unpack('<16I', mu.mem_read(mu.reg_read(a.UC_ARM_REG_R1), 64))))
            return
        if pc != 0x8c5838:
            return
        mu.reg_write(a.UC_ARM_REG_R0, 0)
        mu.reg_write(a.UC_ARM_REG_PC, mu.reg_read(a.UC_ARM_REG_LR))
    u.hook_add(UC_HOOK_CODE, hooks)
    def call(va, *args):
        for i,value in enumerate(expected_regs):
            u.reg_write(getattr(a,f'UC_ARM_REG_R{i+4}'),value)
        for i,value in enumerate(args):
            u.reg_write(getattr(a,f'UC_ARM_REG_R{i}'),value)
        u.reg_write(a.UC_ARM_REG_SP,stack)
        u.reg_write(a.UC_ARM_REG_LR,stop|1)
        u.emu_start(va|1,stop,count=10000)
        assert u.reg_read(a.UC_ARM_REG_PC)==stop
        assert u.reg_read(a.UC_ARM_REG_SP)==stack
        assert [u.reg_read(getattr(a,f'UC_ARM_REG_R{i+4}')) for i in range(8)]==expected_regs
    keys=[struct.unpack_from('<I',u.mem_read(0xc9cf54+8*i,8))[0] for i in range(31)]
    result={}
    for mode in keys+[0x882,0x883,0xffff,0xffffffff]:
        u.mem_write(dest,b'\x5a'*96)
        call(0x93d37a,mode,dest+8)
        words=list(struct.unpack('<16I',u.mem_read(dest+8,64)))
        assert bytes(u.mem_read(dest,8))==b'\x5a'*8
        assert bytes(u.mem_read(dest+72,24))==b'\x5a'*24
        call(0x93d3f2,mode,dest+8,dest+12)
        tail=list(struct.unpack('<2I',u.mem_read(dest+8,8)))
        result[mode]={'range':words,'tail':tail}
    # Execute the actual configuration caller and all three native setters.
    # Its target register block is mapped RAM; only the logger is stubbed.
    u.mem_write(owner, struct.pack('<2I',0,0x2012000))
    call(0x93d1ca,0x882,owner)
    assert len(captured)==1
    assert captured[0]==result[0x882]['range']
    packed=list(struct.unpack('<8I',u.mem_read(0x2012000+3356,32)))
    enable=list(struct.unpack('<2I',u.mem_read(0x2012000+3328,8)))
    return result, captured[0], packed, enable


def main():
    meta=json.loads((CP/'manifest.json').read_text('utf8'))
    plan=json.loads((CP/'slvs_policy.json').read_text('utf8'))
    bridge=meta['parts']['resident']['symbols']['k58_zpd_range_bridge'] & ~1
    guard=next(g for g in plan['guards'] if int(g['va'],0)==bridge)
    guarded=bytes.fromhex(guard['expected'])
    assert len(guarded)==44 and struct.unpack_from('<I',guarded,40)[0]==0x93d37f
    assert guarded[16:20]==bytes.fromhex('dff814f0')
    base,base_config,base_packed,base_enable=lookup_replay(BASE)
    new,new_config,new_packed,new_enable=lookup_replay(CP)
    assert base[0x882]=={'range':[0]*16,'tail':[1,1]}
    assert new[0x882]==base[0x880]
    assert new[0x882]['range']==[2,3516,0,3,2,3516,0,1,2,3516,1,2,2,3516,2,3]
    assert new[0x882]['tail']==[1,1]
    assert all(new[k]==v for k,v in base.items() if k!=0x882)
    assert base_config==[0]*16 and new_config==base[0x880]['range']
    assert base_packed==[0]*8
    assert new_packed==[0x0dbc0002,0x30000,0x0dbc0002,0x10000,0x0dbc0002,0x20001,0x0dbc0002,0x30002]
    assert base_enable==new_enable==[1,1]
    regression=verify(CP,'0x4b3236e2',OUT)
    report={'status':'PASS_OFFLINE_ONLY','cp_sha256':regression['cp_sha256'],
            'e1_0882':base[0x882],'e2_0882':new[0x882],
            'unchanged_modes':len(base)-1,'callee_saved_registers_and_stack_preserved':True,
            'native_configuration_caller_checked':True,'e1_geometry_regression':regression,
            'e1_packed_ranges':base_packed,'e2_packed_ranges':new_packed,
            'enable_words_unchanged':new_enable,
            'scope':'No sensor, hardware completion or optical AF verification'}
    (OUT/'profile_verification.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(json.dumps(report,indent=2))


if __name__=='__main__':main()
