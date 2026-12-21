"""Failure-oriented execution of the installed ZPD diagnostic hook (no camera)."""
from pathlib import Path
import json
import struct
import sys
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn import arm_const as a
from test_cp import load_cp_uc, MODE_PLAN


def verify_diag(directory):
    u, meta, _, syms = load_cp_uc(Path(directory))
    layout = meta.get('hs58k_diag', {'offset': 0xAE80, 'state_bytes': 44824})
    st, stack, stop = 0x2010000, 0x2060000, 0x3ecb8a
    base = st + layout['offset']
    bound = syms['k60_stream_bound']
    # Layout before hw_diag is unchanged: validity word + 624 B table.
    valid = base - 628
    k58_error = valid - (18*4 + 31*4 + 31*348 + 31*272) - 4
    lock = base + 256
    put = lambda p, v: u.mem_write(p, struct.pack('<I', v))
    get = lambda p: struct.unpack('<I', u.mem_read(p, 4))[0]
    u.mem_map(0xf3480000, 0x20000)
    allowed = {0xf3481b10, 0xf3481f10, 0xf3481f6c, 0xf3481b14,
               0xf3481f14, 0xf3481b18, 0xf3481f18, 0xf3481020, 0xf3481038,
               *[0xf3490000+x for x in (0xb0,0xb4,0xc0,0x7c,0x80,0x98,0x9c,0xa0,0xf4,0xf8,0x4a8,0x4ac)]}
    reads, writes, calls = [], [], []
    complete = set()
    native_rc = [0x30208]
    change_epoch = [False]
    def read(mu, access, addr, size, value, data):
        assert addr in allowed, hex(addr)
        reads.append(addr)
        if addr in complete:
            put(addr, 0)
    def write(mu, access, addr, size, value, data):
        assert addr in (0xf3481b14, 0xf3481f14), hex(addr)
        writes.append(addr)
    def native(mu, pc, size, data):
        if pc == 0x6c5158:
            calls.append(mu.reg_read(a.UC_ARM_REG_R0))
            if change_epoch[0]: put(st+20, get(st+20)+2)
            mu.reg_write(a.UC_ARM_REG_R0, native_rc[0])
            mu.reg_write(a.UC_ARM_REG_PC, mu.reg_read(a.UC_ARM_REG_LR))
    u.hook_add(UC_HOOK_MEM_READ, read, begin=0xf3480000, end=0xf349ffff)
    u.hook_add(UC_HOOK_MEM_WRITE, write, begin=0xf3480000, end=0xf349ffff)
    u.hook_add(UC_HOOK_CODE, native)
    def reset():
        u.mem_write(st, bytes(46000))
        put(bound, st); put(MODE_PLAN, 0x882); put(0x12ba69c, 0x882)
        put(st+20, 3); put(valid, 1); u.mem_write(0x10c4114, b'\x01')
        put(0xf3481b10, 1); put(0xf3481f10, 1)
        put(0xf3481b18, 0x00150dc0); put(0xf3481f18, 0x00140dbc)
        put(0xf34900b0, 1); put(0xf34900b4, 0xabcdef)
        put(0xf34900c0, 5); put(0xf349007c, 0)
        for off,val in ((0x80,0x11111111),(0x98,0x22222222),(0x9c,0x33333333),(0xa0,0x44444444),
                        (0xf4,1),(0xf8,1),(0x4a8,1),(0x4ac,3)):
            put(0xf3490000+off,val)
        put(0xf3481020,0x01a70d3f);put(0xf3481038,7)
        complete.clear(); reads.clear(); writes.clear(); calls.clear()
        native_rc[0] = 0x30208; change_epoch[0] = False
    def call():
        before = len(calls)
        u.reg_write(a.UC_ARM_REG_R0, 0xffffff)
        u.reg_write(a.UC_ARM_REG_SP, stack);u.reg_write(a.UC_ARM_REG_LR, stop|1)
        for r in range(4,12): u.reg_write(getattr(a, f'UC_ARM_REG_R{r}'), 0xabc000+r)
        u.emu_start(0x3ecb87, stop, count=30000)
        assert u.reg_read(a.UC_ARM_REG_PC) == stop
        assert u.reg_read(a.UC_ARM_REG_SP) == stack
        assert calls[before:] == [0xffffff]
        assert u.reg_read(a.UC_ARM_REG_R0) == native_rc[0]
        for r in range(4,12): assert u.reg_read(getattr(a, f'UC_ARM_REG_R{r}')) == 0xabc000+r
    def record(slot=0): return struct.unpack('<32I', u.mem_read(base+slot*128,128))
    cases=[]
    # These must not touch peripherals, even if the receiver's stale active byte is 1.
    for name, mutate in [
        ('no_state',lambda:put(bound,0)), ('stock_mode',lambda:put(MODE_PLAN,0x821)),
        ('controller_not_applied',lambda:put(0x12ba69c,0x821)),
        ('inactive_epoch',lambda:put(st+20,4)), ('catalog_error',lambda:put(k58_error,1)),
        ('catalog_disabled',lambda:put(valid,0)), ('selection_in_progress',lambda:put(st+68,1)),
        ('receiver_inactive',lambda:u.mem_write(0x10c4114,b'\x00')),
        ('nested_writer',lambda:put(lock,1))]:
        reset();mutate();call();assert not reads and not writes,name;cases.append(name)
    reset();call();hd=record()
    assert hd[0]==2 and hd[1]==0x30208 and hd[17]==3
    assert hd[2] & (3<<27) == 3<<27
    assert hd[2] & (3<<25) == 0
    assert hd[3]==hd[4]==0xffffffff
    assert 0xf3481b18 not in reads and 0xf3481f18 not in reads
    assert reads.count(0xf3481b14)==257 and reads.count(0xf3481f14)==257
    assert record(1)==hd
    assert hd[5:9]==(1,0xabcdef,5,0)
    assert hd[9:16]==(0x11111111,0x22222222,0x33333333,0x44444444,0x3111,0x01a70d3f,7)
    assert hd[18:26]==struct.unpack('<8I',u.mem_read(syms['k58_tune'],32))
    reads.clear();writes.clear();call();assert not reads and not writes and record()==hd
    cases+=['both_timeout_no_stale_read','first_error_frozen']
    reset();complete.add(0xf3481b14);call();hd=record()
    assert hd[2]&(1<<25) and hd[2]&(1<<28)
    assert not hd[2]&(1<<26) and hd[3]==0x00150dc0 and hd[4]==0xffffffff
    cases.append('one_channel_timeout')
    reset();complete.update((0xf3481b14,0xf3481f14));native_rc[0]=0;call();first=record()
    assert first[2]& (3<<25)==3<<25 and not first[2]&(3<<27)
    assert first[3:5]==(0x00150dc0,0x00140dbc) and record(1)[0]==0
    native_rc[0]=0x30208;put(0xf34900b4,0x17e);call()
    assert record()==first and record(1)[1]==0x30208 and record(1)[6]==0x17e
    put(st+20,5);call();assert record()[17]==record(1)[17]==5
    cases+=['successful_latches','first_success_preserved','epoch_rearm']
    reset();change_epoch[0]=True;call()
    assert record()[0]==record(1)[0]==0 and get(lock)==0
    cases.append('discard_cross_epoch')
    return {'status':'PASS_OFFLINE_ONLY','cp_sha256':meta['cp_sha256'],'cases':cases}


if __name__=='__main__':
    print(json.dumps(verify_diag(sys.argv[1]),indent=2))
