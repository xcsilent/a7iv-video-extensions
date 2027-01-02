"""Build clean Zero-8K AP (Official 6.02 appFw.so + Custom LUT + 6-Profile Extended Format + libmpr.so 3.5K OG / S35 4K 3:2).

Zero retired-8K (format=5) hooks, zero UXC file modifications, zero added .rela.dyn.
Outputs:
  - <output>/lib/appFw.so   (Official 6.02 + Custom LUT + Extended Format 0xA5..0xAB + AV-CAM.BIN auto-patch)
  - <output>/lib/libmpr.so  (Official 6.02 + PH1.p_memsz 0x164A48 + 3.5K OG / S35 4K 3:2 recording & playback patches)
  - <output>/manifest.json
"""

import argparse
from io import BytesIO
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from elftools.elf.elffile import ELFFile
from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
ABI_DIR = ROOT / 'tools/firmware/abi'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.common.binary_diff import sha256_bytes as sha
from tools.common.paths import DEFAULT_WSL_DISTRO, to_wsl_path
from tools.firmware.abi.abi_constants import (
    CP_PROTOCOL_ABI,
    CP_PROTOCOL_BUILD,
    OFFICIAL_APPFW_SHA256,
    OFFICIAL_LIBMPR_SHA256,
)

OFFICIAL_APPFW = ROOT / 'build/official/extracted/nflasha15/lib/appFw.so'
OFFICIAL_LIBMPR = ROOT / 'build/official/extracted/nflasha15/lib/libmpr.so'
LIBMPR_OG_PLAN = HERE / 'open_gate/libmpr_iso_35k.json'
LIBMPR_GYRO_100P_C = HERE / 'open_gate/libmpr_gyro_100p.c'
AV_CAM_OG_PLAN = HERE / 'open_gate/av_cam_iso_35k.json'
DEFAULT_OUTPUT = ROOT / 'build/dev/ap-lut-dev'
AP_LUT_UIPC_C = HERE / 'lut/ap_lut_uipc.c'
AP_EXT_MENU_C = HERE / 'ext_menu/ap_ext_menu.c'

# Verified 0-xref dead debug printer sub_25D6D4 (0x25D6D4..0x25E718, 4164 B) in official 6.02 libmpr.so
LIBMPR_GYRO_SLOT_VA = 0x25D6D4
LIBMPR_GYRO_SLOT_MAX = 0x1044
LIBMPR_GYRO_SLOT_PRE = 'fd7bbaa9fd030091'

# Whole dead functions, including interiors: zero external IDA xrefs on AP6.02.
EXT_SLOTS = (
    ('ext_init', 0x320E15C, 0x918, 'fd7bb4a9fd030091'),
    ('ext_display', 0x354B498, 0x498, 'ff0740d1ff4301d1'),
    ('ext_callbacks', 0x27D568C, 0x658, 'ff1f40d101008052'),
    ('ext_bb', 0x3209AA4, 0x218, 'fd7bb6a9040080d2'),
    ('ext_raw_ui', 0x272B608, 0x280, 'fd7bb7a9fd030091'),
    ('ext_procam', 0x31761C4, 0x1DE8, 'ff4305d142440190'),
    ('ext_hud_a', 0x379BFFC, 0xD80, 'ff431fd1fd7bbaa9'),
    ('ext_hud_b', 0x37ABF60, 0x60C, 'ffc309d1fd7bb9a9'),
    ('ext_m1_a', 0x37A39B8, 0x430, 'fd7bb9a9fd030091'),
    ('ext_m1_b', 0x37A2D40, 0x410, 'fd7baea9fd030091'),
    ('ext_aux', 0x379F570, 0xA68, 'ffc30ed1fd7bbaa9'),
    ('ext_ntsc', 0x37A05BC, 0x50C, 'fd7ba2a9fd030091'),
    ('ext_48p_a', 0x37AC698, 0x484, 'fd7ba7a9fd030091'),
    ('ext_48p_b', 0x379D2A0, 0x350, 'fd7ba5a9fd030091'),
)
EXT_BSS_VA, EXT_BSS_END = 0x8F60000, 0x8F61000

# Verified dead/owned slots in model_user_lut_files.cpp for AP->CP LUT UIPC + S-Log3 ISP bridge
LUT_MAIN_VA,  LUT_MAIN_MAX  = 0x313A6FC, 0xF8
LUT_USER_VA,  LUT_USER_MAX  = 0x313A620, 0x50
LUT_BOOT1_VA, LUT_BOOT1_MAX = 0x313AA10, 0x64
LUT_BOOT2_VA, LUT_BOOT2_MAX = 0x313ADB0, 0x64
LUT_BOOT3_VA, LUT_BOOT3_MAX = 0x313B134, 0x64
LUT_BOOT4_VA, LUT_BOOT4_MAX = 0x313BA84, 0x64
LUT_BOOT5_VA, LUT_BOOT5_MAX = 0x313AAEC, 0x44
LUT_BOOT6_VA, LUT_BOOT6_MAX = 0x313AA84, 0x2C
LUT_ISO_VA,   LUT_ISO_MAX   = 0x313ABE8, 0x70
LUT_ISO2_VA,  LUT_ISO2_MAX  = 0x313B1E8, 0x6C
LUT_ISO3_VA,  LUT_ISO3_MAX  = 0x313AB3C, 0x68
LUT_ISO4_VA,  LUT_ISO4_MAX  = 0x313B260, 0x68
LUT_ISP_VA,   LUT_ISP_MAX   = 0x313AE70, 0x16C
LUT_PARAM_VA, LUT_PARAM_MAX = 0x313AFE4, 0xE4
LUT_SYNC_VA,  LUT_SYNC_MAX  = 0x313B2D4, 0xA8
LUT_HOOKS_VA, LUT_HOOKS_MAX = 0x313B3CC, 0x9C
LUT_BULK_VA,  LUT_BULK_MAX  = 0x313B83C, 0x80
LUT_LIVE_VA,  LUT_LIVE_MAX  = 0x3137FE0, 0x7C
LUT_DISP_VA,  LUT_DISP_MAX  = 0x3158610, 0x48
LUT_PB_VA,    LUT_PB_MAX    = 0x315A9A4, 0x2A4
LUT_EI_VA,    LUT_EI_MAX    = 0x3196A54, 0x28C
LUT_EI2_VA,   LUT_EI2_MAX   = 0x3185F4C, 0x1F8
LUT_ISP_BSS_VA              = 0x8F5FFD0  # 16 B owned tail BSS in PT_LOAD[1]

STUB_SET_DISPLAY_LUT_VA    = 0x35E7A60
STUB_SET_LUT_PARAM_VA      = 0x35E7A68
STUB_APPLY_LUT_VA          = 0x35E7A70
STUB_SET_USER_LUT_VA       = 0x35E7A78
STUB_SET_EXPOSURE_INDEX_VA = 0x35E7C68
STUB_BB_SET_LUT_VA         = 0x35BF0D4
STUB_BB_SET_LOOKNAME_VA = 0x35BF0E4
STUB_BB_SET_GAMUT_VA    = 0x35BF0F4
SEQ_LUT_MEM_ALLOC_VA    = 0x321C5A0
PP_CLAMP_CALL_VA        = 0x35F4A60
PP_CLAMP4063_CALL_VA    = 0x35EE5B0
PP_TRACE_CALL_VA        = 0x35F4A74
CL_TRACE_CALL_VA        = 0x35F5560
ISO_TRACE_CALL_VA       = 0x35F66FC
ISO_POST_CALL_VA        = 0x35A0974
DRO_TRACE_CALL_VA       = 0x35F7CBC
BULK4063_TRACE_VA       = 0x35EEE70
BULK4063_POST_CALL_VA   = 0x359EFB4

MENU_COL19_PATCHES = (
    ('LogShootSet_0x9b',      0x59586C0),
    ('LogShooting_0x9c',      0x590AB2A),
    ('ColorGamut_0x9d',       0x58FF05A),
    ('EmbedLutFile_0x9e',     0x5910A3A),
    ('SelectLUT_0x1f5',       0x5907342),
    ('ManageUserLUT_0x1f6',   0x5928AB0),
    ('ManageUserLUT_1_0x1f7', 0x592F002),
    ('ManageUserLUT_2_0x1f8', 0x592AE4A),
    ('DisplayLUT_0x43c',      0x5904962),
    ('BaseISO_0x1c4',         0x5902A52),
    ('SwitchEI_0x1c5',        0x591FC7A),
    ('EI_Auto_0x1c6',         0x5947FCA),
    ('EI_Low_0x1c7',          0x594336A),
    ('EI_High_0x1c8',         0x594808A),
)

MENU_OPT_COL19_GROUPS = (
    ('LogShooting_opt',    0x404B470, (0, 2, 3, 4)),
    ('ColorGamut_opt',     0x4032AF0, range(0, 3)),
    ('EmbedLutFile_opt',   0x4051E70, range(0, 3)),
    ('PictureProfile_opt', 0x3FEEC70, range(12, 16)),
    ('SelectLUT_opt',      0x3FD6170, range(0, 19)),
    ('DisplayLUT_opt',     0x3FD1970, range(0, 2)),
    ('BaseISO_opt',        0x3FCFC70, (0, 2, 4)),
    ('SwitchEI_opt',       0x4009570, range(0, 6)),
    ('EI_Auto_opt',        0x4034C70, range(1, 20)),
    ('EI_Low_opt',         0x4031CF0, range(1, 14)),
    ('EI_High_opt',        0x4035970, range(1, 14)),
    # Electronic Shutter Phase 2 OSD wheel/menu visibility (rows 5505=1/10000..5511=1/25600;
    # still dynamically gated by sub_1C47F10..40 -> ap_ShutterSpeed_IsValueInRange against CP live max & EV step).
    ('ShutterSpeed_opt',   0x404F770, range(0, 7)),
)

# Exact 4-byte 800/3200 calibration & Cine EI UI patches (zero UXC modification;
# reuses stock "ISO 3200" ResID 0x0200A062 and EI_Low[13] "3200" icon ResIDs 0x02000376/0x02002CBE).
CINE_EI_BASE3200_PATCHES = (
    ('extern_BASE_ISO_3200',         0x02E883E4, 0x52864001, 0x52819001),
    ('BaseISO_452_row2_ISO3200',     0x03FCFD78, 0x0200A0A6, 0x0200A062),
    ('BaseISO_452_row2_ico1_3200',   0x03FCFD90, 0x02000378, 0x02000376),
    ('BaseISO_452_row2_ico2_3200',   0x03FCFD94, 0x02002CBF, 0x02002CBE),
    ('Main1_BaseISO_High3200',       0x0244272C, 0x5289E460, 0x52806EC0),  # MOV W0, #0x0376 (0x02000376 "3200" vs 0x02004F23 "4000")
    ('ResolveHighBaseIso_20',        0x01C0D888, 0x7100541F, 0x7100501F),
    ('EiHeader_sub223748C_Low800',   0x022374AC, 0xB94B3001, 0x528000E1),  # MOV W1, #7  (word_43129D8[7]=800)
    ('EiHeader_sub223748C_High3200', 0x02237528, 0xB94B6801, 0x528001A1),  # MOV W1, #13 (word_43129D8[13]=3200)
    ('EiHeader_sub241072C_Low800',   0x02410748, 0xB97B4801, 0x528000E1),  # MOV W1, #7  (word_4362CD0[7]=800)
    ('EiHeader_sub241072C_High3200', 0x024107C4, 0xB97B8001, 0x528001A1),  # MOV W1, #13 (word_4362CD0[13]=3200)
)

# Live View HUD per-widget col19 (ILCE-7M4) visibility flags (single byte 0x00 -> 0x01 in .rodata):
#   - scr0132_0002 (Standard Movie Live View, gated by 0x2195FF0):
#       [365] No699_CineEIBaseISO (pos 361,455 bottom bar) & [367] No893_LUTIcon (pos 453,32 matching col1/col19 SLogDispAssist)
#   - scr0132_0001 (All-Info Live View, gated by 0x21853A0):
#       [420] No1322_BackgroundOfCineEIForMovieModeIcon, [421] No1148_CineEIBaseISO, [423] No1567_LUTIcon (pos 512,43)
HUD_WIDGET_COL19_PATCHES = (
    ('scr0132_0002_No699_CineEIBaseISO',  0x042F07B3),
    ('scr0132_0002_No893_LUTIcon',        0x042F0243),
    ('scr0132_0001_No1322_CineEIBg',      0x042EB0F3),
    ('scr0132_0001_No1148_CineEIBaseISO', 0x042E8A53),
    ('scr0132_0001_No1567_LUTIcon',       0x042E84E3),
)

# Main1 (主1) Movie shooting-setting tile slots (off_5A5D5B0, Movie col19 at desc_va + 172 + 19*8 = +324):
# Enables mutually exclusive Cine EI / LUT tiles matching reference col1/col17/col18 so Main1 right column
# and bottom LUT slots populate cleanly instead of going blank when Log Shooting / Cine EI is enabled.
MAIN1_TILE_COL19_PATCHES = (
    ('Main1_BaseISO_0x1b8',    0x058FE878, 0x058FE9BC, 440,  1, 7),
    ('Main1_ISO_EI_0x52c',     0x059061E0, 0x05906324, 1324, 1, 8),
    ('Main1_SelectLUT_0x1e9',  0x05900E48, 0x05900F8C, 489,  1, 11),
    ('Main1_DisplayLUT_0x429', 0x058FED58, 0x058FEE9C, 1065, 1, 15),
)

# Fn Menu Setting table (dword_3EFB588): *item_ea is func_id; 3-byte flags at item_va + 4 + col*3 = (Still, Movie, PB).
# Matches reference col1/col17/col18 so Movie Fn Menu Setting offers ISO/EI, Base ISO, Select LUT, and Display LUT.
# Intentionally preserves stock A7M4 Movie ISO (0x1c0) alongside ISO/EI (0x542) so existing factory NVRAM Fn
# assignments stay functional without requiring users to manually rebind after upgrade.
FN_MENU_MOVIE_FLAGS = bytes((0, 1, 0))
FN_MENU_COL19_PATCHES = (
    ('Fn_ISO_EI_0x542',     0x03F011D8, 0x03F01215, 0x542, FN_MENU_MOVIE_FLAGS),
    ('Fn_BaseISO_0x1c4',    0x03F01218, 0x03F01255, 0x1C4, FN_MENU_MOVIE_FLAGS),
    ('Fn_SelectLUT_0x1f5',  0x03F03314, 0x03F03351, 0x1F5, FN_MENU_MOVIE_FLAGS),
    ('Fn_DisplayLUT_0x43c', 0x03F13F64, 0x03F13FA1, 0x43C, FN_MENU_MOVIE_FLAGS),
)

# Third-party battery soft-cert bypass (infra_wrapper_upm_callback_battery_level @ 0x3642438):
# Replace the 4 LDRSB wX, [x19, #0x20] reads with MOV wX, #1 (BL_CERTIFICATION_STATUS_OK).
# Preserves shared tail CMP/CSET at 0x3642648/0x36427F8 (vertical grip +0xD on notify 220)
# and leaves all kernel/hardware safety shutdowns in upm.ko untouched.
BATTERY_CERT_BYPASS_PATCHES = (
    ('single_main_cert', 0x03642634, 0x39C08261, 0x52800021),
    ('single_sub_cert',  0x03642738, 0x39C08261, 0x52800021),
    ('dual_main_cert',   0x036427E4, 0x39C08260, 0x52800020),
    ('dual_sub_cert',    0x036428E4, 0x39C08260, 0x52800020),
)

# Custom Key/Dial Set table (dword_3F1DBC8): *item_ea is menu_id; 14-byte flags at item_va + 4 + col*14
# Layout: [0..5]=Still (menu_type 8..13), [6..11]=Movie (14..19), [12..13]=Playback (20..21).
# Matches reference LUT/Cine-EI models (col 1, 17, 18), while intentionally keeping stock A7M4 Movie ISO (0x1c0)
# enabled so existing NVRAM custom-key/wheel ISO bindings continue to work out of the box.
CUSTOM_KEY_MOVIE_FLAGS = bytes((0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 1, 0, 0))
CUSTOM_KEY_MOVIE_DIAL_FLAGS = bytes((0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 1, 1, 0, 0))
CUSTOM_KEY_MOVIE_PB_FLAGS = bytes((0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 1, 1, 1))
CUSTOM_KEY_COL19_PATCHES = (
    ('DisplayLUTSwitch_0x59c', 0x3F9E5BC, 0x3F9E6CA, CUSTOM_KEY_MOVIE_PB_FLAGS),
    ('SelectLUT_0x1f5',        0x3F44E90, 0x3F44F9E, CUSTOM_KEY_MOVIE_FLAGS),
    ('ISO_EI_0x542',           0x3F3B658, 0x3F3B766, CUSTOM_KEY_MOVIE_DIAL_FLAGS),
    ('BaseISOSwitch_0x543',    0x3F3B890, 0x3F3B99E, CUSTOM_KEY_MOVIE_FLAGS),
)

OFF_560C110 = 0x560C110
FN_UNAVAIL = 0x294FF0C
HAITA_PRMID_LIMITS = (
    (1438, 'setting_log_shooting',                    4),
    (1439, 'setting_gamut',                           3),
    (1440, 'setting_embed_lut_file',                  3),
    (1636, 'setting_base_iso',                        3),
    (1637, 'setting_base_iso_switch_ei',             15),
    (1638, 'setting_exposure_index_base_iso_auto',   26),
    (1639, 'setting_exposure_index_base_iso_low',    14),
    (1640, 'setting_exposure_index_base_iso_high',   26),
    (1683, 'setting_select_lut',                     19),
    (2068, 'setting_apply_lut',                       2),
    (7820, 'cube_file_import_req',                   19),
    (8075, 'setting_base_sensitivity',                3),
    (8076, 'setting_pplut1_link',                    19),
    (8077, 'setting_pplut2_link',                    19),
    (8078, 'setting_pplut3_link',                    19),
    (8079, 'setting_pplut4_link',                    19),
    (8085, 'setting_ei_ev_offset_auto',              13),
    (8086, 'setting_ei_ev_offset_low',               13),
    (8087, 'setting_ei_ev_offset_high',              13),
)

PP_TABLE_VA    = 0x4AB7CB0
STR_LUT_AAA_VA = 0x4B95C59
STR_LUT_DIR_VA = 0x4B95C6B
UX_LAYER_AAA_VA = 0x4B95C67  # appFw 0x1869A84 reads "AAA" from the end of the path
LUT_DIRS = {'setting': '/setting/lut', 'cert': '/cert/lut', 'cert-link': '/usr/data/lut'}
MOUNT_LUT_VA   = 0x313A8E8
UMOUNT_LUT_VA  = 0x313A938
PLT_MKDIR_VA   = 0x1717FA0


# sha imported from tools.common.binary_diff


def encode_adrp(pc: int, target: int, rd: int) -> int:
    page_delta = (target & ~0xFFF) - (pc & ~0xFFF)
    if page_delta % 0x1000 or not -(1 << 32) <= page_delta < (1 << 32):
        raise ValueError(f'ADRP out of range: {pc:#x} -> {target:#x}')
    imm = (page_delta >> 12) & 0x1FFFFF
    return 0x90000000 | ((imm & 0x3) << 29) | (((imm >> 2) & 0x7FFFF) << 5) | (rd & 0x1F)


def encode_add_imm(rd: int, rn: int, imm12: int) -> int:
    if not 0 <= imm12 < 0x1000:
        raise ValueError(f'ADD imm12 out of range: {imm12:#x}')
    return 0x91000000 | (imm12 << 10) | ((rn & 0x1F) << 5) | (rd & 0x1F)


def encode_b(pc: int, target: int) -> int:
    delta = target - pc
    if delta % 4 or not -(1 << 27) <= delta < (1 << 27):
        raise ValueError(f'B out of range: {pc:#x} -> {target:#x}')
    return 0x14000000 | ((delta >> 2) & 0x03FFFFFF)


def encode_bl(pc: int, target: int) -> int:
    delta = target - pc
    if delta % 4 or not -(1 << 27) <= delta < (1 << 27):
        raise ValueError(f'BL out of range: {pc:#x} -> {target:#x}')
    return 0x94000000 | ((delta >> 2) & 0x03FFFFFF)


def encode_avail_stub(limit: int) -> bytes:
    insns = (0x7100001F | (limit << 10), 0x1A9F27E0, 0xD65F03C0)
    blob = struct.pack('<3I', *insns)
    md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
    decoded = [(i.mnemonic, i.op_str) for i in md.disasm(blob, 0)]
    expected = [('cmp', f'w0, #{limit:#x}' if limit >= 10 else f'w0, #{limit}'), ('cset', 'w0, lo'), ('ret', '')]
    assert decoded == expected, (decoded, expected)
    return blob


def encode_mount_lut_patch(aaa_va: int, *, cert_link: bool = False) -> bytes:
    # The stock /usr/data/lut strings remain file I/O paths. mkdir must use
    # the backing path even if the symlink is dangling after a /cert reset.
    dir_va = STR_LUT_DIR_VA
    tail = b''
    if cert_link:
        dir_va = MOUNT_LUT_VA + 13 * 4
        tail = b'/cert/lut\x00'
        aaa_va = dir_va + len(tail)
        tail += b'/cert/lut/AAA\x00'
    pc, words = MOUNT_LUT_VA, []
    def emit(w):
        nonlocal pc
        words.append(w)
        pc += 4
    emit(0xA9BF7BFD)
    emit(0x910003FD)
    emit(encode_adrp(pc, dir_va, 0))
    emit(encode_add_imm(0, 0, dir_va & 0xFFF))
    emit(0x52803DA1)
    emit(encode_bl(pc, PLT_MKDIR_VA))
    emit(encode_adrp(pc, aaa_va, 0))
    emit(encode_add_imm(0, 0, aaa_va & 0xFFF))
    emit(0x52803DA1)
    emit(encode_bl(pc, PLT_MKDIR_VA))
    emit(0x52800000)
    emit(0xA8C17BFD)
    emit(0xD65F03C0)
    assert not cert_link or pc == dir_va
    blob = struct.pack(f'<{len(words)}I', *words) + tail
    assert len(blob) <= UMOUNT_LUT_VA - MOUNT_LUT_VA
    return blob


def encode_pp_clamp_stub(ldr_insn: int = 0xB9400400, exp_ldr: str = 'w0, [x0, #4]') -> bytes:
    insns = (ldr_insn, 0x71002C1F, 0x1A8083E0, 0xD65F03C0)
    blob = struct.pack('<4I', *insns)
    md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
    decoded = [(i.mnemonic, i.op_str) for i in md.disasm(blob, 0)]
    expected = [
        ('ldr', exp_ldr),
        ('cmp', 'w0, #0xb'),
        ('csel', 'w0, wzr, w0, hi'),
        ('ret', ''),
    ]
    assert decoded == expected, (decoded, expected)
    return blob


def generate_av_cam_header(out_path: Path) -> dict:
    """Emit compact C header from opengate_av_iso_35k.json (isolated 3.5K OG + 3:2 Proxy patches)."""
    plan = json.loads(AV_CAM_OG_PLAN.read_text('utf-8'))
    # Use the normal-recording NTSC ENC_OPEN IPC latch hook (0x171120) as the final installation
    # marker so partial writes or stale 6.03/6.04 DRAM images never pass the fast-path check.
    sentinel_va = 0x171120
    patches = sorted(plan['patches'], key=lambda p: 1 if int(p['va'], 16) == sentinel_va else 0)
    def fnv1a_32(buf: bytes) -> int:
        h = 0x811C9DC5
        for b in buf:
            h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
        return h

    entries, new_buf = [], bytearray()
    sentinel_word = None
    for p in patches:
        off = int(p['va'], 16)
        old_b = bytes.fromhex(p['old'])
        new_b = bytes.fromhex(p['new'])
        assert len(old_b) == len(new_b) > 0
        assert off + len(new_b) <= 0xBC0000, f'AV-CAM patch out of 12MB map: {off:#x}+{len(new_b)}'
        assert len(new_b) <= 0xFFFF and len(new_buf) <= 0xFFFF, 'AV-CAM patch table uint16 overflow'
        if off == sentinel_va:
            assert len(new_b) == 4
            sentinel_word = struct.unpack('<I', new_b)[0]
        entries.append((off, len(new_b), len(new_buf), fnv1a_32(old_b)))
        new_buf.extend(new_b)
    assert sentinel_word is not None, 'decoder preset sentinel missing from AV-CAM plan'

    def fmt_bytes(buf: bytes) -> str:
        return ','.join(str(b) for b in buf)

    sentinel_page = 0x401000000 + (sentinel_va & ~0xFFF)
    sentinel_off = sentinel_va & 0xFFF
    lines = [
        '/* Auto-generated from tools/memdbg/plans/opengate_av_iso_35k.json */',
        '#pragma once',
        '#include <stdint.h>',
        f'#define AV_CAM_35K_SENTINEL_PAGE {sentinel_page:#x}LL',
        f'#define AV_CAM_35K_SENTINEL_OFF  {sentinel_off:#x}U',
        f'#define AV_CAM_35K_SENTINEL_WORD {sentinel_word:#010x}U',
        'typedef struct { uint32_t off; uint32_t old_fnv; uint16_t len; uint16_t data_off; } AvCamPatch;',
        f'enum {{ AV_CAM_35K_PATCH_COUNT = {len(entries)} }};',
        'static const AvCamPatch av_cam_35k_patches[AV_CAM_35K_PATCH_COUNT] = {',
    ]
    for off, length, doff, old_fnv in entries:
        lines.append(f'    {{{off:#x}U, {old_fnv:#010x}U, {length}U, {doff}U}},')
    lines.append('};')
    lines.append(f'static const unsigned char av_cam_35k_new[{len(new_buf)}] = {{{fmt_bytes(new_buf)}}};')
    out_path.write_text('\n'.join(lines) + '\n', encoding='ascii')
    return {
        'plan': AV_CAM_OG_PLAN.name,
        'plan_sha256': sha(AV_CAM_OG_PLAN.read_bytes()),
        'patch_count': len(entries),
        'payload_bytes': len(new_buf),
    }


def compile_ap_lut_uipc() -> tuple[dict[str, bytes], dict[str, int]]:
    to_wsl = to_wsl_path
    sections = (
        ('lut_main',  LUT_MAIN_VA,  LUT_MAIN_MAX),
        ('lut_user',  LUT_USER_VA,  LUT_USER_MAX),
        ('lut_boot1', LUT_BOOT1_VA, LUT_BOOT1_MAX),
        ('lut_boot2', LUT_BOOT2_VA, LUT_BOOT2_MAX),
        ('lut_boot3', LUT_BOOT3_VA, LUT_BOOT3_MAX),
        ('lut_boot4', LUT_BOOT4_VA, LUT_BOOT4_MAX),
        ('lut_boot5', LUT_BOOT5_VA, LUT_BOOT5_MAX),
        ('lut_boot6', LUT_BOOT6_VA, LUT_BOOT6_MAX),
        ('lut_iso',   LUT_ISO_VA,   LUT_ISO_MAX),
        ('lut_iso2',  LUT_ISO2_VA,  LUT_ISO2_MAX),
        ('lut_iso3',  LUT_ISO3_VA,  LUT_ISO3_MAX),
        ('lut_iso4',  LUT_ISO4_VA,  LUT_ISO4_MAX),
        ('lut_isp',   LUT_ISP_VA,   LUT_ISP_MAX),
        ('lut_param', LUT_PARAM_VA, LUT_PARAM_MAX),
        ('lut_sync',  LUT_SYNC_VA,  LUT_SYNC_MAX),
        ('lut_hooks', LUT_HOOKS_VA, LUT_HOOKS_MAX),
        ('lut_bulk',  LUT_BULK_VA,  LUT_BULK_MAX),
        ('lut_live',  LUT_LIVE_VA,  LUT_LIVE_MAX),
        ('lut_disp',  LUT_DISP_VA,  LUT_DISP_MAX),
        ('lut_pb',    LUT_PB_VA,    LUT_PB_MAX),
        ('lut_ei',    LUT_EI_VA,    LUT_EI_MAX),
        ('lut_ei2',   LUT_EI2_VA,   LUT_EI2_MAX),
    )
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        ld_path, obj_path, elf_path = tdp / 'lut_uipc.ld', tdp / 'ap_lut_uipc.o', tdp / 'ap_lut_uipc.elf'
        sec_lines = ''.join(
            f'  .{n} {va:#x} : {{ *(.text.{n}) . = ALIGN(4); *(.rodata.{n}) }}\n'
            for n, va, _ in sections
        )
        chk_lines = ''.join(f'  ASSERT(SIZEOF(.{n}) <= {mx:#x}, "{n} overflow")\n' for n, _, mx in sections)
        ld_path.write_text(
            'osal_valloc_msg_wait = 0x1718130;\n'
            'osal_snd_msg         = 0x17169c0;\n'
            'osal_free_msg        = 0x1718450;\n'
            'ap_next_seq_token    = 0x35e7de4;\n'
            'ap_uipc_trace        = 0x37279dc;\n'
            'ap_infra_exec_wait   = 0x35ed6e0;\n'
            'ap_iso4029_exec      = 0x35f6678;\n'
            'ap_bulk4063_detail   = 0x35ed960;\n'
            'ap_model_lock        = 0x2ee71e8;\n'
            'ap_model_unlock      = 0x2ee6ec4;\n'
            'ap_dmm62a_open       = 0x313a1b8;\n'
            'ap_send_lut_dmm      = 0x3503930;\n'
            'ap_bb_send_wait      = 0x35b8ab4;\n'
            'ap_bb_map_status     = 0x35b6e80;\n'
            'dword_8A8B0FC        = 0x8a8b0fc;\n'
            'dword_8A8B114        = 0x8a8b114;\n'
            'qword_8A8B100        = 0x8a8b100;\n'
            'g_shoot_mode         = 0x7fdb4b8;\n'
            'g_direct_rec         = 0x7fe28d8;\n'
            'g_still_movie_switch = 0x8002328;\n'
            'g_log_shooting       = 0x7fec770;\n'
            'g_setting_gamut      = 0x7fec798;\n'
            'g_setting_gamut2     = 0x7fec7a0;\n'
            'g_apply_lut          = 0x7fec7d8;\n'
            'g_display_lut        = 0x7ff1908;\n'
            'g_iso                = 0x7fee2d8;\n'
            'g_base_iso           = 0x7fee3c0;\n'
            'g_base_iso_switch_ei = 0x7fee3e8;\n'
            'g_ei_auto            = 0x7fee420;\n'
            'g_ei_low             = 0x7fee458;\n'
            'g_ei_high            = 0x7fee490;\n'
            'g_picture_prof       = 0x7feeac8;\n'
            'g_select_lut         = 0x7feeaf8;\n'
            'g_iso_pp_min         = 0x802e948;\n'
            'g_iso_pp_max         = 0x802e990;\n'
            'g_iso_min            = 0x802ed68;\n'
            'g_iso_max            = 0x802ee40;\n'
            'g_exist_user_lut     = 0x806a250;\n'
            'g_user_lut_gamut     = 0x806c3e8;\n'
            'g_base_iso_high      = 0x806cf10;\n'
            'g_pplut_link         = 0x806cf78;\n'
            'g_ev_auto            = 0x806d168;\n'
            'g_ev_low             = 0x806d198;\n'
            'g_ev_high            = 0x806d1c8;\n'
            f'g_lut_isp_state      = {LUT_ISP_BSS_VA:#x};\n'
            'SECTIONS {\n'
            f'{sec_lines}{chk_lines}'
            '  /DISCARD/ : { *(.comment*) *(.note*) *(.eh_frame*) *(.ARM*) }\n'
            '}\n',
            encoding='ascii',
        )
        objcopy_steps = ' && '.join(
            f'aarch64-linux-gnu-objcopy -O binary --only-section=.{n} {to_wsl(elf_path)} {to_wsl(tdp / f"{n}.bin")}'
            for n, _, _ in sections
        )
        cmd = (
            f'aarch64-linux-gnu-gcc -Oz -fomit-frame-pointer -fPIE -ffreestanding '
            f'-fno-stack-protector -fno-asynchronous-unwind-tables -fno-unwind-tables '
            f'-fno-jump-tables -Wall -Wextra -Werror -I {to_wsl(ABI_DIR)} '
            f'-c {to_wsl(AP_LUT_UIPC_C)} -o {to_wsl(obj_path)} && '
            f'aarch64-linux-gnu-ld -T {to_wsl(ld_path)} -o {to_wsl(elf_path)} {to_wsl(obj_path)} && '
            f'{objcopy_steps}'
        )
        res = subprocess.run(['wsl', '-d', DEFAULT_WSL_DISTRO, '--', 'bash', '-lc', cmd], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f'ap_lut_uipc compile/link failed:\n{res.stdout}\n{res.stderr}')
        with elf_path.open('rb') as f:
            e = ELFFile(f)
            syms = {s.name: s['st_value'] for s in e.get_section_by_name('.symtab').iter_symbols() if s.name}
        blobs = {n: (tdp / f'{n}.bin').read_bytes() for n, _, _ in sections}
        return blobs, {
            'ap_lut_set_param': syms['ap_lut_set_param'],
            'ap_lut_apply': syms['ap_lut_apply'],
            'ap_lut_set_user': syms['ap_lut_set_user'],
            'ap_pp_hook': syms['ap_pp_hook'],
            'ap_cl_hook': syms['ap_cl_hook'],
            'ap_iso_hook': syms['ap_iso_hook'],
            'ap_iso_post_hook': syms['ap_iso_post_hook'],
            'ap_dro_hook': syms['ap_dro_hook'],
            'ap_bulk4063_hook': syms['ap_bulk4063_hook'],
            'ap_bulk4063_post_lut': syms['ap_bulk4063_post_lut'],
            'ap_lut_mem_alloc': syms['ap_lut_mem_alloc'],
            'ap_bb_set_lut': syms['ap_bb_set_lut'],
            'ap_bb_set_gamut': syms['ap_bb_set_gamut'],
            'ap_bb_set_lookname': syms['ap_bb_set_lookname'],
            'ap_ei_set': syms['ap_ei_set'],
        }


def patch_appfw_custom_lut(raw: bytes, *, lut_storage: str = 'setting') -> tuple[bytes, dict]:
    """Apply pure Custom LUT + S-Log3 ISP patches directly to official 6.02 appFw.so."""
    elf = ELFFile(BytesIO(raw))
    loads = [s for s in elf.iter_segments() if s['p_type'] == 'PT_LOAD']
    exec_seg = loads[0]
    assert exec_seg['p_offset'] == 0 and exec_seg['p_vaddr'] == 0 and exec_seg['p_flags'] == 5
    cursor = (exec_seg['p_filesz'] + 3) & ~3
    next_load_off = loads[1]['p_offset']

    def va2off(va: int) -> int:
        for s in loads:
            if s['p_vaddr'] <= va < s['p_vaddr'] + s['p_filesz']:
                return s['p_offset'] + (va - s['p_vaddr'])
        raise ValueError(f'VA not file-backed: {va:#x}')

    image = bytearray(raw)
    details = {
        'menu_col19': [],
        'menu_opt_col19': [],
        'custom_key_col19': [],
        'fn_menu_col19': [],
        'main1_tile_col19': [],
        'cine_ei_base3200': [],
        'hud_widget_col19': [],
        'haita_relocs': [],
        'storage': {},
        'stubs': {},
    }

    stub_va_by_limit = {}
    for limit in (2, 3, 4, 13, 14, 15, 19, 26):
        blob = encode_avail_stub(limit)
        assert cursor + len(blob) <= next_load_off and not any(raw[cursor:cursor + len(blob)])
        image[cursor:cursor + len(blob)] = blob
        stub_va_by_limit[limit] = cursor
        details['stubs'][f'avail_lt_{limit}'] = hex(cursor)
        cursor += len(blob)
    pp_clamp_blob = encode_pp_clamp_stub(0xB9400400, 'w0, [x0, #4]')
    assert cursor + len(pp_clamp_blob) <= next_load_off and not any(raw[cursor:cursor + len(pp_clamp_blob)])
    image[cursor:cursor + len(pp_clamp_blob)] = pp_clamp_blob
    pp_clamp_va = cursor
    details['stubs']['pp_clamp'] = hex(pp_clamp_va)
    cursor += len(pp_clamp_blob)

    pp_clamp4063_blob = encode_pp_clamp_stub(0xB9410660, 'w0, [x19, #0x104]')
    assert cursor + len(pp_clamp4063_blob) <= next_load_off and not any(raw[cursor:cursor + len(pp_clamp4063_blob)])
    image[cursor:cursor + len(pp_clamp4063_blob)] = pp_clamp4063_blob
    pp_clamp4063_va = cursor
    details['stubs']['pp_clamp4063'] = hex(pp_clamp4063_va)
    cursor += len(pp_clamp4063_blob)

    load0_idx = next(i for i, s in enumerate(elf.iter_segments())
                     if s['p_type'] == 'PT_LOAD' and s['p_vaddr'] == 0)
    ph0_off = elf.header['e_phoff'] + load0_idx * elf.header['e_phentsize']
    struct.pack_into('<QQ', image, ph0_off + 32, cursor, cursor)
    details['pt_load0_end'] = hex(cursor)

    for name, va in MENU_COL19_PATCHES:
        off = va2off(va)
        assert image[off:off + 2] == b'\x00\x00', (name, hex(va))
        image[off:off + 2] = b'\x01\x00'
        details['menu_col19'].append({'name': name, 'va': hex(va), 'file_off': hex(off)})

    for group_name, base_va, indices in MENU_OPT_COL19_GROUPS:
        for idx in indices:
            row_va = base_va + idx * 0x80
            col19_va = row_va + 0x6A
            off = va2off(col19_va)
            assert image[off:off + 2] == b'\x00\x00', (group_name, idx)
            image[off:off + 2] = b'\x01\x00'
            details['menu_opt_col19'].append({
                'group': group_name, 'index': idx, 'row_va': hex(row_va), 'va': hex(col19_va), 'file_off': hex(off),
            })

    for name, item_va, col19_va, flags in CUSTOM_KEY_COL19_PATCHES:
        assert col19_va == item_va + 4 + 19 * 14 and len(flags) == 14
        off = va2off(col19_va)
        assert image[off:off + 14] == b'\x00' * 14, (name, hex(col19_va))
        image[off:off + 14] = flags
        details['custom_key_col19'].append({
            'name': name, 'item_va': hex(item_va), 'va': hex(col19_va),
            'file_off': hex(off), 'flags': list(flags),
        })

    for name, item_va, col19_va, exp_fid, flags in FN_MENU_COL19_PATCHES:
        assert col19_va == item_va + 4 + 19 * 3 and len(flags) == 3
        assert struct.unpack_from('<I', image, va2off(item_va))[0] == exp_fid, (name, hex(item_va))
        off = va2off(col19_va)
        assert image[off:off + 3] == b'\x00\x00\x00', (name, hex(col19_va))
        image[off:off + 3] = flags
        details['fn_menu_col19'].append({
            'name': name, 'item_va': hex(item_va), 'va': hex(col19_va),
            'file_off': hex(off), 'fid': hex(exp_fid), 'flags': list(flags),
        })

    for name, desc_va, col19_va, exp_mid, page, slot in MAIN1_TILE_COL19_PATCHES:
        assert col19_va == desc_va + 172 + 19 * 8
        assert struct.unpack_from('<I', image, va2off(desc_va + 4))[0] == exp_mid, (name, hex(desc_va))
        off = va2off(col19_va)
        assert struct.unpack_from('<II', image, off) == (0, 0), (name, hex(col19_va))
        struct.pack_into('<II', image, off, page, slot)
        details['main1_tile_col19'].append({
            'name': name, 'desc_va': hex(desc_va), 'va': hex(col19_va),
            'file_off': hex(off), 'menu_id': exp_mid, 'page': page, 'slot': slot,
        })

    for name, va, old_u32, new_u32 in CINE_EI_BASE3200_PATCHES:
        off = va2off(va)
        cur = struct.unpack_from('<I', image, off)[0]
        assert cur == old_u32, (name, hex(va), hex(cur), hex(old_u32))
        struct.pack_into('<I', image, off, new_u32)
        details['cine_ei_base3200'].append({
            'name': name, 'va': hex(va), 'file_off': hex(off),
            'old': hex(old_u32), 'new': hex(new_u32),
        })

    for name, va in HUD_WIDGET_COL19_PATCHES:
        off = va2off(va)
        assert image[off] == 0, (name, hex(va), image[off])
        image[off] = 1
        details['hud_widget_col19'].append({'name': name, 'va': hex(va), 'file_off': hex(off)})

    target_by_va = {OFF_560C110 + pid * 24: (pid, name, limit) for pid, name, limit in HAITA_PRMID_LIMITS}
    rela = elf.get_section_by_name('.rela.dyn')
    rela_off, matched = rela['sh_offset'], set()
    for idx, rel in enumerate(rela.iter_relocations()):
        r_off = rel['r_offset']
        if r_off in target_by_va:
            pid, name, limit = target_by_va[r_off]
            assert rel['r_info_type'] == 1027 and rel['r_addend'] == FN_UNAVAIL
            new_fn = stub_va_by_limit[limit]
            ent_off = rela_off + idx * 24
            struct.pack_into('<q', image, ent_off + 16, new_fn)
            data_off = va2off(r_off)
            struct.pack_into('<Q', image, data_off, new_fn)
            matched.add(r_off)
            details['haita_relocs'].append({
                'prmid': pid, 'name': name, 'limit': limit,
                'table_va': hex(r_off), 'rela_file_off': hex(ent_off), 'new_fn_va': hex(new_fn),
            })
    assert len(matched) == len(target_by_va)

    pp_off = va2off(PP_TABLE_VA)
    assert image[pp_off:pp_off + 16] == b'\x01' * 12 + b'\x00' * 4
    image[pp_off + 12:pp_off + 16] = b'\x01\x01\x01\x01'
    details['pplut_table_va'] = hex(PP_TABLE_VA)

    # Keep the suffix used by ux::core::ID::genID at its stock address.
    # Left-aligning the shorter /cert path here previously produced a ZERO layer ID.
    off_aaa, off_dir = va2off(STR_LUT_AAA_VA), va2off(STR_LUT_DIR_VA)
    assert image[off_aaa:off_aaa + 18] == b'/usr/data/lut/AAA\x00'
    assert image[off_dir:off_dir + 14] == b'/usr/data/lut\x00'
    root = LUT_DIRS[lut_storage]
    aaa = (root + '/AAA\x00').encode('ascii')
    directory = (root + '\x00').encode('ascii')
    assert len(aaa) <= 18 and len(directory) <= 14
    aaa_va = STR_LUT_DIR_VA - len(aaa)
    image[off_aaa:off_aaa + 18] = aaa.rjust(18, b'\x00')
    image[off_dir:off_dir + 14] = directory.ljust(14, b'\x00')
    assert image[va2off(UX_LAYER_AAA_VA):off_dir] == b'AAA\x00'

    mount_off, umount_off = va2off(MOUNT_LUT_VA), va2off(UMOUNT_LUT_VA)
    assert image[mount_off:mount_off + 8] == bytes.fromhex('fd7bbea9c1d200f0')
    assert image[umount_off:umount_off + 8] == bytes.fromhex('fd7bbea9c0d200f0')
    mount_code = encode_mount_lut_patch(aaa_va, cert_link=lut_storage == 'cert-link')
    umount_code = struct.pack('<2I', 0x52800000, 0xD65F03C0)
    image[mount_off:mount_off + len(mount_code)] = mount_code
    image[umount_off:umount_off + len(umount_code)] = umount_code
    details['storage'] = {'dir': root, 'aaa_dir': root + '/AAA', 'aaa_va': hex(aaa_va),
                          'mount_va': hex(MOUNT_LUT_VA), 'umount_va': hex(UMOUNT_LUT_VA)}
    if lut_storage == 'cert-link':
        assert image[off_aaa:off_dir + 14] == raw[off_aaa:off_dir + 14]
        details['storage']['link_target'] = LUT_DIRS['cert']

    blobs, lut_syms = compile_ap_lut_uipc()
    slot_specs = (
        ('lut_main',  LUT_MAIN_VA,  'fd7bada9e40300aa'),
        ('lut_user',  LUT_USER_VA,  'fd7bbea9fd030091'),
        ('lut_boot1', LUT_BOOT1_VA, '220040f9020000f9'),
        ('lut_boot2', LUT_BOOT2_VA, '220040f9020000f9'),
        ('lut_boot3', LUT_BOOT3_VA, '220040f9020000f9'),
        ('lut_boot4', LUT_BOOT4_VA, 'fd7bbea9fd030091'),
        ('lut_boot5', LUT_BOOT5_VA, '1f0000f9c0035fd6'),
        ('lut_boot6', LUT_BOOT6_VA, '010040f9200440f9'),
        ('lut_iso',   LUT_ISO_VA,   '020040f9200040f9'),
        ('lut_iso2',  LUT_ISO2_VA,  '000040f9822280d2'),
        ('lut_iso3',  LUT_ISO3_VA,  'fd7bbea9fd030091'),
        ('lut_iso4',  LUT_ISO4_VA,  'fd7bbea9fd030091'),
        ('lut_isp',   LUT_ISP_VA,   '1f0000f9c0035fd6'),
        ('lut_param', LUT_PARAM_VA, 'fd7bbea9fd030091'),
        ('lut_sync',  LUT_SYNC_VA,  '020040f9200040f9'),
        ('lut_hooks', LUT_HOOKS_VA, 'fd7bbea9fd030091'),
        ('lut_bulk',  LUT_BULK_VA,  'fd7bbda9fd030091'),
        ('lut_live',  LUT_LIVE_VA,  'fd7bbda9fd030091'),
        ('lut_disp',  LUT_DISP_VA,  'fd7bbaa9fd030091'),
        ('lut_pb',    LUT_PB_VA,    'ffc306d1fd7bbaa9'),
        ('lut_ei',    LUT_EI_VA,    'fd7bb7a945dc4191'),
        ('lut_ei2',   LUT_EI2_VA,   'fd7bb9a9fd030091'),
    )
    for name, va, exp_b8 in slot_specs:
        off = va2off(va)
        assert image[off:off + 8] == bytes.fromhex(exp_b8), (name, image[off:off + 8].hex())
        image[off:off + len(blobs[name])] = blobs[name]

    load1_idx = next(i for i, s in enumerate(elf.iter_segments()) if s['p_type'] == 'PT_LOAD' and s['p_vaddr'] == loads[1]['p_vaddr'])
    assert loads[1]['p_vaddr'] + loads[1]['p_memsz'] == LUT_ISP_BSS_VA
    ph1_off = elf.header['e_phoff'] + load1_idx * elf.header['e_phentsize']
    struct.pack_into('<Q', image, ph1_off + 40, loads[1]['p_memsz'] + 0x10)

    stub_pre = bytes.fromhex('3f0000b9c0035fd6')
    hooks = {}
    for hname, sva, dst_va in (
        ('SetDisplayLut',     STUB_SET_DISPLAY_LUT_VA,    lut_syms['ap_lut_apply']),
        ('SetLutParam',       STUB_SET_LUT_PARAM_VA,      lut_syms['ap_lut_set_param']),
        ('ApplyLut',          STUB_APPLY_LUT_VA,          lut_syms['ap_lut_apply']),
        ('SetUserLut',        STUB_SET_USER_LUT_VA,       lut_syms['ap_lut_set_user']),
        ('SetExposureIndex',  STUB_SET_EXPOSURE_INDEX_VA, lut_syms['ap_ei_set']),
        ('BbSetLut',          STUB_BB_SET_LUT_VA,         lut_syms['ap_bb_set_lut']),
        ('BbSetLookname',     STUB_BB_SET_LOOKNAME_VA,    lut_syms['ap_bb_set_lookname']),
        ('BbSetGamut',        STUB_BB_SET_GAMUT_VA,       lut_syms['ap_bb_set_gamut']),
    ):
        soff = va2off(sva)
        assert image[soff:soff + 8] == stub_pre, hname
        image[soff:soff + 8] = struct.pack('<2I', encode_b(sva, dst_va), 0xD503201F)
        hooks[hname] = {'stub_va': hex(sva), 'target_va': hex(dst_va)}

    mem_alloc_off = va2off(SEQ_LUT_MEM_ALLOC_VA)
    assert image[mem_alloc_off:mem_alloc_off + 8] == bytes.fromhex('fd7bbfa980138052'), 'SeqLutMemAlloc'
    image[mem_alloc_off:mem_alloc_off + 8] = struct.pack(
        '<2I', encode_b(SEQ_LUT_MEM_ALLOC_VA, lut_syms['ap_lut_mem_alloc']), 0xD503201F
    )
    hooks['SeqLutMemAlloc'] = {'stub_va': hex(SEQ_LUT_MEM_ALLOC_VA), 'target_va': hex(lut_syms['ap_lut_mem_alloc'])}

    for hname, call_va, exp_hex, dst_va in (
        ('PPClamp',      PP_CLAMP_CALL_VA,      '000440b9', pp_clamp_va),
        ('PPClamp4063',  PP_CLAMP4063_CALL_VA,  '600641b9', pp_clamp4063_va),
        ('PP4056',       PP_TRACE_CALL_VA,      'dacb0494', lut_syms['ap_pp_hook']),
        ('CL402F',       CL_TRACE_CALL_VA,      '1fc90494', lut_syms['ap_cl_hook']),
        ('ISO4029',      ISO_TRACE_CALL_VA,     'b8c40494', lut_syms['ap_iso_hook']),
        ('ISO4029Post',  ISO_POST_CALL_VA,      '41570194', lut_syms['ap_iso_post_hook']),
        ('DRO4010',      DRO_TRACE_CALL_VA,     '48bf0494', lut_syms['ap_dro_hook']),
        ('Bulk4063',     BULK4063_TRACE_VA,     'dbe20494', lut_syms['ap_bulk4063_hook']),
        ('Bulk4063Post', BULK4063_POST_CALL_VA, '6b3a0194', lut_syms['ap_bulk4063_post_lut']),
    ):
        coff = va2off(call_va)
        assert image[coff:coff + 4] == bytes.fromhex(exp_hex), (hname, image[coff:coff + 4].hex())
        image[coff:coff + 4] = struct.pack('<I', encode_bl(call_va, dst_va))
        hooks[hname] = {'call_va': hex(call_va), 'target_va': hex(dst_va)}

    details['uipc_bridge'] = {
        'source_sha256': sha(AP_LUT_UIPC_C.read_bytes()),
        **{f'{n}_va': hex(va) for n, va, _ in slot_specs},
        **{f'{n}_bytes': len(blobs[n]) for n, _, _ in slot_specs},
        'lut_isp_bss_va': hex(LUT_ISP_BSS_VA),
        'hooks': hooks,
    }
    return bytes(image), details


def patch_appfw_ext_menu(raw: bytes, *, raw_plugin: bool = True, ext_icons: bool = True) -> tuple[bytes, dict]:
    """Install clean Zero-8K Extended Format + 6-profile (4K60/3.5K OG/FHD/5.8K/S35 4K 3:2) CP/MPR/AV-CAM hooks."""
    elf = ELFFile(BytesIO(raw))
    loads = [s for s in elf.iter_segments() if s['p_type'] == 'PT_LOAD']
    ext_wire_va = (loads[0]['p_filesz'] + 15) & ~15
    ext_wire_max = loads[1]['p_offset'] - ext_wire_va
    assert ext_wire_max >= 0xA00 and not any(raw[ext_wire_va:loads[1]['p_offset']])

    symbols = dict(
        ext_state=EXT_BSS_VA, ext_raw_bridge=EXT_BSS_VA + 0xF00, ext_image_base=0,
        ext_page_template=0x594DF48, ext_row_template=0x4007870,
        ext_pages=0x7614238, ext_items=0x7614148, ext_parents=0x7614208,
        ext_raw_ui=0x7614358, ext_ui_raw=0x7614388, ext_indices=0x76142F8,
        ext_inverse=0x7614328, ext_layout0=0x7E49C08, ext_layout1=0x7E51A50,
        ext_layout2=0x7E599D8, ext_layout3=0x7E61960,
        ext_factory_init=0x1731F40, ext_factory_display=0x1C07D70,
        ext_insert_page=0x1CD0D90, ext_insert_item=0x1CD0FE4,
        ext_insert_parent=0x1CD1934, ext_insert_raw_ui=0x1CD253C,
        ext_insert_ui_raw=0x1CD2730, ext_insert_index=0x1CD29F8,
        ext_insert_inverse=0x1CD2BEC,
        ext_native_format=0x1C34968, ext_native_hs4k_rate=0x1C360E0,
        ext_stage_hs_rate=0x1CCB6BC, ext_stage_hd_rate=0x1CCB5B4,
        ext_hs_rate_value=0x7FEAF48, ext_s4k_rate_value=0x7FEAF70,
        ext_hd_rate_value=0x7FEAF98, ext_si4k_rate_value=0x7FEAFC0,
        ext_s35_shooting_value=0x7FEC918,
        ext_native_shd_rate=0x1C361D0,
        ext_request=0x26D43FC, ext_request_rate=0x264E0B4, ext_service=0x7FC7C20,
        ext_enqueue_movie_format=0x24EF9BC, ext_enqueue_apsc=0x24F1014,
        ext_notify_prop=0x256C714,
        ext_current_menu_id_ptr=0x28F18F0,
        ext_native_restriction=0x1C9F058,
        ext_native_page_restr=0x1C83604, ext_native_item_restr=0x1C8378C,
        ext_native_shd_item_restr=0x1C8371C,
        ext_native_list_items=0x1C157A4, ext_native_list_items_util=0x1C0E52C,
        ext_native_set_cursor=0x1B32DE4,
        ext_native_list_count=0x1C159E4, ext_native_selected_item=0x1C153F8,
        ext_native_item_index_util=0x1C09974, ext_native_item_index=0x1C14F8C,
        ext_native_item_at_index=0x1C15704,
        ext_native_main1_icon_continue=0x18A5B00,
        ext_wgt_local_pos=0x1715190, ext_wgt_width=0x1717EC0,
        ext_main1_swipe=0x18A5A88, ext_str_init=0x18C3B34, ext_str_draw=0x18C4788,
        ext_native_main_val_continue=0x1C1474C,
        ext_native_fps_str_copy=0x1856CFC,
        ext_native_set_text=0x1714DA0, ext_native_set_id=0x1716EE0,
        ext_native_key_continue=0x183FEA8,
        ext_native_ui_notify_continue=0x1F02688,
        ext_native_rec_state_continue=0x241CB28,
        ext_native_rec_dot_continue=0x241CC34,
        ext_native_rec_time_continue=0x241CCB0,
        ext_native_rec_frame_lcd_continue=0x218D744,
        ext_native_rec_frame_evf_continue=0x21981AC,
        ext_native_upm_pre_suspend=0x36458D4,
        ext_native_usb_1113_continue=0x1C4C898,
        ext_native_usb_1120_continue=0x1C4C7B8,
        ext_native_usb_1121_continue=0x1C4C208,
        ext_native_leaf_caution_continue=0x1C0EC7C,
        ext_native_leaf_caution_epilogue=0x1C0EC2C,
        ext_native_cl_send_ipc_continue=0x351A73C,
        ext_native_af_fn_icon_continue=0x242F2D8,
        ext_native_af_osd_icon_continue=0x242F458,
        ext_native_af_sw_get_continue=0x2E2F0FC,
        ext_native_af_sw_set_continue=0x2E35EEC,
        ext_native_set_movie_rec_param=0x17185E0,
        ext_native_mp_send=0x183C8E0,
        ext_native_format_wrapper_continue=0x359F2D0,
        ext_native_format_wire_continue=0x35F8DFC,
        ext_native_apsc_wire_continue=0x35E5478,
        ext_native_frame_size_wire_continue=0x35F2DE4,
        ext_native_vdt_proxy_store_h=0x35BD1F4,
        ext_native_vdt_rate_continue=0x35BD1FC,
        ext_native_hud_fps_continue=0x2442314,
        ext_native_item_visible_continue=0x1C0F130,
        ext_native_item_text_continue=0x1C10CD8,
        ext_native_item_text_raw_continue=0x1C0DF94,
        ext_native_item_grid_r8_continue=0x1C10A38,
        ext_native_item_grid_r9_continue=0x1C10B38,
        ext_native_hs_rec_setting_get_continue=0x1C364CC,
        ext_native_convert_main_continue=0x3619814,
        ext_native_vdt_proxy_continue=0x35BD254,
        ext_native_s35_value_continue=0x1C7B2F8,
        ext_native_s35_restr_continue=0x1C7B218,
        ext_native_s35_set_continue=0x1CA21E0,
        ext_native_s35_action_continue=0x1CD2FDC,
        ext_native_s35_toggle_continue=0x1BA2D9C,
        ext_native_s35_toggle_done=0x1BA2E48,
        ext_native_s35_toggle_ret=0x1BA2DF0,
        ext_format_value=0x7FEAED0, ext_exposure_mode=0x8002E68,
        ext_direct_rec=0x7FE28D8, ext_still_movie_switch=0x8002328,
        ext_video_standard=0x8003548, ext_lang_value=0x7FF05A0,
        ext_menu_tab_idx=0x7FE6258, ext_menu_tab_types=0x7E59878,
        ext_mpr_got_slot=0x5A58C30, ext_dlopen=0x1716310, ext_dlsym=0x17166A0,
        ext_open=0x1715170, ext_read=0x1715270, ext_write=0x17163C0,
        ext_fsync=0x17175B0, ext_close=0x17173F0, ext_rename=0x1714E50,
        ext_osal_valloc_msg_wait=0x1718130, ext_osal_snd_msg=0x17169C0,
        ext_osal_free_msg=0x1718450,
        **({
            'ext_imgdata_ctor': 0x1715380,
            'ext_imgdata_dtor': 0x1715BC0,
            'ext_create_img_param_ctor': 0x17172B0,
            'ext_resmgr_create_image': 0x1715FD0,
            'ext_imgdata_sys_get': 0x1714DD0,
            'ext_gfximg_get_internal': 0x1715510,
            'ext_bmp_write_lock': 0x1717830,
            'ext_bmp_write_unlock': 0x1716D20,
            'ext_imgdata_get_res_id': 0x1716900,
        } if ext_icons else {}),
    )
    fixed_slots = EXT_SLOTS
    all_slots = fixed_slots + (('ext_wire', ext_wire_va, ext_wire_max, None),)

    linux = to_wsl_path

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        av_meta = generate_av_cam_header(tmp / 'av_cam_35k_patches.h')
        ld, obj, binary = tmp / 'ext.ld', tmp / 'ext.o', tmp / 'ext.elf'
        ld.write_text(
            ''.join(f'{n} = {v:#x};\n' for n, v in symbols.items()) +
            'SECTIONS {\n' + ''.join(
                f'.{n} {va:#x} : {{ *(.text.{n}) ' +
                (
                    '*(.data*) *(.rodata*) ' if n == 'ext_procam'
                    else f'*(.{n}_rodata) ' if n in ('ext_wire', 'ext_hud_a', 'ext_hud_b', 'ext_m1_a', 'ext_m1_b', 'ext_init', 'ext_callbacks', 'ext_aux', 'ext_ntsc', 'ext_48p_a', 'ext_48p_b')
                    else ''
                ) + '}\n' +
                f'ASSERT(SIZEOF(.{n}) <= {size:#x}, "{n} overflow")\n'
                for n, va, size, _ in all_slots) +
            '/DISCARD/ : { *(.comment*) *(.note*) *(.eh_frame*) }\n}\n',
            encoding='ascii',
        )
        commands = [
            ['aarch64-linux-gnu-gcc', '-Oz', '-fomit-frame-pointer', '-fPIE',
             '-ffreestanding', '-fno-stack-protector', '-fno-asynchronous-unwind-tables',
             '-fno-unwind-tables', '-fno-jump-tables', '-Wall', '-Wextra', '-Werror',
             *(['-DRAW_PLUGIN'] if raw_plugin else []),
             *(['-DEXT_MENU_ICONS'] if ext_icons else []),
             '-I', linux(tmp), '-I', linux(ABI_DIR),
             '-c', linux(AP_EXT_MENU_C), '-o', linux(obj)],
            ['aarch64-linux-gnu-ld', '-T', linux(ld), '-o', linux(binary), linux(obj)],
        ]
        for command in commands:
            res = subprocess.run(['wsl', '-d', DEFAULT_WSL_DISTRO, '--', *command],
                                 capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f'ap_ext_menu build failed:\n{res.stdout}\n{res.stderr}')

        object_elf = ELFFile(BytesIO(obj.read_bytes()))
        allowed_relocs = (275, 277, 278, 282, 283, 284, 285, 286, 299)
        bad_relocs = [
            (s.name, r['r_info_type'])
            for s in object_elf.iter_sections() if s['sh_type'] == 'SHT_RELA'
            for r in s.iter_relocations()
            if r['r_info_type'] not in allowed_relocs
        ]
        assert not bad_relocs, bad_relocs

        linked = ELFFile(BytesIO(binary.read_bytes()))
        assert not any(s.num_relocations() for s in linked.iter_sections()
                       if s['sh_type'] in ('SHT_REL', 'SHT_RELA'))
        assert all(not s['sh_size'] or not (s['sh_flags'] & 2) or
                   s.name in {'.' + n for n, *_ in all_slots}
                   for s in linked.iter_sections())
        syms = {s.name: s['st_value'] for s in linked.get_section_by_name('.symtab').iter_symbols()
                if s.name.startswith('ext_')}
        blobs = {
            n: (sec.data() if (sec := linked.get_section_by_name('.' + n)) is not None else b'')
            for n, *_ in all_slots
        }

    def offset(va: int) -> int:
        s = next(s for s in loads if s['p_vaddr'] <= va < s['p_vaddr'] + s['p_filesz'])
        return s['p_offset'] + va - s['p_vaddr']

    image = bytearray(raw)
    for n, va, size, expected in fixed_slots:
        off = offset(va)
        assert raw[off:off + 8] == bytes.fromhex(expected), (n, raw[off:off + 8].hex())
        assert len(blobs[n]) <= size
        image[off:off + len(blobs[n])] = blobs[n]

    wire_blob = blobs['ext_wire']
    assert len(wire_blob) <= ext_wire_max
    image[ext_wire_va:ext_wire_va + len(wire_blob)] = wire_blob
    load0_idx = next(i for i, s in enumerate(elf.iter_segments())
                     if s['p_type'] == 'PT_LOAD' and s['p_vaddr'] == 0)
    ph0_off = elf.header['e_phoff'] + load0_idx * elf.header['e_phentsize']
    new_pt0_end = (ext_wire_va + len(wire_blob) + 3) & ~3
    struct.pack_into('<QQ', image, ph0_off + 32, new_pt0_end, new_pt0_end)

    hooks = (
        (0x17379B0, encode_b(0x17379B0, 0x1731F40), 'ext_init', False),
        (0x1C15C18, encode_bl(0x1C15C18, 0x1C07D70), 'ext_display', True),
        (0x1C9F054, 0x53003C00, 'ext_restriction', False),
        (0x18C4C38, 0x97F948AA, 'ext_set_string', True),
        (0x1C14748, 0xA9BE7BFD, 'ext_main_val_text', False),
        (0x1CD2F40, encode_bl(0x1CD2F40, 0x26D43FC), 'ext_file_format_confirm', True),
        (0x1B492C4, encode_bl(0x1B492C4, 0x26D43FC), 'ext_file_format_confirm', True),
        (0x1B4BF28, encode_bl(0x1B4BF28, 0x26D43FC), 'ext_file_format_confirm', True),
        (0x2649B78, 0xB9000014, 'ext_format_interlock', True),
        (0x18B48AC, 0xAA1503E3, 'ext_hud_text', True),
        (0x317AAF8, 0xAA1303E0, 'ext_boot_load', True),
        (0x2221878, encode_bl(0x2221878, 0x1C157A4), 'ext_list_populate', True),
        (0x221F658, encode_bl(0x221F658, 0x1C157A4), 'ext_list_items_merged', True),
        (0x2221054, encode_bl(0x2221054, 0x1C159E4), 'ext_list_count_merged', True),
        (0x2221214, encode_bl(0x2221214, 0x1C153F8), 'ext_list_selected_item', True),
        (0x2221A00, encode_bl(0x2221A00, 0x1C153F8), 'ext_list_selected_item', True),
        (0x1C09EE4, 0xD63F00C0, 'ext_bb_list_items', True),
        (0x1C0C09C, 0xD63F0280, 'ext_bb_list_items', True),
        (0x1C0C0B8, 0xD63F02E0, 'ext_bb_item_index_util', True),
        (0x1C02A2C, encode_bl(0x1C02A2C, 0x1C14F8C), 'ext_bb_item_index', True),
        (0x1C02E48, encode_bl(0x1C02E48, 0x1C14F8C), 'ext_bb_item_index', True),
        (0x1C15604, 0xF9404680, 'ext_bb_cancel_guard', True),
        (0x1C1551C, encode_bl(0x1C1551C, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x1C026D0, encode_bl(0x1C026D0, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x1C0330C, encode_bl(0x1C0330C, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x21B0108, encode_bl(0x21B0108, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x21B3200, encode_bl(0x21B3200, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x21B4AC0, encode_bl(0x21B4AC0, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x21B4AF4, encode_bl(0x21B4AF4, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x21B4B14, encode_bl(0x21B4B14, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x21B4B60, encode_bl(0x21B4B60, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x21B4C1C, encode_bl(0x21B4C1C, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x21B64DC, encode_bl(0x21B64DC, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x21BAEFC, encode_bl(0x21BAEFC, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x21BE744, encode_bl(0x21BE744, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x23EB198, encode_bl(0x23EB198, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x23EBBE0, encode_bl(0x23EBBE0, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x23EC524, encode_bl(0x23EC524, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x23EC588, encode_bl(0x23EC588, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x23EC5A0, encode_bl(0x23EC5A0, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x23EC648, encode_bl(0x23EC648, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x23EC728, encode_bl(0x23EC728, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x23ED3CC, encode_bl(0x23ED3CC, 0x1C153F8), 'ext_bb_selected_item', True),
        (0x2230C60, encode_bl(0x2230C60, 0x1C15704), 'ext_bb_item_at_index', True),
        (0x2231368, encode_bl(0x2231368, 0x1C153F8), 'ext_bb_selected_item', True),
        ((0x18A5C74, 0xB9003E61, 'ext_main1_icon_hook', True) if ext_icons else (0x18A5AFC, 0xA9B97BFD, 'ext_main1_icon_tile', False)),
        (0x222122C, encode_bl(0x222122C, 0x1B32E30), 'ext_ctrl_select', True),
        (0x359F2CC, 0xA9BE7BFD, 'ext_format_input', False),
        (0x35F8DF8, 0x794077A0, 'ext_format_wire', False),
        (0x35E5474, 0x7100041F, 'ext_apsc_wire', False),
        (0x35F2DE0, 0xB9400800, 'ext_frame_size_wire', False),
        (0x1C7B2F4, 0xA9BD7BFD, 'ext_s35_value', False),
        (0x1C7B214, 0xA9BD7BFD, 'ext_s35_restr', False),
        (0x1CA21DC, 0xA9B97BFD, 'ext_s35_set', False),
        (0x1CD2FD8, 0xA9BD7BFD, 'ext_s35_action', False),
        (0x1BA2D98, 0xAA1303E0, 'ext_s35_toggle', False),
        (0x361E568, encode_bl(0x361E568, 0x17185E0), 'ext_set_movie_rec_param', True),
        (0x361E65C, encode_bl(0x361E65C, 0x17185E0), 'ext_set_movie_rec_param', True),
        (0x35BD1F8, 0xB9400E60, 'ext_vdt_rate_hook', False),
        (0x2442310, 0xB940FA80, 'ext_hud_fps_hook', False),
        (0x1C0F12C, 0x5282BB03, 'ext_item_visible_hook', False),
        (0x1C10CD4, 0xA9BB7BFD, 'ext_item_text_hook', False),
        (0x1C0DF90, 0x528566C3, 'ext_item_text_raw_hook', False),
        (0x1C10A34, 0xA9BB7BFD, 'ext_item_grid_r8_hook', False),
        (0x1C10B34, 0xA9BB7BFD, 'ext_item_grid_r9_hook', False),
        (0x1C364C8, 0x2A1403E0, 'ext_hs_rec_setting_get_tail', False),
        (0x3619810, 0xA94153F3, 'ext_convert_main_params_epilogue', False),
        (0x35BD250, 0xB9401260, 'ext_vdt_proxy_pin_fmt', False),
        (0x18B7C08, encode_bl(0x18B7C08, 0x183C8E0), 'ext_af_window_send', True),
        (0x18B4F4C, encode_bl(0x18B4F4C, 0x1856CFC), 'ext_hud_fps_text_hook', True),
        (0x18B4FF8, encode_bl(0x18B4FF8, 0x1856CFC), 'ext_hud_fps_text_hook', True),
        (0x18B50BC, encode_bl(0x18B50BC, 0x1856CFC), 'ext_hud_fps_text_hook', True),
        (0x18B5160, encode_bl(0x18B5160, 0x1856CFC), 'ext_hud_fps_text_hook', True),
        (0x18B51AC, encode_bl(0x18B51AC, 0x1856CFC), 'ext_hud_fps_text_hook', True),
        (0x227A368, 0xB90032C0, 'ext_m1_fps_text_hook', True),
        (0x1B374E0, encode_bl(0x1B374E0, 0x28F18F0), 'ext_dlg_menu_id_ptr', True),
        (0x1B510E4, encode_bl(0x1B510E4, 0x28F18F0), 'ext_dlg_menu_id_ptr', True),
    ) + (
        (
            (0x183FEA4, 0xA9BB7BFD, 'ext_key_hook', False),
            (0x1F02684, 0xA9BD7BFD, 'ext_ui_notify_hook', False),
            (0x241CB24, 0x12800000, 'ext_rec_state_hook', False),
            (0x241CC30, 0x12800000, 'ext_rec_dot_hook', False),
            (0x241CCAC, 0x12800000, 'ext_rec_time_hook', False),
            (0x218D740, 0xA9BD7BFD, 'ext_rec_frame_lcd_hook', False),
            (0x21981A8, 0xA9BC7BFD, 'ext_rec_frame_evf_hook', False),
            (0x35AE7B4, encode_bl(0x35AE7B4, 0x36458D4), 'ext_power_off_hook', True),
            (0x1C4C894, 0xA9BD7BFD, 'ext_usb_restr_1113', False),
            (0x1C4C7B4, 0xA9BD7BFD, 'ext_usb_restr_1120', False),
            (0x1C4C204, 0xA9BD7BFD, 'ext_usb_restr_1121', False),
            (0x1C0EC78, 0xF9404020, 'ext_leaf_caution_hook', False),
            (0x351A738, 0xA9BA7BFD, 'ext_cl_send_ipc_hook', False),
            (0x242F2D4, 0x12800000, 'ext_af_fn_icon_hook', False),
            (0x242F454, 0x12800000, 'ext_af_osd_icon_hook', False),
            (0x2E2F0F8, 0xA9BD7BFD, 'ext_af_sw_get_hook', False),
            (0x2E35EE8, 0xA9B77BFD, 'ext_af_sw_set_hook', False),
        ) if raw_plugin else ()
    ) + (
        (
            (0x18B470C, 0xB9003C01, 'ext_hud_icon_hook', True),
            (0x18B4D88, 0xB9003C01, 'ext_hud_fps_icon_hook', True),
        ) if ext_icons else ()
    )
    for va, expected, name, link in hooks:
        off = offset(va)
        got = struct.unpack_from('<I', raw, off)[0]
        assert got == expected, (name, hex(va), hex(got), hex(expected))
        struct.pack_into('<I', image, off, (encode_bl if link else encode_b)(va, syms[name]))

    # Redirect ap_CreativeLook_MapSelToLookIdx (0x2E2FFE0) out-of-range branch from assert (0x2E3008C)
    # to ST 8-slider slot 0 (0x2E2FFFC: mov w0, #0; ret) so custom .clk rows (val >= 0x20) open Sony's
    # native 8-slider fine-tune panel (Screen 218) while leaving FL2 (slot 16) & FL3 (slot 17) untouched.
    # libclk_core.so backs up and losslessly restores stock look + ST slot 0 sliders on enter/exit.
    if raw_plugin:
        clk_slot0_off = offset(0x2E2FFE0)
        got_slot0 = struct.unpack_from('<I', raw, clk_slot0_off)[0]
        assert got_slot0 == 0x54000568, ('clk_slot0', hex(got_slot0))
        struct.pack_into('<I', image, clk_slot0_off, 0x540000E8)

    load1_idx = next(i for i, s in enumerate(elf.iter_segments())
                     if s['p_type'] == 'PT_LOAD' and s['p_vaddr'] == loads[1]['p_vaddr'])
    assert loads[1]['p_vaddr'] + loads[1]['p_memsz'] == LUT_ISP_BSS_VA + 16
    ph = elf.header['e_phoff'] + load1_idx * elf.header['e_phentsize']
    struct.pack_into('<Q', image, ph + 40, EXT_BSS_END - loads[1]['p_vaddr'])

    rela = elf.get_section_by_name('.rela.dyn')
    assert image[rela['sh_offset']:rela['sh_offset'] + rela['sh_size']] == rela.data()

    return bytes(image), dict(
        architecture='zero_8k_format6_native',
        source_sha256=sha(AP_EXT_MENU_C.read_bytes()),
        symbols=syms,
        pt_load0_end=hex(new_pt0_end),
        slots=[dict(name=n, va=hex(va), capacity=size, bytes=len(blobs[n])) for n, va, size, _ in all_slots],
        bss=[hex(EXT_BSS_VA), hex(EXT_BSS_END)],
        raw_page=1589, logical_menu=1567,
        items=[5593, 5594, 5595, 5596, 5597, 5598, 5599, 5610], rows=8,
        hs58k=True,
        hs58k_profiles=dict(hs4k=dict(name='XAVC HS 5.8K>4K 1.2x', tag=0xA9, native_format=6),
                            shd=dict(name='XAVC S 5.8K>HD 1.2x', tag=0xAA, native_format=8)),
        s35_og_profile=dict(name='XAVC HS 4K 3:2 1.39x', tag=0xAB, native_format=6, width=3840, height=2560, mode='0x0822'),
        s35_35k_og_profile=dict(name='XAVC HS 3.5K OG (APS-C S35=On)', tag=0xA5, native_format=6, width=3456, height=2304, mode='0x0823'),
        k32_100p_profile=dict(name='XAVC HS 3.2K 1.1x', tag=0xAC, native_format=6, width=3200, height=1792, fps=100, mode='0x5220'),
        restriction_callback=4231,
        hooks=len(hooks),
        raw_plugin=raw_plugin,
        ext_menu_icons=ext_icons,
        av_cam_35k=av_meta,
        text=dict(
            title='0x0200fff1 (Extended Format)',
            off='0x0200871f (>)',
            full='0x0200fff2 (XAVC HS 3.5K>4K FF)',
            og='0x0200fff3 (XAVC HS 3.5K OG)',
            fhd='0x0200fff4 (XAVC S 3.5K>HD FF)',
            hs58k_4k='0x0200fff5 (XAVC HS 5.8K>4K 1.2x)',
            hs58k_hd='0x0200fff6 (XAVC S 5.8K>HD 1.2x)',
            s35_og='0x0200fff7 (XAVC HS 4K 3:2 1.39x)',
            k32_100p='0x0200fff8 (XAVC HS 3.2K 1.1x)',
        ),
    )


def compile_libmpr_gyro_100p() -> tuple[bytes, dict[str, int]]:
    """Compile pure-PIC 3.2K 100p LMB Gyro/RTMD hooks into libmpr.so dead slot sub_25D6D4."""
    linux = to_wsl_path
    symbols = dict(
        mpr_lmb_peek_head=0xFD7DC,
        mpr_lmb_peek_next=0xFD86C,
        mpr_lmb_pop_head=0xFD968,
        mpr_og_flag=0x45EE80,
        mpr_ntsc_fps_flag=0x45EE88,
        mpr_ret_109cd8=0x109CD8,
        mpr_ret_1093e4=0x1093E4,
        mpr_ret_109408=0x109408,
        mpr_ret_10a928=0x10A928,
        mpr_skip_pop_10a92c=0x10A92C,
        mpr_ret_225f24=0x225F24,
        mpr_ret_225ff8=0x225FF8,
        mpr_ret_226380=0x226380,
        mpr_ret_2c937c=0x2C937C,
        mpr_ret_2c942c=0x2C942C,
        mpr_ret_11ab88=0x11AB88,
        mpr_ret_11ab8c=0x11AB8C,
        mpr_ret_11abb0=0x11ABB0,
        mpr_ret_247e0c=0x247E0C,
        mpr_ret_103eb8=0x103EB8,
        mpr_ret_2505d4=0x2505D4,
        mpr_ret_19db5c=0x19DB5C,
        mpr_ret_d42c0=0xD42C0,
        mpr_ret_d4374=0xD4374,
        mpr_ret_d6894=0xD6894,
        mpr_ret_d6a4c=0xD6A4C,
        mpr_ret_2264ac=0x2264AC,
    )
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        ld, obj, binary = tmp / 'gyro100p.ld', tmp / 'gyro100p.o', tmp / 'gyro100p.elf'
        ld.write_text(
            ''.join(f'{n} = {v:#x};\n' for n, v in symbols.items()) +
            'SECTIONS {\n'
            f'  .gyro100p {LIBMPR_GYRO_SLOT_VA:#x} : {{ *(.text.hooks) *(.text*) . = ALIGN(4); *(.rodata*) }}\n'
            f'  ASSERT(SIZEOF(.gyro100p) <= {LIBMPR_GYRO_SLOT_MAX:#x}, "gyro100p overflow")\n'
            '  .data : { *(.data*) }\n'
            '  .bss  : { *(.bss*) *(COMMON) }\n'
            '  ASSERT(SIZEOF(.data) == 0 && SIZEOF(.bss) == 0, "gyro100p must have zero .data/.bss")\n'
            '  /DISCARD/ : { *(.comment*) *(.note*) *(.eh_frame*) *(.ARM*) }\n'
            '}\n',
            encoding='ascii',
        )
        commands = [
            ['aarch64-linux-gnu-gcc', '-Os', '-fPIE', '-ffreestanding', '-fno-builtin',
             '-fno-tree-loop-distribute-patterns', '-fno-stack-protector',
             '-fno-asynchronous-unwind-tables', '-fno-unwind-tables', '-fno-jump-tables',
             '-Wall', '-Wextra', '-Werror',
             '-c', linux(LIBMPR_GYRO_100P_C), '-o', linux(obj)],
            ['aarch64-linux-gnu-ld', '-T', linux(ld), '-o', linux(binary), linux(obj)],
        ]
        for command in commands:
            res = subprocess.run(['wsl', '-d', DEFAULT_WSL_DISTRO, '--', *command],
                                 capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f'libmpr_gyro_100p build failed:\n{res.stdout}\n{res.stderr}')

        object_elf = ELFFile(BytesIO(obj.read_bytes()))
        allowed_relocs = (275, 277, 278, 280, 282, 283, 284, 285, 286, 299)
        bad_relocs = [
            (s.name, r['r_info_type'])
            for s in object_elf.iter_sections() if s['sh_type'] == 'SHT_RELA'
            for r in s.iter_relocations()
            if r['r_info_type'] not in allowed_relocs
        ]
        assert not bad_relocs, bad_relocs

        linked = ELFFile(BytesIO(binary.read_bytes()))
        assert not any(s.num_relocations() for s in linked.iter_sections()
                       if s['sh_type'] in ('SHT_REL', 'SHT_RELA'))
        symtab = linked.get_section_by_name('.symtab')
        undef = [s.name for s in symtab.iter_symbols() if s.name and s['st_shndx'] == 'SHN_UNDEF']
        assert not undef, f'libmpr_gyro_100p unresolved symbols: {undef}'
        assert all(not s['sh_size'] or not (s['sh_flags'] & 2) or s.name == '.gyro100p'
                   for s in linked.iter_sections())
        sec = linked.get_section_by_name('.gyro100p')
        blob = sec.data()
        assert 0 < len(blob) <= LIBMPR_GYRO_SLOT_MAX
        syms = {s.name: s['st_value'] for s in symtab.iter_symbols() if s.name.startswith('mpr_')}
        return blob, syms


def patch_libmpr_35k(raw: bytes) -> tuple[bytes, dict]:
    """Statically build 3.5K OG + 3.2K 100p Gyro/RTMD libmpr.so with PH1.p_memsz expanded."""
    assert sha(raw) == OFFICIAL_LIBMPR_SHA256, 'libmpr.so does not match official 6.02 baseline'
    elf = ELFFile(BytesIO(raw))
    loads = [s for s in elf.iter_segments() if s['p_type'] == 'PT_LOAD']
    assert len(loads) == 2 and loads[0]['p_vaddr'] == 0 and loads[0]['p_filesz'] == 0x2E9E44
    assert loads[1]['p_offset'] == 0x2EA448 and loads[1]['p_vaddr'] == 0x2FA448 and loads[1]['p_memsz'] == 0x1649A8
    assert raw[0x2E9E44:0x2EA448] == bytes(0x2EA448 - 0x2E9E44), 'libmpr PT_LOAD[0] tail not zero'

    def va2off(va: int) -> int:
        if 0 <= va < 0x2EA448:
            return va
        for s in loads:
            if s['p_vaddr'] <= va < s['p_vaddr'] + s['p_filesz']:
                return s['p_offset'] + (va - s['p_vaddr'])
        raise ValueError(f'libmpr VA not file-backed: {va:#x}')

    plan = json.loads(LIBMPR_OG_PLAN.read_text('utf-8'))
    image = bytearray(raw)
    for g in plan['guards']:
        off = va2off(int(g['va'], 16))
        exp = bytes.fromhex(g['expected'])
        assert image[off:off + len(exp)] == exp, ('libmpr guard mismatch', g['va'])
    for p in plan['patches']:
        off = va2off(int(p['va'], 16))
        old_b = bytes.fromhex(p['old'])
        new_b = bytes.fromhex(p['new'])
        assert len(old_b) == len(new_b)
        assert image[off:off + len(old_b)] == old_b, ('libmpr preimage mismatch', p['va'])
        image[off:off + len(new_b)] = new_b

    # Install 3.2K 100p LMB Gyro/RTMD unlock & 50 Hz -> 100 fps half-slot splitter in sub_25D6D4
    gyro_blob, gyro_syms = compile_libmpr_gyro_100p()
    slot_off = va2off(LIBMPR_GYRO_SLOT_VA)
    assert image[slot_off:slot_off + 8] == bytes.fromhex(LIBMPR_GYRO_SLOT_PRE), (
        'libmpr gyro slot preimage mismatch', image[slot_off:slot_off + 8].hex()
    )
    image[slot_off:slot_off + len(gyro_blob)] = gyro_blob
    gyro_hook_specs = (
        ('lmb_fps_gate',   0x109CD0, '1ff00071', 'mpr_hook_lmb_fps_gate',   False),
        ('lmb_sync_vfc',   0x1093E0, '63c20191', 'mpr_hook_lmb_sync_vfc',   False),
        ('fetch_lmb_100p', 0x109404, '5f1c0071', 'mpr_hook_fetch_lmb_100p', False),
        ('lmb_pop_100p',   0x10A924, '40d30191', 'mpr_hook_lmb_pop_100p',   False),
        ('enc_open_ntsc1', 0x0D2C38, '7f3e0239', 'mpr_hook_enc_open_ntsc',  True),
        ('enc_open_ntsc2', 0x0D2F0C, '7f3e0239', 'mpr_hook_enc_open_ntsc',  True),
        ('mp4_mvhd_ts',    0x225F20, 'c2149e52', 'mpr_hook_mp4_mvhd_ts',    False),
        ('mp4_mdhd_ts',    0x225FF4, '3f804c71', 'mpr_hook_mp4_mdhd_ts',    False),
        ('mp4_stts_delta', 0x22637C, '3f804c71', 'mpr_hook_mp4_stts_delta', False),
        ('fr_num_den',     0x2C9378, '1f2c0071', 'mpr_hook_fr_num_den',     False),
        ('fr_num',         0x2C9428, '1f2c0071', 'mpr_hook_fr_num',         False),
        ('chunk_align_48', 0x11AB84, '5fc80071', 'mpr_hook_chunk_align_48', False),
        ('chunk_align_96', 0x11ABAC, '5f900171', 'mpr_hook_chunk_align_96', False),
        ('nrt_timescale',  0x247E08, 'ea03012a', 'mpr_hook_nrt_timescale',  False),
        ('mp_conv_fr',     0x103EB4, 'fd7bbca9', 'mpr_hook_mp_conv_fr',     False),
        ('nrt_avc_fps',    0x2505D0, '60864629', 'mpr_hook_nrt_avc_fps',    False),
        ('rtmd_fps',       0x19DB58, '809e41b9', 'mpr_hook_rtmd_fps',       False),
        ('sidb_fr_main',   0x0D42BC, '80da41b9', 'mpr_hook_sidb_fr_main',   False),
        ('sidb_fr_proxy',  0x0D4370, '800a42b9', 'mpr_hook_sidb_fr_proxy',  False),
        ('mpf_fr_main',    0x0D6890, 'c0da41b9', 'mpr_hook_mpf_fr_main',    False),
        ('mpf_fr_proxy',   0x0D6A48, 'c00a42b9', 'mpr_hook_mpf_fr_proxy',   False),
        ('vprf_ntsc',      0x2264A8, '3f804c71', 'mpr_hook_vprf_ntsc',      False),
    )
    gyro_hooks = {}
    for hname, hva, old_hex, sym_name, is_bl in gyro_hook_specs:
        hoff = va2off(hva)
        assert image[hoff:hoff + 4] == bytes.fromhex(old_hex), (hname, hex(hva), image[hoff:hoff + 4].hex())
        dst_va = gyro_syms[sym_name]
        struct.pack_into('<I', image, hoff, (encode_bl if is_bl else encode_b)(hva, dst_va))
        gyro_hooks[hname] = {'va': hex(hva), 'target_va': hex(dst_va), 'symbol': sym_name}

    # Extend PT_LOAD[0].p_filesz/p_memsz 0x2E9E44 -> 0x2EA448 (covers 0x2E9E50..0x2EA447 caves; PT_LOAD[1] starts at vaddr 0x2FA448)
    load0_idx = next(i for i, s in enumerate(elf.iter_segments())
                     if s['p_type'] == 'PT_LOAD' and s['p_vaddr'] == 0)
    ph0_off = elf.header['e_phoff'] + load0_idx * elf.header['e_phentsize']
    assert struct.unpack_from('<QQ', image, ph0_off + 32) == (0x2E9E44, 0x2E9E44)
    struct.pack_into('<QQ', image, ph0_off + 32, 0x2EA448, 0x2EA448)

    # Extend PT_LOAD[1].p_memsz from 0x1649A8 -> 0x164A48 (covers 0x45EE80..0x45EE8F: og_flag, pb_wh, ntsc_fps_flag; 0 extra pages)
    load1_idx = next(i for i, s in enumerate(elf.iter_segments())
                     if s['p_type'] == 'PT_LOAD' and s['p_vaddr'] == 0x2FA448)
    ph1_off = elf.header['e_phoff'] + load1_idx * elf.header['e_phentsize']
    assert ph1_off + 40 == 0xA0
    assert struct.unpack_from('<Q', image, 0xA0)[0] == 0x1649A8
    struct.pack_into('<Q', image, 0xA0, 0x164A48)

    out = bytes(image)
    return out, {
        'source_sha256': OFFICIAL_LIBMPR_SHA256,
        'output_sha256': sha(out),
        'output_bytes': len(out),
        'ph0_p_filesz_before': '0x2e9e44',
        'ph0_p_filesz_after': '0x2ea448',
        'ph1_p_memsz_before': '0x1649a8',
        'ph1_p_memsz_after': '0x164a48',
        'og_flag_va': '0x45ee80',
        'pb_wh_va': '0x45ee84',
        'ntsc_fps_flag_va': '0x45ee88',
        'plan': LIBMPR_OG_PLAN.name,
        'plan_sha256': sha(LIBMPR_OG_PLAN.read_bytes()),
        'patches_applied': len(plan['patches']),
        'gyro_100p': {
            'source_sha256': sha(LIBMPR_GYRO_100P_C.read_bytes()),
            'slot_va': hex(LIBMPR_GYRO_SLOT_VA),
            'bytes': len(gyro_blob),
            'capacity': LIBMPR_GYRO_SLOT_MAX,
            'hooks': gyro_hooks,
        },
    }


def patch_appfw_battery_cert(raw: bytes) -> tuple[bytes, list[dict]]:
    """Bypass soft certification_status==2 in infra_wrapper_upm_callback_battery_level (4 insns, 16 B)."""
    image = bytearray(raw)
    details = []
    for name, va, old_u32, new_u32 in BATTERY_CERT_BYPASS_PATCHES:
        cur = struct.unpack_from('<I', image, va)[0]
        assert cur == old_u32, (name, hex(va), hex(cur), hex(old_u32))
        struct.pack_into('<I', image, va, new_u32)
        details.append({'name': name, 'va': hex(va), 'old': hex(old_u32), 'new': hex(new_u32)})
    return bytes(image), details


def build_ap(output: Path = DEFAULT_OUTPUT, *, appfw_src: Path = OFFICIAL_APPFW,
             libmpr_src: Path = OFFICIAL_LIBMPR, lut_storage: str = 'cert-link',
             raw_plugin: bool = True, ext_icons: bool = True) -> dict:
    src_appfw = appfw_src.read_bytes()
    assert sha(src_appfw) == OFFICIAL_APPFW_SHA256, 'appFw.so does not match official 6.02 baseline'
    src_libmpr = libmpr_src.read_bytes()

    patched_appfw, lut_details = patch_appfw_custom_lut(src_appfw, lut_storage=lut_storage)
    patched_appfw, ext_details = patch_appfw_ext_menu(patched_appfw, raw_plugin=raw_plugin, ext_icons=ext_icons)
    patched_appfw, batt_details = patch_appfw_battery_cert(patched_appfw)
    patched_libmpr, mpr_details = patch_libmpr_35k(src_libmpr)

    (output / 'lib').mkdir(parents=True, exist_ok=True)
    (output / 'lib/appFw.so').write_bytes(patched_appfw)
    (output / 'lib/libmpr.so').write_bytes(patched_libmpr)

    manifest = {
        'architecture': 'zero_8k_clean_ap_v2',
        'cp_abi': CP_PROTOCOL_ABI,
        'required_cp_build': hex(CP_PROTOCOL_BUILD),
        'lut_storage': lut_storage,
        'raw_plugin': raw_plugin,
        'uxc_modified': 0,
        'files': {
            'lib/appFw.so': {
                'source_sha256': OFFICIAL_APPFW_SHA256,
                'output_sha256': sha(patched_appfw),
                'source_bytes': len(src_appfw),
                'output_bytes': len(patched_appfw),
            },
            'lib/libmpr.so': {
                'source_sha256': OFFICIAL_LIBMPR_SHA256,
                'output_sha256': mpr_details['output_sha256'],
                'source_bytes': len(src_libmpr),
                'output_bytes': mpr_details['output_bytes'],
            },
        },
        'custom_lut': lut_details,
        'extended_format': ext_details,
        'battery_cert_bypass': batt_details,
        'libmpr_35k': mpr_details,
    }
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', 'utf-8')
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument('--overwrite', action='store_true')
    parser.add_argument('--lut-storage', choices=LUT_DIRS, default='cert-link',
                        help='cert-link requires /usr/data/lut -> /cert/lut. No option migrates existing LUTs.')
    parser.add_argument('--raw-plugin', action=argparse.BooleanOptionalAction, default=True,
                        help='Load optional /log/librawrec.so -> /usr/lib/librawrec.so RAW6 plugin at boot (default: enabled; --no-raw-plugin to disable)')
    parser.add_argument('--ext-icons', action=argparse.BooleanOptionalAction, default=True,
                        help='Register all 7 custom bold Extended Format Menu/Fn icons at runtime (default: enabled; --no-ext-icons to disable)')
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists() and not args.overwrite:
        parser.error(f'output exists (pass --overwrite): {output}')

    manifest = build_ap(output, lut_storage=args.lut_storage, raw_plugin=args.raw_plugin, ext_icons=args.ext_icons)
    lut = manifest['custom_lut']
    ext = manifest['extended_format']
    mpr = manifest['libmpr_35k']
    print(json.dumps({
        'output': str(output),
        'architecture': manifest['architecture'],
        'cp_abi': manifest['cp_abi'],
        'appfw_sha256': manifest['files']['lib/appFw.so']['output_sha256'],
        'raw_plugin': manifest['raw_plugin'],
        'lut_storage': lut['storage'],
        'libmpr_sha256': mpr['output_sha256'],
        'libmpr_gyro_100p': f"{mpr['gyro_100p']['bytes']}/{mpr['gyro_100p']['capacity']}",
        'ext_slots': {s['name']: f"{s['bytes']}/{s['capacity']}" for s in ext['slots']},
        'ext_hooks': ext['hooks'],
        'pt_load0_end': ext['pt_load0_end'],
        'menu_col19_count': len(lut['menu_col19']),
        'menu_opt_col19_count': len(lut['menu_opt_col19']),
        'haita_relocs_count': len(lut['haita_relocs']),
    }, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
