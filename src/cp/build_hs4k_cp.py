"""Standalone lean CP firmware builder for ILCE-7M4 XAVC HS 4K FULL (+ optional Custom LUT).

Zero legacy probe dependencies. Directly compiles and links the lean 4K HS FULL
production core (tools/hs4k/cp/) onto the read-only official 6.02 CPAPP-B.BIN
baseline, with an optional --lut flag (default ON) for the native VFX MLUT engine.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
from elftools.elf.elffile import ELFFile

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
MEMDBG = ROOT / 'tools/memdbg'

BASE = 0x108000
OFFICIAL_CP = ROOT / 'build/official/extracted/nflasha8/CPAPP-B.BIN'
OFFICIAL_SHA = '7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b'

# Verified A7M4 6.02 initialized-data extension & .stream BSS reservation
START = 0x1044110
HELPER = 0x1044120
CODE = 0x10441E0
END = 0x1046000
PAYLOAD = 0x1048000
BINDING = 0x15643FC
STREAM = 0x1564410
STREAM_BYTES = 0x3BF0

DEFAULT_ABI = 138
DEFAULT_BUILD = 0x4B3236CD
DEFAULT_OUT = ROOT / 'build/dev/cp-hs4k-lean'
TRACE_ABI = 139
TRACE_BUILD = 0x4B3236CE
TRACE_OUT = ROOT / 'build/dev/cp-hs4k-event-trace'
CANVAS_BUILDS = {'3840x2560': 0x4B3236CF, '4032x2688': 0x4B3236D0}
CANVASES = {'4352x2904': (4352, 2904), '4032x2688': (4032, 2688), '3840x2560': (3840, 2560)}
OUTPUT_35K_BUILD = 0x4B3236D1
PROFILES_BUILD = 0x4B3236D2
PROFILES_SITES = (
    ("k60_profile_prepared_wh", 0x431890, True, "d0f88000"),
    ("k60_profile_rc_wh", 0x4456B4, True, "d0f88800"),
    ("k60_lcd_aspect_hook", 0x631A90, True, "00f05dfb"),
    ("k60_mode_plans_equivalent_bridge", 0x449902, True, "d4f1caf5"),
    ("k60_pb_lcd_aspect_bridge", 0x1E59A8, True, "44f077f0"),
    ("k60_zpd_hw_table_bridge", 0xA3C976, False, "b1f5106f"),
    ("k60_zpd_grid_desc_bridge", 0xA3CC96, False, "80b56f46"),
    ("k60_zpd_area_desc_bridge", 0xA3CC00, False, "f0b503af"),
    ("k60_idt_aspect_r9", 0x44159A, True, "d9f85804"),
    ("k60_idt_aspect_r9", 0x441AFC, True, "d9f85804"),
    ("k60_idt_aspect_r5", 0xA23D3E, True, "d5f85804"),
    ("k60_af_aspect_bridge", 0x8AA9EA, False, "40f6e850"),
    ("k60_tracking_lcd_aspect", 0x129930, True, "87f079f0"),
)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def thumb_branch(va: int, target: int, link: bool = False) -> bytes:
    disp = (target & ~1) - (va + 4)
    if disp & 1 or not -(1 << 24) <= disp < (1 << 24):
        raise ValueError(f'unencodable Thumb branch: {va:#x} -> {target:#x}')
    imm = disp & 0x1FFFFFF
    s, i1, i2 = (imm >> 24) & 1, (imm >> 23) & 1, (imm >> 22) & 1
    j1, j2 = 1 ^ i1 ^ s, 1 ^ i2 ^ s
    hw1 = 0xF000 | (s << 10) | ((imm >> 12) & 0x3FF)
    hw2 = (0xD000 if link else 0x9000) | (j1 << 13) | (j2 << 11) | ((imm >> 1) & 0x7FF)
    return struct.pack('<HH', hw1, hw2)


def run_tool(name: str, args: list, distro: str = 'Ubuntu-26.04') -> str:
    if os.name == 'nt':
        def convert(val):
            if not isinstance(val, Path):
                return str(val)
            s = str(val.resolve())
            return '/mnt/' + s[0].lower() + s[2:].replace('\\', '/')
        argv = ['wsl', '-d', distro, '--exec', name, *map(convert, args)]
    else:
        argv = [name, *map(str, args)]
    res = subprocess.run(argv, text=True, encoding='utf-8', stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if res.returncode:
        raise RuntimeError(f'{name} failed ({res.returncode}):\n{res.stdout}')
    return res.stdout


def check_official_layout(raw: bytes) -> None:
    if sha(raw) != OFFICIAL_SHA:
        raise ValueError('CP input is not the exact official 6.02 baseline')
    hdr = struct.unpack_from('<6I', raw, 0x2013C)
    if hdr != (0xE0A000, 0x112110, 0xF32000, 0xF1E000, 0x51E3FC, 0x1046000):
        raise ValueError(f'official CP segment layout mismatch: {tuple(map(hex, hdr))}')
    if raw[START - BASE:END - BASE] != bytes(END - START):
        raise ValueError('data-tail extension gap is not zero')
    if raw[0x13CA78 - BASE:0x13CA82 - BASE].hex() != 'f0b503af2de9000f81b0':
        raise ValueError('native 0x13CA78 prologue mismatch')
    if raw[0x13CFE8 - BASE:0x13CFF2 - BASE].hex() != 'd4f8b81094f8ac5089b1':
        raise ValueError('native 0x13CFE8 timing tail mismatch')
    if raw[0x13D36C - BASE:0x13D374 - BASE].hex() != '01b0bde8000ff0bd':
        raise ValueError('native 0x13D36C epilogue mismatch')


# Exact functional hook tables: (symbol, rom_va, is_bl, expected_old_hex_or_target)
CORE_BL_SITES = (
    ('k60_stream_select',            0x0A1E48E, True, 0x42FEB5),
    ('k60_rc_prepare_call',          0x044A5A0, True, 0x4455A5),
    ('k60_preflight_channel_bridge', 0x044A5AE, True, 0x446D7D),
    ('k60_terminal_active_bridge',   0x0439990, True, 0xA1B5D3),
    ('k60_sink_local',               0x0A20550, True, 0x13CA79),
    ('k60_sink_global',              0x0A20582, True, 0xA2305D),
    ('k60_sink_extra',               0x0A2073C, True, 0x44670D),
)

CORE_HEX_SITES = (
    # Format 0xA6 selection & UHD selector=3 sizing
    ('k60_full_format_begin',          0x030448A, True,  'c8e90a15'),
    ('k60_full_format_end',            0x03044F8, True,  'c8f85c00'),
    ('k60_full_format_copy',           0x07D50FA, True,  'b0f55eef'),
    ('k60_full_format_copy',           0x0A21E3A, True,  '64f7bee0'),
    ('k60_full_rc_size_bridge',        0x0445664, True,  '706f0c28'),
    ('k60_calcrc_aspect_r3',           0x0445DE6, True,  'daf87c30'),
    ('k60_calcrc_aspect_r0',           0x0445E72, True,  'daf87c00'),
    ('k60_full_prepared_size_bridge',  0x04312A2, True,  'dbf87400'),
    # SplitEE geometry, NRV, IPL0, coefficients, SubOut2/FOPD, PFR extent
    ('k60_stream_bridge_geometry',     0x0441200, True,  '85f211f8'),
    ('k60_stream_bridge_geometry',     0x0454952, True,  '71f268fc'),
    ('k60_stream_bridge_nrv',          0x04539AC, True,  '72f2eefb'),
    ('k60_stream_bridge_ipl0',         0x012DE94, True,  'aaf169f1'),
    ('k60_stream_bridge_coefficients', 0x06D86A8, False, '40f04781'),
    ('k60_stream_bridge_subout',       0x0453384, False, '0aae00e0'),
    ('k60_pfr_read_group_row',         0x0AFF302, True,  'fdf73cf9'),
    # 0x5002 SplitEE DDX bad-pixel mapping & calibration reload invalidation
    ('k60_ddx_load_bridge',            0x07D9EA6, True,  'fff7e4fa'),
    ('k60_ddx_table_update_bridge',    0x07DDA94, False, 'f0b503af'),
    ('k60_ddx_clear_user_bridge',      0x07DA8B2, True,  '02f01cf8'),
)

CACHE_KEY_SITES = (
    ('k60_stream_bridge_receiver', 0x02411B8, 0xE8),
    ('k60_stream_bridge_ipl0key',  0x02412B8, 0xDC),
    ('k60_stream_bridge_ipl1key',  0x02415FC, 0xE0),
    ('k60_stream_bridge_ipl2key',  0x0241934, 0xE4),
)

MLUT_SITES = (
    ('k60_mlut_boot_bridge',     0x0150A66, True,  '86f19edb'),
    ('k60_mlut_pre_bridge',      0x0A94A0C, False, '80b56f46'),
    ('k60_mlut_lookname_bridge', 0x0A94A32, False, '80b56f46'),
    ('k60_mlut_ei_gain_bridge',  0x0A94A58, False, '80b56f46'),
    ('k60_mlut_user_lut_bridge', 0x0A94A7E, False, '80b56f46'),
    ('k60_mlut_off_bridge',      0x0A94AA4, False, '80b56f46'),
    ('k60_mlut_frame_bridge',        0x0A9520A, True,  'fef7f0fd'),
    ('k60_mlut_preserve_bridge',     0x0A97E7A, True,  'faf7c0fd'),
    ('k60_mlut_preserve_e8e_bridge', 0x0A97EA0, True,  'fbf79efd'),
    ('k60_mlut_uipc_bridge',         0x0A64ACA, True,  '00f01bf8'),
)

TRACE_SITES = (
    ('k60_cp_trace_selected', 0xA86D32, True, 0xA89C23),
    ('k60_cp_trace_final',    0xA86D7A, True, 0xA89B93),
)


def build_cp(out_dir: Path, include_lut: bool = True, abi: int = DEFAULT_ABI,
             build_id: int = DEFAULT_BUILD, overwrite: bool = False,
             distro: str = 'Ubuntu-26.04', event_trace: bool = False,
             intermediate_canvas: str = '4352x2904', enable_35k: bool = False,
             format_profiles: bool = False) -> dict:
    if format_profiles and (enable_35k or event_trace or intermediate_canvas != "4352x2904" or
                            abi != DEFAULT_ABI or build_id != PROFILES_BUILD):
        raise ValueError("format profiles require D2 identity, baseline canvas and no other experiment")
    if intermediate_canvas not in CANVASES:
        raise ValueError('unsupported intermediate canvas')
    if intermediate_canvas != '4352x2904' and build_id in (DEFAULT_BUILD, TRACE_BUILD):
        raise ValueError('Canvas experiments need a distinct build identity')
    if event_trace and (abi, build_id) == (DEFAULT_ABI, DEFAULT_BUILD):
        raise ValueError('The CP event trace build needs its own ABI and build identity')
    if enable_35k and (intermediate_canvas != '4352x2904' or event_trace or abi != DEFAULT_ABI or build_id != OUTPUT_35K_BUILD):
        raise ValueError('3.5K output experiment requires its own D1 build, baseline canvas and no event-trace variant')
    raw = OFFICIAL_CP.read_bytes()
    check_official_layout(raw)

    out_dir = out_dir.resolve()
    if out_dir.exists():
        if not overwrite:
            raise FileExistsError(f'output exists (pass --overwrite): {out_dir}')
        shutil.rmtree(out_dir)
    res_dir = out_dir / 'resident'
    boot_dir = out_dir / 'boot'
    res_dir.mkdir(parents=True, exist_ok=True)
    boot_dir.mkdir(parents=True, exist_ok=True)

    sources = ['hs4k_pipeline.c', 'hs4k_splitee.c', 'hs4k_ddx.c', 'hs4k_format.S', 'hs4k_hooks.S']
    if include_lut:
        sources += ['vfx_mlut.c', 'vfx_mlut_hooks.S']

    source_paths = [HERE / name for name in sources]
    header_paths = [HERE / 'hs4k_splitee.h', HERE / 'hs4k_ddx.h', HERE / 'cp_boot.S']
    if event_trace:
        source_paths += [HERE / 'hs4k_trace_hooks.S', MEMDBG / 'cp_event_trace.c']
        header_paths += [MEMDBG / 'cp_event_trace.h', MEMDBG / 'event_trace_wire.h']
    inputs = {p.relative_to(ROOT).as_posix(): sha(p.read_bytes())
              for p in (*source_paths, *header_paths)}

    cflags = [
        '-Oz', '-mcpu=cortex-a9', '-mthumb', '-mfloat-abi=soft', '-mgeneral-regs-only',
        '-ffreestanding', '-fno-builtin', '-fno-stack-protector', '-fno-unwind-tables',
        '-fno-asynchronous-unwind-tables', '-fno-jump-tables', '-ffunction-sections',
        '-fdata-sections', '-flto', '-fstack-usage', '-Wall', '-Wextra', '-Werror',
        f'-DK60_RT_ABI={abi}u', f'-DK60_RT_BUILD={build_id}u', '-I', HERE,
    ]
    if event_trace:
        cflags += ['-DK60_CP_EVENT_TRACE', '-I', MEMDBG]
    if format_profiles:
        cflags += ['-DK60_FORMAT_PROFILES']
    if enable_35k:
        cflags += ['-DK60_ENABLE_35K']
    if intermediate_canvas != '4352x2904':
        width, height = CANVASES[intermediate_canvas]
        cflags += [f'-DK60_INTERMEDIATE_WIDTH={width}u', f'-DK60_INTERMEDIATE_HEIGHT={height}u']
    objs = []
    for path in source_paths:
        obj = res_dir / (path.name + '.o')
        objs.append(obj)
        run_tool('arm-none-eabi-gcc', ['-c', *cflags, '-o', obj, path], distro)

    bl_sites = CORE_BL_SITES + (TRACE_SITES if event_trace else ())
    roots = [
        'k60_stream_query',
        'k60_ddx_project',
        'k60_ddx_select',
        *(s[0] for s in bl_sites),
        *(s[0] for s in CORE_HEX_SITES),
        *(s[0] for s in (PROFILES_SITES if format_profiles else ())),
        *(s[0] for s in CACHE_KEY_SITES),
        *(s[0] for s in (MLUT_SITES if include_lut else ())),
    ]
    mlut_sec = '*(.text.vfx_mlut_bridges)' if include_lut else ''
    trace_sec = '*(.text.cp_trace_bridges)' if event_trace else ''
    ld_path = res_dir / 'hs4k.ld'
    ld_path.write_text(
        'EXTERN(' + ' '.join(dict.fromkeys(roots)) + ')\n'
        'k60_native_alloc = 0x580498;\n'
        'k60_native_free  = 0x580538;\n'
        'SECTIONS {\n'
        f'  .text {CODE:#x} : {{\n'
        '    *(.text.preflight_bridges) *(.text.stream_bridges) *(.text.terminal_hooks)\n'
        '    *(.text.sensor*) *(.text.stream_hooks) *(.text.stage2_stack)\n'
        f'    *(.text.rc_prepare) *(.text.pfr_dmm) *(.text.subout2_gate) *(.text.mode_preflight) {mlut_sec} {trace_sec}\n'
        '    *(.text.vd_reference)\n'
        '  }\n'
        f'  .stream {STREAM:#x} : {{ *(.text*) *(.rodata*) }}\n'
        f'  .bss {BINDING:#x} (NOLOAD) : {{ *(.bss.bound) *(.bss*) *(COMMON) }}\n'
        '  .data : { *(.data*) }\n'
        f'  ASSERT(ADDR(.text) + SIZEOF(.text) <= {END:#x}, "resident .text overflow")\n'
        f'  ASSERT(SIZEOF(.stream) <= {STREAM_BYTES:#x}, "resident .stream overflow")\n'
        '  ASSERT(SIZEOF(.bss) == 16 && ADDR(.bss) + SIZEOF(.bss) <= 0x156440c && SIZEOF(.data) == 0, "bss/data contract")\n'
        '  /DISCARD/ : { *(.ARM.attributes) *(.note*) *(.comment*) }\n'
        '}\n',
        encoding='ascii',
    )

    elf_path = res_dir / 'resident.elf'
    map_path = res_dir / 'resident.map'
    run_tool('arm-none-eabi-gcc', [
        *cflags, '-nostdlib', '-Wl,--gc-sections', '-Wl,--build-id=none',
        '-Xlinker', '-Map', '-Xlinker', map_path, '-T', ld_path, '-o', elf_path, *objs,
    ], distro)

    with elf_path.open('rb') as f:
        e = ELFFile(f)
        syms = list(e.get_section_by_name('.symtab').iter_symbols())
        undef = [s.name for s in syms if s.name and s['st_shndx'] == 'SHN_UNDEF']
        if undef:
            raise RuntimeError(f'undefined symbols: {undef}')
        symbols = {s.name: s['st_value'] for s in syms if s.name.startswith('k60_')}
        assert symbols['k60_stream_bound'] == BINDING, hex(symbols['k60_stream_bound'])

    blobs = {}
    for sec in ('text', 'stream'):
        p = res_dir / f'{sec}.bin'
        run_tool('arm-none-eabi-objcopy', ['-O', 'binary', f'--only-section=.{sec}', elf_path, p], distro)
        blobs[sec] = p.read_bytes()

    # Build ARM boot hook
    boot_ld = boot_dir / 'boot.ld'
    boot_ld.write_text(
        f'SECTIONS {{ .boot_entry 0x1086d4 : {{ *(.boot_entry) }} '
        f'.boot_helper {HELPER:#x} : {{ *(.boot_helper) }} '
        f'/DISCARD/ : {{ *(.ARM.attributes) *(.note*) *(.comment*) }} }}\n',
        encoding='ascii',
    )
    run_tool('arm-none-eabi-as', ['-march=armv7-a', '-o', boot_dir / 'boot.o', HERE / 'cp_boot.S'], distro)
    run_tool('arm-none-eabi-ld', ['-T', boot_ld, '-o', boot_dir / 'boot.elf', boot_dir / 'boot.o'], distro)
    for sec in ('entry', 'helper'):
        p = boot_dir / f'{sec}.bin'
        run_tool('arm-none-eabi-objcopy', ['-O', 'binary', f'--only-section=.boot_{sec}', boot_dir / 'boot.elf', p], distro)
        blobs[sec] = p.read_bytes()
    assert len(blobs['entry']) == 16 and HELPER + len(blobs['helper']) <= CODE

    extension = bytearray(END - START)
    extension[HELPER - START:HELPER - START + len(blobs['helper'])] = blobs['helper']
    extension[CODE - START:CODE - START + len(blobs['text'])] = blobs['text']

    edits = [
        (0x1086D4, blobs['entry']),
        (0x128140, struct.pack('<I', 0x114000)),
        (0x12814C, struct.pack('<I', 0x522000)),
        (0x574CE4, struct.pack('<I', 0xE304340C)),
        (0x1083EC, struct.pack('<I', 0xE3031FFF)),
        (START, bytes(extension)),
        (PAYLOAD, blobs['stream'] + bytes(STREAM_BYTES - len(blobs['stream']))),
    ]

    for name, va, is_bl, orig_target in bl_sites:
        before = thumb_branch(va, orig_target, is_bl)
        assert raw[va - BASE:va - BASE + 4] == before, (name, hex(va))
        edits.append((va, thumb_branch(va, symbols[name], is_bl)))

    hex_sites = CORE_HEX_SITES + (PROFILES_SITES if format_profiles else ()) + (MLUT_SITES if include_lut else ())
    for name, va, is_bl, old_hex in hex_sites:
        before = bytes.fromhex(old_hex)
        assert raw[va - BASE:va - BASE + len(before)] == before, (name, hex(va))
        edits.append((va, thumb_branch(va, symbols[name], is_bl)))

    for name, va, off in CACHE_KEY_SITES:
        before = bytes.fromhex('286ac4f8') + bytes((off, 0))
        assert raw[va - BASE:va - BASE + 6] == before, (name, hex(va))
        edits.append((va, thumb_branch(va, symbols[name], False) + bytes.fromhex('00bf')))

    for va in (0xBF27FC, 0xBF28B0):
        assert raw[va - BASE:va - BASE + 4] == struct.pack('<I', 0x6C9145), hex(va)
        edits.append((va, struct.pack('<I', symbols['k60_stream_query'] | 1)))

    # Apply non-overlapping edits and verify reversible patch invariant
    candidate = bytearray(raw)
    changes, spans = [], []
    for va, data in edits:
        off, hi = va - BASE, va - BASE + len(data)
        assert hi <= len(raw) and all(hi <= lo or off >= end for lo, end in spans), hex(va)
        spans.append((off, hi))
        changes.append({'va': hex(va), 'file': hex(off), 'old_hex': raw[off:hi].hex(), 'new_hex': data.hex()})
        candidate[off:hi] = data
    restored = bytearray(candidate)
    for c in changes:
        off = int(c['file'], 16)
        old = bytes.fromhex(c['old_hex'])
        restored[off:off + len(old)] = old
    assert restored == raw

    out_name = f'CPAPP-B.hs4k-{"lut-" if include_lut else ""}lean-{"trace-" if event_trace else ""}v{abi}.BIN'
    (out_dir / out_name).write_bytes(candidate)
    inputs[Path(__file__).resolve().relative_to(ROOT).as_posix()] = sha(Path(__file__).read_bytes())

    manifest = {
        'schema': 2,
        'profile': 'hs4k-lean-lut' if include_lut else 'hs4k-lean',
        'input_sha256': OFFICIAL_SHA,
        'cp_sha256': sha(candidate),
        'cp_bytes': len(candidate),
        'output': out_name,
        'protocol_abi': abi,
        'protocol_build': hex(build_id),
        'hevc_hs4k': True,
        'vfx_mlut_custom_lut': include_lut,
        'movie_format_tag': 0xA6,
        'movie_format_tag_offset': 19,
        'intermediate_canvas': {'width': CANVASES[intermediate_canvas][0],
                                'height': CANVASES[intermediate_canvas][1],
                                'family_offset': 76, 'family_bytes': 6956,
                                'input_target_offset': 252,
                                'scope': 'SplitEE intermediate only; final output follows existing CP RAM policy'},
        'full_movie_sysfr': [0, 1],
        'yc_delivery_pins': [0, 1, 2, 3],
        'diag_bound_va': hex(BINDING),
        'text_va': hex(CODE),
        'text_bytes': len(blobs['text']),
        'text_reserved_bytes': END - CODE,
        'stream_va': hex(STREAM),
        'stream_storage': hex(PAYLOAD),
        'stream_bytes': len(blobs['stream']),
        'stream_reserved_bytes': STREAM_BYTES,
        'hook_count': len(changes) - 7,
        'parts': {'resident': {'symbols': symbols, 'bytes': len(blobs['text']), 'sha256': sha(blobs['text'])}},
        'changes': changes,
        'inputs': inputs,
    }
    if format_profiles:
        manifest['format_profiles'] = [
            {'tag': tag, 'code': code, 'width': w, 'height': h, 'wh': hex(w | h << 16)}
            for tag, code, w, h in ((0xA6, 2, 3840, 2160), (0xA7, 3, 3456, 2304), (0xA8, 4, 1920, 1080))]
    if enable_35k:
        manifest['experimental_output_profiles'] = ['3840x2160', '3840x2560', '3456x2304']
    if event_trace:
        manifest['cp_event_trace'] = {
            'producer': 2, 'format': 'CPTRACE1', 'alignment': 64,
            'ring_address': 'align_up(hs4k_bound + diag.state_bytes, 64)',
            'extra_allocation_bytes': 0x18BF, 'completion_owner_va': '0x11e6040',
            'hooks': [hex(site[1]) for site in TRACE_SITES],
        }
    (out_dir / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--no-lut', action='store_true', help='Build pure 4K HS FULL CP without VFX MLUT')
    parser.add_argument('--abi', type=int)
    parser.add_argument('--build-id', type=lambda s: int(s, 0))
    parser.add_argument('--event-trace', action='store_true', help='Include the optional CP task completion event ring')
    parser.add_argument('--format-profiles', action='store_true')
    parser.add_argument('--enable-35k', action='store_true',
                        help='Offline experimental 3456x2304 output whitelist; requires matching AP/AV profile, not a complete recording implementation')
    parser.add_argument('--intermediate-canvas', choices=tuple(CANVASES), default='4352x2904',
                        help='Experimental SplitEE canvas; final recording dimensions stay unchanged')
    parser.add_argument('--overwrite', action='store_true')
    args = parser.parse_args()
    default_out, default_abi, default_build = ((TRACE_OUT, TRACE_ABI, TRACE_BUILD) if args.event_trace
                                               else (DEFAULT_OUT, DEFAULT_ABI, DEFAULT_BUILD))
    if args.intermediate_canvas != '4352x2904':
        if args.event_trace and args.build_id is None:
            parser.error('Combined canvas/trace experiment needs an explicit distinct --build-id')
        default_out = ROOT / ('build/dev/cp-hs4k-canvas-' + args.intermediate_canvas)
        default_build = CANVAS_BUILDS[args.intermediate_canvas]
    if args.format_profiles:
        if args.enable_35k or args.event_trace or args.intermediate_canvas != '4352x2904':
            parser.error('--format-profiles cannot be combined with other experiments')
        default_out = ROOT / 'build/dev/cp-hs4k-format-profiles'
        default_build = PROFILES_BUILD
    if args.enable_35k:
        if args.event_trace or args.intermediate_canvas != '4352x2904':
            parser.error('--enable-35k requires baseline canvas and no event trace')
        default_out = ROOT / 'build/dev/cp-hs4k-output-3456x2304'
        default_build = OUTPUT_35K_BUILD
    m = build_cp(args.output or default_out, include_lut=not args.no_lut,
                 abi=default_abi if args.abi is None else args.abi,
                 build_id=default_build if args.build_id is None else args.build_id,
                 overwrite=args.overwrite, event_trace=args.event_trace,
                 intermediate_canvas=args.intermediate_canvas, enable_35k=args.enable_35k,
                 format_profiles=args.format_profiles)
    print(json.dumps({
        'profile': m['profile'],
        'protocol_abi': m['protocol_abi'],
        'protocol_build': m['protocol_build'],
        'cp_sha256': m['cp_sha256'],
        'text_bytes': f"{m['text_bytes']}/{m['text_reserved_bytes']}",
        'stream_bytes': f"{m['stream_bytes']}/{m['stream_reserved_bytes']}",
        'hook_count': m['hook_count'],
        'intermediate_canvas': m['intermediate_canvas'],
    }, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
