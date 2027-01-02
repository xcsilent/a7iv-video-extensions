"""Focused installed Zero-8K Extended Format test: static ELF guards + Unicorn + native QEMU.

Verifies official 6.02 baseline integrity, all 22 Zero-8K hooks, PIC string/HUD/main-menu-arrow
contracts, format=6 interlock, boot format=5->6 migration & sidecar persistence, and native
std::map + 4-buffer layout + HS4K 24p gate + 6->6 File Format exit under QEMU at two ASLR bases.
"""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from itertools import product

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_INTR
from unicorn import arm64_const as regs

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'tools/firmware/ap'))
from build_ap import EXT_SLOTS, OFFICIAL_APPFW, DEFAULT_OUTPUT, encode_b, encode_bl


def instruction_hooks(raw, offset, base):
    """Check the installed instructions and their LR/register contracts."""
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    mapped = set()
    def write(at, data):
        for page in range(at & ~4095, (at + len(data) + 4095) & ~4095, 4096):
            if page not in mapped:
                cpu.mem_map(page, 4096)
                mapped.add(page)
        cpu.mem_write(at, data)
    for _, va, size, _ in EXT_SLOTS:
        write(base + va, raw[offset(va):offset(va) + size])
    for va in (0x18C4C38, 0x2649B78, 0x18B48AC, 0x1C14748, 0x1C9F054):
        write(base + va, raw[offset(va):offset(va) + 4])
    for va in (0x1714DA0, 0x1716EE0, 0x1C1474C, 0x1C9F058):
        write(base + va, bytes(4))
    write(0x70007000, bytes(4096))
    write(base + 0x8002328, struct.pack('<I', 1))  # still_movie_switch = Movie/S&Q
    write(base + 0x7FE28D8, struct.pack('<I', 1))  # direct_rec = OFF
    write(base + 0x8003548, struct.pack('<I', 1))  # PAL (allows sel=1..7)
    write(base + 0x7FEAF48, struct.pack('<I', 1))  # hs_rate = 50p
    write(base + 0x7FEAF98, struct.pack('<I', 1))  # hd_rate = 50p
    state, native, obj = base + 0x8F60000, base + 0x7FEAED0, base + 0x9001000
    registers = [getattr(regs, f'UC_ARM64_REG_X{i}') for i in range(31)]
    def setup():
        for i, reg in enumerate(registers):
            cpu.reg_write(reg, 0x123400000000 + i * 0x101)
        cpu.reg_write(regs.UC_ARM64_REG_SP, 0x70008000)
    def run(hook, end, linked=True):
        before = [cpu.reg_read(r) for r in registers]
        cpu.emu_start(base + hook, base + end, count=1000)
        assert cpu.reg_read(regs.UC_ARM64_REG_PC) == base + end
        assert cpu.reg_read(regs.UC_ARM64_REG_SP) == 0x70008000
        assert cpu.reg_read(regs.UC_ARM64_REG_X30) == (base + hook + 4 if linked else before[30])
        return before

    # 1. Text IDs (0x0200FFF1..0x0200FFF8 + Main1 2-line 0x0200FFFA..0x02010000)
    texts = {
        0x0200FFF1: b'\xee\x99\xa0Extended Format\0',
        0x0200FFF2: b'XAVC HS 3.5K>4K FF\0',
        0x0200FFF3: b'XAVC HS 3.5K OG\0',
        0x0200FFF4: b'XAVC S 3.5K>HD FF\0',
        0x0200FFF5: b'XAVC HS 5.8K>4K 1.2x\0',
        0x0200FFF6: b'XAVC S 5.8K>HD 1.2x\0',
        0x0200FFF7: b'XAVC HS 4K 3:2 1.39x\0',
        0x0200FFF8: b'XAVC HS 3.2K 1.1x\0',
        0x0200FFFA: b'3.5K>4K\nFF\0',
        0x0200FFFB: b'XAVC HS\n3.5K OG\0',
        0x0200FFFC: b'3.5K>HD\nFF\0',
        0x0200FFFD: b'5.8K>4K\n1.2x\0',
        0x0200FFFE: b'5.8K>HD\n1.2x\0',
        0x0200FFFF: b'5K>4K\nS35 3:2\0',
        0x02010000: b'3.2K\n1.1x\0',
        0x02010001: b'48p\0',
        0x02010002: b'47.95p\0',
    }
    text_cases = 0
    write(base + 0x8003548, struct.pack('<I', 1))  # PAL
    for language, text_id in product((0, 24, 25, 26, 0xFFFFFFFF),
            (0x0200FFF1, 0x0200FFF2, 0x0200FFF3, 0x0200FFF4, 0x0200FFF5, 0x0200FFF6, 0x0200FFF7, 0x0200FFF8,
             0x0200FFFA, 0x0200FFFB, 0x0200FFFC, 0x0200FFFD, 0x0200FFFE, 0x0200FFFF, 0x02010000,
             0x02010001, 0x02010002,
             0x0200871F, 0x0200A4C9, 0x0200FFF0, 0x0200FFF9, 0x02010003, 0, 0xFFFFFFFF)):
        write(base + 0x7FF05A0, struct.pack('<I', language))
        texts[0x0200FFF1] = b'\xee\x99\xa0' + {24: '擴展格式', 25: '扩展格式'}.get(language, 'Extended Format').encode() + b'\0'
        for high in (0, 0xDEADBEEF00000000):
            setup()
            cpu.reg_write(regs.UC_ARM64_REG_X0, obj)
            cpu.reg_write(regs.UC_ARM64_REG_X1, high | text_id)
            before = run(0x18C4C38, 0x1714DA0 if text_id in texts else 0x1716EE0)
            for i, reg in enumerate(registers):
                if i not in (1, 2, 30):
                    assert cpu.reg_read(reg) == before[i], (text_id, i)
            if text_id in texts:
                ptr = cpu.reg_read(regs.UC_ARM64_REG_X1)
                assert any(base + va <= ptr < base + va + size for _, va, size, _ in EXT_SLOTS)
                assert bytes(cpu.mem_read(ptr, len(texts[text_id]))) == texts[text_id]
            else:
                assert cpu.reg_read(regs.UC_ARM64_REG_X1) == before[1]
            text_cases += 1

    # 2. Shooting HUD resolution labels (0x18B48AC):
    #    sel=1/2/4 require movie & format==6; sel=3/5 require movie & format==8
    hud_expected = {
        (6, 1): b'4K FULL\0', (6, 2): b'3.5K OG\0', (8, 3): b'HD 3.5K\0',
        (6, 4): b'4K 5.8K\0', (8, 5): b'HD 5.8K\0', (6, 6): b'4K 3:2 S35\0',
        (6, 7): b'3.2K 100p\0',
    }
    hud_cases = 0
    for exp, fmt, selected in product((0, 7, 12, 15, 16), (5, 6, 7, 8, 9), (0, 1, 2, 3, 4, 5, 6, 7, 8)):
        setup()
        write(base + 0x8002E68, struct.pack('<I', exp))
        write(native, struct.pack('<I', fmt))
        write(state, struct.pack('<4I', 1, 0, selected, selected))
        before = run(0x18B48AC, 0x18B48B0, linked=True)
        for i, reg in enumerate(registers):
            if i not in (3, 4, 30):
                assert cpu.reg_read(reg) == before[i], ('HUD', exp, fmt, selected, i)
        ptr = cpu.reg_read(regs.UC_ARM64_REG_X3)
        if exp in (7, 15) and (fmt, selected) in hud_expected:
            exp_s = hud_expected[(fmt, selected)]
            assert bytes(cpu.mem_read(ptr, len(exp_s))) == exp_s
        else:
            assert ptr == before[21], (exp, fmt, selected, hex(ptr), hex(before[21]))
        hud_cases += 1

    # 2b. P1-9 negative controls for HUD (0x18B48AC): Still dial, Direct Rec, NTSC on sel>=4, rate mismatch;
    #     also assert X2 (ADRP/ADD live across 0x18B48A8..0x18B48B0) and all regs except (3,4,30) untouched!
    for sw, dr, vid_std, hs_r, hd_r, sel, fmt in (
        (0, 1, 1, 1, 1, 1, 6),  # Photo dial
        (1, 0, 1, 1, 1, 2, 6),  # Direct Rec from Photo
        (1, 1, 0, 1, 0, 6, 6),  # NTSC rate mismatch on sel=6
        (1, 1, 0, 0, 0, 7, 6),  # NTSC on sel=7 (3.2K 100p PAL-only; 96p isolated to feat/ntsc-96p)
        (1, 1, 1, 4, 1, 1, 6),  # HS rate=24p != PAL 50p
        (1, 1, 1, 1, 5, 3, 8),  # HD rate=100p != PAL 50p
    ):
        setup()
        write(base + 0x8002328, struct.pack('<I', sw))
        write(base + 0x7FE28D8, struct.pack('<I', dr))
        write(base + 0x8002E68, struct.pack('<I', 7))
        write(base + 0x8003548, struct.pack('<I', vid_std))
        write(base + 0x7FEAF48, struct.pack('<I', hs_r))
        write(base + 0x7FEAF98, struct.pack('<I', hd_r))
        write(native, struct.pack('<I', fmt))
        write(state, struct.pack('<4I', 1, 0, sel, sel))
        before = run(0x18B48AC, 0x18B48B0, linked=True)
        for i, reg in enumerate(registers):
            if i not in (3, 4, 30):
                assert cpu.reg_read(reg) == before[i], ('HUD_P1_9', sw, dr, vid_std, sel, i)
        assert cpu.reg_read(regs.UC_ARM64_REG_X3) == before[21], ('HUD_P1_9_ptr', sw, dr, vid_std, sel)
        hud_cases += 1
    # 2c. Stage 1+2a NTSC positive HUD labels (sel=4..6)
    for sel, fmt, exp_s in ((4, 6, b'5.8K 48p\0'), (5, 8, b'HD 48p\0'), (6, 6, b'4K 3:2 48p\0')):
        setup()
        write(base + 0x8002328, struct.pack('<I', 1))
        write(base + 0x7FE28D8, struct.pack('<I', 1))
        write(base + 0x8002E68, struct.pack('<I', 7))
        write(base + 0x8003548, struct.pack('<I', 0))  # NTSC
        write(base + 0x7FEAF48, struct.pack('<I', 0))
        write(base + 0x7FEAF98, struct.pack('<I', 0))
        write(native, struct.pack('<I', fmt))
        write(state, struct.pack('<4I', 1, 0, sel, sel))
        before = run(0x18B48AC, 0x18B48B0, linked=True)
        for i, reg in enumerate(registers):
            if i not in (3, 4, 30):
                assert cpu.reg_read(reg) == before[i], ('HUD_NTSC58K', sel, i)
        ptr = cpu.reg_read(regs.UC_ARM64_REG_X3)
        assert bytes(cpu.mem_read(ptr, len(exp_s))) == exp_s
        hud_cases += 1
    write(base + 0x8002328, struct.pack('<I', 1))
    write(base + 0x7FE28D8, struct.pack('<I', 1))
    write(base + 0x8003548, struct.pack('<I', 1))
    write(base + 0x7FEAF48, struct.pack('<I', 1))
    write(base + 0x7FEAF98, struct.pack('<I', 1))

    # 3. Main-menu File Format (menu 34) arrow 0x0200871F when Movie mode & ext_active_movie() != 0
    main_val_cases = 0
    for exp, menu_id, selected in product((0, 7, 12, 15, 16), (34, 35, 1567), (0, 1, 2, 3)):
        setup()
        write(base + 0x8002E68, struct.pack('<I', exp))
        write(native, struct.pack('<I', 8 if selected == 3 else 6))
        write(state, struct.pack('<4I', 1, 0, selected, selected))
        cpu.reg_write(regs.UC_ARM64_REG_X0, menu_id)
        if exp in (7, 15) and menu_id == 34 and selected != 0:
            cpu.reg_write(regs.UC_ARM64_REG_X30, base + 0x1C1474C)
            cpu.emu_start(base + 0x1C14748, base + 0x1C1474C, count=500)
            assert cpu.reg_read(regs.UC_ARM64_REG_W0) == 0x0200871F
            assert cpu.reg_read(regs.UC_ARM64_REG_SP) == 0x70008000
        else:
            cpu.emu_start(base + 0x1C14748, base + 0x1C1474C, count=500)
            assert cpu.reg_read(regs.UC_ARM64_REG_SP) == 0x70008000 - 0x20
        main_val_cases += 1
    # 3b. P1-9 negative controls for 0x1C14748 (Main Val) & 0x1C9F054 (Restriction):
    #     Still dial / Direct Rec / wrong rate / wrong format must fall through to native!
    for sw, dr, vid_std, hs_r, sel, fmt in (
        (0, 1, 1, 1, 1, 6),  # Photo dial
        (1, 0, 1, 1, 1, 6),  # Direct Rec
        (1, 1, 1, 4, 1, 6),  # HS rate mismatch
        (1, 1, 0, 1, 6, 6),  # NTSC rate mismatch on sel=6
        (1, 1, 1, 1, 1, 7),  # format mismatch
    ):
        setup()
        write(base + 0x8002328, struct.pack('<I', sw))
        write(base + 0x7FE28D8, struct.pack('<I', dr))
        write(base + 0x8002E68, struct.pack('<I', 7))
        write(base + 0x8003548, struct.pack('<I', vid_std))
        write(base + 0x7FEAF48, struct.pack('<I', hs_r))
        write(native, struct.pack('<I', fmt))
        write(state, struct.pack('<4I', 1, 0, sel, sel))
        cpu.reg_write(regs.UC_ARM64_REG_X0, 34)
        cpu.reg_write(regs.UC_ARM64_REG_X1, 0xCAFEBABE)
        cpu.emu_start(base + 0x1C14748, base + 0x1C1474C, count=500)
        assert cpu.reg_read(regs.UC_ARM64_REG_SP) == 0x70008000 - 0x20
        assert cpu.reg_read(regs.UC_ARM64_REG_X0) == 34 and cpu.reg_read(regs.UC_ARM64_REG_X1) == 0xCAFEBABE
        setup()
        cpu.reg_write(regs.UC_ARM64_REG_X0, 117)
        cpu.emu_start(base + 0x1C9F054, base + 0x1C9F058, count=500)
        assert cpu.reg_read(regs.UC_ARM64_REG_PC) == base + 0x1C9F058
        assert cpu.reg_read(regs.UC_ARM64_REG_SP) == 0x70008000
        main_val_cases += 1
    write(base + 0x8002328, struct.pack('<I', 1))
    write(base + 0x7FE28D8, struct.pack('<I', 1))
    write(base + 0x8003548, struct.pack('<I', 1))
    write(base + 0x7FEAF48, struct.pack('<I', 1))

    # 4. Format interlock (0x2649B78): clears selected/preference whenever prop 1324 writes format != base_fmt(sel)
    interlock_cases = 0
    for prop, destination, value, selected in product(
            (1323, 1324, 1325), (native, native + 4),
            (0, 5, 6, 7, 8, 9, 10), (0, 1, 2, 3, 4, 5)):
        setup()
        original_state = bytearray(b'\xa5' * 4096)
        struct.pack_into('<4I', original_state, 0, 1, 0, selected, selected)
        write(state, bytes(original_state))
        write(obj, struct.pack('<5I', 0, 0, 0, 0, prop))
        write(native, b'\xcc' * 16)
        cpu.reg_write(regs.UC_ARM64_REG_X0, destination)
        cpu.reg_write(regs.UC_ARM64_REG_X19, obj)
        cpu.reg_write(regs.UC_ARM64_REG_X20, 0xFACE00000000 | value)
        before = run(0x2649B78, 0x2649B7C)
        for i, reg in enumerate(registers):
            if i not in (1, 2, 3, 30):
                assert cpu.reg_read(reg) == before[i], (prop, value, i)
        expected_store = bytearray(b'\xcc' * 16)
        struct.pack_into('<I', expected_store, destination - native, value)
        assert bytes(cpu.mem_read(native, 16)) == expected_store
        expected_fmt = 8 if selected in (3, 5) else 6
        if prop == 1324 and destination == native and selected != 0 and value != expected_fmt:
            struct.pack_into('<2I', original_state, 8, 0, 0)
            struct.pack_into('<I', original_state, 0x8DC, 1)  # P1-10: interlock_dirty = 1
        assert bytes(cpu.mem_read(state, 4096)) == original_state, (prop, destination, value, selected)
        interlock_cases += 1

    return dict(base=hex(base), text_cases=text_cases, hud_cases=hud_cases,
                main_val_cases=main_val_cases, interlock_cases=interlock_cases, register_and_stack_contracts='PASS')


def sidecar_hooks(raw, offset, syms, base, wire_va, wire_len):
    """Installed boot/confirm instructions against fault-injected POSIX PLTs."""
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    mapped = set()
    def write(at, data):
        for page in range(at & ~4095, (at + len(data) + 4095) & ~4095, 4096):
            if page not in mapped:
                cpu.mem_map(page, 4096)
                mapped.add(page)
        cpu.mem_write(at, data)
    for _, va, size, _ in EXT_SLOTS:
        write(base + va, raw[offset(va):offset(va) + size])
    write(base + wire_va, raw[wire_va:wire_va + wire_len])
    write(base + 0x317AAF8, raw[offset(0x317AAF8):offset(0x317AAF8) + 8])
    for va in (0x1CD2F40, 0x1B492C4, 0x1B4BF28, 0x2649B78):
        write(base + va, raw[offset(va):offset(va) + 4])
    write(base + 0x5A58C30, bytes(8))
    write(base + 0x7FE28D8, struct.pack('<I', 1))  # direct_rec = OFF (Movie dial)
    write(base + 0x8002328, struct.pack('<I', 1))  # still_movie_switch = Movie/S&Q dial
    write(base + 0x7FEAED0, struct.pack('<I', 6))
    write(base + 0x8002E68, struct.pack('<I', 7))  # Movie exposure mode (M)
    write(base + 0x8003548, struct.pack('<I', 0))
    state, stack, end = base + 0x8F60000, 0x70008000, base + 0x9000000
    write(state, bytes(4096))
    write(stack - 8192, bytes(8192))
    write(end, bytes(4))
    addresses = {
        0x1715170: 'open', 0x1715270: 'read', 0x17163C0: 'write',
        0x17175B0: 'fsync', 0x17173F0: 'close', 0x1714E50: 'rename',
        0x17166A0: 'dlsym',
        0x1C8378C: 'restriction', 0x1C8371C: 'shd_restriction',
        0x1C34968: 'format', 0x1C360E0: 'hs4k_rate', 0x1C361D0: 'shd_rate',
        0x26D43FC: 'request', 0x264E0B4: 'request_rate',
        0x1CCB6BC: 'stage_hs_rate', 0x1CCB5B4: 'stage_hd_rate',
        0x24EF9BC: 'enqueue_fmt', 0x24F1014: 'enqueue_apsc',
        0x256C714: 'notify_prop',
        0x28F18F0: 'cur_menu_ptr',
        0x1718130: 'osal_valloc', 0x17169C0: 'osal_snd', 0x1718450: 'osal_free',
    }
    def sidecar_word(sel, s35=0):
        return (sel & 0xFF) | ((s35 & 0xFF) << 8) | (((sel ^ s35 ^ 0x5A) & 0xFF) << 16) | (0xA7 << 24)
    pcie_gens = []
    for va in addresses:
        write(base + va, bytes(4))
    registers = [getattr(regs, f'UC_ARM64_REG_X{i}') for i in range(31)]
    events = []
    config = {}
    disk = b''
    pending = None

    def selection_state():
        return struct.unpack('<2I', cpu.mem_read(state + 8, 8))

    def string(at):
        out = bytearray()
        while (c := bytes(cpu.mem_read(at + len(out), 1))) != b'\0':
            out.extend(c)
        return bytes(out)

    def fixture(mu, pc, size, _):
        nonlocal disk, pending
        name = addresses.get(pc - base)
        if name is None:
            return
        assert mu.reg_read(regs.UC_ARM64_REG_SP) % 16 == 0
        x = [mu.reg_read(r) for r in registers]
        result = 0
        events.append(name)
        if name == 'open':
            path = string(x[0])
            if not config['load'] and path == b'/log':
                assert x[1] == 0
                result = 18
            else:
                assert path == (b'/log/ext_fmt.bin' if config['load'] else b'/log/ext_fmt.tmp'), path
                assert x[1] == (0 if config['load'] else 0x241)
                if not config['load']:
                    assert x[2] == 0o600
                    assert selection_state() == (config['selection'],) * 2
                result = -1 if config.get('fail') == name else 17
        elif name == 'read':
            assert x[0] == 17 and x[2] == 5
            data = config['data']
            write(x[1], data[:5])
            result = config.get('read_result', min(5, len(data)))
        elif name == 'write':
            assert x[0] == 17 and x[2] == 4
            pending = bytes(mu.mem_read(x[1], 4))
            exp_w = config.get('disk_word', sidecar_word(config['selection']))
            assert pending == struct.pack('<I', exp_w), (pending.hex(), hex(exp_w))
            result = config.get('write_result', 4)
        elif name in ('fsync', 'close'):
            assert x[0] in (17, 18)
            result = -1 if (x[0] == 17 and config.get('fail') == name) else 0
        elif name == 'rename':
            assert string(x[0]) == b'/log/ext_fmt.tmp' and string(x[1]) == b'/log/ext_fmt.bin'
            result = -1 if config.get('fail') == name else 0
            if result == 0:
                disk = pending
        elif name == 'osal_valloc':
            write(x[1], struct.pack('<Q', base + 0x9005000))
            write(base + 0x9005000, bytes(8))
            result = 0
        elif name == 'osal_snd':
            if x[0] == 0x8092090C:
                pcie_gens.append(struct.unpack('<I', mu.mem_read(x[1], 4))[0])
            result = 0
        elif name == 'osal_free':
            result = 0
        elif name == 'dlsym':
            result = 0
        elif name in ('restriction', 'shd_restriction'):
            result = config.get('blocked', 0)
        elif name == 'format':
            result = config['format']
        elif name in ('hs4k_rate', 'shd_rate'):
            result = config.get('rate', 0)
        elif name == 'request':
            assert struct.unpack('<Q', mu.mem_read(x[0], 8))[0] == base + 0x7FC7C20
            exp_fmt = 8 if config['selection'] == 3 else 6
            if config.get('file_format_confirm'):
                assert selection_state() == (0, 0), selection_state()
                assert struct.unpack('<I', mu.mem_read(state, 4))[0] == 1
                config['format'] = x[1]
                write(base + 0x7FEAED0, struct.pack('<I', x[1]))
            elif config.get('reject_rate') and 'request_rate' in events:
                # Rollback to previous format after rate-change rejection
                assert selection_state() == config.get('old_state', (0, 0)), selection_state()
                config['format'] = x[1]
                write(base + 0x7FEAED0, struct.pack('<I', x[1]))
            else:
                # Direct-target switch: target profile is already published before ext_request
                assert selection_state() == (config['selection'],) * 2, (config['selection'], selection_state())
                assert struct.unpack('<I', mu.mem_read(state, 4))[0] == 2
                assert x[1] == exp_fmt, (config['selection'], x[1], exp_fmt)
                if config.get('reject_to_fmt') is not None:
                    config['format'] = config['reject_to_fmt']
                    write(base + 0x7FEAED0, struct.pack('<I', config['reject_to_fmt']))
                elif not config.get('reject'):
                    config['format'] = exp_fmt
                    write(base + 0x7FEAED0, struct.pack('<I', exp_fmt))
        elif name == 'stage_hs_rate' or name == 'stage_hd_rate':
            assert name == ('stage_hd_rate' if config['selection'] == 3 else 'stage_hs_rate')
            if not config.get('allow_rollback_rate'):
                assert selection_state() == (config['selection'],) * 2
        elif name == 'request_rate':
            if not config.get('allow_rollback_rate'):
                assert selection_state() == (config['selection'],) * 2
            if not config.get('reject_rate'):
                config['rate'] = x[1]
        elif name == 'enqueue_fmt':
            assert struct.unpack('<4I', mu.mem_read(x[0], 16)) == (0xF3, 1, 0, 0)
        elif name == 'enqueue_apsc':
            assert struct.unpack('<4I', mu.mem_read(x[0], 16)) == (0x71, 1, 0, 0)
        elif name == 'cur_menu_ptr':
            result = base + 0x7FE6C60
        for i in range(19):
            mu.reg_write(registers[i], 0xBAD00000 + i)
        mu.reg_write(regs.UC_ARM64_REG_X30, 0xBAD00030)
        mu.reg_write(regs.UC_ARM64_REG_X0, result & ((1 << 64) - 1))
        mu.reg_write(regs.UC_ARM64_REG_PC, x[30])

    cpu.hook_add(UC_HOOK_CODE, fixture)
    # Map fake patched libmpr & fast-path AV-CAM page so selection=2 (3.5K OG) succeeds when ready
    FAKE_MPR = 0x30000000
    FAKE_AV_PG = 0x31000000
    write(FAKE_MPR + 0x78, struct.pack('<II', 1, 6))
    write(FAKE_MPR + 0x88, struct.pack('<Q', 0x2FA448))
    write(FAKE_MPR + 0xA0, struct.pack('<Q', 0x164A48))
    write(FAKE_MPR + 0xD2B7C, struct.pack('<I', 0x94085CCF))
    write(FAKE_MPR + 0x45EE80, bytes(12))
    av_plan = json.loads((ROOT / 'tools/firmware/ap/open_gate/av_cam_iso_35k.json').read_text('utf-8'))
    sent_patch = next(p for p in av_plan['patches'] if int(p['va'], 16) == 0x171120)
    write(FAKE_AV_PG + 0x120, bytes.fromhex(sent_patch['new']))
    av_ready = [False]

    def svc_fixture(uc, intno, _):
        nr = uc.reg_read(regs.UC_ARM64_REG_X8)
        if not av_ready[0]:
            uc.reg_write(regs.UC_ARM64_REG_X0, (-2) & ((1 << 64) - 1))
        elif nr == 56:
            uc.reg_write(regs.UC_ARM64_REG_X0, 42)
        elif nr == 222:
            uc.reg_write(regs.UC_ARM64_REG_X0, FAKE_AV_PG)
        else:
            uc.reg_write(regs.UC_ARM64_REG_X0, 0)

    cpu.hook_add(UC_HOOK_INTR, svc_fixture)

    def run(start, stop, arg=0):
        events.clear()
        for i, reg in enumerate(registers):
            cpu.reg_write(reg, 0x12340000 + i * 0x101)
        cpu.reg_write(regs.UC_ARM64_REG_X0, arg)
        cpu.reg_write(regs.UC_ARM64_REG_X30, end)
        cpu.reg_write(regs.UC_ARM64_REG_SP, stack)
        before = [cpu.reg_read(r) for r in registers]
        cpu.emu_start(base + start, stop, count=10000)
        assert cpu.reg_read(regs.UC_ARM64_REG_PC) == stop
        assert cpu.reg_read(regs.UC_ARM64_REG_SP) == stack
        for i in range(19, 30):
            assert cpu.reg_read(registers[i]) == before[i], (hex(start), i)
        return before

    # Boot load + legacy format=5 -> 6 migration check
    loads = 0
    for data, result, fmt_val, expected_sel, expected_pref in [
            (struct.pack('<I', 0), 4, 6, 0, 0),
            (struct.pack('<I', 1), 4, 6, 1, 1),
            (struct.pack('<I', 2), 4, 6, 0, 2),
            (struct.pack('<I', 3), 4, 8, 3, 3),
            (struct.pack('<I', 3), 4, 6, 0, 3),  # safe upgrade from old format=6/pref=3
            (struct.pack('<I', 1), 4, 8, 0, 1),
            (struct.pack('<I', 4), 4, 6, 0, 4),  # 5.8K requires PAL (video_standard=0 here)
            (struct.pack('<I', 5), 4, 8, 0, 5),
            (struct.pack('<I', 6), 4, 6, 0, 6),  # S35 4K OG requires PAL + OG ready
            (struct.pack('<I', 7), 4, 6, 0, 7),  # 3.2K 100p requires PAL + OG ready
            (b'', 0, 6, 0, 0), (b'\x02', 1, 6, 0, 0), (b'\x02\0\0\0x', 5, 6, 0, 0),
            (b'', -1, 6, 0, 0), (struct.pack('<I', 8), 4, 6, 0, 0), (b'\xff' * 4, 4, 6, 0, 0)]:
        config = dict(load=True, data=data, read_result=result)
        write(base + 0x7FEAED0, struct.pack('<I', fmt_val))
        write(state, struct.pack('<4I', 0, 0, 0, 0))
        before = run(0x317AAF8, base + 0x317AAFC)
        assert cpu.reg_read(regs.UC_ARM64_REG_X0) == before[19]
        assert selection_state() == (expected_sel, expected_pref)
        assert events[:3] == ['open', 'read', 'close']
        loads += 1

    # Legacy format=5 migration guard on cold boot (missing sidecar -> migrates 5->6, pref=1)
    config = dict(load=True, fail='open')
    write(base + 0x7FEAED0, struct.pack('<I', 5))
    write(state, struct.pack('<4I', 0, 0, 0, 0))
    run(0x317AAF8, base + 0x317AAFC)
    assert struct.unpack('<I', cpu.mem_read(base + 0x7FEAED0, 4))[0] == 6
    assert selection_state() == (1, 1)

    # Cold boot packed s35_og_val sidecar tests (P2-4):
    # legacy hi==0 (0x00000002/0102/0202) & new checksummed words load cleanly;
    # corrupt s35 >= 3 OR bad high-16-bit magic/xor cleanly rejected!
    for raw_word, exp_pref, exp_s35 in (
        (0x00000002, 2, 0),
        (0x00000102, 2, 1),
        (0x00000202, 2, 2),
        (sidecar_word(2, 1), 2, 1),
        (sidecar_word(7, 2), 7, 2),
        (0xA7000102, 0, 0),  # bad xor byte -> rejected
        (0x55590102, 0, 0),  # bad magic byte -> rejected
        (0x00000302, 0, 0),
        (0x0000FF02, 0, 0),
    ):
        config = dict(load=True, data=struct.pack('<I', raw_word), read_result=4)
        write(base + 0x7FEAED0, struct.pack('<I', 6))
        write(state, struct.pack('<4I', 0, 0, 0, 0))
        run(0x317AAF8, base + 0x317AAFC)
        assert selection_state() == (0, exp_pref), (hex(raw_word), selection_state())
        assert struct.unpack('<I', cpu.mem_read(state + 4, 4))[0] == exp_s35, hex(raw_word)
    # Verify ext_save_sidecar writes checksummed word + best-effort /log dir fsync
    for s35_v in (0, 1, 2):
        expected_word = sidecar_word(2, s35_v)
        config = dict(load=False, selection=2, disk_word=expected_word, format=6, rate=0)
        write(state, struct.pack('<4I', 1, s35_v, 2, 2))
        disk = b'old!'
        run(syms['ext_save_sidecar'], end, 2)
        assert disk == struct.pack('<I', expected_word), (s35_v, disk)
        assert events.count('fsync') == 2, events  # file fsync + /log parent dir fsync
    write(state + 4, struct.pack('<I', 0))

    # Cold boot on Photo dial (still_movie_switch=0): preserves sidecar preference but keeps selected=0!
    config = dict(load=True, data=struct.pack('<I', 1), read_result=4)
    write(base + 0x8002328, struct.pack('<I', 0))
    write(base + 0x7FEAED0, struct.pack('<I', 6))
    write(state, struct.pack('<4I', 0, 0, 0, 0))
    run(0x317AAF8, base + 0x317AAFC)
    assert selection_state() == (0, 1)
    write(base + 0x8002328, struct.pack('<I', 1))

    # Confirm save fault-injection (rows 1..3 = items 5594..5596, plus row 6 = 5599 S35 4K OG, row 7 = 5610 3.2K 100p)
    write(state, struct.pack('<4I', 1, 0, 0, 0))
    for n in range(8):
        row = bytearray(128)
        item_n = 5610 if n == 7 else 5593 + n
        struct.pack_into('<II', row, 0, item_n, item_n)
        struct.pack_into('<I', row, 52, n)
        write(state + 0xD8 + n * 128, bytes(row))
    # Verify selection=2 (3.5K OG) refuses cleanly when AV-CAM is unavailable,
    # whereas selection=3 (XAVC S 3.5K HD, format=8) uses native AV-CAM/libmpr and succeeds
    config = dict(load=False, selection=2, format=7, rate=0)
    av_ready[0] = False
    write(base + 0x5A58C30, bytes(8))
    write(state + 8, struct.pack('<2I', 1, 1))
    run(syms['ext_confirm'], end, 5595)
    assert selection_state() == (1, 1)
    config = dict(load=False, selection=3, format=7, rate=0)
    run(syms['ext_confirm'], end, 5596)
    assert selection_state() == (3, 3) and config['format'] == 8
    # Now enable patched libmpr + AV-CAM fast-path so selections 1..3 succeed
    av_ready[0] = True
    write(base + 0x5A58C30, struct.pack('<Q', FAKE_MPR + 0xF2EA0))
    # A restored preference remains dormant until the actual format input can use both libraries.
    write(base + 0x7FEAED0, struct.pack('<I', 6))
    write(state + 8, struct.pack('<2I', 0, 2))
    req = base + 0x9003000
    write(req, bytes(32))
    av_ready[0] = False
    run(syms['ext_prepare_format_input'], end, req)
    assert selection_state() == (0, 2) and bytes(cpu.mem_read(req, 32)) == bytes(32)
    av_ready[0] = True
    run(syms['ext_prepare_format_input'], end, req)
    assert selection_state() == (2, 2) and struct.unpack_from('<I', cpu.mem_read(req, 32), 24)[0] == 0x4C4C4655
    for sel in (1, 2, 3):
        config = dict(load=False, selection=sel, format=6, rate=4, reject_rate=True)
        write(state + 8, bytes(8))
        disk = b'old!'
        run(syms['ext_confirm'], end, 5593 + sel)
        assert 'request_rate' in events and selection_state() == (0, 0)
        assert config['format'] == 6, (sel, config['format'])  # rolled back from 8 -> 6 on rate rejection
        assert disk == b'old!' and 'enqueue_fmt' not in events
    # Verify same-format/same-rate transitions from stock (6->6 for 1/2, 8->8 for 3)
    # push 0x71 (APS-C=FF) BEFORE direct-target ext_request without duplicate 0xF3.
    for sel_req, base_fmt in ((1, 6), (2, 6), (3, 8)):
        write(state + 8, struct.pack('<2I', 0, 0))
        config = dict(load=False, selection=sel_req, format=base_fmt, rate=0)
        run(syms['ext_confirm'], end, 5593 + sel_req)
        assert selection_state() == (sel_req, sel_req)
        assert 'enqueue_apsc' in events and events.index('enqueue_apsc') < events.index('request'), (sel_req, events)
        assert 'enqueue_fmt' not in events, (sel_req, events)
    # Extended-to-extended same-fmt (1 -> 2) & cross-fmt (2 -> 3): direct-target with zero redundant 0x71/0xF3
    write(state + 8, struct.pack('<2I', 1, 1))
    config = dict(load=False, selection=2, format=6, rate=0)
    run(syms['ext_confirm'], end, 5595)
    assert selection_state() == (2, 2) and 'request' in events
    assert 'enqueue_apsc' not in events and 'enqueue_fmt' not in events, events
    config = dict(load=False, selection=3, format=6, rate=0)
    run(syms['ext_confirm'], end, 5596)
    assert selection_state() == (3, 3) and config['format'] == 8
    assert 'enqueue_apsc' not in events and 'enqueue_fmt' not in events, events
    saves = 0
    for selection, failure in product((1, 2, 3), (None, 'open', 'write', 'fsync', 'close', 'rename')):
        config = dict(load=False, selection=selection, fail=failure, format=7, rate=0)
        if failure == 'write':
            config['write_result'] = 3
        disk = b'old!'
        run(syms['ext_confirm'], end, 5593 + selection)
        assert selection_state() == (selection, selection)
        assert disk == (struct.pack('<I', sidecar_word(selection)) if failure is None else b'old!')
        saves += 1

    # A-2: Dialog sibling BL sites 0x1B492C4 (dlg_rec320) & 0x1B4BF28 (dlg_rec356)
    # switching from sel=2 (3.5K OG) -> stock fmt=6 must cleanly exit extended mode, clear libmpr OG, & save sidecar=0
    svc_ptr = base + 0x9006000
    write(svc_ptr, struct.pack('<Q', base + 0x7FC7C20))
    for dlg_va in (0x1B492C4, 0x1B4BF28):
        write(state, struct.pack('<4I', 1, 0, 2, 2))
        write(FAKE_MPR + 0x45EE80, struct.pack('<I', 1))
        write(base + 0x7FEAED0, struct.pack('<I', 6))
        config = dict(load=False, selection=0, format=6, rate=0,
                      disk_word=sidecar_word(0), file_format_confirm=True)
        disk = b'old!'
        events.clear()
        for i, reg in enumerate(registers):
            cpu.reg_write(reg, 0x12340000 + i * 0x101)
        cpu.reg_write(regs.UC_ARM64_REG_X0, svc_ptr)
        cpu.reg_write(regs.UC_ARM64_REG_X1, 6)
        cpu.reg_write(regs.UC_ARM64_REG_X30, end)
        cpu.reg_write(regs.UC_ARM64_REG_SP, stack)
        cpu.emu_start(base + dlg_va, base + dlg_va + 4, count=10000)
        assert selection_state() == (0, 0), hex(dlg_va)
        assert struct.unpack('<I', cpu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0, hex(dlg_va)
        assert disk == struct.pack('<I', sidecar_word(0)), (hex(dlg_va), disk.hex())
        assert 'enqueue_apsc' in events and 'request' in events and 'enqueue_fmt' in events, (hex(dlg_va), events)

    # P1-10: ext_format_interlock switching sel=2 -> fmt=7 sets interlock_dirty=1 (no I/O inside model lock),
    # then ext_get() flushes libmpr OG=0 + sidecar=0 outside the model lock!
    write(state, struct.pack('<4I', 1, 0, 2, 2))
    write(state + 0x8DC, struct.pack('<I', 0))
    write(FAKE_MPR + 0x45EE80, struct.pack('<I', 1))
    prop_obj = base + 0x9006100
    write(prop_obj, struct.pack('<5I', 0, 0, 0, 0, 1324))
    events.clear()
    cpu.reg_write(regs.UC_ARM64_REG_X0, base + 0x7FEAED0)
    cpu.reg_write(regs.UC_ARM64_REG_X19, prop_obj)
    cpu.reg_write(regs.UC_ARM64_REG_X20, 7)
    cpu.reg_write(regs.UC_ARM64_REG_SP, stack)
    cpu.emu_start(base + 0x2649B78, base + 0x2649B7C, count=1000)
    assert selection_state() == (0, 0)
    assert struct.unpack('<I', cpu.mem_read(state + 0x8DC, 4))[0] == 1
    assert events == []  # zero file I/O inside model lock
    config = dict(load=False, selection=0, format=7, rate=0, disk_word=sidecar_word(0))
    disk = b'old!'
    run(syms['ext_get'], end)
    assert struct.unpack('<I', cpu.mem_read(state + 0x8DC, 4))[0] == 0
    assert struct.unpack('<I', cpu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0
    assert disk == struct.pack('<I', sidecar_word(0))

    # beda02d P3 (a): ext_confirm rejected after step=0 rate change (old_fmt==target_fmt==6) rolls back rate 1 -> 4
    write(base + 0x8003548, struct.pack('<I', 1))  # PAL
    write(base + 0x7FEAF48, struct.pack('<I', 4))  # 24p
    write(base + 0x7FEAED0, struct.pack('<I', 6))
    write(state, struct.pack('<4I', 1, 0, 0, 0))
    config = dict(load=False, selection=1, format=6, rate=4, reject_to_fmt=7, allow_rollback_rate=True)
    run(syms['ext_confirm'], end, 5594)
    assert selection_state() == (0, 0)
    assert config['rate'] == 4, config['rate']  # rolled back from 1 -> 4!

    # beda02d P3 (b): ext_confirm from old_sel=7 -> sel=3 rejected on step=1 rate restores fmt=6, sel=(7,7) & PCIe Gen2
    write(base + 0x8003548, struct.pack('<I', 1))  # PAL
    write(base + 0x7FEAF48, struct.pack('<I', 1))  # HS 50p
    write(base + 0x7FEAED0, struct.pack('<I', 6))
    write(state, struct.pack('<4I', 1, 0, 7, 7))
    write(state + 0x8D8, struct.pack('<I', 0))  # simulate pcie_gen2 dropped mid-attempt
    pcie_gens.clear()
    config = dict(load=False, selection=3, format=6, rate=5, reject_rate=True, old_state=(7, 7))
    run(syms['ext_confirm'], end, 5596)
    assert selection_state() == (7, 7) and config['format'] == 6
    assert pcie_gens == [2] and struct.unpack('<I', cpu.mem_read(state + 0x8D8, 4))[0] == 1
    write(base + 0x8003548, struct.pack('<I', 0))  # restore NTSC
    write(base + 0x7FEAF48, struct.pack('<I', 0))

    # Rejection rollback
    for selection in (1, 2, 3):
        config = dict(load=False, selection=selection, reject=True, format=7, rate=0)
        old = (0, 2)
        write(state + 8, struct.pack('<2I', *old))
        disk = b'old!'
        run(syms['ext_confirm'], end, 5593 + selection)
        assert selection_state() == old and disk == b'old!'

    # Row 6 (5599 S35 4K 3:2): PAL + NTSC 47.952p; Row 7 (5610 3.2K 1.1x): PAL-only here (96p on feat/ntsc-96p).
    write(base + 0x8003548, struct.pack('<I', 0))  # NTSC: sel=6 (48p) succeeds, sel=7 refused
    write(FAKE_MPR + 0xD2B7C, struct.pack('<I', 0x94085CCF))
    write(state + 8, struct.pack('<2I', 0, 0))
    config = dict(load=False, selection=6, format=7, rate=0)
    run(syms['ext_confirm'], end, 5599)
    assert selection_state() == (6, 6)
    assert struct.unpack('<I', cpu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 2
    assert struct.unpack('<I', cpu.mem_read(FAKE_MPR + 0x45EE88, 4))[0] == 1
    write(state + 8, struct.pack('<2I', 0, 0))
    config = dict(load=False, selection=7, format=7, rate=0)
    run(syms['ext_confirm'], end, 5610)
    assert selection_state() == (0, 0)
    write(base + 0x8003548, struct.pack('<I', 1))  # PAL
    for raw_item in range(5600, 5609):
        config = dict(load=False, selection=7, format=7, rate=1)
        run(syms['ext_confirm'], end, raw_item)
        assert selection_state() == (0, 0), raw_item
    for stale_word in (0x94085CC6, 0x94085CC9):
        write(state + 16, bytes(8))  # clear cached mpr_og_flag ptr
        write(FAKE_MPR + 0xD2B7C, struct.pack('<I', stale_word))
        config = dict(load=False, selection=7, format=7, rate=1)
        run(syms['ext_confirm'], end, 5610)
        assert selection_state() == (0, 0), hex(stale_word)
    write(FAKE_MPR + 0xD2B7C, struct.pack('<I', 0x94085CCF))  # matching 3.2K-100p libmpr
    config = dict(load=False, selection=7, format=7, rate=1)
    run(syms['ext_confirm'], end, 5610)
    assert selection_state() == (7, 7)
    assert struct.unpack('<I', cpu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 3
    write(base + 0x7FEAF48, struct.pack('<I', 1))
    write(req, bytes(32))
    run(syms['ext_prepare_format_input'], end, req)
    assert struct.unpack('<8I', cpu.mem_read(req, 32)) == (0, 4, 2, 21, 1, 0, 0x4C4C4655, 0)

    # HUD frame-rate hook at 0x2442310 (translator_movie_rec_frame_rate::translate case 6):
    # returns w0=6 (100p -> a2[13]=5) ONLY when sel==7 in Movie PAL mode, else native [x20,#0xf8].
    write(base + 0x2442310, raw[offset(0x2442310):offset(0x2442310) + 4])
    write(base + 0x2442314, bytes(4))
    fake_model = base + 0x9004000
    for exp_m, sel_m, nat_rate, want_w0 in (
        (7, 7, 1, 6),   # 3.2K 100p in Movie PAL -> 100p (w0=6)
        (15, 7, 1, 6),  # 3.2K 100p in Movie M PAL -> 100p (w0=6)
        (0, 7, 1, 1),   # Still mode -> native 50p (w0=1)
        (7, 6, 1, 1),   # 4K 3:2 S35 -> native 50p (w0=1)
        (7, 0, 0, 0),   # Stock 60p -> native 60p (w0=0)
    ):
        write(base + 0x8002E68, struct.pack('<I', exp_m))
        write(base + 0x7FEAED0, struct.pack('<I', 6))
        write(base + 0x7FEAF48, struct.pack('<I', 1))
        write(state + 8, struct.pack('<2I', sel_m, sel_m))
        write(fake_model + 0xF8, struct.pack('<I', nat_rate))
        cpu.reg_write(regs.UC_ARM64_REG_X20, fake_model)
        cpu.reg_write(regs.UC_ARM64_REG_SP, stack)
        cpu.reg_write(regs.UC_ARM64_REG_X30, end)
        cpu.emu_start(base + 0x2442310, base + 0x2442314, count=2000)
        assert cpu.reg_read(regs.UC_ARM64_REG_PC) == base + 0x2442314
        assert cpu.reg_read(regs.UC_ARM64_REG_W0) == want_w0, (exp_m, sel_m, nat_rate, want_w0)
    # 3.2K 100p (sel==7) Record Setting & Rec Frame Rate menu virtualization + convert2MovieMainParams epilogue
    for va in (0x1C0F12C, 0x1C10CD4, 0x1C0DF90, 0x1C10A34, 0x1C10B34, 0x1C364C8, 0x3619810):
        write(base + va, raw[offset(va):offset(va) + 4])
        write(base + va + 4, bytes(4))
    # 1) ext_item_visible_hook (0x1C0F12C): hides items 222/223/224 ONLY when sel==7 in Movie PAL
    for exp_m, sel_m, item_id, want_hide in (
        (7, 7, 220, False), (7, 7, 221, False),
        (7, 7, 222, True),  (7, 7, 223, True), (7, 7, 224, True),
        (7, 7, 150, False), (7, 7, 5592, False),
        (0, 7, 222, False), (7, 1, 222, False), (7, 6, 223, False), (7, 0, 224, False),
    ):
        write(base + 0x8002E68, struct.pack('<I', exp_m))
        write(base + 0x7FEAED0, struct.pack('<I', 6))
        write(base + 0x7FEAF48, struct.pack('<I', 1))
        write(state + 8, struct.pack('<2I', sel_m, sel_m))
        cpu.reg_write(regs.UC_ARM64_REG_X0, base + 0x9005000)
        cpu.reg_write(regs.UC_ARM64_REG_X1, item_id)
        cpu.reg_write(regs.UC_ARM64_REG_SP, stack)
        cpu.reg_write(regs.UC_ARM64_REG_X30, end)
        stop_at = end if want_hide else (base + 0x1C0F130)
        cpu.emu_start(base + 0x1C0F12C, stop_at, count=2000)
        assert cpu.reg_read(regs.UC_ARM64_REG_PC) == stop_at, (exp_m, sel_m, item_id)
        assert cpu.reg_read(regs.UC_ARM64_REG_SP) == stack
        if want_hide:
            assert cpu.reg_read(regs.UC_ARM64_REG_W0) == 0
        else:
            assert cpu.reg_read(regs.UC_ARM64_REG_X0) == base + 0x9005000
            assert cpu.reg_read(regs.UC_ARM64_REG_W1) == item_id
            assert cpu.reg_read(regs.UC_ARM64_REG_W3) == 0x15D8
    # 2) ext_item_text_hook (0x1C10CD4), ext_item_text_raw_hook (0x1C0DF90),
    #    ext_item_grid_r8_hook (0x1C10A34), ext_item_grid_r9_hook (0x1C10B34)
    k32_res_map = {
        0x1C10CD4: ({220: 0x0200A4CF, 221: 0x0200A4C7, 150: 0x0200A1E6}, -0x50),
        0x1C0DF90: ({220: 0x0200A4CF, 221: 0x0200A4C7, 150: 0x0200A1E6}, 0),
        0x1C10A34: ({220: 0x02003B2A, 221: 0x02003AA6, 150: 0x02003A6A}, -0x50),
        0x1C10B34: ({220: 0x02003BDB, 221: 0x02003AA7, 150: 0x02003A6B}, -0x50),
    }
    for hook_va, (remap, nat_sp_delta) in k32_res_map.items():
        for exp_m, sel_m, item_id in (
            (7, 7, 220), (7, 7, 221), (7, 7, 150), (7, 7, 222), (7, 7, 149),
            (0, 7, 220), (7, 1, 220), (7, 6, 221), (7, 0, 150),
        ):
            write(base + 0x8002E68, struct.pack('<I', exp_m))
            write(base + 0x7FEAED0, struct.pack('<I', 6))
            write(base + 0x7FEAF48, struct.pack('<I', 1))
            write(state + 8, struct.pack('<2I', sel_m, sel_m))
            cpu.reg_write(regs.UC_ARM64_REG_X0, base + 0x9005100)
            cpu.reg_write(regs.UC_ARM64_REG_X1, item_id)
            cpu.reg_write(regs.UC_ARM64_REG_SP, stack)
            cpu.reg_write(regs.UC_ARM64_REG_X30, end)
            want = remap.get(item_id) if (exp_m == 7 and sel_m == 7) else None
            stop_at = end if want is not None else (base + hook_va + 4)
            cpu.emu_start(base + hook_va, stop_at, count=2000)
            assert cpu.reg_read(regs.UC_ARM64_REG_PC) == stop_at, (hex(hook_va), exp_m, sel_m, item_id)
            if want is not None:
                assert cpu.reg_read(regs.UC_ARM64_REG_W0) == want
                assert cpu.reg_read(regs.UC_ARM64_REG_SP) == stack
            else:
                assert cpu.reg_read(regs.UC_ARM64_REG_X0) == base + 0x9005100
                assert cpu.reg_read(regs.UC_ARM64_REG_W1) == item_id
                assert cpu.reg_read(regs.UC_ARM64_REG_SP) == stack + nat_sp_delta
                if hook_va == 0x1C0DF90:
                    assert cpu.reg_read(regs.UC_ARM64_REG_W3) == 0x2B36
    # 3) ext_hs_rec_setting_get_tail (0x1C364C8): normalizes 16->8, 21/26->12 ONLY when sel==7
    for exp_m, sel_m, raw_val, want_val in (
        (7, 7, 8, 8), (7, 7, 12, 12), (7, 7, 16, 8), (7, 7, 21, 12), (7, 7, 26, 12),
        (0, 7, 16, 16), (7, 1, 16, 16), (7, 1, 21, 21), (7, 0, 26, 26),
    ):
        write(base + 0x8002E68, struct.pack('<I', exp_m))
        write(base + 0x7FEAED0, struct.pack('<I', 6))
        write(base + 0x7FEAF48, struct.pack('<I', 1))
        write(state + 8, struct.pack('<2I', sel_m, sel_m))
        cpu.reg_write(regs.UC_ARM64_REG_X20, raw_val)
        cpu.reg_write(regs.UC_ARM64_REG_SP, stack)
        cpu.emu_start(base + 0x1C364C8, base + 0x1C364CC, count=2000)
        assert cpu.reg_read(regs.UC_ARM64_REG_PC) == base + 0x1C364CC
        assert cpu.reg_read(regs.UC_ARM64_REG_W0) == want_val, (exp_m, sel_m, raw_val, want_val)
        assert cpu.reg_read(regs.UC_ARM64_REG_SP) == stack
    # 4) ext_convert_main_params_epilogue (0x3619810): remaps (comb 5/7, fps 5) -> (fps 8, vq 22/46) ONLY when sel==7
    out_buf = base + 0x9005200
    for exp_m, sel_m, comb_in, fps_in, vq_in, want_fps, want_vq in (
        (7, 7, 7, 5, 22, 8, 46),  # 3.2K 100p 4:2:2 (200M -> 280M @ 100p)
        (7, 7, 7, 5, 12, 8, 46),  # 3.2K 100p 4:2:2 (100M -> 280M @ 100p)
        (7, 7, 5, 5, 13, 8, 22),  # 3.2K 100p 4:2:0 (150M -> 200M @ 100p)
        (7, 7, 5, 5, 44, 8, 22),  # 3.2K 100p 4:2:0 (45M  -> 200M @ 100p)
        (7, 7, 7, 0, 12, 0, 12),  # Non-50p (24p) untouched
        (7, 7, 2, 5, 37, 5, 37),  # Non-HEVC comb (AVC S 4K) untouched
        (0, 7, 7, 5, 22, 5, 22),  # Still mode untouched
        (7, 1, 7, 5, 22, 5, 22),  # 4K FULL (sel=1) untouched
        (7, 0, 7, 5, 22, 5, 22),  # Stock HS 4K untouched
    ):
        write(base + 0x8002E68, struct.pack('<I', exp_m))
        write(base + 0x7FEAED0, struct.pack('<I', 6))
        write(base + 0x7FEAF48, struct.pack('<I', 1))
        write(state + 8, struct.pack('<2I', sel_m, sel_m))
        write(out_buf, struct.pack('<3I', comb_in, vq_in, fps_in))
        write(stack + 0x10, struct.pack('<2Q', 0x1111222233334444, 0x5555666677778888))
        cpu.reg_write(regs.UC_ARM64_REG_X19, out_buf)
        cpu.reg_write(regs.UC_ARM64_REG_X20, out_buf + 4)
        cpu.reg_write(regs.UC_ARM64_REG_X21, out_buf + 8)
        cpu.reg_write(regs.UC_ARM64_REG_SP, stack)
        cpu.emu_start(base + 0x3619810, base + 0x3619814, count=2000)
        assert cpu.reg_read(regs.UC_ARM64_REG_PC) == base + 0x3619814
        assert cpu.reg_read(regs.UC_ARM64_REG_X19) == 0x1111222233334444
        assert cpu.reg_read(regs.UC_ARM64_REG_X20) == 0x5555666677778888
        got_c, got_vq, got_fps = struct.unpack('<3I', cpu.mem_read(out_buf, 12))
        assert (got_c, got_fps, got_vq) == (comb_in, want_fps, want_vq), (
            exp_m, sel_m, comb_in, fps_in, vq_in, got_c, got_fps, got_vq
        )

    write(base + 0x8002E68, struct.pack('<I', 7))
    write(state + 8, struct.pack('<2I', 7, 7))
    config = dict(load=False, selection=6, format=7, rate=1)
    run(syms['ext_confirm'], end, 5599)
    assert selection_state() == (6, 6)
    assert struct.unpack('<I', cpu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 2
    config = dict(load=False, selection=2, format=6, rate=1)
    run(syms['ext_confirm'], end, 5595)
    assert selection_state() == (2, 2)
    assert struct.unpack('<I', cpu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 1
    config = dict(load=False, selection=1, format=6, rate=1)
    run(syms['ext_confirm'], end, 5594)
    assert selection_state() == (1, 1)
    assert struct.unpack('<I', cpu.mem_read(FAKE_MPR + 0x45EE80, 4))[0] == 0
    write(base + 0x8003548, struct.pack('<I', 0))  # restore NTSC for subsequent tests

    # Dialog menu_id remap (dlg_etc051 / dlg_set088): 1567 -> 34, all other menu IDs untouched
    for mid in (0, 34, 35, 79, 1567):
        write(base + 0x7FE6C60, struct.pack('<I', mid))
        run(syms['ext_dlg_menu_id_ptr'], end)
        ptr = cpu.reg_read(regs.UC_ARM64_REG_X0)
        val = struct.unpack('<I', cpu.mem_read(ptr, 4))[0]
        if mid == 1567:
            assert val == 34 and ptr != base + 0x7FE6C60
        else:
            assert ptr == base + 0x7FE6C60 and val == mid

    # 3.5K OG AfWindow layout-check bypass (0x18B7C08 -> ext_af_window_send -> 0x183C8E0):
    # Only sets pkt[+0x270] = 1 when Movie mode + format==6 + selected==2 (3.5K OG).
    write(base + 0x18B7C08, raw[offset(0x18B7C08):offset(0x18B7C08) + 4])
    write(base + 0x183C8E0, bytes(4))
    pkt_buf = base + 0x9002000
    af_win_cases = 0
    for exp, fmt, sel, pal, orig_flag in product((0, 7, 15), (6, 7, 8), (0, 1, 2, 3, 6, 7), (0, 1), (0, 2)):
        write(base + 0x8003548, struct.pack('<I', pal))
        write(base + 0x7FEAF48, struct.pack('<I', pal))
        write(base + 0x8002E68, struct.pack('<I', exp))
        write(base + 0x7FEAED0, struct.pack('<I', fmt))
        write(state, struct.pack('<4I', 1, 0, sel, sel))
        pkt = bytearray(0x280)
        struct.pack_into('<I', pkt, 0x270, orig_flag)
        write(pkt_buf, bytes(pkt))
        for i, reg in enumerate(registers):
            cpu.reg_write(reg, 0x12340000 + i * 0x101)
        cpu.reg_write(regs.UC_ARM64_REG_X0, base + 0x9003000)
        cpu.reg_write(regs.UC_ARM64_REG_X1, base + 0x9003100)
        cpu.reg_write(regs.UC_ARM64_REG_X2, pkt_buf)
        cpu.reg_write(regs.UC_ARM64_REG_X30, end)
        cpu.reg_write(regs.UC_ARM64_REG_SP, stack)
        before = [cpu.reg_read(r) for r in registers]
        cpu.emu_start(base + 0x18B7C08, base + 0x183C8E0, count=2000)
        assert cpu.reg_read(regs.UC_ARM64_REG_PC) == base + 0x183C8E0
        assert cpu.reg_read(regs.UC_ARM64_REG_SP) == stack
        assert cpu.reg_read(regs.UC_ARM64_REG_X0) == base + 0x9003000
        assert cpu.reg_read(regs.UC_ARM64_REG_X1) == base + 0x9003100
        assert cpu.reg_read(regs.UC_ARM64_REG_X2) == pkt_buf
        assert cpu.reg_read(regs.UC_ARM64_REG_X30) == base + 0x18B7C0C
        for i in range(19, 30):
            assert cpu.reg_read(registers[i]) == before[i], ('af_win', exp, fmt, sel, i)
        got_flag = struct.unpack('<I', cpu.mem_read(pkt_buf + 0x270, 4))[0]
        want_flag = 1 if (exp in (7, 15) and fmt == 6 and sel in (2, 6)) else orig_flag
        assert got_flag == want_flag, (exp, fmt, sel, pal, orig_flag, got_flag, want_flag)
        af_win_cases += 1

    return dict(base=hex(base), boot_cases=loads + 1, save_cases=saves, rejection_cases=3,
                dlg_menu_cases=5, af_win_cases=af_win_cases,
                atomic_order_and_failure_paths='PASS', callee_saved_and_stack='PASS')


def linux(p):
    p = p.resolve()
    return '/mnt/' + p.drive[0].lower() + p.as_posix()[2:]


def verify_ap(ap, binary, lib):
    appfw = ap / 'lib/appFw.so'
    raw = appfw.read_bytes()
    meta = json.loads((ap / 'manifest.json').read_text('utf-8'))
    digest = sha256(raw).hexdigest()
    assert digest == meta['files']['lib/appFw.so']['output_sha256']
    extension = meta['extended_format']
    assert extension['architecture'] == 'zero_8k_format6_native'
    assert extension['av_cam_35k']['patch_count'] == 28
    assert extension['items'] == [5593, 5594, 5595, 5596, 5597, 5598, 5599, 5610]
    assert extension['rows'] == 8
    elf = ELFFile(BytesIO(raw))
    source = OFFICIAL_APPFW.read_bytes()
    original = ELFFile(BytesIO(source))
    loads = [s for s in elf.iter_segments() if s['p_type'] == 'PT_LOAD']
    def offset(va):
        s = next(s for s in loads if s['p_vaddr'] <= va < s['p_vaddr'] + s['p_filesz'])
        return s['p_offset'] + va - s['p_vaddr']
    assert len(raw) == len(source)
    assert loads[0]['p_filesz'] == int(extension['pt_load0_end'], 16)
    assert loads[0]['p_memsz'] == loads[0]['p_filesz']
    assert loads[1]['p_vaddr'] + loads[1]['p_memsz'] == 0x8F61000
    a = list(original.get_section_by_name('.rela.dyn').iter_relocations())
    b = list(elf.get_section_by_name('.rela.dyn').iter_relocations())
    allowed = {int(r['table_va'], 16): int(r['new_fn_va'], 16)
               for r in meta['custom_lut']['haita_relocs']}
    assert len(a) == len(b)
    changed = {new['r_offset']: new['r_addend'] for old, new in zip(a, b) if old['r_addend'] != new['r_addend']}
    assert changed == allowed

    for name, va, size, expected in EXT_SLOTS:
        off = offset(va)
        assert source[off:off + 8] == bytes.fromhex(expected)
        row = next(r for r in extension['slots'] if r['name'] == name)
        assert 0 < row['bytes'] <= size
        assert raw[off + row['bytes']:off + size] == source[off + row['bytes']:off + size]

    wire_row = next(r for r in extension['slots'] if r['name'] == 'ext_wire')
    wire_va, wire_len = int(wire_row['va'], 16), wire_row['bytes']
    syms = extension['symbols']
    for va, name, link in (
        (0x17379B0, 'ext_init', False), (0x1C15C18, 'ext_display', True),
        (0x1C9F054, 'ext_restriction', False), (0x18C4C38, 'ext_set_string', True),
        (0x1C14748, 'ext_main_val_text', False), (0x1CD2F40, 'ext_file_format_confirm', True),
        (0x1B492C4, 'ext_file_format_confirm', True), (0x1B4BF28, 'ext_file_format_confirm', True),
        (0x2649B78, 'ext_format_interlock', True), (0x18B48AC, 'ext_hud_text', True),
        (0x317AAF8, 'ext_boot_load', True), (0x2221878, 'ext_list_populate', True),
        (0x222122C, 'ext_ctrl_select', True), (0x359F2CC, 'ext_format_input', False),
        (0x35F8DF8, 'ext_format_wire', False), (0x35E5474, 'ext_apsc_wire', False),
        (0x35F2DE0, 'ext_frame_size_wire', False), (0x1C7B2F4, 'ext_s35_value', False),
        (0x1C7B214, 'ext_s35_restr', False), (0x1CA21DC, 'ext_s35_set', False),
        (0x1CD2FD8, 'ext_s35_action', False), (0x1BA2D98, 'ext_s35_toggle', False),
        (0x361E568, 'ext_set_movie_rec_param', True),
        (0x361E65C, 'ext_set_movie_rec_param', True), (0x35BD1F8, 'ext_vdt_rate_hook', False),
        (0x2442310, 'ext_hud_fps_hook', False),
        (0x1C0F12C, 'ext_item_visible_hook', False),
        (0x1C10CD4, 'ext_item_text_hook', False),
        (0x1C0DF90, 'ext_item_text_raw_hook', False),
        (0x1C10A34, 'ext_item_grid_r8_hook', False),
        (0x1C10B34, 'ext_item_grid_r9_hook', False),
        (0x1C364C8, 'ext_hs_rec_setting_get_tail', False),
        (0x3619810, 'ext_convert_main_params_epilogue', False),
        (0x35BD250, 'ext_vdt_proxy_pin_fmt', False),
        (0x18B7C08, 'ext_af_window_send', True),
        (0x1B374E0, 'ext_dlg_menu_id_ptr', True), (0x1B510E4, 'ext_dlg_menu_id_ptr', True),
    ):
        assert struct.unpack_from('<I', raw, offset(va))[0] == (encode_bl if link else encode_b)(va, syms[name])

    bases = (0, 0x5000000000)
    instruction_runs = [instruction_hooks(raw, offset, base) for base in bases]
    sidecar_runs = [sidecar_hooks(raw, offset, syms, base, wire_va, wire_len) for base in bases]
    runs = []
    for base in bases:
        done = subprocess.run(['wsl', '-d', 'Ubuntu-26.04', '--', 'qemu-aarch64',
            '-L', '/usr/aarch64-linux-gnu', linux(binary), linux(appfw),
            linux(lib), hex(base)], capture_output=True, text=True, timeout=90)
        assert done.returncode == 0, (base, done.stdout, done.stderr)
        runs.append(json.loads(done.stdout))
    return dict(appfw_sha256=digest, added_dynamic_relocations=0,
                slots={r['name']: r['bytes'] for r in extension['slots']},
                instruction_runs=instruction_runs, sidecar_runs=sidecar_runs, runs=runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ap', type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    lib = ROOT / 'build/official/extracted/nflasha15/lib/libstdc++.so.6.0.22'
    assert sha256(lib.read_bytes()).hexdigest() == '28f2d082aea5206c42ba15664f39e2eaf7febed8f6264305e7e16aa44c878389'
    out = ROOT / 'build/tests'
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='ap-ext-menu-', dir=out) as tmp:
        binary = Path(tmp) / 'test_ap_ext_menu.elf'
        command = ['wsl', '-d', 'Ubuntu-26.04', '--', 'aarch64-linux-gnu-gcc', '-O2',
                   '-fno-pie', '-no-pie', '-Wall', '-Wextra',
                   linux(Path(__file__).with_suffix('.c')), '-ldl', '-o', linux(binary)]
        done = subprocess.run(command, capture_output=True, text=True, timeout=90)
        assert done.returncode == 0, done.stderr
        res = verify_ap(args.ap, binary, lib)
    print(json.dumps(dict(status='PASS', result=res), indent=2))


if __name__ == '__main__':
    main()
