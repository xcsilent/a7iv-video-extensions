"""Installed 5.8K AP menu/codec/PAL gate regression, with explicit OS stubs."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import struct
from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
from unicorn import arm64_const as r

ROOT = Path(__file__).resolve().parents[4]


def verify(ap, base):
    raw = (ap/'lib/appFw.so').read_bytes()
    manifest = json.loads((ap/'manifest.json').read_text('utf-8'))
    assert sha256(raw).hexdigest() == manifest['files']['lib/appFw.so']['output_sha256']
    ext = manifest['extended_format']
    rows = 8
    assert ext['rows'] == 8 and ext['items'] == [5593, 5594, 5595, 5596, 5597, 5598, 5599, 5610]
    syms = ext['symbols']
    elf = ELFFile(BytesIO(raw))
    loads = [s for s in elf.iter_segments() if s['p_type'] == 'PT_LOAD']
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    pages = set()
    def put(p, data):
        for page in range(p&~4095, (p+len(data)+4095)&~4095, 4096):
            if page not in pages:
                cpu.mem_map(page, 4096)
                pages.add(page)
        cpu.mem_write(p, bytes(data))
    def rom(va, size):
        s = next(s for s in loads if s['p_vaddr'] <= va < s['p_vaddr']+s['p_filesz'])
        off = s['p_offset']+va-s['p_vaddr']
        put(base+va, raw[off:off+size])
    for slot in ext['slots']:
        rom(int(slot['va'], 16), slot['bytes'])
    for va, size in ((0x594df48,192),(0x4007870,384)):
        rom(va,size)
    state, stack, stop, req = base+0x8f60000, 0x70008000, base+0x9100000, base+0x9101000
    fake_mpr = base + 0x20000000
    for p,n in ((state,4096),(stack-8192,16384),(stop,8192),
                (base+0x7fe2000,4096),(base+0x7fe9000,0x3000),(base+0x8002000,8192),(base+0x5a58000,4096),
                (fake_mpr,4096),(fake_mpr+0xD2000,4096),(fake_mpr+0x45E000,4096)):
        put(p, bytes(n))
    put(fake_mpr + 0x78, struct.pack('<II', 1, 2))
    put(fake_mpr + 0x88, struct.pack('<Q', 0x2FA448))
    put(fake_mpr + 0xA0, struct.pack('<Q', 0x164A48))
    put(fake_mpr + 0xD2B7C, struct.pack('<I', 0x94085CCF))
    put(base + 0x5A58C30, struct.pack('<Q', fake_mpr + 0xF2EA0))
    regs = [getattr(r,f'UC_ARM64_REG_X{i}') for i in range(31)]
    def word(va, v): put(base+va, struct.pack('<I',v))
    def read(p,n=4): return bytes(cpu.mem_read(p,n))
    def selected(): return struct.unpack('<2I',read(state+8,8))
    calls, inserts, dlopen_paths = [], {}, []
    cfg = dict(format=6, rate=0, blocked=0, reject=False, reject_rate=False)
    table_stubs = {0x1cd0d90:16,0x1cd0fe4:16,0x1cd1934:8,0x1cd253c:8,
                   0x1cd2730:8,0x1cd29f8:8,0x1cd2bec:8}
    stubs = {0x1c34968:'format',0x1c360e0:'hs',0x1c361d0:'hd',0x1c362c0:'sihd',
             0x1c8378c:'restrict_hs',0x1c8371c:'restrict_hd',0x1c836ac:'restrict_sihd',
             0x26d43fc:'request',0x264e0b4:'rate_request',0x1ccb6bc:'stage_hs',
             0x1ccb5b4:'stage_hd',0x1ccb4ac:'stage_sihd',0x24ef9bc:'enqueue_fmt',
             0x24f1014:'enqueue_apsc',0x256c714:'notify_prop',0x1716310:'dlopen',0x17166a0:'dlsym',
             0x1715170:'open',0x17173f0:'close',0x1718f00:'loader_init'}
    stubs[0x1731f40] = 'factory'
    stubs[syms['ext_ensure_av_cam_35k']] = 'av_cam_ready'
    for va in (*stubs,*table_stubs):
        if va != syms['ext_ensure_av_cam_35k']: put(base+va,bytes(4))
    def hook(u,pc,size,data):
        va=pc-base
        if va not in stubs and va not in table_stubs: return
        x=[u.reg_read(reg) for reg in regs]
        result=0
        if va in table_stubs:
            inserts[va]=read(x[1],x[2]-x[1])
        else:
            name=stubs[va]; calls.append(name)
            if name=='factory': result=0x12345678
            elif name=='av_cam_ready': result=1
            elif name=='format': result=cfg['format']
            elif name in ('hs','hd','sihd'): result=cfg['rate']
            elif name.startswith('restrict_'): result=cfg['blocked']
            elif name=='request':
                req_sel = selected()[0]
                if cfg.get('reject_rate') and 'rate_request' in calls:
                    assert req_sel == cfg.get('old_sel', 0), (req_sel, cfg)
                else:
                    assert req_sel == cfg['target_sel'], (req_sel, cfg)
                    assert struct.unpack('<I', read(state, 4))[0] == 2
                if not cfg['reject']: cfg['format']=x[1]; word(0x7feaed0,x[1])
            elif name=='rate_request':
                assert selected()[0] == cfg['target_sel']
                if not cfg['reject_rate']: cfg['rate']=x[1]
            elif name.startswith('stage_'):
                assert selected()[0] == cfg['target_sel']
            elif name.startswith('enqueue_'):
                assert read(x[0],16)==struct.pack('<4I',0xf3 if name=='enqueue_fmt' else 0x71,1,0,0)
            elif name=='open':
                path = read(x[0], 48).split(b'\x00', 1)[0].decode('ascii', 'ignore')
                result = cfg.get('log_loader_fd', 0xffffffffffffffff) if path == '/log/liba7iv_loader.so' else 0xffffffffffffffff
            elif name=='close':
                dlopen_paths.append(('close', x[0]))
                result=0
            elif name=='dlopen':
                path = read(x[0], 48).split(b'\x00', 1)[0].decode('ascii')
                dlopen_paths.append((path, x[1]))
                result=cfg.get('dlopen_ret', 0)
            elif name=='dlsym':
                sym = read(x[1], 32).split(b'\x00', 1)[0].decode('ascii')
                dlopen_paths.append(('dlsym:' + sym, x[0]))
                result=cfg.get('dlsym_ret', 0)
            elif name=='loader_init':
                dlopen_paths.append(('loader_init', x[0], x[1]))
                result=0
        # Native calls may clobber every caller-saved register.
        for i in range(19): u.reg_write(regs[i],0xbad00000+i)
        u.reg_write(r.UC_ARM64_REG_X0,result)
        u.reg_write(r.UC_ARM64_REG_PC,x[30])
    cpu.hook_add(UC_HOOK_CODE,hook)
    def run(name,arg=0,end=None):
        calls.clear()
        for i,reg in enumerate(regs): cpu.reg_write(reg,0xfeed0000+i)
        cpu.reg_write(r.UC_ARM64_REG_SP,stack)
        cpu.reg_write(r.UC_ARM64_REG_X30,stop)
        cpu.reg_write(r.UC_ARM64_REG_X0,arg)
        cpu.emu_start(base+syms[name],end or stop,count=30000)
        assert cpu.reg_read(r.UC_ARM64_REG_PC)==(end or stop)
        assert cpu.reg_read(r.UC_ARM64_REG_SP)==stack
        for i in range(19,30): assert cpu.reg_read(regs[i])==0xfeed0000+i
        return cpu.reg_read(r.UC_ARM64_REG_X0)
    word(0x7fe28d8,1); word(0x8002328,1); word(0x8002e68,7)
    assert run('ext_init')==0x12345678
    if ext.get('raw_plugin'):
        # Branch 1: /log/liba7iv_loader.so absent -> falls back to /usr/lib/liba7iv_loader.so
        assert dlopen_paths == [('/usr/lib/liba7iv_loader.so', 2)], dlopen_paths
        # Branch 2: /log/liba7iv_loader.so present but broken (dlopen=NULL) -> closes fd=7 and MUST NOT fall back to /usr/lib
        dlopen_paths.clear()
        cfg['log_loader_fd'] = 7
        run('ext_load_raw_plugin')
        assert dlopen_paths == [('close', 7), ('/log/liba7iv_loader.so', 2)], dlopen_paths
        # Branch 3: /log/liba7iv_loader.so present & dlopen+dlsym succeed -> invokes blr x16(base, base+0x8F60F00)
        dlopen_paths.clear()
        cfg['dlopen_ret'] = 0x12340000
        cfg['dlsym_ret'] = base + 0x1718f00
        run('ext_load_raw_plugin')
        assert dlopen_paths == [
            ('close', 7),
            ('/log/liba7iv_loader.so', 2),
            ('dlsym:a7iv_loader_init', 0x12340000),
            ('loader_init', base, base + 0x8F60F00),
        ], dlopen_paths
        cfg.pop('log_loader_fd', None)
        cfg.pop('dlopen_ret', None)
        cfg.pop('dlsym_ret', None)
    assert len(inserts)==7
    assert len(inserts[0x1cd0fe4])==rows*16
    for n in range(rows):
        row=read(state+216+128*n,128)
        item_n = 5610 if n == 7 else 5593 + n
        assert struct.unpack_from('<2I',row)==(item_n,item_n)
        assert struct.unpack_from('<I',row,12)[0]==(0x02002a75 if n in (3,5) else 0x020024d5)
        assert struct.unpack_from('<I',row,32)[0]==(0x02003a7f if n in (3,5) else 0x02003a78)
        assert struct.unpack_from('<I',row,52)[0]==n
        exp_restr = 106 if n in (3, 5) else (4232 if n == 7 else 4231)
        assert struct.unpack_from('<H',row,116)[0]==exp_restr
    cases=0
    for sel,fmt,rate_va in ((4,6,0x7feaf48),(5,8,0x7feaf98)):
        for pal,blocked,reject,reject_rate in ((0,0,False,False),(1,1,False,False),
                (1,0,True,False),(1,0,False,True),(1,0,False,False)):
            word(0x8003548,pal); word(0x7feaed0,7); word(rate_va,4)
            put(state+8,bytes(8)); put(fake_mpr+0x45EE80,bytes(16))
            cfg.update(format=7,rate=4,blocked=blocked,reject=reject,reject_rate=reject_rate,target_sel=sel,old_sel=0)
            run('ext_confirm',5593+sel)
            ok=not(blocked or reject or reject_rate)
            assert selected()==((sel,sel) if ok else (0,0)),(sel,cfg,selected())
            if ok:
                assert cfg['format']==fmt and cfg['rate']==pal
                assert ('stage_hd' if sel==5 else 'stage_hs') in calls
                assert 'enqueue_fmt' in calls and 'enqueue_apsc' in calls
                assert struct.unpack('<I', read(fake_mpr + 0x45EE88, 4))[0] == (0 if pal else 1)
            elif blocked: assert 'request' not in calls
            cases+=1
        # Direct-target extended-to-extended switch (5.8K>HD <-> 5.8K>4K & same-fmt 4->1):
        # ext_request MUST see target_sel (never 0) and emit zero redundant 0x71/0xF3 resync.
        other_sel = 5 if sel == 4 else 4
        other_fmt = 8 if other_sel == 5 else 6
        word(0x8003548, 1); word(0x7feaed0, other_fmt); word(rate_va, 1)
        put(state+8, struct.pack('<2I', other_sel, other_sel))
        cfg.update(format=other_fmt, rate=1, blocked=0, reject=False, reject_rate=False, target_sel=sel, old_sel=other_sel)
        run('ext_confirm', 5593+sel)
        assert selected() == (sel, sel) and cfg['format'] == fmt
        assert 'request' in calls and 'enqueue_apsc' not in calls and 'enqueue_fmt' not in calls, (sel, calls)
        # Stock-to-extended at matching rate: 0x71 MUST precede ext_request, with zero duplicate 0xF3.
        word(0x7feaed0, fmt); word(rate_va, 1)
        put(state+8, bytes(8))
        cfg.update(format=fmt, rate=1, blocked=0, reject=False, reject_rate=False, target_sel=sel, old_sel=0)
        run('ext_confirm', 5593+sel)
        assert selected() == (sel, sel)
        assert 'enqueue_apsc' in calls and calls.index('enqueue_apsc') < calls.index('request'), calls
        assert 'enqueue_fmt' not in calls, calls
        cases+=2
        for pal,rate in ((1,1),(0,0),(0,1),(1,0),(1,4)):
            word(0x8003548,pal); word(0x7feaed0,fmt); word(rate_va,rate)
            put(state+8,struct.pack('<2I',sel,sel)); put(req,bytes([0xa5])*32)
            run('ext_prepare_format_input',req)
            expected=struct.pack('<8I',0xa5a5a5a5,4,2,18,1,0,0x4c4c4655,0)
            assert read(req,32)==(expected if rate==pal else bytes([0xa5])*32)
            cases+=1
        # Photo dial (still_movie_switch=0) and Direct Rec (direct_rec=0) MUST disable 5.8K
        for sw_v,dr_v in ((0,1),(0,0),(1,0)):
            word(0x8003548,1); word(0x7feaed0,fmt); word(rate_va,1)
            word(0x8002328,sw_v); word(0x7fe28d8,dr_v)
            put(state+8,struct.pack('<2I',0,sel)); put(req,bytes([0xa5])*32)
            run('ext_prepare_format_input',req)
            assert read(req,32)==bytes([0xa5])*32,(sel,sw_v,dr_v)
            assert selected()==(0,sel),(sel,sw_v,dr_v,selected())
            cases+=1
        word(0x8002328,1); word(0x7fe28d8,1)
    def cstr(p):
        b=read(p,32)
        return b[:b.index(0)].decode('ascii')
    # HUD resolution label: 4K 5.8K (sel=4, fmt=6) and HD 5.8K (sel=5, fmt=8)
    fallback=base+0x9102000
    put(fallback,b'ORIG\0')
    for sel,fmt,want in ((4,6,'4K 5.8K'),(5,8,'HD 5.8K'),(4,7,'ORIG'),(5,10,'ORIG'),(5,6,'ORIG'),(6,6,'4K 3:2 S35'),(6,7,'ORIG'),(7,6,'3.2K 100p'),(7,7,'ORIG')):
        word(0x7fe28d8,1); word(0x8002328,1); word(0x8002e68,7); word(0x7feaed0,fmt)
        put(state+8,struct.pack('<2I',sel,sel))
        cpu.reg_write(r.UC_ARM64_REG_X21,fallback)
        cpu.reg_write(r.UC_ARM64_REG_SP,stack); cpu.reg_write(r.UC_ARM64_REG_X30,stop)
        cpu.emu_start(base+syms['ext_hud_text'],stop,count=3000)
        assert cpu.reg_read(r.UC_ARM64_REG_PC)==stop
        assert cstr(cpu.reg_read(r.UC_ARM64_REG_X3))==want,(sel,fmt,want)
        cases+=1
    # Menu restriction table: 4232/4233 PAL-gated callbacks + HS4K 24p (117) blocked under sel=4/6/7
    # + XAVC S HD non-50p (131..135) blocked under sel=5 (with P1-9 full Movie+PAL+format+rate gates)
    put(base+0x1c9f058,bytes(4))
    assert run('ext_restriction',4232)==base+syms['ext_58k_hs_restr']
    assert run('ext_restriction',4233)==base+syms['ext_58k_hd_restr']
    word(0x7fe28d8,1); word(0x8002328,1); word(0x8002e68,7); word(0x8003548,1)
    word(0x7feaf48,1); word(0x7feaf98,1); word(0x7feaed0,6)
    put(state+8,struct.pack('<2I',4,4))
    assert run('ext_restriction',117)==base+syms['ext_always_blocked']
    put(state+8,struct.pack('<2I',6,6))
    assert run('ext_restriction',117)==base+syms['ext_always_blocked']
    put(state+8,struct.pack('<2I',7,7))
    assert run('ext_restriction',117)==base+syms['ext_always_blocked']
    word(0x7feaed0,8); put(state+8,struct.pack('<2I',5,5))
    for idx in range(131,136):
        assert run('ext_restriction',idx)==base+syms['ext_always_blocked']
    # P1-9 negative guard: format mismatch (fmt=7) must NOT block 117, falls through to 0x1C9F058
    word(0x7feaed0,7); put(state+8,struct.pack('<2I',4,4))
    assert run('ext_restriction',117,end=base+0x1c9f058) or True
    assert cpu.reg_read(r.UC_ARM64_REG_PC)==base+0x1c9f058
    cases+=9
    # Menu item strings: 0x0200FFF2/FFF4/FFF5/FFF6 + Main1 2-line 0x0200FFFA..FFFE
    put(base+0x1714da0,bytes(4))
    for sid,want in (
        (0x0200fff2,'XAVC HS 3.5K>4K FF'),
        (0x0200fff4,'XAVC S 3.5K>HD FF'),
        (0x0200fff5,'XAVC HS 5.8K>4K 1.2x'),
        (0x0200fff6,'XAVC S 5.8K>HD 1.2x'),
        (0x0200fffa,'3.5K>4K\nFF'),
        (0x0200fffb,'XAVC HS\n3.5K OG'),
        (0x0200fffc,'3.5K>HD\nFF'),
        (0x0200fffd,'5.8K>4K\n1.2x'),
        (0x0200fffe,'5.8K>HD\n1.2x'),
        (0x0200fff7,'XAVC HS 4K 3:2 1.39x'),
        (0x0200fff8,'XAVC HS 3.2K 1.1x'),
        (0x0200ffff,'5K>4K\nS35 3:2'),
        (0x02010000,'3.2K\n1.1x'),
    ):
        cpu.reg_write(r.UC_ARM64_REG_X1,sid); cpu.reg_write(r.UC_ARM64_REG_SP,stack)
        cpu.emu_start(base+syms['ext_set_string'],base+0x1714da0,count=3000)
        assert cpu.reg_read(r.UC_ARM64_REG_PC)==base+0x1714da0
        assert cstr(cpu.reg_read(r.UC_ARM64_REG_X1))==want
        cases+=1
    # Format wire tag: sel=4 -> 0xA9, sel=5 -> 0xAA, sel=6 -> 0xAB; sel=2 + s35_og_val=1 -> 0xA5
    fp,x19=base+0x9103000,base+0x9104000
    put(base+0x35f8dfc,bytes(4))
    for sel,s35,tag in ((4,0,0xa9),(5,0,0xaa),(6,0,0xab),(7,0,0xac),(2,0,0xa7),(2,1,0xa5),(2,2,0xa7)):
        put(fp,bytes(128)); put(x19,struct.pack('<8I',0,4,0,0,0,0,0x4c4c4655,0))
        put(state+4,struct.pack('<3I',s35,sel,sel))
        cpu.reg_write(r.UC_ARM64_REG_X29,fp); cpu.reg_write(r.UC_ARM64_REG_X19,x19)
        cpu.reg_write(r.UC_ARM64_REG_SP,stack)
        cpu.emu_start(base+syms['ext_format_wire'],base+0x35f8dfc,count=3000)
        assert cpu.reg_read(r.UC_ARM64_REG_PC)==base+0x35f8dfc
        assert read(fp+0x4b,1)==bytes([tag])
        cases+=1
    # Super35 menu value & HUD for sel=2 (3.5K OG S35 toggle) and sel=4/5/6
    word(0x7fe28d8,1); word(0x8002328,1); word(0x8002e68,7); word(0x8003548,1)
    for sel,s35,fmt,rate_va,want_s35 in ((4,0,6,0x7feaf48,2),(5,0,8,0x7feaf98,2),(6,0,6,0x7feaf48,0),(7,0,6,0x7feaf48,2),(2,0,6,0x7feaf48,2),(2,1,6,0x7feaf48,0),(2,2,6,0x7feaf48,1)):
        word(0x7feaed0,fmt); word(rate_va,1); put(state+4,struct.pack('<3I',s35,sel,sel))
        assert run('ext_s35_value')==want_s35,(sel,s35,want_s35)
        cases+=1
    # HUD label switches "3.5K OG" <-> "3.5K S35" when sel=2 toggles s35_og_val=0/1
    orig_p=base+0x9100000; put(orig_p,b'ORIG\0')
    word(0x7feaed0,6); word(0x7feaf48,1)
    for s35,want in ((0,'3.5K OG'),(1,'3.5K S35'),(2,'3.5K OG')):
        put(state+4,struct.pack('<3I',s35,2,2))
        cpu.reg_write(r.UC_ARM64_REG_X21,orig_p); cpu.reg_write(r.UC_ARM64_REG_SP,stack)
        cpu.reg_write(r.UC_ARM64_REG_X30,stop)
        cpu.emu_start(base+syms['ext_hud_text'],stop,count=3000)
        assert cstr(cpu.reg_read(r.UC_ARM64_REG_X3))==want,(s35,want)
        cases+=1
    return dict(base=hex(base),cases=cases,rows=rows,sha256=sha256(raw).hexdigest())


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ap',type=Path,default=ROOT/'build/dev/ap-lut-dev')
    args=parser.parse_args()
    print(json.dumps([verify(args.ap,b) for b in (0,0x5000000000)],indent=2))
