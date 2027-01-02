"""Standalone CP firmware builder for ILCE-7M4 video extensions.

Zero legacy probe dependencies. Always compiles and links the full production
feature set onto the read-only official 6.02 CPAPP-B.BIN baseline:
  - 4K60 FULL (0x5002, tag 0xA6)
  - 3.5K Open Gate & FHD FULL multi-profile support (tags 0xA7/0xA8)
  - Independent 5.8K 1.2x PAL50 frontend (0x0882, tags 0xA9/0xAA)
  - Native VFX MLUT Custom LUT engine
  - 4-byte third-party lens filter bypass (cp_Mount_IsModelIdFiltered @ 0x997618)
  - Pure electronic shutter (Silent Mode) Phase 2 dynamic unlock (@ 0x2CC412):
      14-bit still 1/12800 s (1/3 EV) / 1/12000 s (1/2 EV),
      12-bit still 1/25600 s (1/3 EV) / 1/16000 s (1/2 EV)

Optional debug switches (--event-trace, --abi, --build-id) are preserved.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from elftools.elf.elffile import ELFFile

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
ABI_DIR = ROOT / 'tools/firmware/abi'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.common.binary_diff import sha256_bytes as sha
from tools.common.paths import DEFAULT_WSL_DISTRO, to_wsl_path
from tools.firmware.abi.abi_constants import (
    CP_BASE_VA as BASE,
    CP_EXT_CODE_VA as EXT_CODE,
    CP_EXT_CODE_BYTES as EXT_CODE_BYTES,
    CP_PROTOCOL_ABI as DEFAULT_ABI,
    CP_PROTOCOL_BUILD as HS58K_BUILD,
    CP_RAW_FMT_CTL_VA as RAW_FMT_CTL_VA,
    CP_RAWFMT_BUILD as RAWFMT_BUILD,
    CP_STREAM_BASE_VA as STREAM,
    CP_STREAM_BOUND_VA as BINDING,
    CP_STREAM_BYTES as STREAM_BYTES,
    CP_STREAM_TAIL_VA as STREAM_RESERVED_TAIL_VA,
    CP_STREAM_USABLE_BYTES as STREAM_USABLE_BYTES,
    CP_TRACE_ABI as TRACE_ABI,
    CP_TRACE_BUILD as TRACE_BUILD,
    CP_PIN_TRACE_BUILD, CP_PIN_TRACE_SLOTS, CP_PIN_TRACE_STRIDE, CP_DMM_VALID_SLOTS,
    OFFICIAL_CP_SHA256 as OFFICIAL_SHA,
)

OFFICIAL_CP = ROOT / 'build/official/extracted/nflasha8/CPAPP-B.BIN'

# Verified A7M4 6.02 initialized-data extension & .stream BSS reservation
START = 0x1044110
HELPER = 0x1044120
CODE = 0x1044220
END = 0x1046000
PAYLOAD = 0x1048000

DEFAULT_BUILD = HS58K_BUILD
DEFAULT_OUT = ROOT / 'build/dev/cp-hs58k'
TRACE_OUT = ROOT / 'build/dev/cp-hs4k-event-trace'
RAWFMT_OUT = ROOT / 'build/dev/cp-hs58k-rawfmt'
LENS_UNFILTERED_VA = 0x997618
LENS_UNFILTERED_OLD = bytes.fromhex('43f27470')
# MOVS r0,#0 / BX lr at cp_Mount_IsModelIdFiltered: disables all 12 >=0xC000 model-ID filter call sites from cold boot.
LENS_UNFILTERED_NEW = bytes.fromhex('00207047')
HS58K_SITES = (
    ('k58_zpd_scale_bridge', 0x91238a, 'b0b502af'),
    ('k58_slvsec_policy_bridge', 0x3459bc, '53f14ef6'),
    ('k58_arfocus_window_bridge', 0x9452c4, 'f0b503af'),
    ('k58_upm_mode_bridge', 0x457c9c, 'f0b503af'),
    ('k58_upm_check_bridge', 0xa24e68, 'f0b503af'),

    ('k58_zpd_range_bridge', 0x93d37a, 'f0b503af'),

    ('k58_zaf_table_bridge', 0x255FE4, '016845f21f02'),
    ('k58_defaults_bridge', 0x2562E4, '45f22001'),
    ('k58_main_descriptor_bridge', 0x255988, '016845f22002'),
    ('k58_log_index_bridge', 0x89B9EA, '4cf2b061c0f20411'),
    ('k58_lmb_100p_bridge', 0x476066, '8cf80110'),
    ('k58_clamp_divisor_freq_bridge', 0xA1E6E2, '136819b1'),
    ('k58_ec_ae_23d_bridge', 0x2E0F86, '89f83d02'),
    ('k58_ec_vd_23d_bridge', 0x7A655E, '8bf83d02'),
    ('k58_ec_ae_floor_bridge', 0x2E1E4A, '99f83812'),
    ('k58_ec_fps_238_bridge', 0x7B123E, '40f65e10'),
    ('k58_prepared_freq_bridge', 0x431324, 'caf84804'),
)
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


def run_tool(name: str, args: list, distro: str = DEFAULT_WSL_DISTRO) -> str:
    if os.name == 'nt':
        convert = lambda val: to_wsl_path(val) if isinstance(val, Path) else str(val)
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
    if raw[EXT_CODE - BASE:EXT_CODE + EXT_CODE_BYTES - BASE] != bytes(EXT_CODE_BYTES):
        raise ValueError('extended RX code window (0x110000..0x128000) is not zero')
    if struct.unpack_from('<I', raw, 0x5819A4 - BASE)[0] != 0xE3082000:
        raise ValueError('native 0x5819A4 unmap low-halfword mismatch')
    if struct.unpack_from('<I', raw, 0x5819B8 - BASE)[0] != 0xE3402012:
        raise ValueError('native 0x5819B8 unmap high-halfword mismatch')
    if struct.unpack_from('<5I', raw, 0x00D6EE9C - BASE) != (0x00108000, 0x00020000, 0x0, 0x00E81D5F, 0x00108000):
        raise ValueError('native 0x00D6EE9C SOLID BOOT memory map descriptor mismatch')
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
    ('k60_terminal_active_hfr_bridge', 0x043363C, True, 0xA1B5D3),
    ('k60_sink_local',               0x0A20550, True, 0x13CA79),
    ('k60_sink_global',              0x0A20582, True, 0xA2305D),
    ('k60_sink_extra',               0x0A2073C, True, 0x44670D),
    ('k60_splitee_pfr_guard',        0x06CE020, True, 0x6C943B),
    ('k60_splitee_pfr_guard',        0x0246CC6, True, 0x6C943B),
    ('k60_acquire_esram_guard',      0x0A24C02, True, 0x3EB7F5),
    ('k60_acquire_esram_guard',      0x0A249E0, True, 0x3EB7F5),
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
    ('k60_preview_nrv_query',          0x04539AC, True,  '72f2eefb'),
    ('k60_preview_ipl0_words',         0x012DE94, True,  'aaf169f1'),
    ('k60_preview_ipl0_coefficients',  0x06D86A8, False, '40f04781'),
    ('k60_stream_subout_gate',         0x0453384, False, '0aae00e0'),
    ('k60_pfr_read_group_row',         0x0AFF302, True,  'fdf73cf9'),
    # 0x5002 SplitEE DDX bad-pixel mapping & calibration reload invalidation
    ('k60_ddx_load_bridge',            0x07D9EA6, True,  'fff7e4fa'),
    ('k60_ddx_table_update_bridge',    0x07DDA94, False, 'f0b503af'),
    ('k60_ddx_clear_user_bridge',      0x07DA8B2, True,  '02f01cf8'),
    ('k60_ddx_find_index_bridge',      0x0319BD8, False, 'f0b503af'),
)

CACHE_KEY_SITES = (
    ('k60_preview_key_receiver', 0x02411B8, 0xE8),
    ('k60_preview_key_ipl0',     0x02412B8, 0xDC),
    ('k60_preview_key_ipl1',     0x02415FC, 0xE0),
    ('k60_preview_key_ipl2',     0x0241934, 0xE4),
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
    ('k60_mlut_vef_off_bridge',      0x04B604E, True,  'def185f7'),
    ('k60_mlut_uipc_bridge',         0x0A64ACA, True,  '00f01bf8'),
)

CLK_SITES = (
    ('k60_clk_cc1_bridge',           0x06A4E76, False, 'f0b503af'),
    ('k60_clk_devgma_bridge',        0x03D0726, True,  '51f82210'),
    ('k60_clk_devlmx_bridge',        0x06A3EFE, True,  '00f091fe'),
    ('k60_clk_devlut_bridge',        0x06A0742, True,  '82f737f5'),
)

ESHUTTER_SITES = (
    ('k60_eshutter_max_tv_bridge',   0x02CC412, True,  'b4f8b840'),
)

TRACE_SITES = (
    ('k60_cp_trace_selected', 0xA86D32, True, 0xA89C23),
    ('k60_cp_trace_final',    0xA86D7A, True, 0xA89B93),
)

PIN_TRACE_SITES = (
    ('k60_trace_hfr_share', 0x4343AE, True, 0xA32839),
    ('k60_trace_pin_send',  0x451AA2, True, 0x3EB4A5),
)

RAW_FMT_SITES = (
    ('k60_stream_bridge_rawfmt', 0x043AF50, True, '4bf80010'),
)


def build_cp(out_dir: Path, abi: int = DEFAULT_ABI,
             build_id: int = DEFAULT_BUILD, overwrite: bool = False,
             distro: str = DEFAULT_WSL_DISTRO, event_trace: bool = False,
             raw_fmt: bool = False, pin_trace: bool = False) -> dict:
    if pin_trace != (build_id == CP_PIN_TRACE_BUILD) or (pin_trace and
            (event_trace or raw_fmt or abi != DEFAULT_ABI)):
        raise ValueError('Pin tracing requires its dedicated build identity and no other debug switches')
    if event_trace and (abi, build_id) == (DEFAULT_ABI, DEFAULT_BUILD):
        raise ValueError('The CP event trace build needs its own ABI and build identity')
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

    sources = [
        'splitee/cp_pipeline.c', 'splitee/cp_splitee.c', 'splitee/cp_ddx.c', 'splitee/cp_hooks.S',
        'profiles/cp_profiles.S',
        'hs58k/cp_hs58k_catalog.c', 'hs58k/cp_hs58k_hooks.S',
        'vfx_mlut/cp_vfx_mlut.c', 'vfx_mlut/cp_vfx_mlut_hooks.S',
        'clk/cp_clk.c', 'clk/cp_clk_hooks.S',
        'eshutter/cp_eshutter_hooks.S',
    ]

    source_paths = [HERE / name for name in sources]
    boot_asm_path = HERE / 'boot/cp_boot.S'
    header_paths = [
        HERE / 'boot/cp_mem_utils.h',
        HERE / 'splitee/cp_splitee.h',
        HERE / 'splitee/cp_ddx.h',
        HERE / 'hs58k/cp_hs58k_catalog.h',
        ABI_DIR / 'wire_format_abi.h',
        ABI_DIR / 'lut_uipc_abi.h',
        ABI_DIR / 'clk_abi.h',
        ABI_DIR / 'cp_diag_abi.h',
    ]
    if event_trace:
        source_paths += [HERE / 'extras/cp_trace_hooks.S', HERE / 'extras/cp_event_trace.c']
        header_paths += [HERE / 'extras/cp_event_trace.h', HERE / 'extras/event_trace_wire.h']
    inputs = {p.relative_to(ROOT).as_posix(): sha(p.read_bytes())
              for p in (*source_paths, boot_asm_path, *header_paths)}

    cflags = [
        '-Oz', '-mcpu=cortex-a9', '-mthumb', '-mfloat-abi=soft', '-mgeneral-regs-only',
        '-ffreestanding', '-fno-builtin', '-fno-stack-protector', '-fno-unwind-tables',
        '-fno-asynchronous-unwind-tables', '-fno-jump-tables', '-ffunction-sections',
        '-fdata-sections', '-fmerge-all-constants', '-flto', '-fstack-usage', '-Wall', '-Wextra', '-Werror',
        f'-DK60_RT_ABI={abi}u', f'-DK60_RT_BUILD={build_id}u',
        '-I', ABI_DIR, '-I', HERE / 'boot', '-I', HERE / 'splitee',
        '-I', HERE / 'hs58k', '-I', HERE / 'extras',
    ]
    if event_trace:
        cflags += ['-DK60_CP_EVENT_TRACE']
    if raw_fmt:
        cflags += ['-DK60_RAW_FMT_HOOK']
    if pin_trace:
        # GCC 14.2 Thumb layout for the instrumented build only. Keep the
        # existing linker limits and the same size tests as the lean build.
        cflags += ['-fno-tree-tail-merge', '-fno-reorder-blocks', '-fno-move-loop-invariants',
                   '-fno-tree-dominator-opts', '-fno-tree-sra',
                   '-DK60_PIN_TRACE', f'-DDMM_VALID_SLOTS={CP_DMM_VALID_SLOTS}',
                   f'-DPIN_TRACE_SLOTS={CP_PIN_TRACE_SLOTS}',
                   f'-DPIN_TRACE_STRIDE={CP_PIN_TRACE_STRIDE}']
    objs = []
    for path in source_paths:
        obj = res_dir / (path.name + '.o')
        objs.append(obj)
        run_tool('arm-none-eabi-gcc', ['-c', *cflags, '-o', obj, path], distro)

    bl_sites = CORE_BL_SITES + (TRACE_SITES if event_trace else ())
    if pin_trace:
        bl_sites += PIN_TRACE_SITES
    roots = [
        *(s[0] for s in HS58K_SITES),
        'k58_stage_bytes',
        'k58_seamless_group_bridge',
        'k58_tune',
        'k822_ipl0_2_ptr',
        'k60_stream_query',
        'k60_ddx_project',
        'k60_ddx_select',
        *(s[0] for s in bl_sites),
        *(s[0] for s in CORE_HEX_SITES),
        *(s[0] for s in PROFILES_SITES),
        *(s[0] for s in CACHE_KEY_SITES),
        *(s[0] for s in MLUT_SITES),
        *(s[0] for s in CLK_SITES),
        *(s[0] for s in ESHUTTER_SITES),
        *(s[0] for s in (RAW_FMT_SITES if raw_fmt else ())),
    ]
    stream_code_limit = STREAM_RESERVED_TAIL_VA - STREAM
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
        '    *(.text.k58_hooks)\n'
        f'    *(.text.rc_prepare) *(.text.pfr_dmm) *(.text.subout2_gate) *(.text.mode_preflight) *(.text.vfx_mlut_bridges) *(.text.clk_bridges) *(.text.eshutter_bridges) {trace_sec}\n'
        '    *(.text.vd_reference)\n'
        '  }\n'
        f'  .ext_code {EXT_CODE:#x} : {{ *(.text*) *(.rodata*) }}\n'
        f'  .stream {STREAM:#x} : {{ *(.stream*) }}\n'
        f'  .bss {BINDING:#x} (NOLOAD) : {{ *(.bss.bound) *(.bss*) *(COMMON) }}\n'
        '  .data : { *(.data*) }\n'
        f'  ASSERT(ADDR(.text) + SIZEOF(.text) <= {END:#x}, "resident .text overflow")\n'
        f'  ASSERT(SIZEOF(.ext_code) <= {EXT_CODE_BYTES:#x}, "resident .ext_code overflow")\n'
        f'  ASSERT(SIZEOF(.stream) <= {stream_code_limit:#x}, "resident .stream overflow")\n'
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
        symbols = {s.name: s['st_value'] for s in syms if s.name.startswith(('k60_', 'k58_', 'k822_'))}
        assert symbols['k60_stream_bound'] == BINDING, hex(symbols['k60_stream_bound'])

    blobs = {}
    for sec in ('text', 'ext_code', 'stream'):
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
    run_tool('arm-none-eabi-as', ['-march=armv7-a', '-o', boot_dir / 'boot.o', boot_asm_path], distro)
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
        # Keep 0x00110000..0x00128000 (.ext_code RX window) mapped and executable past
        # both 0x581900 late unmap (shrink unmap[0] 0x0..0x128000 -> 0x0..0x110000) AND
        # loc_5788D0 SOLID static memory map table 0x00D6EE60 entry [3] 'BOOT'
        # (shrink BOOT.size 0x20000 -> 0x8000 so sub_5783E0 only maps 0x108000..0x10FFFF
        # as RW+XN=1 and does not overwrite 0x110000..0x127FFF to non-executable 0x41F).
        (0x5819A4, struct.pack('<I', 0xE3002000)),
        (0x5819B8, struct.pack('<I', 0xE3402011)),
        (0x00D6EEA0, struct.pack('<I', 0x00008000)),
        (EXT_CODE, blobs['ext_code']),
        (START, bytes(extension)),
        (PAYLOAD, blobs['stream'] + bytes(STREAM_BYTES - len(blobs['stream']))),
    ]

    for name, va, is_bl, orig_target in bl_sites:
        before = thumb_branch(va, orig_target, is_bl)
        assert raw[va - BASE:va - BASE + 4] == before, (name, hex(va))
        edits.append((va, thumb_branch(va, symbols[name], is_bl)))

    hex_sites = CORE_HEX_SITES + PROFILES_SITES + MLUT_SITES + CLK_SITES + ESHUTTER_SITES + (RAW_FMT_SITES if raw_fmt else ())
    for name, va, is_bl, old_hex in hex_sites:
        before = bytes.fromhex(old_hex)
        if len(before) != 4:
            raise ValueError(f'{name} @ {va:#x}: expected 4-byte old_hex, got {len(before)} B')
        assert raw[va - BASE:va - BASE + 4] == before, (name, hex(va))
        edits.append((va, thumb_branch(va, symbols[name], is_bl)))

    for name, va, off in CACHE_KEY_SITES:
        before = bytes.fromhex('286ac4f8') + bytes((off, 0))
        assert raw[va - BASE:va - BASE + 6] == before, (name, hex(va))
        edits.append((va, thumb_branch(va, symbols[name], False) + bytes.fromhex('00bf')))

    for va in (0xBF27FC, 0xBF28B0):
        assert raw[va - BASE:va - BASE + 4] == struct.pack('<I', 0x6C9145), hex(va)
        edits.append((va, struct.pack('<I', symbols['k60_stream_query'] | 1)))

    for name, va, expected in HS58K_SITES:
        old = bytes.fromhex(expected)
        assert raw[va-BASE:va-BASE+len(old)] == old, (name, hex(va))
        edits.append((va, thumb_branch(va, symbols[name]) + bytes.fromhex('00bf')*((len(old)-4)//2)))
    va = 0xC98314
    assert raw[va-BASE:va-BASE+4] == struct.pack('<I',0x89AA87)
    edits.append((va,struct.pack('<I',symbols['k58_stage_bytes']|1)))
    va = 0xC9831C
    assert raw[va-BASE:va-BASE+4] == struct.pack('<I',0x89ACCD)
    edits.append((va,struct.pack('<I',symbols['k58_seamless_group_bridge']|1)))

    # Hide private catalog indices 30..33 (0x0882/0x0822/0x0823/0x5220) from native
    # cp_IMX710_IsModeSupported (0x89B4CC -> 0x89B4F2: CMP R0,#0xFF; IT NE -> CMP R0,#30; IT CC)
    # so stock cp_BuildModePlanByDecisionType (21 call sites) never selects a naked 0x5220
    # without our SplitEE vtable hooks.
    va = 0x89B4F2
    assert raw[va - BASE:va - BASE + 4] == bytes.fromhex('ff2818bf'), hex(va)
    edits.append((va, bytes.fromhex('1e2838bf')))

    # Register custom SplitEE output resolutions in the 3 unused ROM slots [13..15]
    # of Sony's native STP picture table (0x0100C454 + r10*0x300, r9=1 progressive,
    # r10=0..6 all 7 gamma/color-space groups) so pbl_stp_set_func_picture (0x4b0cfc)
    # and sub_A8D834 accept 0x5220 (3200x1792), 0x0822 (3840x2560), and 0x0823 (3456x2304)
    # natively instead of returning STP_ERR:-14.
    stp_custom_wh = ((3200, 1792), (3840, 2560), (3456, 2304))
    stp_empty_slot = b'\xff' * 8 + b'\x00' * 40
    for r10 in range(7):
        tbl_va = 0x0100C454 + r10 * 0x300
        gamma_tail = raw[tbl_va - BASE + 6 * 0x30 + 36 : tbl_va - BASE + 6 * 0x30 + 48]
        slot_va = tbl_va + 13 * 0x30
        assert raw[slot_va - BASE : slot_va - BASE + 3 * 0x30] == stp_empty_slot * 3, hex(slot_va)
        rows = bytearray()
        for w, h in stp_custom_wh:
            assert (w & 15) == 0 and (h & 15) == 0 and (h // 16) % 16 == 0
            mb_x, mb_y = w // 16, h // 16
            p2 = ((mb_y & ~3) << 6) + (mb_x >> 2)
            rows += struct.pack(
                '<18H',
                w, h, w, h,
                0, 1, 0, 1,        # allow 2-IP & 4-IP (matches stock 3840x2160/4096x2160)
                5, 0, mb_x, mb_y,
                180, 0, p2, mb_y // 16, 4, mb_y - 1,
            ) + gamma_tail
        edits.append((slot_va, bytes(rows)))

    # Apply non-overlapping edits and verify reversible patch invariant
    candidate = bytearray(raw)
    changes, spans = [], []
    for va, data in edits:
        off, hi = va - BASE, va - BASE + len(data)
        assert hi <= len(raw) and all(hi <= lo or off >= end for lo, end in spans), hex(va)
        spans.append((off, hi))
        changes.append({'va': hex(va), 'file': hex(off), 'old_hex': raw[off:hi].hex(), 'new_hex': data.hex()})
        candidate[off:hi] = data
    off = LENS_UNFILTERED_VA - BASE
    hi = off + len(LENS_UNFILTERED_OLD)
    if (candidate[off:hi] != LENS_UNFILTERED_OLD or len(LENS_UNFILTERED_NEW) != hi - off or
            any(lo < hi and off < end for lo, end in spans)):
        raise ValueError('lens-unfiltered instruction guard or overlap mismatch')
    candidate[off:hi] = LENS_UNFILTERED_NEW
    spans.append((off, hi))
    changes.append({'va': hex(LENS_UNFILTERED_VA), 'file': hex(off),
                    'old_hex': LENS_UNFILTERED_OLD.hex(), 'new_hex': LENS_UNFILTERED_NEW.hex()})
    hook_count = len(changes) - 18
    restored = bytearray(candidate)
    for c in changes:
        off = int(c['file'], 16)
        old = bytes.fromhex(c['old_hex'])
        restored[off:off + len(old)] = old
    assert restored == raw

    suffix = ('trace-' if event_trace else '') + ('rawfmt-' if raw_fmt else '')
    if pin_trace:
        suffix = 'pin-trace-'
    out_name = f'CPAPP-B.hs4k-lut-lean-{suffix}v{abi}.BIN'
    (out_dir / out_name).write_bytes(candidate)
    inputs[Path(__file__).resolve().relative_to(ROOT).as_posix()] = sha(Path(__file__).read_bytes())

    manifest = {
        'schema': 2,
        'profile': 'hs4k-lean-lut',
        'input_sha256': OFFICIAL_SHA,
        'cp_sha256': sha(candidate),
        'cp_bytes': len(candidate),
        'output': out_name,
        'protocol_abi': abi,
        'protocol_build': hex(build_id),
        'hevc_hs4k': True,
        'vfx_mlut_custom_lut': True,
        'movie_format_tag': 0xA6,
        'movie_format_tag_offset': 19,
        'intermediate_canvas': {'width': 4352,
                                'height': 2904,
                                'family_offset': 76, 'family_bytes': 6956,
                                'input_target_offset': 252,
                                'scope': 'SplitEE intermediate only; final output follows existing CP RAM policy'},
        'full_movie_sysfr': [0, 1],
        'yc_delivery_pins': [0, 1, 2, 3],
        'diag_bound_va': hex(BINDING),
        'text_va': hex(CODE),
        'text_bytes': len(blobs['text']),
        'text_reserved_bytes': END - CODE,
        'ext_code_va': hex(EXT_CODE),
        'ext_code_bytes': len(blobs['ext_code']),
        'ext_code_reserved_bytes': EXT_CODE_BYTES,
        'stream_va': hex(STREAM),
        'stream_storage': hex(PAYLOAD),
        'stream_bytes': len(blobs['stream']),
        'stream_usable_bytes': STREAM_USABLE_BYTES,
        'stream_reserved_bytes': STREAM_BYTES,
        'hook_count': hook_count,
        'lens_unfiltered': True,
        'eshutter_12800': {
            'hook_va': '0x2cc412',
            'silent_mode_off': '0x4a8',
            'step_mode_off': '0x350',
            'max_tv_third_ev': '0x1daa',
            'max_tv_half_ev': '0x1d80',
            'max_tv_12bit_third_ev': '0x1eaa',
            'max_tv_12bit_half_ev': '0x1e00',
            'still_12bit_cap_va': '0x0143c738',
            'format_snapshot_b_va': '0x011cf970',
            'nominal': '14-bit: 1/12800 (1/3 EV), 1/12000 (1/2 EV); 12-bit: 1/25600 (1/3 EV), 1/16000 (1/2 EV)',
        },
        'parts': {
            'resident': {'symbols': symbols, 'bytes': len(blobs['text']), 'sha256': sha(blobs['text'])},
            'ext_code': {'bytes': len(blobs['ext_code']), 'sha256': sha(blobs['ext_code'])},
        },
        'changes': changes,
        'inputs': inputs,
        'format_profiles': [
            {'tag': tag, 'code': code, 'width': w, 'height': h, 'wh': hex(w | h << 16)}
            for tag, code, w, h in ((0xA6, 2, 3840, 2160), (0xA7, 3, 3456, 2304), (0xA8, 4, 1920, 1080))
        ],
        'hs58k': dict(mode='0x0882', catalog_index=30, tags=[0xA9,0xAA],
            sensor_scan=[7008,3240], receiver=[5760,3240], crop_left=448,
            ee_intermediate=[3840,2160], outputs=[[3840,2160],[1920,1080]],
            fps=50, standard='PAL'),
        's35_og': dict(mode='0x0822', catalog_index=31, tags=[0xAB],
            sensor_scan=[5024,3350], receiver=[5024,3350], x_orig=992, y_orig=660,
            ee_intermediate=[4336,2890], outputs=[[3840,2560]],
            fps=50, standard='PAL'),
        's35_35k_og': dict(mode='0x0823', catalog_index=32, tags=[0xA5],
            sensor_scan=[4672,3114], receiver=[4672,3114], x_orig=1168, y_orig=778,
            ee_intermediate=[4336,2890], outputs=[[3456,2304]],
            fps=[50, 60], standard='PAL/NTSC'),
        'k32_100p': dict(mode='0x5220', catalog_index=33, tags=[0xAC],
            sensor_scan=[3200,1792], receiver=[3200,1792], x_orig=152, y_orig=268,
            ee_intermediate=[3200,1792], outputs=[[3200,1792]],
            fps=100, standard='PAL'),
    }
    if pin_trace:
        manifest['pin_trace'] = dict(
            schema='slot-gen-v2', valid_slots=CP_DMM_VALID_SLOTS,
            slots=CP_PIN_TRACE_SLOTS, stride=CP_PIN_TRACE_STRIDE,
            address='hs4k_bound + diag.state_bytes',
            extra_allocation_bytes=CP_PIN_TRACE_SLOTS * CP_PIN_TRACE_STRIDE,
            hooks=[hex(site[1]) for site in PIN_TRACE_SITES])
    if event_trace:
        manifest['cp_event_trace'] = {
            'producer': 2, 'format': 'CPTRACE1', 'alignment': 64,
            'ring_address': 'align_up(hs4k_bound + diag.state_bytes, 64)',
            'extra_allocation_bytes': 0x18BF, 'completion_owner_va': '0x11e6040',
            'hooks': [hex(site[1]) for site in TRACE_SITES],
        }
    if raw_fmt:
        manifest['raw_fmt_hook'] = {
            'va': hex(RAW_FMT_SITES[0][1]),
            'ctl_va': hex(RAW_FMT_CTL_VA),
            'ctl_bytes': 12,
            'formats': [6, 13, 14, 15, 16],
        }
    (out_dir / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--abi', type=int)
    parser.add_argument('--build-id', type=lambda s: int(s, 0))
    parser.add_argument('--event-trace', action='store_true', help='Include the optional CP task completion event ring')
    parser.add_argument('--pin-trace', action='store_true', help='Trace Pin 0 and HFR references by DMM slot')
    parser.add_argument('--raw-fmt', action='store_true',
                        help='Include dynamic Layer 1 RAW format override hook at 0x43AF50 (ctl at 0x1567FF0)')
    parser.add_argument('--overwrite', action='store_true')
    args = parser.parse_args()
    default_out, default_abi, default_build = ((TRACE_OUT, TRACE_ABI, TRACE_BUILD) if args.event_trace
                                               else (DEFAULT_OUT, DEFAULT_ABI, DEFAULT_BUILD))
    if args.raw_fmt:
        default_out = (ROOT / 'build/dev/cp-hs58k-trace-rawfmt') if args.event_trace else RAWFMT_OUT
        default_build = RAWFMT_BUILD if not args.event_trace else TRACE_BUILD
    if args.pin_trace:
        default_out, default_build = ROOT / 'build/dev/cp-pin-trace', CP_PIN_TRACE_BUILD
    m = build_cp(args.output or default_out,
                 abi=default_abi if args.abi is None else args.abi,
                 build_id=default_build if args.build_id is None else args.build_id,
                 overwrite=args.overwrite, event_trace=args.event_trace,
                 raw_fmt=args.raw_fmt, pin_trace=args.pin_trace)
    print(json.dumps({
        'profile': m['profile'],
        'protocol_abi': m['protocol_abi'],
        'protocol_build': m['protocol_build'],
        'cp_sha256': m['cp_sha256'],
        'text_bytes': f"{m['text_bytes']}/{m['text_reserved_bytes']}",
        'ext_code_bytes': f"{m['ext_code_bytes']}/{m['ext_code_reserved_bytes']}",
        'stream_bytes': f"{m['stream_bytes']}/{m['stream_usable_bytes']} (reserved {m['stream_reserved_bytes']})",
        'hook_count': m['hook_count'],
    }, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
