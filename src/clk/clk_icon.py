"""Custom 70x35 4-bit dual-palette icon ("CLKI" v1) generator and codec for .clk files.

Binary chunk layout (fixed 1,312 bytes / 0x520, appended after the 2,560 B .clk recipe):
  +0x000  4 B     magic          "CLKI" (0x494B4C43)
  +0x004  1 B     version        1
  +0x005  1 B     format         0 (4-bit 16-color dual RGBA4444 palette)
  +0x006  1 B     width          70
  +0x007  1 B     height         35
  +0x008  4 B     payload_bytes  1296 (32 + 32 + 1225 + 7)
  +0x00C  4 B     crc32          IEEE CRC-32 of [0x000..0x00C) + [0x010..0x520)
  +0x010  32 B    pal_norm[16]   Normal-state little-endian RGBA4444 palette (idx 0 = 0x0000)
  +0x030  32 B    pal_sel[16]    Selected-state little-endian RGBA4444 palette (idx 0 = 0x0000)
  +0x050  1225 B  pixels[1225]   Row-major 70x35 4-bit indices: high nibble = even x, low nibble = odd x
  +0x519  7 B     pad[7]         Zero padding to 16-byte alignment (total 1,312 B)
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import struct
import zlib

import numpy as np
from PIL import Image, ImageDraw, ImageFont

CLK_ICON_MAGIC = b"CLKI"
CLK_ICON_VERSION = 1
CLK_ICON_FMT_IDX4_DUAL = 0
CLK_ICON_W = 70
CLK_ICON_H = 35
CLK_ICON_PIXEL_BYTES = (CLK_ICON_W * CLK_ICON_H) // 2  # 1,225 B
CLK_ICON_PAYLOAD_BYTES = 1296  # 32 + 32 + 1225 + 7
CLK_ICON_CHUNK_SIZE = 1312  # 0x520

# Pure Sony stock Creative Look 16-color dual RGBA4444 palettes (measured from 0x02000713 / 0x0200093B):
#   0: transparent
#   1..3: semi-transparent black AA edge (0x0004, 0x0009, 0x000D)
#   4: opaque 1 px black outline (0x000F)
#   5..15: grayscale ramp 2..13 -> normal white 0xDDDF / selected Sony orange 0xD63F
SONY_BOX_PAL_NORM: tuple[int, ...] = (
    0x0000,
    0x0004,
    0x0009,
    0x000D,
    0x000F,
    0x222F,
    0x333F,
    0x444F,
    0x555F,
    0x666F,
    0x777F,
    0x888F,
    0x999F,
    0xAAAF,
    0xCCCF,
    0xDDDF,
)

SONY_BOX_PAL_SEL: tuple[int, ...] = (
    0x0000,
    0x0004,
    0x0009,
    0x000D,
    0x000F,
    0x210F,
    0x311F,
    0x421F,
    0x521F,
    0x631F,
    0x731F,
    0x842F,
    0x942F,
    0xA52F,
    0xC53F,
    0xD63F,
)

# Compact built-in 5x7 bitmap font fallback (used only if no bold TTF is available)
_FONT_5X7: dict[str, tuple[str, ...]] = {
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("01110", "10000", "11110", "10001", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": ("11100", "10010", "10001", "10001", "10001", "10010", "11100"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01110", "10001", "10000", "10111", "10001", "10001", "01110"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "J": ("00111", "00010", "00010", "00010", "10010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
    "+": ("00000", "00100", "00100", "11111", "00100", "00100", "00000"),
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
}

_FONT_CANDIDATES = (
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/calibrib.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "arialbd.ttf",
    "DejaVuSans-Bold.ttf",
)

_CJK_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/Dengb.ttf",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansSC-Bold.otf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def rgba8888_to_rgba4444(r: int, g: int, b: int, a: int) -> int:
    r4 = min(15, (int(r) + 8) // 17)
    g4 = min(15, (int(g) + 8) // 17)
    b4 = min(15, (int(b) + 8) // 17)
    a4 = min(15, (int(a) + 8) // 17)
    if a4 == 0:
        return 0x0000
    return (r4 << 12) | (g4 << 8) | (b4 << 4) | a4


def rgba4444_to_rgba8888(val: int) -> tuple[int, int, int, int]:
    r4 = (val >> 12) & 0xF
    g4 = (val >> 8) & 0xF
    b4 = (val >> 4) & 0xF
    a4 = val & 0xF
    return (r4 * 17, g4 * 17, b4 * 17, a4 * 17)


def _auto_sony_orange_4444(val: int) -> int:
    """Map an RGBA4444 normal color to its Sony orange selected-state counterpart."""
    a4 = val & 0xF
    if a4 == 0:
        return 0x0000
    r4 = (val >> 12) & 0xF
    g4 = (val >> 8) & 0xF
    b4 = (val >> 4) & 0xF
    if max(r4, g4, b4) == 0:
        return val  # Preserve black outline & semi-transparent shadow AA
    # Near-neutral gray/white -> exact Sony linear orange formula
    if max(r4, g4, b4) - min(r4, g4, b4) <= 2:
        v = min(13, int(round((r4 + g4 + b4) / 3.0)))
        sr = v
        sg = min(15, int(round(v * 6.0 / 13.0)))
        sb = min(15, int(round(v * 3.0 / 13.0)))
        return (sr << 12) | (sg << 8) | (sb << 4) | a4
    # Chromatic pixel -> preserve hue with a subtle warm Sony-orange lift
    sr = min(15, int(round(r4 * 0.85 + 13 * 0.15)))
    sg = min(15, int(round(g4 * 0.85 + 6 * 0.15)))
    sb = min(15, int(round(b4 * 0.85 + 3 * 0.15)))
    return (sr << 12) | (sg << 8) | (sb << 4) | a4


def pack_idx4(indices_hw: np.ndarray) -> bytes:
    """Pack (35, 70) uint8 palette indices [0..15] into 1,225 B (high nibble=even x, low nibble=odd x)."""
    arr = np.asarray(indices_hw, dtype=np.uint8)
    if arr.shape != (CLK_ICON_H, CLK_ICON_W):
        raise ValueError(f"Expected index grid ({CLK_ICON_H}, {CLK_ICON_W}), got {arr.shape}")
    if int(arr.max()) > 15:
        raise ValueError("Palette index exceeds 15")
    hi = (arr[:, 0::2] & 0xF) << 4
    lo = arr[:, 1::2] & 0xF
    packed = (hi | lo).astype(np.uint8).tobytes()
    assert len(packed) == CLK_ICON_PIXEL_BYTES
    return packed


def unpack_idx4(pixels_idx4: bytes) -> np.ndarray:
    """Unpack 1,225 B 4-bit stream (high nibble=even x, low nibble=odd x) into (35, 70) uint8 array."""
    if len(pixels_idx4) != CLK_ICON_PIXEL_BYTES:
        raise ValueError(f"Expected {CLK_ICON_PIXEL_BYTES} packed pixel bytes, got {len(pixels_idx4)}")
    raw = np.frombuffer(pixels_idx4, dtype=np.uint8).reshape(CLK_ICON_H, CLK_ICON_W // 2)
    out = np.empty((CLK_ICON_H, CLK_ICON_W), dtype=np.uint8)
    out[:, 0::2] = (raw >> 4) & 0xF
    out[:, 1::2] = raw & 0xF
    return out


@dataclass
class ClkIcon:
    pal_norm: tuple[int, ...]
    pal_sel: tuple[int, ...]
    pixels_idx4: bytes

    def __post_init__(self) -> None:
        if len(self.pal_norm) != 16 or len(self.pal_sel) != 16:
            raise ValueError("pal_norm and pal_sel must each have 16 uint16 RGBA4444 entries")
        self.pal_norm = tuple(int(v) & 0xFFFF for v in self.pal_norm)
        self.pal_sel = tuple(int(v) & 0xFFFF for v in self.pal_sel)
        if not isinstance(self.pixels_idx4, (bytes, bytearray)):
            raise TypeError("pixels_idx4 must be bytes")
        self.pixels_idx4 = bytes(self.pixels_idx4)
        if len(self.pixels_idx4) != CLK_ICON_PIXEL_BYTES:
            raise ValueError(
                f"pixels_idx4 must be {CLK_ICON_PIXEL_BYTES} bytes, got {len(self.pixels_idx4)}"
            )

    def to_bytes(self) -> bytes:
        hdr_no_crc = struct.pack(
            "<4sBBBBI",
            CLK_ICON_MAGIC,
            CLK_ICON_VERSION,
            CLK_ICON_FMT_IDX4_DUAL,
            CLK_ICON_W,
            CLK_ICON_H,
            CLK_ICON_PAYLOAD_BYTES,
        )
        assert len(hdr_no_crc) == 12
        payload = (
            struct.pack("<16H", *self.pal_norm)
            + struct.pack("<16H", *self.pal_sel)
            + self.pixels_idx4
            + bytes(7)
        )
        assert len(payload) == CLK_ICON_PAYLOAD_BYTES
        crc = zlib.crc32(hdr_no_crc + payload) & 0xFFFFFFFF
        out = hdr_no_crc + struct.pack("<I", crc) + payload
        assert len(out) == CLK_ICON_CHUNK_SIZE
        return out

    @property
    def crc32(self) -> int:
        return struct.unpack_from("<I", self.to_bytes(), 12)[0]

    @classmethod
    def from_bytes(cls, data: bytes) -> "ClkIcon":
        if len(data) != CLK_ICON_CHUNK_SIZE:
            raise ValueError(
                f"Invalid CLKI chunk size: expected {CLK_ICON_CHUNK_SIZE}, got {len(data)}"
            )
        magic, version, fmt, w, h, payload_bytes, stored_crc = struct.unpack_from(
            "<4sBBBBII", data, 0
        )
        if magic != CLK_ICON_MAGIC:
            raise ValueError(f"Invalid CLKI magic: {magic!r}")
        if version != CLK_ICON_VERSION:
            raise ValueError(f"Unsupported CLKI version: {version}")
        if fmt != CLK_ICON_FMT_IDX4_DUAL:
            raise ValueError(f"Unsupported CLKI format: {fmt}")
        if w != CLK_ICON_W or h != CLK_ICON_H:
            raise ValueError(f"Unsupported CLKI dimensions: {w}x{h} (expected {CLK_ICON_W}x{CLK_ICON_H})")
        if payload_bytes != CLK_ICON_PAYLOAD_BYTES:
            raise ValueError(
                f"Invalid CLKI payload_bytes: {payload_bytes} (expected {CLK_ICON_PAYLOAD_BYTES})"
            )
        calc_crc = zlib.crc32(data[:12] + data[16:]) & 0xFFFFFFFF
        if stored_crc != calc_crc:
            raise ValueError(
                f"CLKI CRC-32 mismatch: stored=0x{stored_crc:08x}, calc=0x{calc_crc:08x}"
            )
        pal_norm = struct.unpack_from("<16H", data, 0x10)
        pal_sel = struct.unpack_from("<16H", data, 0x30)
        pixels = bytes(data[0x50 : 0x50 + CLK_ICON_PIXEL_BYTES])
        return cls(pal_norm=pal_norm, pal_sel=pal_sel, pixels_idx4=pixels)

    def to_rgba_images(self) -> tuple[Image.Image, Image.Image]:
        """Decode into (normal_rgba, selected_rgba) 70x35 Pillow RGBA images for preview/testing."""
        idx = unpack_idx4(self.pixels_idx4)
        imgs: list[Image.Image] = []
        for pal in (self.pal_norm, self.pal_sel):
            lut = np.array([rgba4444_to_rgba8888(c) for c in pal], dtype=np.uint8)
            rgba = lut[idx]
            imgs.append(Image.fromarray(rgba, mode="RGBA"))
        return imgs[0], imgs[1]


def derive_badge_label(name: str) -> str:
    """Derive a crisp 1-3 char uppercase ASCII badge label from a Creative Look name.

    Examples:
      'FL2'          -> 'FL2'
      'NC'           -> 'NC'
      'ClassicNeg'   -> 'CN'
      'Portra400'    -> 'P4'
      'TealOrange'   -> 'TO'
      'FujiPro400H'  -> 'FP4'
      '胶片预设'     -> 'CL'
    """
    cleaned = (name or "").strip()
    ascii_only = re.sub(r"[^0-9A-Za-z]+", " ", cleaned).strip()
    if not ascii_only:
        return "CL"

    compact = ascii_only.replace(" ", "")
    if 1 <= len(compact) <= 3:
        return compact.upper()

    # Split on whitespace, CamelCase boundaries, and letter<->digit boundaries
    tokens = re.findall(r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z]+|[0-9]+", ascii_only)
    if len(tokens) >= 2:
        chars: list[str] = []
        for tok in tokens:
            chars.append(tok[0].upper())
            if len(chars) == 3:
                break
        return "".join(chars)

    # Single long ASCII word (e.g. 'Velvia', 'Kodachrome') -> first 2 uppercase chars
    return compact[:2].upper()


def _load_bold_font(size: int) -> ImageFont.FreeTypeFont | None:
    for cand in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(cand, size=size)
        except OSError:
            continue
    return None


def _load_cjk_bold_font(size: int) -> ImageFont.FreeTypeFont | None:
    for cand in _CJK_FONT_CANDIDATES:
        try:
            return ImageFont.truetype(cand, size=size)
        except OSError:
            continue
    return None


def has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def derive_smart_badge_label(name: str, *, prefer_cjk: bool = True) -> str:
    """Derive a crisp Sony box badge label: up to 2 CJK chars when Chinese fits cleanly, else 1-3 ASCII chars."""
    cleaned = (name or "").strip()
    if prefer_cjk and has_cjk(cleaned):
        cjk_chars = _CJK_RE.findall(cleaned)
        if 1 <= len(cjk_chars) <= 2:
            return "".join(cjk_chars)
        if len(cjk_chars) > 2:
            return "".join(cjk_chars[-2:])
    return derive_badge_label(cleaned)


def _draw_bitmap_label_2x(draw: ImageDraw.ImageDraw, label: str, cx: int, cy: int, scale: int) -> None:
    """Fallback crisp pixel-font renderer when no system bold TTF is present."""
    glyphs = [_FONT_5X7.get(ch, _FONT_5X7["-"]) for ch in label]
    gw = 5 * scale
    gh = 7 * scale
    gap = max(2, scale)
    total_w = len(glyphs) * gw + max(0, len(glyphs) - 1) * gap
    x0 = cx - total_w // 2
    y0 = cy - gh // 2
    for gi, rows in enumerate(glyphs):
        gx = x0 + gi * (gw + gap)
        for ry, row in enumerate(rows):
            for rx, bit in enumerate(row):
                if bit == "1":
                    px = gx + rx * scale
                    py = y0 + ry * scale
                    draw.rectangle([px, py, px + scale - 1, py + scale - 1], fill=255)


def render_sony_box_icon(label: str, *, fallback_ascii: str | None = None) -> ClkIcon:
    """Render a pure Sony stock-style 70x35 Creative Look icon (white normal / Sony orange selected).

    Matches official ST/FL2 geometry:
      - Outer box x=[19..50], y=[6..31] (2 px stroke, top-right cutout for star)
      - Sony 4-point star at top-right (center ~(47, 7))
      - Centered bold 1-3 ASCII character or 1-2 CJK Chinese character badge label
      - 1 px black outline (0x000F) with AA shadow (0x0004/0x0009/0x000D) on transparent background
    """
    raw_label = (label or "").strip()
    is_cjk = has_cjk(raw_label)
    if is_cjk:
        # Keep up to 2 CJK chars (or 1 CJK + 1-2 ASCII); fall back to ASCII if no CJK TTF exists
        kept = re.sub(r"[^0-9A-Za-z+\-\u4e00-\u9fff]", "", raw_label)
        cjk_only = _CJK_RE.findall(kept)
        if len(cjk_only) >= 2:
            badge = "".join(cjk_only[:2])
        else:
            badge = kept[:2] if kept else "CL"
        if _load_cjk_bold_font(24) is None:
            is_cjk = False
            badge = re.sub(r"[^0-9A-Za-z+\-]", "", (fallback_ascii or derive_badge_label(raw_label)).upper())[:3] or "CL"
    else:
        badge = re.sub(r"[^0-9A-Za-z+\-]", "", raw_label.upper())[:3] or "CL"

    # 2x supersampled grayscale foreground mask (140 x 70)
    w2, h2 = CLK_ICON_W * 2, CLK_ICON_H * 2
    mask_img = Image.new("L", (w2, h2), 0)
    draw = ImageDraw.Draw(mask_img)

    # 1. Outer square frame (x=19..50, y=6..31 -> 2x: 38..100, 12..62, stroke=4 px)
    # Slightly widen box by 2 px on each side for 2-char CJK legibility while staying inside 70x35 safely
    bx0, by0, bx1, by1 = (34, 12, 104, 62) if (is_cjk and len(badge) >= 2) else (38, 12, 100, 62)
    stroke = 4
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=4, outline=255, width=stroke)

    # Clear top-right corner gap for the 4-point Sony star
    star_dx = 4 if (is_cjk and len(badge) >= 2) else 0
    draw.rectangle([82 + star_dx, 0, 108 + star_dx, 28], fill=0)

    # 2. Sony 4-point star at (47.5, 7.5) -> 2x: (95, 15)
    scx, scy = 95 + star_dx, 15
    outer_r = 12
    inner_r = 3.6
    star_pts = [
        (scx, scy - outer_r),
        (scx + inner_r, scy - inner_r),
        (scx + outer_r, scy),
        (scx + inner_r, scy + inner_r),
        (scx, scy + outer_r),
        (scx - inner_r, scy + inner_r),
        (scx - outer_r, scy),
        (scx - inner_r, scy - inner_r),
    ]
    draw.polygon(star_pts, fill=255)

    # 3. Centered bold badge text inside inner box
    inner_cx, inner_cy = 69, 39
    if is_cjk:
        max_tw = 56 if len(badge) >= 2 else 36
        max_th = 34
        font_size = 28 if len(badge) == 1 else 26
        font = _load_cjk_bold_font(font_size)
        while font is not None and font_size > 14:
            bbox = draw.textbbox((0, 0), badge, font=font)
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            if tw <= max_tw and th <= max_th:
                break
            font_size -= 1
            font = _load_cjk_bold_font(font_size)
        if font is not None:
            bbox = draw.textbbox((0, 0), badge, font=font)
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            tx = inner_cx - tw / 2.0 - bbox[0]
            ty = inner_cy - th / 2.0 - bbox[1]
            draw.text((tx, ty), badge, fill=255, font=font)
    else:
        max_tw = 48
        max_th = 30
        font_size = 28 if len(badge) <= 2 else 21
        font = _load_bold_font(font_size)
        if font is not None:
            while font_size > 12:
                bbox = draw.textbbox((0, 0), badge, font=font)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
                if tw <= max_tw and th <= max_th:
                    break
                font_size -= 2
                font = _load_bold_font(font_size)
            if font is not None:
                bbox = draw.textbbox((0, 0), badge, font=font)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
                tx = inner_cx - tw / 2.0 - bbox[0]
                ty = inner_cy - th / 2.0 - bbox[1]
                draw.text((tx, ty), badge, fill=255, font=font)
        else:
            scale = 3 if len(badge) <= 2 else 2
            _draw_bitmap_label_2x(draw, badge, inner_cx, inner_cy, scale)

    # Downsample 2x -> 1x (70 x 35)
    fg_img = mask_img.resize((CLK_ICON_W, CLK_ICON_H), Image.Resampling.LANCZOS)
    fg = np.asarray(fg_img, dtype=np.float32) / 255.0

    # 1 px neighborhood dilation for Sony-style dark outline + AA halo
    padded = np.pad(fg, 1, mode="constant", constant_values=0.0)
    nbr_cross = np.maximum.reduce([
        padded[0:-2, 1:-1],
        padded[2:, 1:-1],
        padded[1:-1, 0:-2],
        padded[1:-1, 2:],
    ])
    nbr_diag = np.maximum.reduce([
        padded[0:-2, 0:-2],
        padded[0:-2, 2:],
        padded[2:, 0:-2],
        padded[2:, 2:],
    ])

    idx = np.zeros((CLK_ICON_H, CLK_ICON_W), dtype=np.uint8)
    # Foreground brightness -> palette indices 5..15 (0x222F .. 0xDDDF)
    fg_mask = fg >= 0.14
    fg_level = np.clip(np.round(5.0 + (fg - 0.14) / 0.78 * 10.0), 5, 15).astype(np.uint8)
    idx[fg_mask] = fg_level[fg_mask]

    # Background pixels touching foreground -> 1 px black outline (4 = 0x000F) / AA halo (1..3)
    bg_mask = ~fg_mask
    outline_strength = np.maximum(nbr_cross, 0.72 * nbr_diag)
    idx[bg_mask & (outline_strength >= 0.45)] = 4
    idx[bg_mask & (outline_strength >= 0.25) & (outline_strength < 0.45)] = 3
    idx[bg_mask & (outline_strength >= 0.12) & (outline_strength < 0.25)] = 2
    idx[bg_mask & (outline_strength >= 0.05) & (outline_strength < 0.12)] = 1

    return ClkIcon(
        pal_norm=SONY_BOX_PAL_NORM,
        pal_sel=SONY_BOX_PAL_SEL,
        pixels_idx4=pack_idx4(idx),
    )


def _fit_rgba_canvas(src: Path | str | Image.Image) -> Image.Image:
    im = src.convert("RGBA") if isinstance(src, Image.Image) else Image.open(src).convert("RGBA")
    if im.size == (CLK_ICON_W, CLK_ICON_H):
        return im
    sw, sh = im.size
    if sw <= 0 or sh <= 0:
        raise ValueError(f"Invalid PNG dimensions: {im.size}")
    scale = min(CLK_ICON_W / sw, CLK_ICON_H / sh)
    nw = max(1, min(CLK_ICON_W, int(round(sw * scale))))
    nh = max(1, min(CLK_ICON_H, int(round(sh * scale))))
    resized = im.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (CLK_ICON_W, CLK_ICON_H), (0, 0, 0, 0))
    canvas.paste(resized, ((CLK_ICON_W - nw) // 2, (CLK_ICON_H - nh) // 2))
    return canvas


def icon_from_png(
    norm_png: Path | str | Image.Image,
    sel_png: Path | str | Image.Image | None = None,
    *,
    auto_orange_sel: bool = True,
) -> ClkIcon:
    """Import a custom PNG (optionally with a dedicated selected-state PNG) into a ClkIcon.

    Proportionally fits and centers into 70x35, reserves index 0 for transparent (0x0000),
    and quantizes visible pixels into up to 15 RGBA4444 entries.
    """
    norm_im = _fit_rgba_canvas(norm_png)
    norm_arr = np.asarray(norm_im, dtype=np.uint8)
    vis_mask = norm_arr[..., 3] >= 24

    idx = np.zeros((CLK_ICON_H, CLK_ICON_W), dtype=np.uint8)
    pal_norm = [0x0000] * 16
    pal_sel = [0x0000] * 16

    if np.any(vis_mask):
        # Quantize visible pixels to <= 15 colors using Pillow MEDIANCUT on an opaque-alpha RGB view
        # (composite alpha separately per cluster to preserve RGBA4444 translucency cleanly).
        vis_rgba = norm_arr[vis_mask]
        q_img = Image.fromarray(vis_rgba[:, :3].reshape(1, -1, 3), mode="RGB").quantize(
            colors=15, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE
        )
        q_idx = np.asarray(q_img, dtype=np.uint8).reshape(-1)
        unique_bins = np.unique(q_idx)

        sel_arr = np.asarray(_fit_rgba_canvas(sel_png), dtype=np.uint8) if sel_png is not None else None
        sel_vis = sel_arr[vis_mask] if sel_arr is not None else None

        remap = np.zeros(256, dtype=np.uint8)
        for slot, b in enumerate(unique_bins[:15], start=1):
            remap[b] = slot
            grp = vis_rgba[q_idx == b]
            mr, mg, mb, ma = np.median(grp, axis=0)
            c_norm = rgba8888_to_rgba4444(int(round(mr)), int(round(mg)), int(round(mb)), int(round(ma)))
            pal_norm[slot] = c_norm
            if sel_vis is not None:
                sgrp = sel_vis[q_idx == b]
                sr, sg, sb, sa = np.median(sgrp, axis=0)
                pal_sel[slot] = rgba8888_to_rgba4444(int(round(sr)), int(round(sg)), int(round(sb)), int(round(sa)))
            elif auto_orange_sel:
                pal_sel[slot] = _auto_sony_orange_4444(c_norm)
            else:
                pal_sel[slot] = c_norm

        idx[vis_mask] = remap[q_idx]

    return ClkIcon(
        pal_norm=tuple(pal_norm),
        pal_sel=tuple(pal_sel),
        pixels_idx4=pack_idx4(idx),
    )


def patch_clk_file_icon(
    src_path: Path,
    dst_path: Path,
    *,
    png_norm: Path | None = None,
    png_sel: Path | None = None,
    label: str | None = None,
    force: bool = False,
    strip: bool = False,
    preview_dir: Path | None = None,
) -> tuple[str, str]:
    """Attach, replace, or strip the trailing CLKI icon chunk without altering the first 2,560 B."""
    if __package__:
        from .clk_format import CLK_SIZE, CLK_SIZE_WITH_ICON, ClkRecipe
    else:
        from tools.clk.clk_format import CLK_SIZE, CLK_SIZE_WITH_ICON, ClkRecipe

    raw = src_path.read_bytes()
    rec = ClkRecipe.from_bytes(raw)
    recipe_2560 = raw[:CLK_SIZE]

    if strip:
        if len(raw) == CLK_SIZE:
            if dst_path != src_path:
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                dst_path.write_bytes(recipe_2560)
            return "unchanged", "-"
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        dst_path.write_bytes(recipe_2560)
        return "stripped", "-"

    if len(raw) == CLK_SIZE_WITH_ICON and not force:
        if dst_path != src_path:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            dst_path.write_bytes(raw)
        return "skipped", "existing"

    if png_norm is not None:
        icon = icon_from_png(png_norm, sel_png=png_sel)
        badge_desc = png_norm.name
    else:
        badge = label if label is not None else derive_badge_label(rec.name)
        icon = render_sony_box_icon(badge)
        badge_desc = badge

    out_bytes = recipe_2560 + icon.to_bytes()
    assert len(out_bytes) == CLK_SIZE_WITH_ICON
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_bytes(out_bytes)

    if preview_dir is not None:
        preview_dir.mkdir(parents=True, exist_ok=True)
        im_n, im_s = icon.to_rgba_images()
        im_n.save(preview_dir / f"{dst_path.stem}_norm.png")
        im_s.save(preview_dir / f"{dst_path.stem}_sel.png")

    return ("updated" if len(raw) == CLK_SIZE_WITH_ICON else "upgraded"), badge_desc


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    if __package__ in (None, ""):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

    ap = argparse.ArgumentParser(
        description="Batch attach, replace, or strip Sony-style 70x35 custom icons on .clk files (preserves first 2,560 B & CRC-32)."
    )
    ap.add_argument("input", type=Path, help="Input .clk file or directory containing .clk files")
    ap.add_argument("-o", "--output", type=Path, default=None, help="Output file/directory (default: update in-place)")
    ap.add_argument("--icon", type=Path, default=None, help="Custom normal-state PNG icon")
    ap.add_argument("--icon-sel", type=Path, default=None, help="Optional selected-state PNG icon")
    ap.add_argument("--icon-label", default=None, help="Override 1-3 char Sony box badge label")
    ap.add_argument("--force", action="store_true", help="Overwrite existing CLKI icon chunks")
    ap.add_argument("--strip", action="store_true", help="Remove CLKI icon chunk back to 2,560 B")
    ap.add_argument("--preview-dir", type=Path, default=None, help="Optional directory to save RGBA PNG previews")
    args = ap.parse_args(argv)

    inp: Path = args.input
    if inp.is_file():
        dst = args.output if args.output is not None else inp
        if dst.is_dir():
            dst = dst / inp.name
        status, desc = patch_clk_file_icon(
            inp, dst,
            png_norm=args.icon, png_sel=args.icon_sel, label=args.icon_label,
            force=args.force, strip=args.strip, preview_dir=args.preview_dir,
        )
        print(f"[{status:8s}] {dst} (icon={desc}, {dst.stat().st_size} B)")
        return 0

    if not inp.is_dir():
        print(f"error: input not found: {inp}", file=sys.stderr)
        return 1

    clk_files = sorted(p for p in inp.iterdir() if p.is_file() and p.suffix.lower() == ".clk")
    if not clk_files:
        print(f"No .clk files found in {inp}")
        return 0

    out_dir = args.output if args.output is not None else inp
    counts: dict[str, int] = {}
    for src in clk_files:
        dst = out_dir / src.name
        status, desc = patch_clk_file_icon(
            src, dst,
            png_norm=args.icon, png_sel=args.icon_sel, label=args.icon_label,
            force=args.force, strip=args.strip, preview_dir=args.preview_dir,
        )
        counts[status] = counts.get(status, 0) + 1
        print(f"[{status:8s}] {dst.name} (icon={desc}, {dst.stat().st_size} B)")
    summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    print(f"Done ({len(clk_files)} files): {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
