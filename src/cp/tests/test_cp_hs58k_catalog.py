"""Execute the private catalog module and original CP arithmetic, never MMIO.

The separate installed-image regression checks publication and dispatch. This
test exhaustively compares stock catalog requests and register staging bytes.
"""
from pathlib import Path
import json
import struct
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT/'build/test-deps/unicorn-2.1.3'))
sys.path.insert(0, str(ROOT/'tools/firmware/cp/hs58k'))
sys.path.insert(0, str(ROOT/'tools/reverse/video5002'))
from hs58k50_geometry import checked_source, recipe, Geometry
from execute_cp_catalog_request import EXPECTED_CATALOG
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_MEM_WRITE
from unicorn import arm_const as arm

BASE, CODE, OUT, STOCK, STACK = 0x108000, 0x21000000, 0x22000000, 0x22010000, 0x23010000


def compile_module():
    out = ROOT/'build/tests/hs58k-catalog'
    out.mkdir(parents=True, exist_ok=True)
    ld = out/'module.ld'
    ld.write_text('SECTIONS { .text 0x21000000 : { *(.text*) *(.rodata*) } '
                  '/DISCARD/ : { *(.ARM.attributes) *(.comment*) } }\n', encoding='ascii')
    linux = lambda p: '/mnt/'+p.drive[0].lower()+p.as_posix()[2:]
    elf = out/'module.elf'
    cmd = ['wsl', '-d', 'Ubuntu-26.04', '--', 'arm-none-eabi-gcc', '-Os',
           '-mcpu=cortex-a9', '-mthumb', '-mfloat-abi=soft', '-mgeneral-regs-only',
           '-ffreestanding', '-fno-builtin', '-fno-stack-protector', '-nostdlib',
           '-Wall', '-Wextra', '-Werror', '-Wl,--build-id=none', '-T', linux(ld),
           linux(ROOT/'tools/firmware/cp/hs58k/cp_hs58k_catalog.c'), '-o', linux(elf)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stdout+done.stderr)
    # Minimal ELF32 build-output reader; no extra Python dependency.
    blob = elf.read_bytes()
    assert blob[:6] == b'\x7fELF\x01\x01'
    shoff = struct.unpack_from('<I', blob, 32)[0]
    size, count, names = struct.unpack_from('<3H', blob, 46)
    sections = [struct.unpack_from('<10I', blob, shoff+i*size) for i in range(count)]
    def data(s): return blob[s[4]:s[4]+s[5]]
    def name(strings, n): return strings[n:strings.index(0, n)].decode()
    names = data(sections[names])
    text = next(s for s in sections if name(names, s[0]) == '.text')
    sym = next(s for s in sections if s[1] == 2)
    strings = data(sections[sym[6]])
    symbols = {}
    for off in range(sym[4], sym[4]+sym[5], sym[9]):
        n, value = struct.unpack_from('<II', blob, off)
        symbols[name(strings, n)] = value
    return data(text), symbols


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = checked_source()
        cls.code, cls.syms = compile_module()

    def setUp(self):
        self.uc = u = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        u.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
        u.mem_map(BASE, (len(self.raw)+4095)&~4095)
        u.mem_write(BASE, self.raw)
        for p, n in ((CODE, 0x10000), (OUT, 0x20000), (STACK-0x10000, 0x11000),
                     (0x1fd1000, 0x4000), (0x1484000, 4096)):
            u.mem_map(p, n)
        u.mem_write(CODE, self.code)
        self.cache = bytes((i*17+9)&255 for i in range(30*348))
        u.mem_write(0x1fd1224, self.cache)
        u.mem_write(STOCK, struct.pack('<18I', *EXPECTED_CATALOG))
        u.reg_write(arm.UC_ARM_REG_C1_C0_2, 0xf00000)
        u.reg_write(arm.UC_ARM_REG_FPEXC, 0x40000000)
        u.reg_write(arm.UC_ARM_REG_FPSCR, 0)

    def call(self, address, *args):
        u = self.uc
        u.mem_write(STACK-4096, bytes(8192))
        for i, v in enumerate(args[:4]):
            u.reg_write(getattr(arm, f'UC_ARM_REG_R{i}'), v)
        for i, v in enumerate(args[4:]):
            u.mem_write(STACK+i*4, struct.pack('<I', v))
        u.reg_write(arm.UC_ARM_REG_SP, STACK)
        u.reg_write(arm.UC_ARM_REG_LR, BASE|1)
        u.emu_start(address|1, BASE, count=1000000)
        self.assertEqual(u.reg_read(arm.UC_ARM_REG_PC), BASE)
        self.assertEqual(u.reg_read(arm.UC_ARM_REG_SP), STACK)
        return u.reg_read(arm.UC_ARM_REG_R0)

    def request(self, catalog, index, bank, fill):
        u = self.uc
        view = struct.unpack('<18I', u.mem_read(catalog, 72))
        output = STOCK+0x1000
        u.mem_write(output-16, bytes([fill])*(348+32))
        self.call(0x348ea4, catalog, 0, view[11+bank]+24*index, index, output, 0)
        self.assertEqual(bytes(u.mem_read(output-16, 16)), bytes([fill])*16)
        self.assertEqual(bytes(u.mem_read(output+348, 16)), bytes([fill])*16)
        return bytes(u.mem_read(output, 348))

    def test_private_catalog_preserves_all_stock_requests(self):
        u = self.uc
        self.assertEqual(self.call(self.syms['k58_catalog_build'], OUT, STOCK, 0), 0)
        view = struct.unpack('<18I', u.mem_read(OUT, 72))
        self.assertEqual(view[1], 34)
        keys = struct.unpack('<34I', u.mem_read(view[2], 136))
        self.assertEqual(keys[30], 0x882)
        self.assertEqual(keys[31], 0x822)
        self.assertEqual(keys[32], 0x823)
        self.assertEqual(keys[33], 0x5220)
        self.assertEqual(bytes(u.mem_read(view[4], 30*348)), self.cache)
        for index in range(30):
            for bank in (0, 1):
                for fill in (0, 165):
                    self.assertEqual(self.request(OUT, index, bank, fill),
                                     self.request(STOCK, index, bank, fill), (index, bank, fill))
        for fill in (0, 165):
            request = self.request(OUT, 30, 1, fill)
            self.assertEqual(struct.unpack_from('<I', request, 0x00)[0], 0)
            self.assertEqual(struct.unpack_from('<I', request, 0x20)[0], 0x882)
            self.assertEqual(struct.unpack_from('<H', request, 0x50)[0], 5760)
            self.assertEqual(struct.unpack_from('<H', request, 0x62)[0], 3240)
            self.assertEqual(struct.unpack_from('<H', request, 0x88)[0], 81)
            self.assertEqual(struct.unpack_from('<H', request, 0x10)[0], 2)
            self.assertEqual(struct.unpack_from('<2H', request, 0xf0), (0, 702))
            self.assertEqual(struct.unpack_from('<2H', request, 0x154), (1, 8*48+19))
            self.assertLessEqual(abs(struct.unpack_from('<I', request, 0xcc)[0] - (40000 << 8)), 512)
            self.assertEqual(request[0x24:0x3c], struct.pack('<6I', 466, 3090, 0, 466, 3090, 0))
            # The verified 2V/cnq=0 tune requests about 40 ms; check readout fits it.
            start_256, active_256 = struct.unpack_from('<2H', request, 0xe6)
            self.assertLess(start_256 + active_256, 10240)
        # Verify built 624-byte ZafSgcTable inside struct k58_catalog (K58_COUNT=34)
        zaf_off = 18*4 + 34*4 + 34*348 + 34*272
        self.assertEqual(struct.unpack('<I', u.mem_read(OUT + zaf_off, 4))[0], 1)
        zaf = struct.unpack('<156I', u.mem_read(OUT + zaf_off + 16, 624))
        self.assertEqual(zaf[0x004//4], 0x0dc8 | (85 << 16))
        self.assertEqual(zaf[0x034//4], 8 | (0x0dc0 << 16))
        self.assertEqual(zaf[0x038//4], 81 | (2 << 16))
        self.assertEqual(zaf[0x03c//4], 8 | (0x0dbc << 16))
        self.assertEqual(zaf[0x040//4], 81)
        self.assertEqual(zaf[0x0b4//4], 3240 + 81 + 102)
        self.assertEqual(zaf[0x13c//4], (466 * 11) // 2)
        # Verify row 31 (0x0822 S35 3:2 5024x3350, 1.395x) request & ZafSgcTable + IPL0_2
        for fill in (0, 165):
            req822 = self.request(OUT, 31, 1, fill)
            self.assertEqual(struct.unpack_from('<I', req822, 0x00)[0], 2)
            self.assertEqual(struct.unpack_from('<I', req822, 0x20)[0], 0x822)
            self.assertEqual(struct.unpack_from('<H', req822, 0x4c)[0], 12)
            self.assertEqual(struct.unpack_from('<H', req822, 0x50)[0], 5024)
            self.assertEqual(struct.unpack_from('<H', req822, 0x54)[0], 12)
            self.assertEqual(struct.unpack_from('<H', req822, 0x62)[0], 3350)
            self.assertEqual(struct.unpack_from('<H', req822, 0x88)[0], 69)
            self.assertEqual(struct.unpack_from('<2H', req822, 0xf0), (992, 660))
            self.assertEqual(struct.unpack_from('<2H', req822, 0x154), (989, 14*48+19))
        zaf822_off = zaf_off + 4 + 624 + 12
        zaf822 = struct.unpack('<156I', u.mem_read(OUT + zaf822_off, 624))
        self.assertEqual(zaf822[0x004//4], 0x09e8 | (73 << 16))
        self.assertEqual(zaf822[0x034//4], 14 | (0x09e0 << 16))
        self.assertEqual(zaf822[0x038//4], 69 | (496 << 16))
        self.assertEqual(zaf822[0x0b4//4], 3350 + 69 + 102)
        self.assertEqual(zaf822[0x13c//4], (356 * 11) // 2)
        ipl0_822 = struct.unpack('<28I', u.mem_read(OUT + zaf822_off + 624, 112))
        self.assertEqual(ipl0_822[0], 0x02940101)
        # Verify row 32 (0x0823 S35 3.5K 3:2 4672x3114, 1.50x, NTSC & PAL) + ZafSgcTable + IPL0_2
        for bank in (0, 1):
            for fill in (0, 165):
                req823 = self.request(OUT, 32, bank, fill)
                self.assertEqual(struct.unpack_from('<I', req823, 0x00)[0], 2)
                self.assertEqual(struct.unpack_from('<I', req823, 0x20)[0], 0x823)
                self.assertEqual(struct.unpack_from('<H', req823, 0x4c)[0], 188)
                self.assertEqual(struct.unpack_from('<H', req823, 0x50)[0], 4672)
                self.assertEqual(struct.unpack_from('<H', req823, 0x54)[0], 188)
                self.assertEqual(struct.unpack_from('<H', req823, 0x62)[0], 3114)
                self.assertEqual(struct.unpack_from('<H', req823, 0x88)[0], 65)
                self.assertEqual(struct.unpack_from('<2H', req823, 0xf0), (1168, 778))
                self.assertEqual(struct.unpack_from('<2H', req823, 0x154), (989, 16*48+19))
        zaf823_off = zaf822_off + 624 + 112
        zaf823 = struct.unpack('<156I', u.mem_read(OUT + zaf823_off, 624))
        self.assertEqual(zaf823[0x004//4], 0x09e8 | (69 << 16))
        self.assertEqual(zaf823[0x034//4], 16 | (0x09e0 << 16))
        self.assertEqual(zaf823[0x038//4], 65 | (496 << 16))
        self.assertEqual(zaf823[0x0b4//4], 3114 + 65 + 102)
        self.assertEqual(zaf823[0x13c//4], (356 * 11) // 2)
        ipl0_823 = struct.unpack('<28I', u.mem_read(OUT + zaf823_off + 624, 112))
        self.assertEqual(ipl0_823[0], 0x030a0101)
        # Verify row 33 (0x5220 3200x1792 2x2 100p, H=360/V=2000/cnq=0, Z=75/E=11) + ZafSgcTable + IPL0_2
        for fill in (0, 165):
            req5220 = self.request(OUT, 33, 1, fill)
            self.assertEqual(struct.unpack_from('<I', req5220, 0x00)[0], 0)
            self.assertEqual(struct.unpack_from('<I', req5220, 0x20)[0], 0x5220)
            self.assertEqual(struct.unpack_from('<H', req5220, 0x4c)[0], 158)
            self.assertEqual(struct.unpack_from('<H', req5220, 0x50)[0], 3200)
            self.assertEqual(struct.unpack_from('<H', req5220, 0x54)[0], 158)
            self.assertEqual(struct.unpack_from('<H', req5220, 0x62)[0], 1792)
            self.assertEqual(struct.unpack_from('<H', req5220, 0x88)[0], 75)
            self.assertEqual(struct.unpack_from('<2H', req5220, 0xf0), (152, 268))
            self.assertEqual(req5220[0x24:0x3c], struct.pack('<6I', 360, 2000, 0, 360, 2000, 0))
            self.assertEqual(struct.unpack_from('<H', req5220, 0xe4)[0], 2560)
        zaf5220_off = zaf823_off + 624 + 112
        zaf5220 = struct.unpack('<156I', u.mem_read(OUT + zaf5220_off, 624))
        self.assertEqual(zaf5220[0x004//4], 0x0dc8 | (79 << 16))
        self.assertEqual(zaf5220[0x034//4], 11 | (0x0dc0 << 16))
        self.assertEqual(zaf5220[0x038//4], 75 | (2 << 16))
        self.assertEqual(zaf5220[0x0b4//4], 1792 + 75 + 102)
        self.assertEqual(zaf5220[0x13c//4], (360 * 11) // 2)
        ipl0_5220 = struct.unpack('<28I', u.mem_read(OUT + zaf5220_off + 624, 112))
        self.assertEqual(ipl0_5220[0], 0x010c0101)
        self.assertEqual(bytes(u.mem_read(BASE, len(self.raw))), self.raw)
        self.assertEqual(bytes(u.mem_read(0x1fd1224, 30*348)), self.cache)

    def test_reject_before_touching_output(self):
        for left in (1, 1252, 0xffffffff):
            self.uc.mem_write(OUT, b'unchanged')
            self.assertNotEqual(self.call(self.syms['k58_catalog_build'], OUT, STOCK, left), 0)
            self.assertEqual(bytes(self.uc.mem_read(OUT, 9)), b'unchanged')
        self.uc.mem_write(STOCK+4, struct.pack('<I', 31))
        self.assertNotEqual(self.call(self.syms['k58_catalog_build'], OUT, STOCK, 0), 0)

    def test_pal_catalog_selector_and_fixed_new_mode_period(self):
        u=self.uc
        u.mem_write(STOCK+12,struct.pack('<I',1))
        self.assertEqual(self.call(self.syms['k58_catalog_build'],OUT,STOCK,0),0)
        self.assertEqual(struct.unpack('<I',u.mem_read(OUT+12,4))[0],1)
        self.assertEqual(self.request(OUT,30,0,0),self.request(OUT,30,1,0))

    def test_stage_is_private_and_stock_switch_restores_bytes(self):
        u = self.uc
        rows = []
        for i in range(129):
            at = 0xfb33ec+24*i-BASE
            dst = struct.unpack_from('<I', self.raw, at)[0]
            addr = struct.unpack_from('<H', self.raw, dst-2-BASE)[0]
            rows.append((dst, addr, self.raw[at+4:at+24]))
        changed = {1:0x03, 4:1, 5:5, 6:0x0f, 7:3, 8:0x5e, 9:6, 14:8, 16:41, 25:51}
        writes = set()
        u.hook_add(UC_HOOK_MEM_WRITE, lambda u,a,p,n,v,d: writes.add(p)
                   if not STACK-4096 <= p < STACK+4096 else None)
        self.assertEqual(self.call(self.syms['k58_stage_bytes'], 0, 30), 0)
        self.assertEqual(writes, {r[0] for r in rows})
        for dst, addr, values in rows:
            self.assertEqual(u.mem_read(dst, 1)[0], changed.get(addr, values[14]))
        writes.clear()
        changed822 = {6:0xe5, 7:2, 8:0x95, 9:6, 14:0x0e, 16:0x23, 25:0x2d}
        self.assertEqual(self.call(self.syms['k58_stage_bytes'], 0, 31), 0)
        self.assertEqual(writes, {r[0] for r in rows})
        for dst, addr, values in rows:
            self.assertEqual(u.mem_read(dst, 1)[0], changed822.get(addr, values[14]), addr)
        writes.clear()
        changed823 = {6:0x5b, 7:3, 8:0x1f, 9:6, 14:0x10, 16:0x21, 25:0x2b}
        self.assertEqual(self.call(self.syms['k58_stage_bytes'], 0, 32), 0)
        self.assertEqual(writes, {r[0] for r in rows})
        for dst, addr, values in rows:
            self.assertEqual(u.mem_read(dst, 1)[0], changed823.get(addr, values[14]), addr)
        writes.clear()
        changed5220 = {1:0x08, 4:1, 5:5, 6:0x63, 7:2, 8:0x93, 9:3, 14:0x0b, 16:0x26, 25:0x30}
        self.assertEqual(self.call(self.syms['k58_stage_bytes'], 0, 33), 0)
        self.assertEqual(writes, {r[0] for r in rows})
        for dst, addr, values in rows:
            self.assertEqual(u.mem_read(dst, 1)[0], changed5220.get(addr, values[2]), addr)
        writes.clear()
        self.assertEqual(self.call(self.syms['k58_stage_bytes'], 0, 34), 1)
        self.assertFalse(writes)
        for index in range(30):
            self.call(self.syms['k58_stage_bytes'], 0, index)
            col = struct.unpack_from('<I', self.raw, 0xfb401c-BASE+4*index)[0]
            for dst, addr, values in rows:
                self.assertEqual(u.mem_read(dst, 1)[0], values[col], (index, addr))

    def test_runtime_k58_tune_override(self):
        u = self.uc
        tune_va = self.syms['k58_tune']
        u.mem_write(tune_va, struct.pack('<8I', 400, 3600, 0, 624, 1, 0, 0, 0))
        self.assertEqual(self.call(self.syms['k58_catalog_build'], OUT, STOCK, 624), 0)
        req = self.request(OUT, 30, 1, 0)
        self.assertEqual(struct.unpack_from('<2I', req, 0x24), (400, 3600))
        self.assertEqual(struct.unpack_from('<I', req, 0x2c)[0], 0)
        self.assertEqual(struct.unpack_from('<I', req, 0x10)[0], 0x010b0001)
        self.assertEqual(struct.unpack_from('<I', req, 0xac)[0], 7119)
        self.assertEqual(struct.unpack_from('<I', req, 0xcc)[0], 20000 << 8)
        self.assertEqual(struct.unpack_from('<H', req, 0xd8)[0], 2500)
        # Verify flags=8 disables ZAF secondary stream and stages r04=0, r05=1, r0e/10/19=0
        u.mem_write(tune_va, struct.pack('<8I', 428, 3360, 0x00040701, 0, 8, 0, 0, 0))
        self.assertEqual(self.call(self.syms['k58_catalog_build'], OUT, STOCK, 0), 0)
        req_nozaf = self.request(OUT, 30, 1, 0)
        self.assertEqual(struct.unpack_from('<H', req_nozaf, 0x88)[0], 0)
        zaf_off = 18*4 + 33*4 + 33*348 + 33*272
        self.assertEqual(struct.unpack('<I', u.mem_read(OUT + zaf_off, 4))[0], 0)
        self.assertEqual(self.call(self.syms['k58_stage_bytes'], 0, 30), 0)
        for i in range(129):
            at = 0xfb33ec + 24 * i - BASE
            dst = struct.unpack_from('<I', self.raw, at)[0]
            addr = struct.unpack_from('<H', self.raw, dst - 2 - BASE)[0]
            if addr == 4:
                self.assertEqual(u.mem_read(dst, 1)[0], 0)
            elif addr == 5:
                self.assertEqual(u.mem_read(dst, 1)[0], 1)
            elif addr in (14, 16, 25):
                self.assertEqual(u.mem_read(dst, 1)[0], 0)
        # Verify runtime ZAF count override via tune[7] (r10=34, r0E=15 -> 67 lines)
        u.mem_write(tune_va, struct.pack('<8I', 421, 3420, 0x00011301, 600, 1, 783, 1630, 0x000f2203))
        self.assertEqual(self.call(self.syms['k58_catalog_build'], OUT, STOCK, 600), 0)
        req_zaf67 = self.request(OUT, 30, 1, 0)
        self.assertEqual(struct.unpack_from('<H', req_zaf67, 0x88)[0], 67)
        self.assertEqual(struct.unpack_from('<2H', req_zaf67, 0xf0), (600, 702))
        self.assertEqual(struct.unpack_from('<2H', req_zaf67, 0x154), (1, 15*48+19))
        self.assertEqual(struct.unpack('<I', u.mem_read(OUT + zaf_off, 4))[0], 1)
        zaf67 = struct.unpack('<156I', u.mem_read(OUT + zaf_off + 16, 624))
        self.assertEqual(zaf67[0x034//4], 15 | (0x0dc0 << 16))
        self.assertEqual(zaf67[0x038//4], 67 | (2 << 16))
        self.assertEqual(zaf67[0x13c//4], (421 * 11) // 2)
        u.mem_write(tune_va, struct.pack('<8I', 200, 3600, 0, 0, 0, 0, 0, 0))
        u.mem_write(OUT, b'untouched')
        self.assertEqual(self.call(self.syms['k58_catalog_build'], OUT, STOCK, 0), 1)
        self.assertEqual(bytes(u.mem_read(OUT, 9)), b'untouched')


if __name__ == '__main__':
    unittest.main()
