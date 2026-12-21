"""E3 native UPM classifier/state/message regression, no hardware or device IO."""
import hashlib
import json
from pathlib import Path
import struct
import sys

ROOT=Path(__file__).resolve().parents[4]
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_cp import load_cp_uc
from test_cp_hs58k_zaf_sgc import verify
from test_cp_hs58k_zpd_profile import lookup_replay
from unicorn import UC_HOOK_CODE
from unicorn import arm_const as a

BASE=ROOT/'build/dev/cp-hs58k'
CP=ROOT/'build/dev/cp-hs58k'
OUT=ROOT/'build/analysis/r10-upm-profile'


def upm_replay(directory):
    u,m,raw,syms=load_cp_uc(directory)
    assert hashlib.sha256(raw).hexdigest()==m['cp_sha256']
    stop,stack,owner,msg=0x207f000,0x2060000,0x2010000,0x2011000
    messages=[];assertions=[]
    def service(mu,pc,size,user):
        if pc==0x4cc3ac:
            ptr=mu.reg_read(a.UC_ARM_REG_R1)
            mu.mem_write(ptr,struct.pack('<I',msg))
            mu.mem_write(msg,bytes(32))
        elif pc==0x4cbce0:
            messages.append(bytes(mu.mem_read(msg,16)).hex())
        elif pc==0xa32386:
            assertions.append(mu.reg_read(a.UC_ARM_REG_R0))
        elif pc not in (0xa316fe,0xa316b8):
            return
        mu.reg_write(a.UC_ARM_REG_R0,0)
        mu.reg_write(a.UC_ARM_REG_PC,mu.reg_read(a.UC_ARM_REG_LR))
    u.hook_add(UC_HOOK_CODE,service)
    def call(va,mode,w,h):
        sentinels=[0x45670000+i for i in range(8)]
        for i,x in enumerate(sentinels):u.reg_write(getattr(a,f'UC_ARM_REG_R{i+4}'),x)
        for i,x in enumerate((owner,mode,w,h)):u.reg_write(getattr(a,f'UC_ARM_REG_R{i}'),x)
        u.reg_write(a.UC_ARM_REG_SP,stack);u.reg_write(a.UC_ARM_REG_LR,stop|1)
        u.emu_start(va|1,stop,count=20000)
        assert u.reg_read(a.UC_ARM_REG_PC)==stop
        assert u.reg_read(a.UC_ARM_REG_SP)==stack
        assert [u.reg_read(getattr(a,f'UC_ARM_REG_R{i+4}')) for i in range(8)]==sentinels
        return u.reg_read(a.UC_ARM_REG_R0)
    keys=[struct.unpack('<I',u.mem_read(0xc9cf54+8*i,4))[0] for i in range(31)]
    result={}
    for key in keys+[0x882,0x883,0xffff]:
        states=[]
        for enabled in (0,1):
            for w,h in ((5760,3240),(3840,2160)):
                for prior_class, prior_wh in ((0,(w,h)), (5,(0,0))):
                    state=struct.pack('<3I2H',enabled,prior_class,prior_class,*prior_wh)
                    u.mem_write(owner,b'\xa5'*32);u.mem_write(owner,state)
                    messages.clear();assertions.clear()
                    changed=call(0xa24e68,key,w,h)
                    call(0x457c9c,key,w,h)
                    final=bytes(u.mem_read(owner,16))
                    assert bytes(u.mem_read(owner+16,16))==b'\xa5'*16
                    states.append({'enabled':enabled,'wh':[w,h],
                                   'initial_class':prior_class,'initial_wh':list(prior_wh),
                                   'changed':changed,'state':final.hex(),
                                   'messages':messages.copy(),'assertions':assertions.copy()})
        result[key]=states
    return result


def main():
    base=upm_replay(BASE);new=upm_replay(CP)
    assert all(new[k]==v for k,v in base.items() if k!=0x882)
    assert new[0x882]==new[0x880]
    for old,fixed in zip(base[0x882],new[0x882]):
        assert old['changed']==(old['initial_class']==0) and len(old['assertions'])==2
        transition = fixed['initial_class']==5
        assert fixed['changed']==transition and not fixed['assertions']
        assert struct.unpack_from('<2H',bytes.fromhex(old['state']),12)==(0,0)
        assert struct.unpack_from('<2H',bytes.fromhex(fixed['state']),12)==tuple(fixed['wh'])
        expected_messages=[]
        if transition:
            if fixed['enabled']:
                expected_messages.append(struct.pack('<4I',0x920114,0,0,0).hex())
            expected_messages.append(struct.pack('<I2H2I',0x920174,*fixed['wh'],0,0).hex())
        assert fixed['messages']==expected_messages
        final_classes=struct.unpack_from('<2I',bytes.fromhex(fixed['state']),4)
        assert final_classes==((0,0) if fixed['enabled'] else (fixed['initial_class'],)*2)
    ranges_before=lookup_replay(BASE)
    ranges_after=lookup_replay(CP)
    assert ranges_before==ranges_after,'E3 changed E2 correlator range/tail behavior'
    regression=verify(CP,'0x4b3236e3',OUT)
    # Every dynamic continuation in the independent plan must match binary.
    u,m,raw,syms=load_cp_uc(CP)
    plan=json.loads((CP/'slvs_policy.json').read_text('utf8'))
    continuations=[g for g in plan['guards'] if g['note'].endswith('continuation')]
    assert len(continuations)==3
    expected_targets = {
        'k58_zpd_range_bridge': 0x93d37f,
        'k58_upm_mode_bridge': 0x457ca1,
        'k58_upm_check_bridge': 0xa24e6d,
    }
    for g in continuations:
        assert bytes(u.mem_read(int(g['va'],0),4)).hex()==g['expected']
        name = g['note'].split()[-2]
        assert int.from_bytes(bytes.fromhex(g['expected']), 'little') == expected_targets[name]
    report={'status':'PASS_OFFLINE_ONLY','cp_sha256':regression['cp_sha256'],
        'unchanged_modes':len(base)-1,'e2_0882':base[0x882],'e3_0882':new[0x882],
        'abi_and_frame_size_guards':True,'continuations_checked':3,
        'e2_range_and_tail_unchanged':True,'geometry_and_zaf_regression':regression,
        'scope':'UPM mode classification and queued payloads only; no actual UPM task, ZPD completion, or optical AF validation'}
    (OUT/'upm_verification.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(json.dumps(report,indent=2))


if __name__=='__main__':main()
