"""r10 ZafSgc-only candidate: execute installed hook, native lookup and request paths."""
import hashlib
import json
from pathlib import Path
import struct
import sys
from unicorn import arm_const as arm

ROOT=Path(__file__).resolve().parents[4]
sys.path.insert(0,str(ROOT/'tools/firmware/cp/tests'))
from hs58k_timing_harness import run_cases

CP=ROOT/'build/dev/cp-hs58k'
OUT=ROOT/'build/analysis/r10-zafsgc-only'


def verify(cp_dir=CP, expected_build='0x4b3236e1', out_dir=OUT):
    meta=json.loads((cp_dir/'manifest.json').read_text('utf-8'))
    contract_name='zaf_contract.json' if expected_build=='0x4b3236e1' else 'zpd_contract.json'
    contract=json.loads((cp_dir/contract_name).read_text('utf-8'))
    digest=hashlib.sha256((cp_dir/meta['output']).read_bytes()).hexdigest()
    assert digest==meta['cp_sha256']==contract['cp_sha256']
    assert meta['protocol_build']==expected_build
    e5=expected_build=='0x4b3236e5'
    cases=[('h422_z37',(422,3408,0x264701,576,1,783,1630,0x1e1303)),
           ('repeat_h422',(422,3408,0x264701,576,1,783,1630,0x1e1303))]
    if e5:
        tune=(420,3424,0x003c6b01,576,1,783,1630,0x000c2503)
        cases=[('z73',tune),('repeat_z73',tune)]
        assert tuple(contract['tune'])==tune
        from test_cp import load_cp_uc
        uc,_,_,symbols=load_cp_uc(cp_dir)
        assert struct.unpack('<8I',uc.mem_read(symbols['k58_tune'],32))==tune
    # The existing r10 replay retains every geometry/timing/staging assertion.
    # Byte-identical requests prove this experiment did not add F5/F8 changes.
    base_sizes=[]
    def base_state(u,m,s,name,t):
        state=struct.unpack('<I',u.mem_read(s['k60_stream_bound'],4))[0]
        base_sizes.append(struct.unpack('<I',u.mem_read(state+0x38,4))[0])
    baseline=run_cases(cases,after_case=base_state)
    hooks=[]
    def after(u,m,syms,name,tune):
        stack,stop,param,config=0x2060000,0x207f000,0x2068000,0x2068100
        def call(va,*args):
            for i,value in enumerate(args):u.reg_write(getattr(arm,f'UC_ARM_REG_R{i}'),value)
            u.reg_write(arm.UC_ARM_REG_SP,stack);u.reg_write(arm.UC_ARM_REG_LR,stop|1)
            u.emu_start(va|1,stop,count=200000)
            assert u.reg_read(arm.UC_ARM_REG_PC)==stop
            assert u.reg_read(arm.UC_ARM_REG_SP)==stack
            return u.reg_read(arm.UC_ARM_REG_R0)
        def param_for(mode,flip=0):u.mem_write(param,struct.pack('<3I',mode,0,flip))
        # Enumerate every official supported key: old route must return its
        # immutable table address even while the 0882 candidate is active.
        keys=[0x821,0x880,0x8c0,0x8c1,0xae0,0xae1,0xb20,0xb21,0xbc0,0xbc1,
              0x5000,0x5001,0x5002,0x5004,0x5020,0x5021,0x5200,0x5201,
              0x5400,0x5401,0xa000,0xa030,0xa100,0xa130,0xc000,0xc010,0xc100,0xc110]
        # Expected pointers enumerated in official native lookup order.
        pointers=[0xc127d0,0xc12a40,0xc12cb0,0xc12f20,0xc13190,0xc13400,0xc13670,
                  0xc127d0,0xc138e0,0xc12f20,0xc13b50,0xc13dc0,0xc14030,0xc142a0,
                  0xc14510,0xc14780,0xc149f0,0xc13dc0,0xc14c60,0xc13dc0,0xc14ed0,
                  0xc15140,0xc153b0,0xc15620,0xc15890,0xc13dc0,0xc13b50,0xc13dc0]
        for key,pointer in zip(keys,pointers):
            param_for(key)
            assert call(0x255fe4,param)==pointer,hex(key)
            param_for(key,1)
            assert call(0x255fe4,param)==0
        param_for(0x882)
        pointer=call(0x255fe4,param)
        assert pointer and pointer%4==0
        u.mem_write(config,b'\0'*12)
        assert call(0x2474f0,param,config)==1
        assert struct.unpack('<3I',u.mem_read(config,12))==(3,0,pointer)
        table=bytes(u.mem_read(pointer,624))
        z=2*((tune[7]>>8)&255)-1;e=tune[7]>>16
        assert struct.unpack_from('<2H',table,0x0c)==(3520,z)
        assert struct.unpack_from('<2H',table,0x14)==(3516,z)
        assert struct.unpack_from('<2H',table,0x34)==(e,3520)
        assert struct.unpack_from('<2H',table,0x3c)==(e,3516)
        assert struct.unpack_from('<I',table,0xb4)[0]==3240+z+102
        assert struct.unpack_from('<I',table,0x13c)[0]==tune[0]*11//2
        # All non-recipe words remain exactly the official 0880 template.
        changes={0x004,0x00c,0x014,0x034,0x038,0x03c,0x040,0x0a4,0x0b4,0x0c8,
                 0x114,0x120,0x130,0x13c,0x140,0x168,0x170,0x180,0x188,0x18c,
                 0x1c0,0x1cc,0x1dc,0x1e4}
        original=bytes(u.mem_read(0xc12a40,624))
        if e5:
            assert hashlib.sha256(table).hexdigest()=='17cd8685ac37440e36f8232661155453a19af353d9b40ebab0f10403eafb3921'
            changes.update({0x88,0x8c,0x128})
        for off in range(0,624,4):
            if off not in changes:assert table[off:off+4]==original[off:off+4]
        for flip in (1,0x100,0x101):
            param_for(0x882,flip)
            assert call(0x255fe4,param)==0
        bound=syms['k60_stream_bound'];saved=bytes(u.mem_read(bound,4))
        u.mem_write(bound,b'\0'*4);param_for(0x882)
        assert call(0x255fe4,param)==0
        u.mem_write(bound,saved)
        catalog=struct.unpack('<I',u.mem_read(0x12ba7f0,4))[0]
        assert pointer==catalog+19432,'E1 read-only probe table offset disagrees with compiled layout'
        # Reject any hot change before rewriting the table or any catalog row.
        original_tune=bytes(u.mem_read(syms['k58_tune'],32))
        original_request=bytes(u.mem_read(struct.unpack('<I',u.mem_read(catalog+16,4))[0]+30*348,348))
        for index,value in ((0,423),(4,9),(7,0x260b03)):
            words=list(tune);words[index]=value
            u.mem_write(syms['k58_tune'],struct.pack('<8I',*words))
            assert call(syms['k58_apply_row30'],catalog,tune[3])==9
            assert bytes(u.mem_read(pointer,624))==table
            assert bytes(u.mem_read(struct.unpack('<I',u.mem_read(catalog+16,4))[0]+30*348,348))==original_request
        u.mem_write(syms['k58_tune'],original_tune)
        assert call(syms['k58_apply_row30'],catalog,tune[3])==0
        # Getter error handling; k58_error immediately precedes its catalog.
        u.mem_write(catalog-4,struct.pack('<I',1))
        assert call(0x255fe4,param)==0
        u.mem_write(catalog-4,b'\0'*4)
        state=struct.unpack('<I',saved)[0]
        size=struct.unpack('<I',u.mem_read(state+0x38,4))[0]
        assert size-base_sizes[0] in range(633,648),(size,base_sizes[0])
        hooks.append({'case':name,'pointer':hex(pointer),'zaf':z,'start':e,
                      'table_sha256':hashlib.sha256(table).hexdigest(),
                      'official_modes_checked':len(keys),'state_bytes':size,
                      'baseline_state_bytes':base_sizes[0],'reject_hot_geometry_changes':True})
    actual=run_cases(cases,cp_dir=cp_dir,expected_sha=digest,
                     expected_build=expected_build,after_case=after)
    assert actual==baseline,'ZafSgc-only candidate changed native request/staging behavior'
    report={'status':'PASS_OFFLINE_ONLY','cp_sha256':digest,'hooks':hooks,
            'native_r10_requests_and_staged_regs_byte_identical':True,
            'scope':'Installed ARM code, native loader/lookup/request replay; no sensor/AF validation'}
    out_dir.mkdir(parents=True,exist_ok=True)
    (out_dir/'verification.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    return report


if __name__=='__main__':print(json.dumps(verify(),indent=2))
