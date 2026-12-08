"""Execute linked CP family builder + original geometry on one captured policy.

No native builder replacement or hardware emulation. Additional core/LUT
regressions live in test_hs4k_cp.py.
"""
from pathlib import Path
import argparse,json,struct,sys

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'build/test-deps/unicorn-2.1.3'))
sys.path.insert(0,str(ROOT/'tools/memdbg'))
from unicorn import arm_const as arm
import hs4k_canvas
from test_hs4k_cp import load_cp_uc


def verify(cp_dir):
    mu,meta,_,syms=load_cp_uc(cp_dir)
    state,request,stack,stop=0x02010000,0x02070000,0x02060000,0x0207F000
    family=state+76
    policy=json.loads((ROOT/'analysis/results/cp/video5002_stage2_actual_output_review.json').read_text(encoding='utf-8'))['cases'][0]['policy_inputs']
    r=bytearray(348)
    struct.pack_into('<I',r,0x20,0x5002)
    r[0x30:0x32]=bytes.fromhex(policy['source80_hex'])[52:54]
    r[0x48:0x6e]=bytes.fromhex(policy['source80_hex'])[:38]
    r[0x6e:0x94]=bytes.fromhex(policy['signal92_hex'])[:38]
    mu.mem_write(request,bytes(r))
    # Native defaults copy these runtime scale factors; zeroed artificial BSS
    # is not a boot-initialized camera. Use the declared captured-policy100/100.
    mu.mem_write(0x123DCF4,struct.pack('<II',100,100))
    mu.mem_write(syms['k60_stream_bound'],struct.pack('<I',state))
    mu.reg_write(arm.UC_ARM_REG_C1_C0_2,0xf00000)
    mu.reg_write(arm.UC_ARM_REG_FPEXC,0x40000000)
    def call(publication):
        mu.mem_write(family,struct.pack('<I',publication))
        for reg,val in ((arm.UC_ARM_REG_R0,family),(arm.UC_ARM_REG_R1,request),
                        (arm.UC_ARM_REG_SP,stack),(arm.UC_ARM_REG_LR,stop|1)):
            mu.reg_write(reg,val)
        mu.emu_start(syms['k60_family_build']|1,stop,count=500000)
        assert mu.reg_read(arm.UC_ARM_REG_PC)==stop
        assert mu.reg_read(arm.UC_ARM_REG_SP)==stack
        return mu.reg_read(arm.UC_ARM_REG_R0)
    assert call(0)==0x80000001
    built=call(1)
    assert built==0,dict(rc=hex(built),target=bytes(mu.mem_read(family+252,4)).hex(),
        ready=bytes(mu.mem_read(family+604,4)).hex(),input=bytes(mu.mem_read(family+12,244)).hex())
    raw=bytes(mu.mem_read(family,hs4k_canvas.FAMILY_BYTES))
    target=meta.get('intermediate_canvas',dict(width=4352,height=2904))
    expected=f"{target['width']}x{target['height']}"
    diag=struct.pack('<16I',0x4B345348,meta['protocol_abi'],int(meta['protocol_build'],0),1,0,1,1,1,0,0,0,0,0,0,24560,0)
    blobs=dict(bound_before=struct.pack('<I',state),bound_after=struct.pack('<I',state),
               diag_before=diag,diag_after=diag,family_before=raw,family_after=raw)
    result=hs4k_canvas.decode(blobs,expected)
    assert result['software_verified'],result
    assert not hs4k_canvas.decode(blobs,'4352x2904' if expected!='4352x2904' else '3840x2560')['software_verified']
    assert bytes(mu.mem_read(request,348))==bytes(r)
    # Publication-ready families must not be rebuilt by a direct builder call.
    assert call(0x46355031)==0x80000001
    assert bytes(mu.mem_read(family+4,len(raw)-4))==raw[4:]
    return dict(status='PASS',cp_sha256=meta['cp_sha256'],canvas=expected,
                software_observation=result,cases=['unclaimed_rejected','linked_family_original_builder',
                'wrong_expected_canvas_rejected','published_rebuild_rejected'],
                scope='One request-derived policy, artificial RAM, original CPU geometry only; no pixels, DMA or real lens/EIS')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cp-dir',type=Path,required=True)
    print(json.dumps(verify(p.parse_args().cp_dir),indent=2))
