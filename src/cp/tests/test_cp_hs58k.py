"""Installed independent 0882 route, native catalog/plan/paired EE arithmetic.

Allocator and hardware-dependent queue/preparation services are explicit
fixtures. No MMIO is exercised and no physical cadence or AF claim is made.
"""
from pathlib import Path
import json
import struct
import sys
from unicorn import UC_HOOK_CODE
from unicorn import arm_const as a
from test_cp import load_cp_uc, B, C, MODE_PLAN, WIRES

ROOT = Path(__file__).resolve().parents[4]


def verify_image(directory):
    u,meta,raw,syms = load_cp_uc(directory)
    assert meta['hs58k']['mode']=='0x0882'
    u.reg_write(a.UC_ARM_REG_C1_C0_2,0xf00000)
    u.reg_write(a.UC_ARM_REG_FPEXC,0x40000000)
    u.mem_map(0x1fd1000,0x4000)
    controller=0x12ba16c
    ctx,source,owner=B+0xdc8,B+0xde8,0x143f724
    stack,stop,msg=0x2060000,0x207f000,0x2068000
    heap=[0x2010000]
    active_wh=[0x08700f00]
    def put(p,v): u.mem_write(p,struct.pack('<I',v))
    def get(p): return struct.unpack('<I',u.mem_read(p,4))[0]
    def call(name,*args,end=None):
        pc=syms[name] if isinstance(name,str) else name
        for i,v in enumerate(args[:4]): u.reg_write(getattr(a,f'UC_ARM_REG_R{i}'),v)
        if len(args)>4: u.mem_write(stack,struct.pack('<'+'I'*(len(args)-4),*args[4:]))
        u.reg_write(a.UC_ARM_REG_SP,stack); u.reg_write(a.UC_ARM_REG_LR,stop|1)
        u.emu_start(pc|1,end or stop,count=2000000)
        assert u.reg_read(a.UC_ARM_REG_PC)==(end or stop),hex(u.reg_read(a.UC_ARM_REG_PC))
        assert u.reg_read(a.UC_ARM_REG_SP)==stack
        return u.reg_read(a.UC_ARM_REG_R0)
    def ret(value=0):
        u.reg_write(a.UC_ARM_REG_R0,value)
        u.reg_write(a.UC_ARM_REG_PC,u.reg_read(a.UC_ARM_REG_LR))
    def native(mu,pc,n,_):
        r0,r1,r2=[mu.reg_read(getattr(a,f'UC_ARM_REG_R{i}')) for i in range(3)]
        if pc==0x580498:
            p=heap[0]; heap[0]+=(r0+7)&~7; ret(p)
        elif pc==0x42feb4:
            put(MODE_PLAN,0x821); ret(0x1234)
        elif pc==0x4455a4:
            u.mem_write(r1,bytes(80)); put(r1,1); put(r1+72,active_wh[0]); ret()
        elif pc==0x446d7c:
            u.mem_write(r1,b'\x01'+bytes(127)); put(ctx+0xb3c,active_wh[0]); put(ctx+0xb48,2); ret()
        elif pc==0x4311f0:
            u.mem_write(owner+0x4bc,bytes(u.mem_read(source+0xf0,348)))
            for off,v in ((0,0xd34cb4),(4,1),(0x4b8,0x882),(0x11a0,3),
                          (0x1204,2),(0x1208,2),(0x8f4,1),(376,729)):
                put(owner+off,v)
            put(ctx+0xb3c,active_wh[0]); put(ctx+0xb48,2); ret(owner+0x460)
        elif pc in (0xa1fae0,0x431158,0x8c5838): ret()
        elif pc==0xa32386: raise AssertionError('Unexpected native assertion '+hex(u.reg_read(a.UC_ARM_REG_LR)))
    u.hook_add(UC_HOOK_CODE,native)
    sys.path.insert(0,str(ROOT/'tools/reverse/video5002'))
    from execute_cp_catalog_request import CONSTRUCTOR_ARGS
    args=list(CONSTRUCTOR_ARGS); args[0]=controller+0x68c
    assert call(0x89af70,*args)==args[0]
    put(controller+0x68c+12,1)  # Real catalog PAL metadata bank, not ctor zero.
    put(controller,0xc98220); put(controller+0x684,args[0])
    recorded=json.loads((ROOT/'analysis/results/cp/controller_constructor_replay.json').read_text('utf-8'))
    u.mem_write(controller+0x548,bytes.fromhex(recorded['configuration_hex']))
    for off,v in ((0,B),(12,ctx),(16,B+0x2520),(92,B+0x4c70)): put(C+off,v)
    put(B+0x19f4,7<<18); put(B+0x11a4,3)
    put(0x123dcf4,100); put(0x123dcf8,100); put(0x143c7c0,729)
    select_args=(C,11,22,0,0,0,0,0,0,0,MODE_PLAN)
    def publish(tag,pal=1):
        wire=bytearray(WIRES['full50']); wire[19]=tag; wire[9]=pal
        u.mem_write(msg,bytes(wire))
        put(syms['k60_full_format_desired'],(get(syms['k60_full_format_desired'])&~15)+17)
        call('k60_full_format_commit',msg)
        put(syms['k60_full_format_snapshot'],get(syms['k60_full_format_desired']))
    # PAL guard; the original S35 dispatcher still owns ordinary/NTSC messages.
    for tag in (0xa9,0xaa,0xab):
        publish(tag,0)
        assert call('k60_stream_select',*select_args)==0x1234
        assert get(MODE_PLAN)==0x821
    results=[]
    for tag,wh in ((0xa9,0x08700f00),(0xaa,0x04380780),(0xa9,0x08700f00)):
        active_wh[0]=wh; publish(tag)
        call('k60_stream_select',*select_args)  # original plan constructor: incidental r0
        assert get(MODE_PLAN)==0x882
        assert get(MODE_PLAN+0x44)==syms['k60_stream_prepare']
        assert call('k60_profile_plan_wh',MODE_PLAN)==wh
        cat=get(controller+0x684)
        want_cnt=32 if meta.get('s35_og') else 31
        assert cat!=controller+0x68c and get(cat+4)==want_cnt
        keys=get(cat+8)
        assert get(keys+9*4)==0x880 and get(keys+23*4)==0x821 and get(keys+30*4)==0x882
        if meta.get('s35_og'):
            assert get(keys+31*4)==0x822
        request=bytes(u.mem_read(get(cat+16)+30*348,348))
        assert struct.unpack_from('<I',request,0x20)[0]==0x882
        assert struct.unpack_from('<H',request,0x10)[0]==2
        assert abs(struct.unpack_from('<I',request,0xcc)[0]-(40000<<8))<=512
        assert struct.unpack_from('<3I',request,0x24)==(466,3090,0)
        assert struct.unpack_from('<H',request,0x88)[0]==81
        assert struct.unpack_from('<2H',request,0xf0)==(600,702)
        assert struct.unpack_from('<2H',request,0x154)==(1,8*48+19)
        assert struct.unpack('<8I',u.mem_read(syms['k58_tune'],32))==(466,3090,0,600,3,783,1630,0x00082903)
        u.mem_write(source,bytes(u.mem_read(MODE_PLAN,0xf0)))
        u.mem_write(source+0xf0,request); put(ctx+0x77c,1)
        assert call('k60_rc_prepare_bound',C,ctx+0xae4)==0
        assert call('k60_preflight_channels',C,ctx+0xb34)==0
        assert call('k60_stream_prepare',owner,0)==owner+0x460
        state=get(syms['k60_stream_bound'])
        assert get(state+24076)==1,hex(get(state+16))
        parent,child=0x1300000,0x1310000
        for ctl,vt in ((parent,0xbf2784),(child,0xbf2838)):
            put(ctl,vt); put(ctl+0x144,ctl+0x6a8)
        put(parent+0x2cc,child)
        windows=[]
        for ctl,cam in ((parent,14),(child,26)):
            assert call('k60_stream_query',ctl,owner+0x4bc,cam)==1
            config=bytes(u.mem_read(ctl+0x6a8,0xaf8))
            packed=struct.unpack_from('<I',config,0xd4)[0]
            windows.append([packed&0x3fff,(packed>>16)&0x3fff])
        assert windows[0][0]==628 and windows[1][1]==6411,windows
        # Verify dynamic SplitEE L2 rect reconfig (0x6CE7A2: breathing/zoom/Active SS) on 0x0882 5.8K
        v26,v29=parent+0x6a8,child+0x6a8
        assert get(v26)==1 and get(v26+4)==0xbf5ec8
        assert get(v29)==1 and get(v29+4)==0xbf6a80
        orig0=bytes(u.mem_read(v26,3000)); orig1=bytes(u.mem_read(v29,3000))
        cfg0=state+76+604+352; cfg1=cfg0+3000
        assert call('k60_preview_ipl0_source',v26,owner+0x4bc)==cfg0+0x314
        assert call('k60_preview_ipl0_source',v29,owner+0x4bc)==cfg1+0x314
        src12,rect8,v151,out_wh,v159,v158=(0x2072000+o for o in (0,0x20,0x60,0x80,0xa0,0xc0))
        # Read actual 0x0882 NRV input geometry from generated config (5760x3240 active)
        u.mem_write(src12,struct.pack('<12H',0,0,5760,3240,0,0,5760,3240,0,0,5760,3240))
        for cw,ch,ow,oh in ((5760,3240,3840,2160),(5488,3088,3664,2064),(5232,2944,3488,1968),(5008,2816,3344,1872),(4800,2700,3200,1800)):
            u.mem_write(v26,orig0); u.mem_write(v29,orig1)
            cx=(5760-cw)//2; cy=(3240-ch)//2
            u.mem_write(rect8,struct.pack('<8I',cx,0,cy,0,cw,0,ch,0))
            u.mem_write(v151,struct.pack('<IHHIIHH',0,2,2,0x3f800000,0x3f800000,ow,oh))
            u.mem_write(out_wh,struct.pack('<2H',ow,oh))
            u.mem_write(v159,orig0[549*4+106*4:549*4+106*4+24])
            u.mem_write(v158,orig1[549*4+106*4:549*4+106*4+24])
            assert call(0x6ce7a2,v26,src12,rect8,v151,out_wh,v159,v158,v29)==0
            assert get(v26)==2 and get(v29)==2
            assert get(v26+4)==0xbf5ec8 and get(v29+4)==0xbf6a80
            assert bytes(u.mem_read(v26+4,0x5dc))==orig0[4:0x5e0]
            assert bytes(u.mem_read(v29+4,0x5dc))==orig1[4:0x5e0]
            lg=struct.unpack('<4H',u.mem_read(v26+0xa24,8))
            rg=struct.unpack('<4H',u.mem_read(v29+0xa24,8))
            assert lg[0]==0 and lg[1]==0 and rg[1]==0 and lg[2]==rg[0] and lg[2]+rg[2]==ow and lg[3]==oh and rg[3]==oh
        assert call('k60_preview_ipl0_source',v26,owner+0x4bc)==cfg0+0x314
        assert call('k60_preview_ipl0_source',v29,owner+0x4bc)==cfg1+0x314
        # Exercise installed assembly through its native continuation, on both
        # sides and both initial/rect kinds. 1x1 must not use the 5002 2x2 tail.
        for live, canonical, descriptor in ((v26,cfg0,0xbf5ec8),(v29,cfg1,0xbf6a80)):
            for kind in (1,2):
                put(live,kind)
                u.reg_write(a.UC_ARM_REG_R8,owner+0x4bc)
                u.reg_write(a.UC_ARM_REG_R0,live)
                u.reg_write(a.UC_ARM_REG_R1,0x2070000)
                u.reg_write(a.UC_ARM_REG_SP,stack)
                u.reg_write(a.UC_ARM_REG_LR,stop|1)
                u.emu_start(syms['k60_preview_ipl0_words']|1,0x6d81aa,count=200000)
                assert u.reg_read(a.UC_ARM_REG_PC)==0x6d81aa
                assert u.reg_read(a.UC_ARM_REG_R0)==descriptor+0x95c, 'wrong 1x1 IPL0 tail'
                assert u.reg_read(a.UC_ARM_REG_R1)==canonical+0x314
                assert u.reg_read(a.UC_ARM_REG_SP)==stack-16
                u.reg_write(a.UC_ARM_REG_R4,live)
                u.reg_write(a.UC_ARM_REG_SP,stack)
                u.reg_write(a.UC_ARM_REG_LR,0x12debb)
                flags=(u.reg_read(a.UC_ARM_REG_CPSR)&~0xf8000000)|(0x98000000 if kind==1 else 0x78000000)
                u.reg_write(a.UC_ARM_REG_CPSR,flags)  # kind1 NE / kind2 native EQ, preserve NZCVQ
                u.emu_start(syms['k60_preview_ipl0_coefficients']|1,0x6d86ae,count=200000)
                assert u.reg_read(a.UC_ARM_REG_PC)==0x6d86ae
                assert u.reg_read(a.UC_ARM_REG_R6)==descriptor, 'wrong 1x1 IPL0 coefficients'
                assert u.reg_read(a.UC_ARM_REG_SP)==stack
                assert u.reg_read(a.UC_ARM_REG_CPSR)&0xf8000000==flags&0xf8000000
        # Non-target caller and unmatched source must keep native fallback.
        for caller, corrupt in ((0x12dead,False),(0x12debb,True)):
            put(v26,1); put(v26+4,0 if corrupt else 0xbf5ec8)
            u.reg_write(a.UC_ARM_REG_R4,v26)
            u.reg_write(a.UC_ARM_REG_R8,owner+0x4bc)
            u.reg_write(a.UC_ARM_REG_SP,stack)
            u.reg_write(a.UC_ARM_REG_LR,caller)
            u.reg_write(a.UC_ARM_REG_CPSR,(u.reg_read(a.UC_ARM_REG_CPSR)&~0xf8000000)|0x98000000)
            u.emu_start(syms['k60_preview_ipl0_coefficients']|1,0x6d893a,count=200000)
            assert u.reg_read(a.UC_ARM_REG_PC)==0x6d893a
            assert u.reg_read(a.UC_ARM_REG_SP)==stack
            assert u.reg_read(a.UC_ARM_REG_LR)==caller
        put(v26,0); assert call('k60_preview_ipl0_source',v26,owner+0x4bc)==0
        put(v26,2); put(v26+4,0); assert call('k60_preview_ipl0_source',v26,owner+0x4bc)==0
        assert get(ctx+0xb3c)==wh
        put(owner+4,0); assert call('k60_stream_clear',owner)==0
        results.append(dict(tag=hex(tag),mode=hex(get(MODE_PLAN)),wh=hex(wh),windows=windows))
    # Verify zero-reboot live k58_tune refresh on subsequent 0x0882 entry
    u.mem_write(syms['k58_tune'],struct.pack('<8I',428,3360,0x00040701,624,8,0,0,0))
    active_wh[0]=0x08700f00; publish(0xa9)
    call('k60_stream_select',*select_args)
    assert get(MODE_PLAN)==0x882
    cat=get(controller+0x684)
    req_live=bytes(u.mem_read(get(cat+16)+30*348,348))
    assert struct.unpack_from('<3I',req_live,0x24)==(428,3360,0x00040701)
    assert abs(struct.unpack_from('<I',req_live,0xcc)[0]-(20000<<8))<=1
    assert struct.unpack_from('<H',req_live,0x88)[0]==0
    u.mem_write(source,bytes(u.mem_read(MODE_PLAN,0xf0))); u.mem_write(source+0xf0,req_live); put(ctx+0x77c,1)
    assert call('k60_rc_prepare_bound',C,ctx+0xae4)==0
    assert call('k60_preflight_channels',C,ctx+0xb34)==0
    assert call('k60_stream_prepare',owner,0)==owner+0x460
    assert get(get(syms['k60_stream_bound'])+24076)==1
    put(owner+4,0); assert call('k60_stream_clear',owner)==0
    u.mem_write(syms['k58_tune'],struct.pack('<8I',640,4500,0,0,0,0,0,0))
    # r9 low-rate diagnostic: refresh the installed catalog and prepare both
    # processing sides, rather than merely writing the tune bytes.
    publish(0xa9)
    call('k60_stream_select',*select_args)
    cat=get(controller+0x684)
    req_slow=bytes(u.mem_read(get(cat+16)+30*348,348))
    assert get(MODE_PLAN)==0x882
    assert struct.unpack_from('<H',req_slow,0x10)[0]==1
    assert struct.unpack_from('<3I',req_slow,0x24)==(640,4500,0)
    assert abs(struct.unpack_from('<I',req_slow,0xcc)[0]-(40000<<8))<=1
    assert struct.unpack_from('<H',req_slow,0x88)[0]==21
    assert [struct.unpack_from('<H',req_slow,off)[0] for off in (0x50,0x62)]==[5760,3240]
    u.mem_write(source+0xf0,req_slow); put(ctx+0x77c,1)
    assert call('k60_rc_prepare_bound',C,ctx+0xae4)==0
    assert call('k60_preflight_channels',C,ctx+0xb34)==0
    assert call('k60_stream_prepare',owner,0)==owner+0x460
    assert get(get(syms['k60_stream_bound'])+24076)==1
    put(owner+4,0); assert call('k60_stream_clear',owner)==0
    # Restore default r11 tune (Z=21, E=38, H=424, left=600) and verify ZafSgcTable + ZpdPre hooks
    u.mem_write(syms['k58_tune'],struct.pack('<8I',424,3392,0x001c3501,600,1,783,1630,0x00260b03))
    publish(0xa9); call('k60_stream_select',*select_args)
    query=0x206a000; dest=0x206b000; tail0=0x206c000; tail20=0x206c100
    # cp_LookupZafSgcTable (0x255FE4): 0x0882 flip=[0,0] returns dynamic table; flip!=0 returns 0; stock preserved
    u.mem_write(query,struct.pack('<IIBBH',0x882,0,0,0,0))
    zaf_ptr=call(0x255fe4,query)
    assert zaf_ptr!=0 and zaf_ptr!=0xc12a40,hex(zaf_ptr)
    assert struct.unpack('<I',u.mem_read(zaf_ptr+0x34,4))[0]==(38|(0x0dc0<<16))
    assert struct.unpack('<I',u.mem_read(zaf_ptr+0x38,4))[0]==(21|(2<<16))
    assert struct.unpack('<I',u.mem_read(zaf_ptr+0x13c,4))[0]==(424*11)//2
    for f0,f1 in ((1,0),(0,1),(1,1)):
        u.mem_write(query,struct.pack('<IIBBH',0x882,0,f0,f1,0))
        assert call(0x255fe4,query)==0
    for smode,swant in ((0x880,0xc12a40),(0x821,0xc127d0)):
        u.mem_write(query,struct.pack('<IIBBH',smode,0,0,0,0))
        assert call(0x255fe4,query)==swant
    # cp_LoadZafSgcTable (0x2474F0): succeeds (returns 1, no 'No ZafSgcTable' log)
    u.mem_write(query,struct.pack('<IIBBH',0x882,0,0,0,0))
    u.mem_write(dest,bytes(16))
    assert call(0x2474f0,query,dest)==1
    assert get(dest)==3 and get(dest+8)==zaf_ptr
    # cp_QueryModeTailGeometry40 (0x6C639A): returns 0 (fixes ZpdPre setParam err 11!) with E=38, Z=21
    u.mem_write(tail0,bytes(20)); u.mem_write(tail20,bytes(20))
    assert call(0x6c639a,0x882,0,0,0,tail0,tail20)==0
    t0=struct.unpack('<10H',u.mem_read(tail0,20))
    assert t0==(3520,97,0,38,3520,21,2,38,3516,21),t0
    # Verify dynamic refresh to Z=37, E=30 updates ZafSgcTable & cp_QueryModeTailGeometry40 immediately
    u.mem_write(syms['k58_tune'],struct.pack('<8I',424,3392,0x001c3501,600,1,783,1630,0x001e1303))
    publish(0xa9); call('k60_stream_select',*select_args)
    assert call(0x6c639a,0x882,0,0,0,tail0,tail20)==0
    t0_37=struct.unpack('<10H',u.mem_read(tail0,20))
    assert t0_37==(3520,97,0,30,3520,37,2,30,3516,37),t0_37
    # Verify flags=8 (ZAF off) fails closed cleanly (returns 11)
    u.mem_write(syms['k58_tune'],struct.pack('<8I',428,3360,0x00040701,600,8,783,1630,0x00260b03))
    publish(0xa9); call('k60_stream_select',*select_args)
    assert call(0x6c639a,0x882,0,0,0,tail0,tail20)==11
    # Verify ZPD phase-correlator range/tail lookup (0x93D37A, 0x93D3F2) aliases 0x0882 -> 0x0880 profile 3
    zpd_out=0x206d000; zpd_t0=0x206d100; zpd_t1=0x206d104
    u.mem_write(zpd_out,bytes(64))
    call(0x93d37a,0x882,zpd_out)
    zpd_w=struct.unpack('<16I',u.mem_read(zpd_out,64))
    assert zpd_w==(2,0xdbc,0,3,2,0xdbc,0,1,2,0xdbc,1,2,2,0xdbc,2,3),zpd_w
    # Unknown mode 0x883 must still fall back to profile 0 (all zeros)
    u.mem_write(zpd_out,bytes(64))
    call(0x93d37a,0x883,zpd_out)
    assert struct.unpack('<16I',u.mem_read(zpd_out,64))==(0,)*16
    put(zpd_t0,0); put(zpd_t1,0)
    call(0x93d3f2,0x882,zpd_t0,zpd_t1)
    assert get(zpd_t0)==1 and get(zpd_t1)==1
    # Verify UPM imager-mode classifier (0xA24E68 & 0x457C9C) maps 0x0882 -> movie mode 0 (not invalid 5)
    upm_owner=0x206d200
    u.mem_write(upm_owner,struct.pack('<IIIHH',1,0,0,5760,3240))
    assert call(0xa24e68,upm_owner,0x882,5760,3240)==0
    assert call(0xa24e68,upm_owner,0x880,5760,3240)==0
    assert call(0xa24e68,upm_owner,0x882,3840,2160)==1
    u.mem_write(upm_owner,struct.pack('<IIIHH',0,0,0,5760,3240))
    call(0x457c9c,upm_owner,0x882,5760,3240)
    assert struct.unpack('<HH',u.mem_read(upm_owner+12,4))==(5760,3240)
    # Failure-path, isolation and ABI checks execute the installed hook in an
    # independent fixture, including latch timeouts and forbidden MMIO reads.
    from test_cp_hs58k_diag import verify_diag
    diagnostic_result = verify_diag(directory)
    # Restore default r13 tune & verify flags&0x10 stages col 16 (r01=0x03 native reg table)
    u.mem_write(syms['k58_tune'],struct.pack('<8I',424,3392,0x001c3501,600,0x11,783,1630,0x00260b03))
    assert call('k58_stage_bytes',0,30)==0
    assert u.mem_read(0x1033cfa,1)==b'\x08' and u.mem_read(0x1033db6,1)==b'\xbb' and u.mem_read(0x1033dde,1)==b'\x02'
    # Descriptor-template aliases do not change the request's independent ID.
    for cam,want in ((14,0xbf5ec8),(26,0xbf6a80),(3,0)):
        u.mem_write(query,struct.pack('<4I',0x882,0,cam,0))
        assert call(0x255988,query)==want
        assert get(query)==0x882
    assert call(0x2562e4,0x882,0,dest)==1
    assert u.mem_read(dest,1)==b'\x01' and get(dest+8)==3 and get(dest+12)==14
    publish(0)
    assert call('k60_stream_select',*select_args)==0x1234
    assert get(MODE_PLAN)==0x821
    return dict(status='PASS_OFFLINE_ONLY',cp_sha256=meta['cp_sha256'],cases=results,diagnostics=diagnostic_result)


if __name__=='__main__':
    print(json.dumps(verify_image(Path(sys.argv[1])),indent=2))
