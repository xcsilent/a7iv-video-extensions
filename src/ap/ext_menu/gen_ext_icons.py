"""Generate compact 16-color 4-bit LZSS C header for all 28 Extended Format icons:
  - 7 Menu/Fn icons (80x40 RGBA4444)
  - 7 LiveView/Info HUD icons (96x32 RGBA4444)
  - 14 Main1 tile icons (80x60 RGBA4444: 7 white + 7 Sony orange via dual 32 B palette)
"""
from collections import Counter
from pathlib import Path
from PIL import Image

SRC_DIR = Path(__file__).resolve().parent / 'icons'
OUT_H = Path(__file__).resolve().parent / 'ap_ext_icons.h'

STEMS = [
    'full',   # row 1: ITEM_FULL (5594) - XAVC HS 3.5K>4K FF
    'og',     # row 2: ITEM_OG   (5595) - XAVC HS 3.5K OG
    'fhd',    # row 3: ITEM_FHD  (5596) - XAVC S 3.5K>HD FF
    '58k4k',  # row 4: ITEM_58K_4K (5597) - XAVC HS 5.8K>4K 1.2x
    '58khd',  # row 5: ITEM_58K_HD (5598) - XAVC S 5.8K>HD 1.2x
    's35og',  # row 6: ITEM_S35_OG (5599) - XAVC HS 4K 3:2 1.39x
    '3k2',    # row 7: ITEM_32K_100P (5610) - XAVC HS 3.2K 100p
]
HDR_IDX = [0, 0, 1, 0, 1, 0, 0]  # 0 = XAVC HS, 1 = XAVC S
HUD_SPLIT_X = 54                 # Left 54x32 shared prefix; right 42x32 badge
M1_HDR_BOX = (4, 5, 64, 29)      # Tight 60x24 header inside 70x60 Main1 icon
M1_BDG_BOX = (2, 34, 68, 52)     # Tight 66x18 badge inside 70x60 Main1 icon


def crop_rgba4(im: Image.Image, box: tuple[int, int, int, int]) -> list[tuple[int, int, int, int]]:
    return [
        (r >> 4, g >> 4, b >> 4, a >> 4)
        for r, g, b, a in im.crop(box).convert('RGBA').get_flattened_data()
    ]


def lzss_enc(raw: bytes) -> bytes:
    out = bytearray()
    i, n = 0, len(raw)
    while i < n:
        fpos = len(out)
        out.append(0)
        fl = 0
        for bit in range(8):
            if i >= n:
                break
            best_l, best_d = 0, 0
            for d in range(1, min(i, 4095) + 1):
                l = 0
                while l < 18 and i + l < n and raw[i - d + l] == raw[i + l]:
                    l += 1
                if l > best_l:
                    best_l, best_d = l, d
                if l == 18:
                    break
            if best_l >= 3:
                fl |= 1 << bit
                out.append(((best_d >> 8) << 4) | (best_l - 3))
                out.append(best_d & 0xFF)
                i += best_l
            else:
                out.append(raw[i])
                i += 1
        out[fpos] = fl
    return bytes(out)


def lzss_dec(src: bytes, out_len: int) -> bytes:
    dst = bytearray()
    i = 0
    while len(dst) < out_len:
        fl = src[i]
        i += 1
        for bit in range(8):
            if len(dst) >= out_len:
                break
            if fl & (1 << bit):
                b0, b1 = src[i], src[i + 1]
                i += 2
                d = ((b0 >> 4) << 8) | b1
                l = (b0 & 0xF) + 3
                for _ in range(l):
                    dst.append(dst[-d])
            else:
                dst.append(src[i])
                i += 1
    return bytes(dst)


def pack_chunks(chunks: list[bytes]) -> tuple[bytes, list[int]]:
    offs, acc = [], 0
    for c in chunks:
        offs.append(acc)
        acc += len(c)
    return b''.join(chunks), offs


def main() -> None:
    menu_imgs = [Image.open(SRC_DIR / f'{s}_menu.png') for s in STEMS]
    hud_imgs = [Image.open(SRC_DIR / f'{s}_hud.png') for s in STEMS]
    m1_imgs = [Image.open(SRC_DIR / f'{s}_m1_norm.png') for s in STEMS]

    # Verify exact prefix identity across HS (0,1,3,5,6) and S (2,4) for Menu, HUD & Main1
    menu_hdr_chunks = [crop_rgba4(menu_imgs[0], (0, 0, 76, 19)), crop_rgba4(menu_imgs[2], (0, 0, 76, 19))]
    for idx, im in enumerate(menu_imgs):
        assert crop_rgba4(im, (0, 0, 76, 19)) == menu_hdr_chunks[HDR_IDX[idx]], f'Menu hdr mismatch: {STEMS[idx]}'
    menu_bdg_chunks = [crop_rgba4(im, (0, 19, 76, 40)) for im in menu_imgs]

    hud_hdr_chunks = [
        crop_rgba4(hud_imgs[0], (0, 0, HUD_SPLIT_X, 32)),
        crop_rgba4(hud_imgs[2], (0, 0, HUD_SPLIT_X, 32)),
    ]
    for idx, im in enumerate(hud_imgs):
        assert crop_rgba4(im, (0, 0, HUD_SPLIT_X, 32)) == hud_hdr_chunks[HDR_IDX[idx]], f'HUD hdr mismatch: {STEMS[idx]}'
    hud_bdg_chunks = [crop_rgba4(im, (HUD_SPLIT_X, 0, 96, 32)) for im in hud_imgs]

    m1_hdr_chunks = [crop_rgba4(m1_imgs[0], M1_HDR_BOX), crop_rgba4(m1_imgs[2], M1_HDR_BOX)]
    for idx, im in enumerate(m1_imgs):
        assert crop_rgba4(im, M1_HDR_BOX) == m1_hdr_chunks[HDR_IDX[idx]], f'Main1 hdr mismatch: {STEMS[idx]}'
    m1_bdg_chunks = [crop_rgba4(im, M1_BDG_BOX) for im in m1_imgs]

    all_chunks = menu_hdr_chunks + menu_bdg_chunks + hud_hdr_chunks + hud_bdg_chunks + m1_hdr_chunks + m1_bdg_chunks
    cnt = Counter(p for c in all_chunks for p in c)

    cents = [
        (0, 0, 0, 0), (14, 14, 14, 15),
        (1, 1, 1, 15), (1, 1, 1, 13), (1, 1, 1, 9), (1, 1, 1, 5), (1, 1, 1, 2),
        (3, 3, 3, 15), (5, 5, 5, 15), (7, 7, 7, 15), (9, 9, 9, 15),
        (11, 11, 11, 15), (13, 13, 13, 15), (15, 15, 15, 15),
        (6, 6, 6, 11), (10, 10, 10, 13),
    ]
    for _ in range(20):
        cl = [[] for _ in range(16)]
        for p, w in cnt.items():
            bi = 0 if p == (0, 0, 0, 0) else min(
                range(1, 16), key=lambda i: (p[0] - cents[i][0]) ** 2 * 3 + (p[3] - cents[i][3]) ** 2 * 2
            )
            cl[bi].append((p, w))
        for i in range(2, 16):
            if cl[i]:
                tw = sum(w for _, w in cl[i])
                g = round(sum(p[0] * w for p, w in cl[i]) / tw)
                a = round(sum(p[3] * w for p, w in cl[i]) / tw)
                cents[i] = (g, g, g, a)

    pal16 = [(c[0] << 12) | (c[1] << 8) | (c[2] << 4) | c[3] for c in cents]
    # Dual Sony orange palette (#DD5533 fg, #221100 halo, preserving alpha) for Main1 selected state
    pal16_orange = [0x0000]
    for g, _, _, a in cents[1:]:
        t = max(0.0, min(1.0, (g - 1.0) / 13.0))
        r4 = round(2.0 + 11.0 * t)
        g4 = round(1.0 + 4.0 * t)
        b4 = round(0.0 + 3.0 * t)
        pal16_orange.append((r4 << 12) | (g4 << 8) | (b4 << 4) | a)

    def pack4(seq: list[tuple[int, int, int, int]]) -> bytes:
        nib = [
            0 if p == (0, 0, 0, 0) else min(
                range(1, 16), key=lambda i: (p[0] - cents[i][0]) ** 2 * 3 + (p[3] - cents[i][3]) ** 2 * 2
            )
            for p in seq
        ]
        return bytes((nib[i] << 4) | nib[i + 1] for i in range(0, len(nib), 2))

    def encode_list(seq_list: list[list[tuple[int, int, int, int]]]) -> list[bytes]:
        packed = [pack4(c) for c in seq_list]
        comp = [lzss_enc(p) for p in packed]
        for p, z in zip(packed, comp):
            assert lzss_dec(z, len(p)) == p
        return comp

    hdr_blob, hdr_off = pack_chunks(encode_list(menu_hdr_chunks))
    bdg_blob, bdg_off = pack_chunks(encode_list(menu_bdg_chunks))
    hud_hdr_blob, hud_hdr_off = pack_chunks(encode_list(hud_hdr_chunks))
    hud_bdg_blob, hud_bdg_off = pack_chunks(encode_list(hud_bdg_chunks))
    m1_hdr_z = encode_list(m1_hdr_chunks)
    m1_bdg_z = encode_list(m1_bdg_chunks)

    # 48p / 47.95p OSD & Main1 dynamic icon chunks (reusing exact shared 16-color palette
    # so the existing 28 format icons remain 100% bit-for-bit unchanged)
    fps48_specs = [
        ('48p_hud_r0.png', 40, 32, (0, 3, 40, 28)),     # LiveView standard OSD 40x32 (0x0200293E)
        ('48p_hud_r1.png', 76, 32, (8, 4, 68, 27)),     # LiveView fractional OSD 76x32 (0x020045E6)
        ('48p_hud_r2.png', 30, 22, (0, 1, 30, 20)),     # Compact / Info OSD 30x22 (0x02003520)
        ('48p_m1_norm.png', 70, 60, (8, 13, 62, 46)),   # Main1 / Fn tile 70x60 (80x60 stride +5 xoff)
    ]
    fps48_z = []
    for fname, ew, eh, box in fps48_specs:
        im = Image.open(SRC_DIR / fname)
        assert im.size == (ew, eh), (fname, im.size)
        raw4 = pack4(crop_rgba4(im, box))
        z = lzss_enc(raw4)
        assert lzss_dec(z, len(raw4)) == raw4
        fps48_z.append((box, z))

    # Slot placement for Main1 chunks (all strictly verified 0-xref dead slots)
    assert len(hud_bdg_blob) + len(m1_hdr_z[0]) <= 0xD80, 'ext_hud_a overflow'
    assert len(hud_hdr_blob) + len(m1_bdg_z[2]) <= 0x60C, 'ext_hud_b overflow'
    assert len(m1_hdr_z[1]) + len(m1_bdg_z[0]) <= 0x430, 'ext_m1_a overflow'
    assert len(m1_bdg_z[1]) + len(m1_bdg_z[3]) <= 0x410, 'ext_m1_b overflow'
    assert sum(len(z) for _, z in fps48_z[:3]) <= 0x484, 'ext_48p_a overflow'
    assert len(fps48_z[3][1]) <= 0x350, 'ext_48p_b overflow'

    fmt = lambda b: ','.join(str(x) for x in b)
    code = (
        '/* Auto-generated 28 Extended Format icons (7 Menu 80x40 + 7 HUD 96x32 + 14 Main1 80x60).\n'
        ' * RGBA4444, Bold, shared 16-color 4-bit LZSS + dual white/orange palettes.\n'
        ' * Rows 1..7: 3.5K>4K FF, 3.5K OG, 3.5K>HD FF, 5.8K>4K 1.2x, 5.8K>HD 1.2x, 4K 3:2 S35, 3.2K 100p. */\n'
        '#pragma once\n'
        '#include <stdint.h>\n'
        'enum {\n'
        '    EXT_ICON_COUNT = 7,\n'
        '    EXT_ICON_W = 76,\n'
        '    EXT_ICON_H = 40,\n'
        '    EXT_ICON_HDR_H = 19,\n'
        '    EXT_ICON_BDG_H = 21,\n'
        '    EXT_ICON_STRIDE = 80,\n'
        '    EXT_ICON_XOFF = 2,\n'
        '    EXT_HUD_ICON_W = 96,\n'
        '    EXT_HUD_ICON_H = 32,\n'
        f'    EXT_HUD_HDR_W = {HUD_SPLIT_X},\n'
        f'    EXT_HUD_BDG_W = {96 - HUD_SPLIT_X},\n'
        '    EXT_M1_ICON_W = 80,\n'
        '    EXT_M1_ICON_H = 60,\n'
        '    EXT_M1_XOFF = 5,\n'
        '    EXT_M1_HDR_X = 4, EXT_M1_HDR_Y = 5, EXT_M1_HDR_W = 60, EXT_M1_HDR_H = 24,\n'
        '    EXT_M1_BDG_X = 2, EXT_M1_BDG_Y = 34, EXT_M1_BDG_W = 66, EXT_M1_BDG_H = 18,\n'
        '};\n'
        f'static const uint16_t ext_icon_pal16[16] = {{{",".join(f"0x{v:04X}U" for v in pal16)}}};\n'
        f'static const uint16_t ext_icon_pal16_orange[16] = {{{",".join(f"0x{v:04X}U" for v in pal16_orange)}}};\n'
        f'static const uint8_t ext_icon_hdr_idx[7] = {{{",".join(str(x) for x in HDR_IDX)}}};\n'
        f'static const uint16_t ext_icon_hdr_off[2] = {{{",".join(str(x) for x in hdr_off)}}};\n'
        f'static const uint16_t ext_icon_bdg_off[7] = {{{",".join(str(x) for x in bdg_off)}}};\n'
        f'static const uint16_t ext_hud_hdr_off[2] = {{{",".join(str(x) for x in hud_hdr_off)}}};\n'
        f'static const uint16_t ext_hud_bdg_off[7] = {{{",".join(str(x) for x in hud_bdg_off)}}};\n'
        '__attribute__((section(".ext_wire_rodata")))\n'
        f'static const uint8_t ext_icon_hdrs_lzss[{len(hdr_blob)}] = {{{fmt(hdr_blob)}}};\n'
        f'static const uint8_t ext_icon_bdgs_lzss[{len(bdg_blob)}] = {{{fmt(bdg_blob)}}};\n'
        '__attribute__((section(".ext_hud_b_rodata")))\n'
        f'static const uint8_t ext_hud_hdrs_lzss[{len(hud_hdr_blob)}] = {{{fmt(hud_hdr_blob)}}};\n'
        '__attribute__((section(".ext_hud_a_rodata")))\n'
        f'static const uint8_t ext_hud_bdgs_lzss[{len(hud_bdg_blob)}] = {{{fmt(hud_bdg_blob)}}};\n'
        '__attribute__((section(".ext_hud_a_rodata")))\n'
        f'static const uint8_t ext_m1_hdr0_lzss[{len(m1_hdr_z[0])}] = {{{fmt(m1_hdr_z[0])}}};\n'
        '__attribute__((section(".ext_m1_a_rodata")))\n'
        f'static const uint8_t ext_m1_hdr1_lzss[{len(m1_hdr_z[1])}] = {{{fmt(m1_hdr_z[1])}}};\n'
        '__attribute__((section(".ext_m1_a_rodata")))\n'
        f'static const uint8_t ext_m1_bdg0_lzss[{len(m1_bdg_z[0])}] = {{{fmt(m1_bdg_z[0])}}};\n'
        '__attribute__((section(".ext_m1_b_rodata")))\n'
        f'static const uint8_t ext_m1_bdg1_lzss[{len(m1_bdg_z[1])}] = {{{fmt(m1_bdg_z[1])}}};\n'
        '__attribute__((section(".ext_hud_b_rodata")))\n'
        f'static const uint8_t ext_m1_bdg2_lzss[{len(m1_bdg_z[2])}] = {{{fmt(m1_bdg_z[2])}}};\n'
        '__attribute__((section(".ext_m1_b_rodata")))\n'
        f'static const uint8_t ext_m1_bdg3_lzss[{len(m1_bdg_z[3])}] = {{{fmt(m1_bdg_z[3])}}};\n'
        f'static const uint8_t ext_m1_bdg4_lzss[{len(m1_bdg_z[4])}] = {{{fmt(m1_bdg_z[4])}}};\n'
        '__attribute__((section(".ext_init_rodata")))\n'
        f'static const uint8_t ext_m1_bdg5_lzss[{len(m1_bdg_z[5])}] = {{{fmt(m1_bdg_z[5])}}};\n'
        '__attribute__((section(".ext_callbacks_rodata")))\n'
        f'static const uint8_t ext_m1_bdg6_lzss[{len(m1_bdg_z[6])}] = {{{fmt(m1_bdg_z[6])}}};\n'
        'enum {\n'
        '    EXT_FPS48_R0_W = 40, EXT_FPS48_R0_H = 32, EXT_FPS48_R0_X = 0, EXT_FPS48_R0_Y = 3, EXT_FPS48_R0_CW = 40, EXT_FPS48_R0_CH = 25,\n'
        '    EXT_FPS48_R1_W = 76, EXT_FPS48_R1_H = 32, EXT_FPS48_R1_X = 8, EXT_FPS48_R1_Y = 4, EXT_FPS48_R1_CW = 60, EXT_FPS48_R1_CH = 23,\n'
        '    EXT_FPS48_R2_W = 30, EXT_FPS48_R2_H = 22, EXT_FPS48_R2_X = 0, EXT_FPS48_R2_Y = 1, EXT_FPS48_R2_CW = 30, EXT_FPS48_R2_CH = 19,\n'
        '    EXT_FPS48_M1_X = 8,  EXT_FPS48_M1_Y = 13, EXT_FPS48_M1_CW = 54, EXT_FPS48_M1_CH = 33,\n'
        '};\n'
        '__attribute__((section(".ext_48p_a_rodata")))\n'
        f'static const uint8_t ext_fps48_r0_lzss[{len(fps48_z[0][1])}] = {{{fmt(fps48_z[0][1])}}};\n'
        '__attribute__((section(".ext_48p_a_rodata")))\n'
        f'static const uint8_t ext_fps48_r1_lzss[{len(fps48_z[1][1])}] = {{{fmt(fps48_z[1][1])}}};\n'
        '__attribute__((section(".ext_48p_a_rodata")))\n'
        f'static const uint8_t ext_fps48_r2_lzss[{len(fps48_z[2][1])}] = {{{fmt(fps48_z[2][1])}}};\n'
        '__attribute__((section(".ext_48p_b_rodata")))\n'
        f'static const uint8_t ext_fps48_m1_lzss[{len(fps48_z[3][1])}] = {{{fmt(fps48_z[3][1])}}};\n'
    )
    OUT_H.write_text(code, encoding='ascii')
    m1_tot = sum(len(x) for x in m1_hdr_z + m1_bdg_z)
    print(
        f'Wrote {OUT_H.name}: '
        f'menu={len(hdr_blob)+len(bdg_blob)}B, hud={len(hud_hdr_blob)+len(hud_bdg_blob)}B, '
        f'm1={m1_tot}B (hdr={[len(x) for x in m1_hdr_z]}, bdg={[len(x) for x in m1_bdg_z]}), '
        f'fps48={[len(z) for _, z in fps48_z]}, '
        f'ext_hud_a={len(hud_bdg_blob)+len(m1_hdr_z[0])}/{0xD80}B, '
        f'ext_hud_b={len(hud_hdr_blob)+len(m1_bdg_z[2])}/{0x60C}B, '
        f'ext_m1_a={len(m1_hdr_z[1])+len(m1_bdg_z[0])}/{0x430}B, '
        f'ext_m1_b={len(m1_bdg_z[1])+len(m1_bdg_z[3])}/{0x410}B'
    )


if __name__ == '__main__':
    main()
