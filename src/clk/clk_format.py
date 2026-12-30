"""Binary 2,560-byte Creative Look Kit (.clk v1) recipe container for ILCE-7M4.

Layout (little-endian, packed, sizeof == 2560 bytes / 0xA00):
  +0x000  4 B   magic            "CLK1" (0x314B4C43)
  +0x004  2 B   version          1
  +0x006  2 B   flags            bit0=DevGma, bit1=DevLmx, bit2=DevLut, bit3=ConvSD,
                                 bit4=CC1, bit5=Lmx3Illum, bit6=Monochrome, bit7=Sliders
  +0x008 24 B   name             UTF-8 null-padded display name
  +0x020  2 B   hw_profile       0x0704 = ILCE-7M4
  +0x022  1 B   base_look_id     fallback native Creative Look & EXIF baseline
  +0x023  1 B   gain_y           Q7 luma gain (128 = 1.0)
  +0x024  1 B   gain_c           Q7 chroma gain (128 = 1.0)
  +0x025  1 B   default_strength 0..100 (0 or 100 = full)
  +0x026  1 B   slider_mask      bit0..7 enable sliders[0..7] defaults
  +0x027  8 B   sliders          int8[8] Contrast/Highlights/Shadows/Fade/Sat/Sharp/Range/Clarity
  +0x02F 13 B   reserved         zero padding
  +0x03C  4 B   crc32            IEEE CRC-32 of header[0:60] + payload[64:2560]
  +0x040 48 B   cc1              3x8 int16 (B, A1-B, A2-B)
  +0x070 576 B  devlmx           3x16x6 int16 Q10 off-diagonal (B, A1, A2)
  +0x2B0 572 B  devgma           129*u32 + 12*u8 shift + 44 B knee/clamp tail
  +0x4EC 1215 B devlut           planar int8[3][405] (dY, dCb, dCr), idx=81*y+9*cb+cr, [-64,+63]
  +0x9AB 85 B   pad              zero padding
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import struct
import zlib

import numpy as np

from .clk_icon import (
    CLK_ICON_CHUNK_SIZE,
    ClkIcon,
    derive_badge_label,
    derive_smart_badge_label,
    icon_from_png,
    render_sony_box_icon,
)
from .rom_tables import (
    DEVGMA_DEFAULT_TAIL_44B,
    DEVGMA_SHIFT_STILL,
    DEVGMA_ST_STILL_Y129,
    DEVLUT_8BANK_PERM_405,
)

CLK_MAGIC = b"CLK1"
CLK_VERSION = 1
CLK_SIZE = 2560
CLK_SIZE_WITH_ICON = CLK_SIZE + CLK_ICON_CHUNK_SIZE  # 3,872 B
HW_PROFILE_A7M4 = 0x0704

FLAG_ENABLE_DEVGMA = 1 << 0
FLAG_ENABLE_DEVLMX = 1 << 1
FLAG_ENABLE_DEVLUT = 1 << 2
FLAG_DEVLUT_CONV_SD = 1 << 3
FLAG_ENABLE_CC1 = 1 << 4
FLAG_LMX_3ILLUM = 1 << 5
FLAG_MONOCHROME = 1 << 6
FLAG_HAS_SLIDERS = 1 << 7
FLAGS_ALL_STILL = FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_ENABLE_DEVLUT

SLIDER_NAMES = (
    "contrast",
    "highlights",
    "shadows",
    "fade",
    "saturation",
    "sharpness",
    "sharpness_range",
    "clarity",
)


def _truncate_utf8(text: str, max_bytes: int = 24) -> bytes:
    """Truncate a Unicode string cleanly on UTF-8 codepoint boundaries."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return raw
    end = max_bytes
    while end > 0 and (raw[end] & 0xC0) == 0x80:
        end -= 1
    return raw[:end]


def build_devgma_572(
    y129: np.ndarray | list[int] | tuple[int, ...],
    shift12: tuple[int, ...] = DEVGMA_SHIFT_STILL,
    tail44: bytes = DEVGMA_DEFAULT_TAIL_44B,
) -> bytes:
    """Pack a 572-byte hardware DevGma/DevKne ROM-compatible table."""
    y = np.asarray(y129, dtype=np.int64)
    if y.shape != (129,):
        raise ValueError(f"DevGma y must have shape (129,), got {y.shape}")
    if len(shift12) != 12 or sum(1 << s for s in shift12) != 128:
        raise ValueError(f"Invalid DevGma shift[12]: {shift12}")
    if len(tail44) != 44:
        raise ValueError(f"DevGma tail must be 44 bytes, got {len(tail44)}")
    y_clamped = np.clip(y, 0, 0x3FFFF).astype("<u4")
    tail = bytearray(tail44)
    if tail44 == DEVGMA_DEFAULT_TAIL_44B:
        y_max = int(y_clamped.max())
        struct.pack_into("<I", tail, 0x10, max(y_max, 131072))
    out = y_clamped.tobytes() + bytes(shift12) + bytes(tail)
    assert len(out) == 572
    return out


def unpack_devgma_572(blob: bytes) -> tuple[np.ndarray, tuple[int, ...], bytes]:
    if len(blob) != 572:
        raise ValueError(f"Expected 572 B DevGma table, got {len(blob)}")
    y129 = np.frombuffer(blob[:516], dtype="<u4").copy()
    shift12 = tuple(blob[516:528])
    tail44 = blob[528:572]
    return y129, shift12, tail44


def pack_devlut_8bank_sram(devlut_3x405: np.ndarray) -> bytes:
    """Pack planar int8[3, 405] into the exact 1,620-byte 8-bank parity SRAM image.

    Matches cp_CC_PackDevLut5x9x9Sram (0x223978) Copy3DLUT path bit-for-bit:
      word = ((dY & 0x7F) << 22) | ((dCb & 0x7F) << 12) | ((dCr & 0x7F) << 2)
    """
    arr = np.asarray(devlut_3x405, dtype=np.int16)
    if arr.shape == (3, 5, 9, 9):
        arr = arr.reshape(3, 405)
    if arr.shape != (3, 405):
        raise ValueError(f"Expected devlut shape (3, 405) or (3, 5, 9, 9), got {arr.shape}")
    arr = np.clip(arr, -64, 63).astype(np.int32)
    dy = arr[0] & 0x7F
    dcb = arr[1] & 0x7F
    dcr = arr[2] & 0x7F
    words_flat = ((dy << 22) | (dcb << 12) | (dcr << 2)).astype("<u4")
    sram = np.zeros(405, dtype="<u4")
    perm = np.asarray(DEVLUT_8BANK_PERM_405, dtype=np.int32)
    sram[perm] = words_flat
    return sram.tobytes()


@dataclass
class ClkRecipe:
    name: str = "CustomLook"
    flags: int = FLAGS_ALL_STILL
    hw_profile: int = HW_PROFILE_A7M4
    base_look_id: int = 0
    gain_y: int = 128
    gain_c: int = 128
    default_strength: int = 100
    slider_mask: int = 0
    sliders: tuple[int, ...] = (0, 0, 0, 0, 0, 0, 0, 0)
    cc1_3x8: np.ndarray = field(
        default_factory=lambda: np.zeros((3, 8), dtype=np.int16)
    )
    devlmx_3x16x6: np.ndarray = field(
        default_factory=lambda: np.zeros((3, 16, 6), dtype=np.int16)
    )
    devlmx_16x6: np.ndarray | None = field(default=None, repr=False)
    devgma_y129: np.ndarray = field(
        default_factory=lambda: np.asarray(DEVGMA_ST_STILL_Y129, dtype=np.uint32)
    )
    devgma_shift12: tuple[int, ...] = DEVGMA_SHIFT_STILL
    devgma_tail44: bytes = DEVGMA_DEFAULT_TAIL_44B
    devlut_3x405: np.ndarray = field(
        default_factory=lambda: np.zeros((3, 405), dtype=np.int8)
    )
    icon: ClkIcon | None = None

    def __post_init__(self) -> None:
        cc1 = np.asarray(self.cc1_3x8, dtype=np.int16)
        if cc1.shape != (3, 8):
            raise ValueError(f"cc1_3x8 must have shape (3, 8), got {cc1.shape}")
        self.cc1_3x8 = cc1.copy()

        if self.devlmx_16x6 is not None:
            c6 = np.asarray(self.devlmx_16x6, dtype=np.int16)
            if c6.shape != (16, 6):
                raise ValueError(f"devlmx_16x6 must have shape (16, 6), got {c6.shape}")
            self.devlmx_3x16x6 = np.broadcast_to(c6[None, :, :], (3, 16, 6)).copy()
        else:
            lmx3 = np.asarray(self.devlmx_3x16x6, dtype=np.int16)
            if lmx3.shape == (16, 6):
                lmx3 = np.broadcast_to(lmx3[None, :, :], (3, 16, 6)).copy()
            elif lmx3.shape != (3, 16, 6):
                raise ValueError(f"devlmx_3x16x6 must have shape (3, 16, 6), got {lmx3.shape}")
            else:
                lmx3 = lmx3.copy()
            self.devlmx_3x16x6 = lmx3
        self.devlmx_16x6 = self.devlmx_3x16x6[0]

        if len(self.sliders) != 8:
            raise ValueError(f"sliders must have length 8, got {len(self.sliders)}")
        self.sliders = tuple(int(v) for v in self.sliders)

    def to_bytes(self) -> bytes:
        if not (0 <= self.hw_profile <= 0xFFFF):
            raise ValueError(f"hw_profile must be in 0..65535, got {self.hw_profile}")
        for field_name, val, hi in (
            ("base_look_id", self.base_look_id, 255),
            ("gain_y", self.gain_y, 255),
            ("gain_c", self.gain_c, 255),
            ("default_strength", self.default_strength, 100),
            ("slider_mask", self.slider_mask, 255),
        ):
            if not (0 <= val <= hi):
                raise ValueError(f"{field_name} must be in 0..{hi}, got {val}")
        for s_name, sval in zip(SLIDER_NAMES, self.sliders):
            if not (-128 <= sval <= 127):
                raise ValueError(f"slider {s_name} must be in -128..127, got {sval}")

        name_raw = _truncate_utf8(self.name, 24).ljust(24, b"\x00")
        meta = struct.pack(
            "<HBBBBB8b13s",
            self.hw_profile,
            self.base_look_id,
            self.gain_y,
            self.gain_c,
            self.default_strength,
            self.slider_mask,
            *self.sliders,
            b"\x00" * 13,
        )
        assert len(meta) == 28

        cc1_bytes = np.asarray(self.cc1_3x8, dtype="<i2").tobytes()
        assert len(cc1_bytes) == 48

        lmx3 = np.asarray(self.devlmx_3x16x6, dtype="<i2")
        if lmx3.shape != (3, 16, 6):
            raise ValueError(f"devlmx_3x16x6 must have shape (3, 16, 6), got {lmx3.shape}")
        lmx_bytes = lmx3.tobytes()
        assert len(lmx_bytes) == 576

        devgma_bytes = build_devgma_572(self.devgma_y129, self.devgma_shift12, self.devgma_tail44)

        lut = np.asarray(self.devlut_3x405, dtype=np.int16)
        if lut.shape == (3, 5, 9, 9):
            lut = lut.reshape(3, 405)
        if lut.shape != (3, 405):
            raise ValueError(f"devlut_3x405 must have shape (3, 405), got {lut.shape}")
        lut_bytes = np.clip(lut, -64, 63).astype(np.int8).tobytes()

        hdr_no_crc = struct.pack("<4sHH", CLK_MAGIC, CLK_VERSION, self.flags & 0xFFFF) + name_raw + meta
        assert len(hdr_no_crc) == 60
        payload = cc1_bytes + lmx_bytes + devgma_bytes + lut_bytes + bytes(85)
        assert len(payload) == CLK_SIZE - 64
        crc = zlib.crc32(hdr_no_crc + payload) & 0xFFFFFFFF
        out = hdr_no_crc + struct.pack("<I", crc) + payload
        assert len(out) == CLK_SIZE
        if self.icon is not None:
            out = out + self.icon.to_bytes()
            assert len(out) == CLK_SIZE_WITH_ICON
        return out

    def with_default_icon(
        self,
        label: str | None = None,
        *,
        fallback_ascii: str | None = None,
    ) -> "ClkRecipe":
        """Attach a pure Sony stock-style 70x35 custom icon (in-place, returns self)."""
        badge = label if label is not None else derive_smart_badge_label(self.name)
        fb = fallback_ascii if fallback_ascii is not None else derive_badge_label(self.name)
        self.icon = render_sony_box_icon(badge, fallback_ascii=fb)
        return self

    def with_png_icon(
        self,
        norm_png: str | Path,
        sel_png: str | Path | None = None,
        *,
        auto_orange_sel: bool = True,
    ) -> "ClkRecipe":
        """Attach a custom PNG icon (in-place, returns self)."""
        self.icon = icon_from_png(norm_png, sel_png=sel_png, auto_orange_sel=auto_orange_sel)
        return self

    @classmethod
    def from_bytes(cls, data: bytes) -> "ClkRecipe":
        if len(data) not in (CLK_SIZE, CLK_SIZE_WITH_ICON):
            raise ValueError(
                f"Invalid .clk size: expected {CLK_SIZE} or {CLK_SIZE_WITH_ICON}, got {len(data)}"
            )
        recipe_raw = data[:CLK_SIZE]
        magic, version, flags = struct.unpack_from("<4sHH", recipe_raw, 0)
        if magic != CLK_MAGIC:
            raise ValueError(f"Invalid .clk magic: {magic!r}")
        if version != CLK_VERSION:
            raise ValueError(f"Unsupported .clk version: {version}")
        stored_crc = struct.unpack_from("<I", recipe_raw, 60)[0]
        calc_crc = zlib.crc32(recipe_raw[:60] + recipe_raw[64:]) & 0xFFFFFFFF
        if stored_crc != calc_crc:
            raise ValueError(f".clk CRC-32 mismatch: stored=0x{stored_crc:08x}, calc=0x{calc_crc:08x}")

        icon = ClkIcon.from_bytes(data[CLK_SIZE:]) if len(data) == CLK_SIZE_WITH_ICON else None

        name = recipe_raw[8:32].split(b"\x00", 1)[0].decode("utf-8", "replace")
        hw_profile, base_look_id, gain_y, gain_c, default_strength, slider_mask, *svals = struct.unpack_from(
            "<HBBBBB8b", recipe_raw, 32
        )

        cc1 = np.frombuffer(recipe_raw[0x040:0x070], dtype="<i2").reshape(3, 8).copy()
        lmx3 = np.frombuffer(recipe_raw[0x070:0x2B0], dtype="<i2").reshape(3, 16, 6).copy()
        y129, shift12, tail44 = unpack_devgma_572(recipe_raw[0x2B0:0x4EC])
        lut = np.frombuffer(recipe_raw[0x4EC:0x9AB], dtype=np.int8).reshape(3, 405).copy()
        return cls(
            name=name,
            flags=flags,
            hw_profile=hw_profile,
            base_look_id=base_look_id,
            gain_y=gain_y,
            gain_c=gain_c,
            default_strength=default_strength,
            slider_mask=slider_mask,
            sliders=tuple(svals),
            cc1_3x8=cc1,
            devlmx_3x16x6=lmx3,
            devgma_y129=y129,
            devgma_shift12=shift12,
            devgma_tail44=tail44,
            devlut_3x405=lut,
            icon=icon,
        )

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(self.to_bytes())
        return p

    @classmethod
    def load(cls, path: str | Path) -> "ClkRecipe":
        return cls.from_bytes(Path(path).read_bytes())
