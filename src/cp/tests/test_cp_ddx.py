"""Mainline Unicorn regression for 0x5002 SplitEE DDX bad-pixel mapping (hs4k_ddx.c).

Exercises the actual linked mainline CP resident image (0x7D9EA6 load hook,
0x7DDA94 calibration table update invalidation, 0x7DA8B2 Pixel Mapping clear
invalidation, lazy one-shot heap allocation + 0x56DED8 L1/L2 cache clean, and
real native 0x7D9472 / 0x6DDA42 replay). Zero device access.
"""
import json
from pathlib import Path
import random
import struct
import sys
import unittest

from unicorn import UC_HOOK_CODE
from unicorn import arm_const as arm

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'tools/firmware/cp'))
sys.path.insert(0, str(ROOT / 'tools/firmware/cp/tests'))
sys.path.insert(0, str(ROOT / 'tools/memdbg'))

from build_cp import build_cp
from test_cp import load_cp_uc
import inject_ddx_5002 as codec

REGS = (arm.UC_ARM_REG_R0, arm.UC_ARM_REG_R1, arm.UC_ARM_REG_R2, arm.UC_ARM_REG_R3)
STOP = 0x0207F000
SP = 0x02060000
DDX_END = 0x3FFEFFE0
FACTORY_OBJ = 0x012762A4
USER_OBJ = 0x01278394
OTHER_OBJ = 0x0127A484
WINDOWS = {1: (0, 0, 2024, 2344), 2: (1368, 0, 2148, 2344)}


def build_oracle(sources):
    out = {}
    for role_key, src in (('table0_factory', sources[0]), ('table1_user', sources[1])):
        pts = codec.decode_ddx(src.table(0))
        sides = {}
        for side, slot_name in ((1, 'left'), (2, 'right')):
            logical = codec.encode_ddx(codec.project(pts, 2, 2, WINDOWS[side]))
            dma = codec.pad_sentinels(logical, 16)
            sides[slot_name] = {
                'logical_bytes': len(logical),
                'dma_bytes': len(dma),
                'data_hex': dma.hex(),
            }
        out[role_key] = sides
    return out


class MainlineDdxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out_dir = ROOT / 'build/dev/cp-hs58k'
        cls.meta = build_cp(cls.out_dir, overwrite=True)
        cls.sources = codec.load_sources()
        cls.plan = build_oracle(cls.sources)

    def setUp(self):
        self.mu, _, _, self.syms = load_cp_uc(self.out_dir)
        self.mu.mem_map(0x01800000, 0x00400000)  # CP BSS (e.g. 0x019C4DB0)
        self.mu.mem_map(0x02100000, 0x00F00000)
        self.mu.reg_write(arm.UC_ARM_REG_C1_C0_2, 0xF00000)
        self.mu.reg_write(arm.UC_ARM_REG_FPEXC, 0x40000000)

        self.heap = 0x02700000
        self.allocs = []
        self.frees = []
        self.cache_cleans = []
        self.loader_calls = []
        self.dma_calls = []
        self.clear_user_calls = []
        self.native_loader = False

        # Bind hs4k_state at 0x02680000 (ddx runtime sits at end: state_bytes - 88)
        self.state_va = 0x02680000
        self.state_bytes = 49256 if self.meta.get('k32_100p') else (47800 if self.meta.get('s35_35k_og') else (46344 if self.meta.get('s35_og') else 44888))
        self.ddx_va = self.state_va + self.state_bytes - 88
        self.mu.mem_write(self.state_va, bytes(self.state_bytes))
        self.put(self.state_va + 56, self.state_bytes)
        self.put(self.syms['k60_stream_bound'], self.state_va)

        # Hook ONLY the stubbed CP addresses so resident C/heapsort runs at full JIT speed
        for addr in (
            0x580498, 0x580538, 0x56DED8, 0x7DC8EE, 0x7D9472,
            0x6DDBDA, 0x551674, 0x6DDCE2, 0x521F90, 0x551EDC,
            0x316390, 0x6DDCFC, 0x7D8A06, 0x6DDAA2, 0x6DDC98, 0x24D4EC,
        ):
            self.mu.hook_add(UC_HOOK_CODE, self.on_code, begin=addr, end=addr)

    def put(self, addr, *vals):
        self.mu.mem_write(addr, struct.pack('<' + 'I' * len(vals), *vals))

    def get(self, addr):
        return struct.unpack('<I', self.mu.mem_read(addr, 4))[0]

    def read(self, addr, n):
        return bytes(self.mu.mem_read(addr, n))

    def ret(self, val=0):
        self.mu.reg_write(arm.UC_ARM_REG_R0, val)
        self.mu.reg_write(arm.UC_ARM_REG_PC, self.mu.reg_read(arm.UC_ARM_REG_LR))

    def on_code(self, uc, pc, _size, _data):
        r0, r1, r2, r3 = (uc.reg_read(r) for r in REGS)
        is_thumb = bool(uc.reg_read(arm.UC_ARM_REG_CPSR) & 0x20)
        sp = uc.reg_read(arm.UC_ARM_REG_SP)
        if pc == 0x580498:  # k60_native_alloc (ARM)
            assert not is_thumb and (sp % 8) == 0, f'alloc mode/sp mismatch: thumb={is_thumb} sp={hex(sp)}'
            p = self.heap
            self.heap = (self.heap + r0 + 7) & ~7
            self.allocs.append((p, r0))
            self.ret(p)
        elif pc == 0x580538:  # k60_native_free (ARM)
            assert not is_thumb and (sp % 8) == 0, f'free mode/sp mismatch: thumb={is_thumb} sp={hex(sp)}'
            self.frees.append(r0)
            self.ret(0)
        elif pc == 0x56DED8:  # native L1+L2 D-cache clean (ARM!)
            assert not is_thumb and (sp % 8) == 0, f'0x56DED8 must be called in ARM mode (8B SP): thumb={is_thumb} sp={hex(sp)}'
            self.cache_cleans.append((r0, r1))
            self.ret(0)
        elif pc == 0x7DC8EE:  # native clear user DDX (Thumb)
            assert is_thumb and (sp % 8) == 0, f'0x7DC8EE mode/sp mismatch: thumb={is_thumb} sp={hex(sp)}'
            self.clear_user_calls.append(self.read_ddx_runtime()['build_state'])
            self.ret(0x33445566)
        elif self.native_loader and pc in (
            0x6DDBDA, 0x551674, 0x6DDCE2, 0x521F90,
            0x551EDC, 0x316390, 0x6DDCFC, 0x7D8A06,
        ):
            self.ret(0)
        elif self.native_loader and pc == 0x6DDAA2:
            self.ret(0x02650000)
        elif self.native_loader and pc == 0x6DDC98:
            self.ret(0)
        elif self.native_loader and pc == 0x24D4EC:
            self.dma_calls.append((r0, r1, r2, r3))
            self.ret(0)
        elif pc == 0x7D9472 and not self.native_loader:
            self.loader_calls.append((
                (r0, r1, r2, r3),
                self.read(r2, 32),
                self.read(r3, 12),
                uc.reg_read(arm.UC_ARM_REG_SP),
            ))
            self.ret(0x89ABCDEF)

    def call(self, fn, args=(), stop=STOP):
        for r, v in zip(REGS, args[:4]):
            self.mu.reg_write(r, v)
        if len(args) > 4:
            self.put(SP, *args[4:])
        self.mu.reg_write(arm.UC_ARM_REG_SP, SP)
        self.mu.reg_write(arm.UC_ARM_REG_LR, stop | 1)
        at = self.syms[fn] if isinstance(fn, str) else fn
        self.mu.emu_start(at | 1, stop, timeout=10_000_000, count=10_000_000)
        self.assertEqual(self.mu.reg_read(arm.UC_ARM_REG_PC), stop)
        self.assertEqual(self.mu.reg_read(arm.UC_ARM_REG_SP), SP)
        return self.mu.reg_read(arm.UC_ARM_REG_R0)

    def read_ddx_runtime(self):
        raw = self.read(self.ddx_va, 88)
        vals = struct.unpack_from('<10I', raw, 0)
        tabs = []
        for s in range(2):
            row = []
            for k in range(2):
                row.append(struct.unpack_from('<3I', raw, 40 + (s * 2 + k) * 12))
            tabs.append(row)
        return {
            'build_state': vals[0], 'inval_epoch': vals[1], 'select_hits': vals[2],
            'last_err': vals[3], 'raw_alloc': vals[4], 'dma_bytes': vals[5],
            'src_flen': vals[6], 'src_ulen': vals[7], 'ready': vals[8],
            'magic': vals[9], 'tables': tabs,
        }

    def install_native_sources(self, factory_bytes=None, user_bytes=None):
        f_data = self.sources[0].table(0) if factory_bytes is None else factory_bytes
        u_data = self.sources[1].table(0) if user_bytes is None else user_bytes
        f_buf, u_buf = 0x02200000, 0x02280000
        self.mu.mem_write(f_buf, f_data)
        self.mu.mem_write(u_buf, u_data)
        for obj, buf, length in ((FACTORY_OBJ, f_buf, len(f_data)), (USER_OBJ, u_buf, len(u_data))):
            self.put(obj + 8, buf)
            self.put(obj + 16, 25, 51)
            self.put(obj + 2424, 0, length)
            self.put(obj + 0x20E8, 0)

    def setup_request(self, side=1, mode=0x5002, flags=None, key=0x12C12C02):
        self.desc, self.win, self.info = 0x02610000, 0x02620000, 0x02630000
        self.mu.mem_write(self.desc, struct.pack('<5I6H', key, 0x01900000, 0x01956C10, 0, 0, *([0] * 6)))
        fl = side if flags is None else flags
        self.mu.mem_write(self.info, struct.pack('<IB', mode, fl))
        x, y, w, h = WINDOWS[side]
        self.mu.mem_write(self.win, struct.pack('<HHii', h, w, y, x))

    def invoke_load_site(self):
        saved = {r: 0xA0000000 + i for i, r in enumerate((
            arm.UC_ARM_REG_R4, arm.UC_ARM_REG_R5, arm.UC_ARM_REG_R7,
            arm.UC_ARM_REG_R8, arm.UC_ARM_REG_R9, arm.UC_ARM_REG_R10, arm.UC_ARM_REG_R11,
        ))}
        for r, v in saved.items():
            self.mu.reg_write(r, v)
        self.mu.reg_write(arm.UC_ARM_REG_R6, self.info)
        rc = self.call(0x7D9EA6, (0x01275F00, 0x02640000, self.desc, self.win), stop=0x7D9EAA)
        for r, v in saved.items():
            self.assertEqual(self.mu.reg_read(r), v)
        self.assertEqual(self.mu.reg_read(arm.UC_ARM_REG_R6), self.info)
        if not self.native_loader:
            self.assertEqual(rc, 0x89ABCDEF)
            self.assertEqual(self.loader_calls[-1][3] % 8, 0)
        return rc

    def project(self, source, side, scratch_words=0x30000, capacity=0x30000):
        src, scratch, dst, meta = 0x02200000, 0x02300000, 0x02400000, 0x02500000
        self.mu.mem_write(src, source)
        self.mu.mem_write(dst, bytes([0xA5]) * (0x30000 + 32))
        self.put(meta, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
        rc = self.call('k60_ddx_project', (src, len(source), side, scratch, scratch_words, dst, capacity, meta))
        res = struct.unpack('<3I', self.read(meta, 12))
        self.assertEqual(self.read(dst + 0x30000, 32), bytes([0xA5]) * 32)
        return rc, res, (self.read(dst, res[2]) if rc == 0 else b'')

    def test_real_four_tables_byte_exact(self):
        for side, slot_name in ((1, 'left'), (2, 'right')):
            for i, key_name in ((0, 'table0_factory'), (1, 'table1_user')):
                exp = self.plan[key_name][slot_name]
                rc, meta, data = self.project(self.sources[i].table(0), side)
                self.assertEqual(rc, 0)
                self.assertEqual(meta[1], exp['logical_bytes'])
                self.assertEqual(meta[2], exp['dma_bytes'])
                self.assertEqual(data.hex(), exp['data_hex'])

    def test_random_projection(self):
        rng = random.Random(5002)
        for _ in range(12):
            pts = {(rng.randrange(7032), rng.randrange(4688)) for _ in range(200)}
            src = codec.encode_ddx(pts)
            for side in (1, 2):
                rc, _, data = self.project(src, side)
                exp = codec.pad_sentinels(codec.encode_ddx(codec.project(pts, 2, 2, WINDOWS[side])), 16)
                self.assertEqual((rc, data), (0, exp))

    def test_invalid_and_empty_tables(self):
        bad_cases = (
            (struct.pack('<II', 1, 1), 1, 100, 100),
            (struct.pack('<II', 0x00006DE1, DDX_END), 1, 100, 100),
            (struct.pack('<II', DDX_END, 1), 1, 100, 100),
            (self.sources[0].table(0), 1, 1, 0x30000),
            (self.sources[0].table(0), 1, 0x30000, 16),
            (b'', 0, 100, 100),
        )
        for args in bad_cases:
            rc, meta, _ = self.project(*args)
            self.assertNotEqual(rc, 0)
            self.assertEqual(meta, (0, 0, 0))
        rc, meta, data = self.project(b'', 1)
        self.assertEqual((rc, meta[1], meta[2], data), (0, 8, 16, struct.pack('<I', DDX_END) * 4))

    def test_lazy_oneshot_build_cache_clean_and_both_sides(self):
        self.install_native_sources()
        # First call (side 1): lazy builds all 4 tables, frees scratch, cleans L1/L2 cache once
        self.setup_request(side=1)
        self.invoke_load_site()
        rt = self.read_ddx_runtime()
        self.assertEqual((rt['build_state'], rt['ready'], rt['magic'], rt['last_err']), (2, 1, 0x44525831, 0))
        self.assertEqual(rt['select_hits'], 1)
        self.assertEqual(rt['dma_bytes'], 13904)
        self.assertEqual(len(self.allocs), 2)          # scratch + permanent DMA buffer
        self.assertEqual(self.frees, [self.allocs[0][0]])  # scratch freed, DMA buffer kept
        self.assertEqual(len(self.cache_cleans), 1)
        self.assertEqual(self.cache_cleans[0][1], 13904)
        # Verify side 1 descriptor and RAM bytes match oracle
        d1 = struct.unpack('<5I6H', self.loader_calls[-1][1])
        self.assertEqual(d1[0], (25 << 20) | (25 << 8) | 2)
        self.assertEqual(d1[3:5], (5304, 1376))
        self.assertEqual(d1[5:], (0x10, 0, 0, 2024, 2344, 54))
        self.assertEqual(self.read(d1[1], 5312).hex(), self.plan['table0_factory']['left']['data_hex'])
        self.assertEqual(self.read(d1[2], 1376).hex(), self.plan['table1_user']['left']['data_hex'])

        # Second call (side 2): reuses built tables with zero extra alloc/cache-clean
        self.setup_request(side=2)
        self.invoke_load_site()
        rt2 = self.read_ddx_runtime()
        self.assertEqual(rt2['select_hits'], 2)
        self.assertEqual(len(self.allocs), 2)
        self.assertEqual(len(self.cache_cleans), 1)
        d2 = struct.unpack('<5I6H', self.loader_calls[-1][1])
        self.assertEqual(d2[0], (26 << 20) | (26 << 8) | 2)
        self.assertEqual(d2[3:5], (5760, 1448))
        self.assertEqual(d2[5:], (0x10, 1368, 0, 2148, 2344, 54))
        self.assertEqual(self.read(d2[1], 5760).hex(), self.plan['table0_factory']['right']['data_hex'])
        self.assertEqual(self.read(d2[2], 1456).hex(), self.plan['table1_user']['right']['data_hex'])

    def test_empty_user_table_succeeds(self):
        self.install_native_sources(user_bytes=b'')
        self.setup_request(side=1)
        self.invoke_load_site()
        rt = self.read_ddx_runtime()
        self.assertEqual((rt['build_state'], rt['ready'], rt['last_err']), (2, 1, 0))
        d = struct.unpack('<5I6H', self.loader_calls[-1][1])
        self.assertEqual(d[4], 8)
        self.assertEqual(self.read(d[2], 16), struct.pack('<I', DDX_END) * 4)

    def test_guards_flags_and_stock_modes(self):
        self.install_native_sources()
        self.setup_request(side=1)
        self.invoke_load_site()
        self.assertEqual(self.read_ddx_runtime()['build_state'], 2)

        # 4 modes x 256 flags sweep: ONLY 0x5002 + flags in (1, 2) with matching window hit
        for mode in (0x5002, 0x5000, 0x5001, 0x8000):
            for fl in range(256):
                side = 2 if fl == 2 else 1
                self.setup_request(side=side, mode=mode, flags=fl)
                before = self.read(self.desc, 32)
                self.invoke_load_site()
                after = self.read(self.desc, 32)
                if mode == 0x5002 and fl in (1, 2):
                    self.assertNotEqual(after, before)
                else:
                    self.assertEqual(after, before)

        # Disabled key (0xFFFF), partial hit, wrong window, bad object status, occupied index -> bypass
        for mut in ('disabled', 'partial', 'win', 'status', 'occupied', 'unbound'):
            self.install_native_sources()
            self.put(self.syms['k60_stream_bound'], self.state_va)
            self.setup_request(side=1)
            if mut == 'disabled':
                self.put(self.desc, 0xFFFF)
            elif mut == 'partial':
                self.put(self.desc, 0x12C00B02)
            elif mut == 'win':
                self.mu.mem_write(self.win, struct.pack('<HHii', 2344, 1758, 0, 0))
            elif mut == 'status':
                self.put(FACTORY_OBJ + 0x20E8, 2)
            elif mut == 'occupied':
                self.put(FACTORY_OBJ + 16, 27)
            elif mut == 'unbound':
                self.put(self.syms['k60_stream_bound'], 0)
            before = self.read(self.desc, 32)
            self.invoke_load_site()
            self.assertEqual(self.read(self.desc, 32), before, mut)

    def test_invalidation_boot_vs_pixel_mapping(self):
        # 1) Pre-build boot call to 0x7DDA94(FACTORY_OBJ, hdr) must NOT lock out first 5002 build
        hdr = 0x02660000
        self.mu.mem_write(hdr, bytes(0x2000))
        self.put(hdr, 1, 1)  # numIndex=1, numImageInfo=1, dir[0].offset=0
        self.put(hdr + 2416, 0, 8)
        self.call(0x7DDA94, (FACTORY_OBJ, hdr))
        rt0 = self.read_ddx_runtime()
        self.assertEqual(rt0['build_state'], 0)
        self.assertEqual(rt0['inval_epoch'], 1)
        self.assertEqual(self.get(FACTORY_OBJ + 16), 1)  # native sub_7DDA94 actually ran!

        # Now install real sources and build READY
        self.install_native_sources()
        self.setup_request(side=1)
        self.invoke_load_site()
        rt1 = self.read_ddx_runtime()
        self.assertEqual((rt1['build_state'], rt1['ready']), (2, 1))
        dma_ptr = rt1['raw_alloc']

        # 2) Unrelated object update at 0x7DDA94 must NOT invalidate factory/user DDX
        self.call(0x7DDA94, (OTHER_OBJ, hdr))
        self.assertEqual(self.read_ddx_runtime()['ready'], 1)

        # 3) Post-build Pixel Mapping update at 0x7DDA94(USER_OBJ, hdr) disables until cold reset
        self.call(0x7DDA94, (USER_OBJ, hdr))
        rt2 = self.read_ddx_runtime()
        self.assertEqual((rt2['build_state'], rt2['ready']), (3, 0))
        self.assertNotIn(dma_ptr, self.frees)  # permanent DMA buffer never freed!

        # Subsequent 0x7D9EA6 bypasses cleanly
        self.install_native_sources()
        self.setup_request(side=1)
        before = self.read(self.desc, 32)
        self.invoke_load_site()
        self.assertEqual(self.read(self.desc, 32), before)

    def test_clear_user_0x7da8b2_invalidates(self):
        self.install_native_sources()
        self.setup_request(side=1)
        self.invoke_load_site()
        self.assertEqual(self.read_ddx_runtime()['ready'], 1)
        rc = self.call(0x7DA8B2, (), stop=0x7DA8B6)
        self.assertEqual(rc, 0x33445566)
        self.assertEqual(self.clear_user_calls, [3])  # invalidated BEFORE native 0x7DC8EE ran!
        self.assertEqual(self.read_ddx_runtime()['ready'], 0)

    def test_native_loader_0x7d9472_direct_dma_and_cache(self):
        self.install_native_sources()
        self.native_loader = True
        cache = 0x01275F00
        self.mu.mem_write(cache, bytes(48))
        self.put(cache, 0xFFFF)
        self.put(cache + 40, 1, 0x1234)
        self.put(0x02640000 + 4, 0xF3510000)

        # First call (side 1): substitutes private tables and hits 0x24D4EC direct DMA once
        self.setup_request(side=1)
        self.invoke_load_site()
        self.assertEqual(len(self.dma_calls), 1)
        self.assertEqual(self.get(cache), (25 << 20) | (25 << 8) | 2)

        # Second identical call (same key & window): native cache hit, zero extra DMA
        self.setup_request(side=1)
        self.invoke_load_site()
        self.assertEqual(len(self.dma_calls), 1)

        # Switching to side 2 (different key & window): triggers fresh DMA for right side
        self.setup_request(side=2)
        self.invoke_load_site()
        self.assertEqual(len(self.dma_calls), 2)
        self.assertEqual(self.get(cache), (26 << 20) | (26 << 8) | 2)

    def test_ddx_find_index_0x319bd8_custom_and_stock(self):
        logged = []
        tbl_obj = 0x02650000
        self.mu.mem_write(tbl_obj, bytes(0x2100))
        self.put(tbl_obj + 0x20E8, 1)  # initialized state != 2
        self.put(tbl_obj + 0x14, 4)    # 4 native entries in defdet.bin index table
        # Entry 0: stock SplitEE 0x0880 side=2 -> table_index = 7
        # Entries 1..3: stock single-EE 0x5002 (FHD/S&Q 100p/120p) with r2=0x00, 0x08, 0x10 -> 11, 12, 13
        self.mu.mem_write(tbl_obj + 0x18 + 0 * 8, struct.pack('<IBBH', 0x0880, 0x02, 0, 7))
        self.mu.mem_write(tbl_obj + 0x18 + 1 * 8, struct.pack('<IBBH', 0x5002, 0x00, 0, 11))
        self.mu.mem_write(tbl_obj + 0x18 + 2 * 8, struct.pack('<IBBH', 0x5002, 0x08, 0, 12))
        self.mu.mem_write(tbl_obj + 0x18 + 3 * 8, struct.pack('<IBBH', 0x5002, 0x10, 0, 13))

        def on_log(uc, _pc, _sz, _ud):
            logged.append((uc.reg_read(arm.UC_ARM_REG_R0), uc.reg_read(arm.UC_ARM_REG_R1)))
            uc.reg_write(arm.UC_ARM_REG_R0, 0)
            uc.reg_write(arm.UC_ARM_REG_PC, uc.reg_read(arm.UC_ARM_REG_LR))

        h = self.mu.hook_add(UC_HOOK_CODE, on_log, begin=0xA32386, end=0xA32386)
        try:
            # 1) Custom SplitEE modes (r2 == 1 or r2 == 2) return 0x12C directly at 0x319BD8
            for mode in (0x5002, 0x5220, 0x0882, 0x0822, 0x0823):
                for side in (1, 2):
                    logged.clear()
                    rc = self.call(0x319BD8, (tbl_obj, mode, side))
                    self.assertEqual(rc, 0x12C, f'expected 0x12C for ({mode:#x}, {side}), got {rc:#x}')
                    self.assertEqual(logged, [], f'expected no log for custom ({mode:#x}, {side})')

            # 1b) A-1: Stock single-EE 0x5002 (r2=0x00, 0x08, 0x10) MUST fall through to native scan!
            for r2_flag, exp_idx in ((0x00, 11), (0x08, 12), (0x10, 13)):
                logged.clear()
                rc = self.call(0x319BD8, (tbl_obj, 0x5002, r2_flag))
                self.assertEqual(rc, exp_idx, f'stock 0x5002 r2={r2_flag:#x} must return native idx {exp_idx}, got {rc:#x}')
                self.assertEqual(logged, [])

            # 2) Stock mode hit runs native scan and returns exact table_index=7 with no log
            logged.clear()
            self.assertEqual(self.call(0x319BD8, (tbl_obj, 0x0880, 0x02)), 7)
            self.assertEqual(logged, [])

            # 3) Stock mode miss runs native scan, returns 0x12C, and preserves native 0xA32386 log
            logged.clear()
            self.assertEqual(self.call(0x319BD8, (tbl_obj, 0x0AE0, 0x02)), 0x12C)
            self.assertEqual(logged, [(0x319C64, 0x0AE0)])
        finally:
            self.mu.hook_del(h)

    def test_5220_splitee_2x2_dynamic_window_and_invalidation(self):
        self.install_native_sources()
        f_pts = codec.decode_ddx(self.sources[0].table(0))
        u_pts = codec.decode_ddx(self.sources[1].table(0))
        wins_5220 = {1: (152, 268, 1760, 1792), 2: (1600, 268, 1752, 1792)}
        ddx58k_va = self.ddx_va - 400

        for side, exp_idx in ((1, 33), (2, 34)):
            x0, y0, ww, hh = wins_5220[side]
            self.setup_request(side=side, mode=0x5220)
            self.mu.mem_write(self.win, struct.pack('<HHii', hh, ww, y0, x0))
            allocs_before = len(self.allocs)
            cleans_before = len(self.cache_cleans)
            self.invoke_load_site()
            self.assertEqual(len(self.allocs), allocs_before + 2)   # scratch + permanent DMA
            self.assertEqual(len(self.cache_cleans), cleans_before + 1)
            d = struct.unpack('<5I6H', self.loader_calls[-1][1])
            self.assertEqual(d[0], (exp_idx << 20) | (exp_idx << 8) | 2)
            self.assertEqual(d[5:], (0x10, x0, y0, ww, hh, 54))
            for k, pts in enumerate((f_pts, u_pts)):
                logical = codec.encode_ddx(codec.project(pts, 2, 2, wins_5220[side]))
                dma = codec.pad_sentinels(logical, 16)
                self.assertEqual(d[3 + k], len(logical))
                self.assertEqual(self.read(d[1 + k], len(dma)), dma)

            # Second identical call reuses cached tables with zero extra alloc/cache-clean
            self.setup_request(side=side, mode=0x5220)
            self.mu.mem_write(self.win, struct.pack('<HHii', hh, ww, y0, x0))
            self.invoke_load_site()
            self.assertEqual(len(self.allocs), allocs_before + 2)
            self.assertEqual(len(self.cache_cleans), cleans_before + 1)

        self.assertEqual(self.get(ddx58k_va + 4), 4)  # select_hits
        self.assertEqual(self.get(ddx58k_va + 8), 0)  # last_err
        for slot in (6, 7):
            self.assertEqual(self.get(ddx58k_va + 16 + slot * 48), 2)  # READY

        # P1-8: Dynamic window change on 0x5220 side 1 MUST rebuild table and defer freeing
        # old_alloc until AFTER 0x7D9473 finishes (never premature UAF, never permanent 192 KB leak).
        old_alloc_s1 = self.get(ddx58k_va + 16 + 6 * 48 + 4)
        new_win_s1 = (160, 260, 1752, 1800)
        self.setup_request(side=1, mode=0x5220)
        self.mu.mem_write(self.win, struct.pack('<HHii', new_win_s1[3], new_win_s1[2], new_win_s1[1], new_win_s1[0]))
        self.invoke_load_site()
        new_alloc_s1 = self.get(ddx58k_va + 16 + 6 * 48 + 4)
        self.assertNotEqual(new_alloc_s1, old_alloc_s1)
        self.assertEqual(self.get(ddx58k_va + 16 + 6 * 48), 2)  # READY with new window
        d_new = struct.unpack('<5I6H', self.loader_calls[-1][1])
        self.assertEqual(d_new[5:], (0x10, new_win_s1[0], new_win_s1[1], new_win_s1[2], new_win_s1[3], 54))
        # Old buffer is held in retired_alloc across the first 0x7D9473 return, not prematurely freed
        self.assertNotIn(old_alloc_s1, self.frees)
        self.assertEqual(self.get(ddx58k_va + 12), old_alloc_s1)
        # On the next 0x7D9473 cycle, retired old_alloc_s1 is cleanly freed with zero leak
        self.setup_request(side=1, mode=0x5220)
        self.mu.mem_write(self.win, struct.pack('<HHii', new_win_s1[3], new_win_s1[2], new_win_s1[1], new_win_s1[0]))
        self.invoke_load_site()
        self.assertIn(old_alloc_s1, self.frees)
        self.assertEqual(self.get(ddx58k_va + 12), 0)

        # Out-of-bounds or unaligned windows must bypass cleanly
        for bad_win in ((152, 268, 3400, 1792), (152, 600, 1760, 1800), (154, 268, 1760, 1792)):
            self.setup_request(side=1, mode=0x5220)
            self.mu.mem_write(self.win, struct.pack('<HHii', bad_win[3], bad_win[2], bad_win[1], bad_win[0]))
            before = self.read(self.desc, 32)
            self.invoke_load_site()
            self.assertEqual(self.read(self.desc, 32), before)

        # Pixel Mapping clear invalidates 0x5220 slots 6 & 7 without freeing permanent DMA
        dma_ptrs = [self.get(ddx58k_va + 16 + slot * 48 + 4) for slot in (6, 7)]
        self.call(0x7DA8B2, (), stop=0x7DA8B6)
        for slot, ptr in zip((6, 7), dma_ptrs):
            self.assertEqual(self.get(ddx58k_va + 16 + slot * 48), 3)  # DISABLED
            self.assertNotIn(ptr, self.frees)


if __name__ == '__main__':
    unittest.main(verbosity=2)
