#!/usr/bin/env python3
"""Convert Adobe .dcp, dcpTool .xml, and Lightroom/ACR .xmp profiles into ILCE-7M4 .clk v1 recipes.

Supported input formats (pure Python + NumPy, zero Adobe installation required):
  1. Adobe DNG Camera Profile (.dcp, binary TIFF magic II 0x4352 / MM 0x4352):
       - Dual-illuminant ColorMatrix1/2, ForwardMatrix1/2, CalibrationIlluminant1/2
       - Dual-illuminant ProfileHueSatMap (2.5D/3D HSV, Linear or sRGB Value encoding)
       - ProfileLookTable (3D ProPhoto HSV, Linear or sRGB Value encoding)
       - ProfileToneCurve (DNG 1.4 monotone cubic Hermite spline)
       - BaselineExposureOffset & DefaultBlackRender
  2. dcpTool XML (.xml, <dcpData> lossless text representation of .dcp):
       - Full import parity with .dcp + `dcp-to-xml` lossless export utility
  3. Adobe Lightroom / ACR .xmp:
       - Enhanced Camera Profile (crs:RGBTable + crs:Table_<md5>: Adobe XML-safe Base85 + zlib
         16-bit delta-encoded 3D LUT with exact primaries 0..4 and gamma 0..4 color management)
       - Parametric Develop Preset (ToneCurvePV2012/R/G/B, 8-band HSL, Color Grading / Split Toning,
         Exposure2012, Contrast2012, Saturation, ConvertToGrayscale) with explicit warnings for
         non-pointwise ACR spatial operators (Highlights/Shadows/Clarity/Texture/Dehaze)

Color accuracy & A7M4 hardware mapping:
  - Evaluates the profile in its exact mathematical working space (ProPhoto RGB / Rec.2020 / sRGB /
    AdobeRGB / Display P3, with Bradford D50<->D65 chromatic adaptation).
  - For dual-illuminant .dcp/.xml profiles, fits independent warm (Illuminant 1, e.g. StdA) and
    daylight (Illuminant 2, e.g. D50/D65) 16-sector DevLmx banks into .clk's 3-illuminant DevLmx.
  - Reports hold-out 21^3 (9,261-color) + neutral-gray + skin-tone CIEDE2000 accuracy metrics.

CLI examples:
  python -B tools/clk/clk_profile_import.py convert profile.dcp -o out.clk
  python -B tools/clk/clk_profile_import.py convert look.xmp -o out.clk --preview-in photo.jpg --preview-out prev.jpg
  python -B tools/clk/clk_profile_import.py convert profile.xml --base-dcp SONY_ILCE-7M4.dcp -o out.clk
  python -B tools/clk/clk_profile_import.py dcp-to-xml SONY_ILCE-7M4.dcp -o SONY_ILCE-7M4.xml
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
from typing import Callable
import uuid
import xml.etree.ElementTree as ET
import zlib

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.clk.camdev_sim import (  # noqa: E402
    apply_devgma,
    apply_devlmx,
    cc1_3x8_to_raw8,
    compose_devlmx_3illum,
    default_daylight_illum,
    delta_e_2000,
    invert_rgb_to_ycbcr_cc1,
    linear_to_srgb,
    relative_devlmx_16x6,
    rgb_to_ycbcr_cc1,
    rgb_to_ycbcr_sony,
    simulate_clk_on_st_srgb,
    srgb_to_linear,
    st_col6_to_linear,
    st_srgb_to_camera_linear,
    ycbcr_to_rgb_sony,
)
from tools.clk.clk_fit import (  # noqa: E402
    apply_clk_to_image,
    build_training_grid,
    fit_clk_recipe,
    fit_devgma_129,
    fit_devlmx_16x6,
    fit_devlut_3x405,
)
from tools.clk.clk_format import (  # noqa: E402
    ClkRecipe,
    FLAG_ENABLE_CC1,
    FLAG_ENABLE_DEVGMA,
    FLAG_ENABLE_DEVLMX,
    FLAG_ENABLE_DEVLUT,
    FLAG_HAS_SLIDERS,
    FLAG_LMX_3ILLUM,
    FLAG_MONOCHROME,
    SLIDER_NAMES,
)
from tools.clk.rom_tables import (  # noqa: E402
    CC1_ST_STILL_3X8,
    DEVGMA_ST_STILL_COL6_Y129,
    DEVGMA_UNIT_Q17,
    DEVLMX_ST_STILL_3X16X6,
)

# ---------------------------------------------------------------------------
# Colorimetry: Matrices & Transfer Functions (DNG 1.4 / DNG 1.6 Exact)
# ---------------------------------------------------------------------------

M_SRGB_TO_XYZ_D65 = np.array([
    [0.4124564, 0.3575761, 0.1804375],
    [0.2126729, 0.7151522, 0.0721750],
    [0.0193339, 0.1191920, 0.9503041],
], dtype=np.float64)

M_ADOBE_TO_XYZ_D65 = np.array([
    [0.5767309, 0.1855540, 0.1881852],
    [0.2973769, 0.6273491, 0.0752741],
    [0.0270343, 0.0706872, 0.9911085],
], dtype=np.float64)

M_P3_TO_XYZ_D65 = np.array([
    [0.4865709, 0.2656677, 0.1982173],
    [0.2289746, 0.6917385, 0.0792869],
    [0.0000000, 0.0451134, 1.0439444],
], dtype=np.float64)

M_REC2020_TO_XYZ_D65 = np.array([
    [0.6369580, 0.1446169, 0.1688810],
    [0.2627002, 0.6779981, 0.0593017],
    [0.0000000, 0.0280727, 1.0609851],
], dtype=np.float64)

M_PROPHOTO_TO_XYZ_D50 = np.array([
    [0.7976749, 0.1351917, 0.0313534],
    [0.2880402, 0.7118741, 0.0000857],
    [0.0000000, 0.0000000, 0.8252100],
], dtype=np.float64)

# Bradford chromatic adaptation D65 <-> D50 (PCS white = D50 [0.96422, 1.0, 0.82521])
M_D65_TO_D50 = np.array([
    [ 1.0478112,  0.0228866, -0.0501270],
    [ 0.0295424,  0.9904844, -0.0170491],
    [-0.0092345,  0.0150436,  0.7521316],
], dtype=np.float64)
M_D50_TO_D65 = np.linalg.inv(M_D65_TO_D50)

M_XYZ_D50_TO_PROPHOTO = np.linalg.inv(M_PROPHOTO_TO_XYZ_D50)
M_SRGB_TO_PROPHOTO = M_XYZ_D50_TO_PROPHOTO @ M_D65_TO_D50 @ M_SRGB_TO_XYZ_D65
M_PROPHOTO_TO_SRGB = np.linalg.inv(M_SRGB_TO_PROPHOTO)

M_XYZ_D65_TO_SRGB = np.linalg.inv(M_SRGB_TO_XYZ_D65)

# DNG 1.6 dng_rgb_table primaries_enum: 0=sRGB, 1=AdobeRGB, 2=ProPhoto, 3=P3, 4=Rec2020
PRIMARIES_INFO = {
    0: ("sRGB", M_SRGB_TO_XYZ_D65, False),
    1: ("AdobeRGB", M_ADOBE_TO_XYZ_D65, False),
    2: ("ProPhotoRGB", M_PROPHOTO_TO_XYZ_D50, True),
    3: ("DisplayP3", M_P3_TO_XYZ_D65, False),
    4: ("Rec2020", M_REC2020_TO_XYZ_D65, False),
}

# DNG 1.6 dng_rgb_table gamma_enum: 0=Linear, 1=sRGB, 2=1.8, 3=2.2, 4=Rec2020
GAMMA_NAMES = {
    0: "Linear",
    1: "sRGB",
    2: "Gamma1.8",
    3: "Gamma2.2",
    4: "Rec2020",
}

DNG_ILLUM_KELVIN = {
    1: 5500,   # Daylight
    2: 4200,   # Fluorescent
    3: 2856,   # Tungsten (incandescent)
    4: 5500,   # Flash
    9: 5500,   # Fine weather
    10: 6500,  # Cloudy weather
    11: 7500,  # Shade
    12: 6400,  # Daylight fluorescent (D 5700 - 7100K)
    13: 5000,  # Day white fluorescent (N 4600 - 5500K)
    14: 4150,  # Cool white fluorescent (W 3800 - 4500K)
    15: 3450,  # White fluorescent (WW 3250 - 3800K)
    16: 2940,  # Warm white fluorescent (L 2600 - 3250K)
    17: 2856,  # Standard Light A
    18: 4874,  # Standard Light B
    19: 6774,  # Standard Light C
    20: 5503,  # D55
    21: 6504,  # D65
    22: 7504,  # D75
    23: 5003,  # D50
    24: 3200,  # ISO Studio Tungsten
}
_DNG_DAYLIGHT_ILLUMS = frozenset({1, 4, 9, 10, 11, 12, 19, 20, 21, 22})


def _srgb_to_space_matrix(primaries_id: int) -> tuple[np.ndarray, np.ndarray]:
    if primaries_id not in PRIMARIES_INFO:
        raise ValueError(f"Unsupported dng_rgb_table primaries enum: {primaries_id}")
    _name, m_to_xyz, is_d50 = PRIMARIES_INFO[primaries_id]
    if is_d50:
        m_fwd = np.linalg.inv(m_to_xyz) @ M_D65_TO_D50 @ M_SRGB_TO_XYZ_D65
    else:
        m_fwd = np.linalg.inv(m_to_xyz) @ M_SRGB_TO_XYZ_D65
    return m_fwd, np.linalg.inv(m_fwd)


def _encode_gamma(x: np.ndarray, gamma_id: int) -> np.ndarray:
    x = np.clip(np.asarray(x, dtype=np.float64), 0.0, 1.0)
    if gamma_id == 0:
        return x
    if gamma_id == 1:
        return linear_to_srgb(x)
    if gamma_id == 2:
        # ProPhoto / ROMM 1.8 transfer function
        return np.where(x < 1.0 / 512.0, 16.0 * x, np.power(x, 1.0 / 1.8))
    if gamma_id == 3:
        return np.power(x, 1.0 / 2.2)
    if gamma_id == 4:
        a, b = 1.09929682680944, 0.018053968510807
        return np.where(x < b, 4.5 * x, a * np.power(x, 0.45) - (a - 1.0))
    raise ValueError(f"Unsupported dng_rgb_table gamma enum: {gamma_id}")


def _decode_gamma(y: np.ndarray, gamma_id: int) -> np.ndarray:
    y = np.clip(np.asarray(y, dtype=np.float64), 0.0, 1.0)
    if gamma_id == 0:
        return y
    if gamma_id == 1:
        return srgb_to_linear(y)
    if gamma_id == 2:
        return np.where(y < 16.0 / 512.0, y / 16.0, np.power(y, 1.8))
    if gamma_id == 3:
        return np.power(y, 2.2)
    if gamma_id == 4:
        a, b = 1.09929682680944, 0.018053968510807
        return np.where(y < 4.5 * b, y / 4.5, np.power(np.clip((y + a - 1.0) / a, 0.0, 1.0), 1.0 / 0.45))
    raise ValueError(f"Unsupported dng_rgb_table gamma enum: {gamma_id}")


# ---------------------------------------------------------------------------
# DNG 1.4 Helpers: RGB <-> HSV, 3D HSV Table Lookup, Monotone Cubic Spline
# ---------------------------------------------------------------------------

def rgb_to_hsv_dng(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized DNG 1.4 RGB -> HSV (H in [0, 6), S in [0, 1], V = max(R,G,B))."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    v = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    gap = v - mn
    s = np.where(v > 1e-12, gap / np.maximum(v, 1e-12), 0.0)
    safe_gap = np.where(gap > 1e-12, gap, 1.0)
    h = np.zeros_like(v)
    m_r = (gap > 1e-12) & (v == r)
    m_g = (gap > 1e-12) & (~m_r) & (v == g)
    m_b = (gap > 1e-12) & (~m_r) & (~m_g)
    h = np.where(m_r, (g - b) / safe_gap, h)
    h = np.where(m_g, 2.0 + (b - r) / safe_gap, h)
    h = np.where(m_b, 4.0 + (r - g) / safe_gap, h)
    h = np.where(h < 0.0, h + 6.0, h)
    return h % 6.0, np.clip(s, 0.0, 1.0), np.maximum(v, 0.0)


def hsv_to_rgb_dng(h: np.ndarray, s: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Vectorized DNG 1.4 HSV (H in [0, 6)) -> RGB."""
    h = h % 6.0
    s = np.clip(s, 0.0, 1.0)
    v = np.maximum(v, 0.0)
    i = np.floor(h).astype(np.int32) % 6
    f = h - np.floor(h)
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))
    r = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5], [v, q, p, p, t, v])
    g = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5], [t, v, v, q, p, p])
    b = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5], [p, p, t, v, v, q])
    return np.stack([r, g, b], axis=-1)


_SRGB_HIGHLIGHT_SLOPE = 1.055 / 2.4


def _dng_srgb_encode_v(v_lin: np.ndarray) -> np.ndarray:
    """Encode linear Value V with sRGB transfer curve on [0, 1] and C1-continuous linear extrapolation > 1."""
    v = np.maximum(np.asarray(v_lin, dtype=np.float64), 0.0)
    return np.where(
        v <= 1.0,
        linear_to_srgb(np.clip(v, 0.0, 1.0)),
        1.0 + _SRGB_HIGHLIGHT_SLOPE * (v - 1.0),
    )


def _dng_srgb_decode_v(v_enc: np.ndarray) -> np.ndarray:
    """Exact inverse of _dng_srgb_encode_v()."""
    ve = np.maximum(np.asarray(v_enc, dtype=np.float64), 0.0)
    return np.where(
        ve <= 1.0,
        srgb_to_linear(np.clip(ve, 0.0, 1.0)),
        1.0 + (ve - 1.0) / _SRGB_HIGHLIGHT_SLOPE,
    )


def apply_dng_hsv_table(
    rgb_prophoto: np.ndarray,
    dims: tuple[int, int, int],
    data: np.ndarray,
    encoding: int = 0,
) -> np.ndarray:
    """Apply DNG 1.4/1.6 HueSatMap or LookTable in ProPhoto RGB.

    dims = (hue_divs, sat_divs, val_divs); data shape = (val_divs, hue_divs, sat_divs, 3)
    with channels (hue_shift_deg, sat_scale, val_scale).
    When encoding == 1 (sRGB), V is sRGB-encoded before lookup & scaling, then decoded back to linear.
    """
    h_divs, s_divs, v_divs = dims
    tbl = np.asarray(data, dtype=np.float64).reshape(v_divs, h_divs, s_divs, 3)
    h, s, v = rgb_to_hsv_dng(rgb_prophoto)

    # Hue wraps circularly in [0, h_divs)
    hf = (h / 6.0) * h_divs
    h0 = np.floor(hf).astype(np.int32) % h_divs
    h1 = (h0 + 1) % h_divs
    fh = (hf - np.floor(hf))[..., None]

    # Sat clamps to [0, s_divs - 1]
    if s_divs > 1:
        sf = np.clip(s, 0.0, 1.0) * (s_divs - 1)
        s0 = np.minimum(np.floor(sf).astype(np.int32), s_divs - 2)
        s1 = s0 + 1
        fs = (sf - s0)[..., None]
    else:
        s0 = s1 = np.zeros_like(h0)
        fs = np.zeros_like(fh)

    v_in = _dng_srgb_encode_v(v) if encoding == 1 else np.maximum(v, 0.0)
    if v_divs > 1:
        vf = np.clip(v_in, 0.0, 1.0) * (v_divs - 1)
        v0 = np.minimum(np.floor(vf).astype(np.int32), v_divs - 2)
        v1 = v0 + 1
        fv = (vf - v0)[..., None]
    else:
        v0 = v1 = np.zeros_like(h0)
        fv = np.zeros_like(fh)

    c000 = tbl[v0, h0, s0]
    c001 = tbl[v0, h0, s1]
    c010 = tbl[v0, h1, s0]
    c011 = tbl[v0, h1, s1]
    c100 = tbl[v1, h0, s0]
    c101 = tbl[v1, h0, s1]
    c110 = tbl[v1, h1, s0]
    c111 = tbl[v1, h1, s1]

    c00 = c000 * (1.0 - fs) + c001 * fs
    c01 = c010 * (1.0 - fs) + c011 * fs
    c10 = c100 * (1.0 - fs) + c101 * fs
    c11 = c110 * (1.0 - fs) + c111 * fs
    c0 = c00 * (1.0 - fh) + c01 * fh
    c1 = c10 * (1.0 - fh) + c11 * fh
    mod = c0 * (1.0 - fv) + c1 * fv

    h_out = (h + mod[..., 0] / 60.0) % 6.0
    s_out = np.clip(s * mod[..., 1], 0.0, 1.0)
    if encoding == 1:
        v_out = np.clip(_dng_srgb_decode_v(np.maximum(v_in * mod[..., 2], 0.0)), 0.0, 4.0)
    else:
        v_out = np.clip(v * mod[..., 2], 0.0, 4.0)
    return hsv_to_rgb_dng(h_out, s_out, v_out)


def _clean_pchip_knots(knots_x: np.ndarray, knots_y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Ensure strictly increasing x knots by sorting and collapsing duplicate x values."""
    kx = np.asarray(knots_x, dtype=np.float64).ravel()
    ky = np.asarray(knots_y, dtype=np.float64).ravel()
    if kx.size <= 1:
        return kx, ky
    if np.any(np.diff(kx) < 0.0):
        order = np.argsort(kx, kind="mergesort")
        kx = kx[order]
        ky = ky[order]
    if np.all(np.diff(kx) > 1e-12):
        return kx, ky
    # Collapse duplicate/nearly-duplicate x knots by averaging their y values
    ux = [float(kx[0])]
    uy_sum = [float(ky[0])]
    uy_cnt = [1]
    for i in range(1, kx.size):
        if kx[i] - ux[-1] <= 1e-12:
            uy_sum[-1] += float(ky[i])
            uy_cnt[-1] += 1
        else:
            ux.append(float(kx[i]))
            uy_sum.append(float(ky[i]))
            uy_cnt.append(1)
    return np.asarray(ux, dtype=np.float64), np.asarray([s / c for s, c in zip(uy_sum, uy_cnt)], dtype=np.float64)


def eval_pchip_curve(x: np.ndarray, knots_x: np.ndarray, knots_y: np.ndarray) -> np.ndarray:
    """Vectorized Fritsch-Carlson monotone piecewise cubic Hermite spline (matches DNG / ACR tone curve)."""
    kx, ky = _clean_pchip_knots(knots_x, knots_y)
    n = kx.size
    if n < 2:
        return np.asarray(x, dtype=np.float64)
    if n == 2:
        return np.interp(x, kx, ky)

    h = np.diff(kx)
    delta = np.diff(ky) / np.maximum(h, 1e-12)
    m = np.zeros(n, dtype=np.float64)
    m[0] = delta[0]
    m[-1] = delta[-1]

    # Vectorized interior harmonic mean slopes (avoids Python loop on 16k-knot DCP curves)
    d_prev = delta[:-1]
    d_next = delta[1:]
    same_sign = (d_prev * d_next) > 0.0
    if np.any(same_sign):
        w1 = 2.0 * h[1:] + h[:-1]
        w2 = h[1:] + 2.0 * h[:-1]
        safe_prev = np.where(same_sign, d_prev, 1.0)
        safe_next = np.where(same_sign, d_next, 1.0)
        m[1:-1] = np.where(same_sign, (w1 + w2) / (w1 / safe_prev + w2 / safe_next), 0.0)

    # End-point overshoot clamping (standard PCHIP)
    if abs(m[0]) > 3.0 * abs(delta[0]):
        m[0] = 3.0 * delta[0]
    if abs(m[-1]) > 3.0 * abs(delta[-1]):
        m[-1] = 3.0 * delta[-1]

    xv = np.clip(np.asarray(x, dtype=np.float64), kx[0], kx[-1])
    idx = np.clip(np.searchsorted(kx, xv, side="right") - 1, 0, n - 2)
    hi = h[idx]
    t = (xv - kx[idx]) / np.maximum(hi, 1e-12)
    t2 = t * t
    t3 = t2 * t
    h00 = 2.0 * t3 - 3.0 * t2 + 1.0
    h10 = t3 - 2.0 * t2 + t
    h01 = -2.0 * t3 + 3.0 * t2
    h11 = t3 - t2
    return h00 * ky[idx] + h10 * hi * m[idx] + h01 * ky[idx + 1] + h11 * hi * m[idx + 1]


def _tone_curve_upper_slope(kx: np.ndarray, ky: np.ndarray) -> float:
    """Compute bounded positive upper endpoint slope for HDR linear extrapolation beyond x=1.0."""
    if kx.size < 2:
        return 1.0
    dx = float(kx[-1] - kx[-2])
    dy = float(ky[-1] - ky[-2])
    slope = dy / max(dx, 1e-6)
    return float(np.clip(slope, 0.1, 4.0))


def apply_dng_tone_curve(rgb_lin_prophoto: np.ndarray, curve_xy: np.ndarray) -> np.ndarray:
    """Apply DNG ProfileToneCurve (Tag 50940) in linear ProPhoto preserving channel order/hue & HDR > 1."""
    pts = np.asarray(curve_xy, dtype=np.float64).reshape(-1, 2)
    if pts.shape[0] < 2 or (pts.shape[0] == 2 and np.allclose(pts, [[0.0, 0.0], [1.0, 1.0]])):
        return rgb_lin_prophoto
    kx, ky = _clean_pchip_knots(pts[:, 0], pts[:, 1])
    if kx.size < 2:
        return rgb_lin_prophoto
    x_hi = float(kx[-1])
    y_hi = float(ky[-1])
    slope_hi = _tone_curve_upper_slope(kx, ky)

    def _eval_hdr(v: np.ndarray) -> np.ndarray:
        base = np.maximum(eval_pchip_curve(np.clip(v, kx[0], x_hi), kx, ky), 0.0)
        return np.where(v > x_hi, y_hi + slope_hi * (v - x_hi), base)

    # DNG 1.6 spec (Tag 50940): ProfileToneCurve is specified in linear gamma, preserving channel ordering (hue)
    lin = np.maximum(np.asarray(rgb_lin_prophoto, dtype=np.float64), 0.0)
    orig_shape = lin.shape
    flat = lin.reshape(-1, 3)
    order = np.argsort(flat, axis=1)
    rows = np.arange(flat.shape[0])
    s0 = flat[rows, order[:, 0]]
    s1 = flat[rows, order[:, 1]]
    s2 = flat[rows, order[:, 2]]

    o0 = _eval_hdr(s0)
    o2 = _eval_hdr(s2)
    span = s2 - s0
    ratio = np.where(span > 1e-8, (s1 - s0) / np.maximum(span, 1e-8), 0.0)
    o1 = o0 + ratio * (o2 - o0)

    out = np.empty_like(flat)
    out[rows, order[:, 0]] = o0
    out[rows, order[:, 1]] = o1
    out[rows, order[:, 2]] = o2
    return out.reshape(orig_shape)


def invert_dng_tone_curve(rgb_lin_prophoto: np.ndarray, curve_xy: np.ndarray) -> np.ndarray:
    """Invert a monotone linear-domain DNG ProfileToneCurve with matching RGB-ratio hue preservation & HDR > 1."""
    pts = np.asarray(curve_xy, dtype=np.float64).reshape(-1, 2)
    if pts.shape[0] < 2 or (pts.shape[0] == 2 and np.allclose(pts, [[0.0, 0.0], [1.0, 1.0]])):
        return rgb_lin_prophoto
    kx, ky = _clean_pchip_knots(pts[:, 0], pts[:, 1])
    if kx.size < 2:
        return rgb_lin_prophoto
    x_hi = float(kx[-1])
    y_hi = float(ky[-1])
    slope_hi = _tone_curve_upper_slope(kx, ky)

    # Dense sampling combining shadow-concentrated sRGB-spaced grid and uniform linear grid
    grid_x = np.unique(
        np.concatenate([
            srgb_to_linear(np.linspace(0.0, 1.0, 2049, dtype=np.float64)),
            np.linspace(0.0, 1.0, 2049, dtype=np.float64),
        ])
    )
    grid_y = np.maximum.accumulate(np.clip(eval_pchip_curve(grid_x, kx, ky), 0.0, max(y_hi, 1.0)))

    def _inv_hdr(o: np.ndarray) -> np.ndarray:
        base = np.interp(np.clip(o, grid_y[0], y_hi), grid_y, grid_x)
        return np.where(o > y_hi, x_hi + (o - y_hi) / slope_hi, base)

    lin = np.maximum(np.asarray(rgb_lin_prophoto, dtype=np.float64), 0.0)
    orig_shape = lin.shape
    flat = lin.reshape(-1, 3)
    order = np.argsort(flat, axis=1)
    rows = np.arange(flat.shape[0])
    o0 = flat[rows, order[:, 0]]
    o1 = flat[rows, order[:, 1]]
    o2 = flat[rows, order[:, 2]]

    s0 = _inv_hdr(o0)
    s2 = _inv_hdr(o2)
    span = o2 - o0
    ratio = np.where(span > 1e-8, (o1 - o0) / np.maximum(span, 1e-8), 0.0)
    s1 = s0 + ratio * (s2 - s0)

    out = np.empty_like(flat)
    out[rows, order[:, 0]] = s0
    out[rows, order[:, 1]] = s1
    out[rows, order[:, 2]] = s2
    return out.reshape(orig_shape)


def invert_dng_hsv_table(
    rgb_prophoto_out: np.ndarray,
    dims: tuple[int, int, int],
    data: np.ndarray,
    encoding: int = 0,
    iters: int = 8,
) -> np.ndarray:
    """Invert a smooth DNG 1.4/1.6 HSV table via damped fixed-point iteration in HSV space."""
    h_divs, s_divs, v_divs = dims
    tbl = np.asarray(data, dtype=np.float64).reshape(v_divs, h_divs, s_divs, 3)
    h_t, s_t, v_t = rgb_to_hsv_dng(np.maximum(rgb_prophoto_out, 0.0))
    v_t_enc = _dng_srgb_encode_v(v_t) if encoding == 1 else v_t
    h, s, v = h_t.copy(), s_t.copy(), v_t.copy()

    for _ in range(iters):
        hf = (h / 6.0) * h_divs
        h0 = np.floor(hf).astype(np.int32) % h_divs
        h1 = (h0 + 1) % h_divs
        fh = (hf - np.floor(hf))[..., None]
        if s_divs > 1:
            sf = np.clip(s, 0.0, 1.0) * (s_divs - 1)
            s0 = np.minimum(np.floor(sf).astype(np.int32), s_divs - 2)
            s1 = s0 + 1
            fs = (sf - s0)[..., None]
        else:
            s0 = s1 = np.zeros_like(h0)
            fs = np.zeros_like(fh)
        v_in = _dng_srgb_encode_v(v) if encoding == 1 else np.maximum(v, 0.0)
        if v_divs > 1:
            vf = np.clip(v_in, 0.0, 1.0) * (v_divs - 1)
            v0 = np.minimum(np.floor(vf).astype(np.int32), v_divs - 2)
            v1 = v0 + 1
            fv = (vf - v0)[..., None]
        else:
            v0 = v1 = np.zeros_like(h0)
            fv = np.zeros_like(fh)

        c00 = tbl[v0, h0, s0] * (1.0 - fs) + tbl[v0, h0, s1] * fs
        c01 = tbl[v0, h1, s0] * (1.0 - fs) + tbl[v0, h1, s1] * fs
        c10 = tbl[v1, h0, s0] * (1.0 - fs) + tbl[v1, h0, s1] * fs
        c11 = tbl[v1, h1, s0] * (1.0 - fs) + tbl[v1, h1, s1] * fs
        mod = (c00 * (1.0 - fh) + c01 * fh) * (1.0 - fv) + (c10 * (1.0 - fh) + c11 * fh) * fv

        h_new = (h_t - mod[..., 0] / 60.0) % 6.0
        s_new = np.clip(s_t / np.maximum(mod[..., 1], 1e-4), 0.0, 1.0)
        if encoding == 1:
            v_new_enc = np.maximum(v_t_enc / np.maximum(mod[..., 2], 1e-4), 0.0)
            v_new = np.clip(_dng_srgb_decode_v(v_new_enc), 0.0, 4.0)
        else:
            v_new = np.clip(v_t / np.maximum(mod[..., 2], 1e-4), 0.0, 4.0)

        # Circular damped update on hue to prevent oscillation near wrap-around
        dh = ((h_new - h + 3.0) % 6.0) - 3.0
        h = (h + 0.7 * dh) % 6.0
        s = 0.3 * s + 0.7 * s_new
        v = 0.3 * v + 0.7 * v_new

    return hsv_to_rgb_dng(h, s, v)


# ---------------------------------------------------------------------------
# Format 1 & 2: Binary .dcp & dcpTool .xml
# ---------------------------------------------------------------------------

# Adobe Camera Raw (ACR3) default display tone curve in linear ProPhoto RGB [0, 1].
# Exact Adobe DNG SDK dng_tone_curve_acr3_default::Evaluate (dng_render.cpp kTable,
# identical to RawTherapee rtengine/dcp.cc adobe_camera_raw_default_curve[]).
# Applied by ACR/Lightroom whenever a DCP omits ProfileToneCurve (Tag 0xC6FC).
ACR3_DEFAULT_TONE_CURVE = np.array([
    [0.00, 0.00000],
    [0.02, 0.02104],
    [0.06, 0.09874],
    [0.10, 0.19491],
    [0.18, 0.38809],
    [0.25, 0.52069],
    [0.35, 0.66176],
    [0.50, 0.80486],
    [0.75, 0.93986],
    [0.90, 0.98266],
    [1.00, 1.00000],
], dtype=np.float64)

_VALID_CURVE_MODES = ("auto", "raw_acr3", "display")
_RE_NON_LINEAR_GUARD = re.compile(r"\b(?:non|bi|tri|co)[-\s]*linear\b", re.IGNORECASE)
_RE_LINEAR_BASE = re.compile(r"(?<![a-z])linear(?![a-z])|线性|リニア", re.IGNORECASE)
_PROPHOTO_LUMA_WEIGHTS = np.array([0.2880402, 0.7118741, 0.0000857], dtype=np.float64)


@dataclass
class DcpProfile:
    profile_name: str = "CustomDCP"
    camera_model: str = ""
    illuminant1: int = 17
    illuminant2: int = 21
    color_matrix1: np.ndarray | None = None
    color_matrix2: np.ndarray | None = None
    forward_matrix1: np.ndarray | None = None
    forward_matrix2: np.ndarray | None = None
    hue_sat_dims: tuple[int, int, int] | None = None
    hue_sat_data1: np.ndarray | None = None
    hue_sat_data2: np.ndarray | None = None
    hue_sat_encoding: int = 0
    look_table_dims: tuple[int, int, int] | None = None
    look_table_data: np.ndarray | None = None
    look_table_encoding: int = 0
    tone_curve: np.ndarray | None = None
    baseline_exposure_offset: float = 0.0
    default_black_render: int = 0

    def has_dual_illuminant(self) -> bool:
        return (
            self.forward_matrix1 is not None and self.forward_matrix2 is not None
        ) or (
            self.color_matrix1 is not None and self.color_matrix2 is not None
        ) or (
            self.hue_sat_data1 is not None and self.hue_sat_data2 is not None
        )

    def illuminant_indices(self) -> tuple[int, int]:
        """Return (warm_idx, day_idx) in {1, 2} ordered by EXIF illuminant color temperature."""
        if not self.has_dual_illuminant():
            return (1, 2)
        k1 = DNG_ILLUM_KELVIN.get(self.illuminant1)
        k2 = DNG_ILLUM_KELVIN.get(self.illuminant2)
        if k1 is not None and k2 is not None and k1 > k2:
            return (2, 1)
        return (1, 2)

    def _cam_to_prophoto_matrix(self, illum_idx: int) -> np.ndarray:
        """Compute white-balanced Camera Linear RGB -> Linear ProPhoto RGB (D50) 3x3 matrix."""
        fm = self.forward_matrix1 if illum_idx == 1 else (self.forward_matrix2 if self.forward_matrix2 is not None else self.forward_matrix1)
        if fm is not None:
            # DNG 1.4: ForwardMatrix maps white-balanced Camera RGB (neutral [1,1,1]) -> XYZ D50
            return M_XYZ_D50_TO_PROPHOTO @ fm
        cm = self.color_matrix1 if illum_idx == 1 else (self.color_matrix2 if self.color_matrix2 is not None else self.color_matrix1)
        if cm is not None:
            # ColorMatrix maps XYZ D50 -> Camera RGB; normalize columns so neutral [1,1,1] -> D50 white
            inv_cm = np.linalg.inv(cm)
            d50_white = np.array([0.96422, 1.0, 0.82521], dtype=np.float64)
            cam_neutral = cm @ d50_white
            fm_approx = inv_cm @ np.diag(cam_neutral)
            return M_XYZ_D50_TO_PROPHOTO @ fm_approx
        return M_SRGB_TO_PROPHOTO.copy()

    def effective_tone_curve(self) -> np.ndarray:
        """Return explicit ProfileToneCurve or Adobe ACR3 default display curve when omitted."""
        return self.tone_curve if self.tone_curve is not None else ACR3_DEFAULT_TONE_CURVE

    def has_identity_tone_curve(self) -> bool:
        """Return True when an explicit ProfileToneCurve is effectively linear y=x."""
        if self.tone_curve is None or self.tone_curve.shape[0] < 2:
            return False
        return bool(np.allclose(self.tone_curve[:, 1], self.tone_curve[:, 0], atol=1e-4))

    def eval_prophoto_look(self, rgb_prophoto_lin: np.ndarray, illum_idx: int = 2) -> np.ndarray:
        """Evaluate HueSatMap + BaselineExposure + LookTable + ToneCurve in ProPhoto RGB."""
        x = np.maximum(np.asarray(rgb_prophoto_lin, dtype=np.float64), 0.0)
        if self.hue_sat_dims is not None:
            hs_data = self.hue_sat_data1 if illum_idx == 1 else (
                self.hue_sat_data2 if self.hue_sat_data2 is not None else self.hue_sat_data1
            )
            if hs_data is not None:
                x = apply_dng_hsv_table(x, self.hue_sat_dims, hs_data, encoding=self.hue_sat_encoding)
        if abs(self.baseline_exposure_offset) > 1e-6:
            x = x * (2.0 ** self.baseline_exposure_offset)
        if self.look_table_dims is not None and self.look_table_data is not None:
            x = apply_dng_hsv_table(x, self.look_table_dims, self.look_table_data, encoding=self.look_table_encoding)
        x = apply_dng_tone_curve(x, self.effective_tone_curve())
        return np.maximum(x, 0.0)

    def invert_prophoto_look(self, rgb_prophoto_out: np.ndarray, illum_idx: int = 2) -> np.ndarray:
        """Invert ToneCurve -> LookTable -> BaselineExposure -> HueSatMap in ProPhoto RGB."""
        x = np.maximum(np.asarray(rgb_prophoto_out, dtype=np.float64), 0.0)
        x = invert_dng_tone_curve(x, self.effective_tone_curve())
        if self.look_table_dims is not None and self.look_table_data is not None:
            x = invert_dng_hsv_table(x, self.look_table_dims, self.look_table_data, encoding=self.look_table_encoding)
        if abs(self.baseline_exposure_offset) > 1e-6:
            x = x * (2.0 ** (-self.baseline_exposure_offset))
        if self.hue_sat_dims is not None:
            hs_data = self.hue_sat_data1 if illum_idx == 1 else (
                self.hue_sat_data2 if self.hue_sat_data2 is not None else self.hue_sat_data1
            )
            if hs_data is not None:
                x = invert_dng_hsv_table(x, self.hue_sat_dims, hs_data, encoding=self.hue_sat_encoding)
        return np.maximum(x, 0.0)

    def eval_srgb(
        self,
        rgb_srgb: np.ndarray,
        *,
        illum_idx: int = 2,
        base_dcp: "DcpProfile | None" = None,
        base_illum_idx: int | None = None,
        curve_mode: str = "auto",
    ) -> np.ndarray:
        """Evaluate sRGB [0,1] -> sRGB [0,1] mapping for this DCP (optionally relative to base_dcp).

        When base_dcp is supplied (e.g. SONY ILCE-7M4.dcp or Adobe Standard.dcp), computes the
        exact differential transform T_target(T_base^-1(rgb_srgb)) by inverting base_dcp's full
        ProPhoto look (ToneCurve -> LookTable -> Exposure -> HueSatMap -> ForwardMatrix^-1) back
        into linear camera RGB, then applying this target DCP forward. Consequently, target == base
        reduces to an exact identity transform without double-applying sensor calibration.

        curve_mode controls standalone (base_dcp=None) input normalization:
          - 'auto' / 'raw_acr3': invert ACR3_DEFAULT_TONE_CURVE in linear ProPhoto RGB.
          - 'display': treat linear ProPhoto input directly without ACR3 inversion.
        """
        if curve_mode not in _VALID_CURVE_MODES:
            raise ValueError(f"Unsupported curve_mode={curve_mode!r}; expected one of {_VALID_CURVE_MODES}")
        lin_srgb = srgb_to_linear(rgb_srgb)
        if base_dcp is not None:
            if base_illum_idx is None:
                w_self, d_self = self.illuminant_indices()
                w_base, d_base = base_dcp.illuminant_indices()
                if illum_idx == w_self:
                    b_idx = w_base
                elif illum_idx == d_self:
                    b_idx = d_base
                else:
                    b_idx = illum_idx
            else:
                b_idx = base_illum_idx
            pro_base_out = np.maximum(lin_srgb @ M_SRGB_TO_PROPHOTO.T, 0.0)
            pro_base_in = base_dcp.invert_prophoto_look(pro_base_out, illum_idx=b_idx)
            m_base_c2p = base_dcp._cam_to_prophoto_matrix(b_idx)
            m_tgt_c2p = self._cam_to_prophoto_matrix(illum_idx)
            if np.allclose(m_base_c2p, m_tgt_c2p, atol=1e-7):
                pro_rgb = pro_base_in
            else:
                cam_rgb = np.maximum(pro_base_in @ np.linalg.inv(m_base_c2p).T, 0.0)
                pro_rgb = np.maximum(cam_rgb @ m_tgt_c2p.T, 0.0)
        else:
            pro_in = np.maximum(lin_srgb @ M_SRGB_TO_PROPHOTO.T, 0.0)
            if curve_mode == "display":
                pro_rgb = pro_in
            else:
                # Input rgb_srgb is already display-referred (e.g. Sony ST / ACR default display curve);
                # invert ACR3_DEFAULT_TONE_CURVE before applying the target DCP's RAW-to-display look
                # so ProfileToneCurve acts differentially rather than double-applying a display S-curve.
                pro_rgb = invert_dng_tone_curve(pro_in, ACR3_DEFAULT_TONE_CURVE)
        pro_out = self.eval_prophoto_look(pro_rgb, illum_idx=illum_idx)
        lin_out = np.clip(pro_out @ M_PROPHOTO_TO_SRGB.T, 0.0, 1.0)
        return linear_to_srgb(lin_out)


def load_dcp(path: str | Path) -> DcpProfile:
    """Parse an Adobe binary .dcp (DNG Camera Profile) file."""
    data = Path(path).read_bytes()
    if len(data) < 12:
        raise ValueError(f"DCP file too short: {path}")
    if data[:2] == b"II":
        end = "<"
    elif data[:2] == b"MM":
        end = ">"
    else:
        raise ValueError(f"Invalid DCP byte order: {data[:4]!r}")
    magic = struct.unpack_from(end + "H", data, 2)[0]
    if magic != 0x4352:  # 'CR'
        raise ValueError(f"Invalid DCP magic: 0x{magic:04X} (expected 0x4352)")

    ifd_off = struct.unpack_from(end + "I", data, 4)[0]
    if ifd_off + 2 > len(data):
        raise ValueError(f"DCP IFD offset out of range: {ifd_off} >= {len(data)}")
    tag_count = struct.unpack_from(end + "H", data, ifd_off)[0]
    if ifd_off + 2 + 12 * tag_count > len(data):
        raise ValueError(f"DCP IFD truncated: tag_count={tag_count}, len={len(data)}")
    tsizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}

    tags: dict[int, tuple[int, int, bytes]] = {}
    pos = ifd_off + 2
    for _ in range(tag_count):
        tag, typ, count, val_raw = struct.unpack_from(end + "HHI4s", data, pos)
        pos += 12
        sz = tsizes.get(typ, 1) * count
        if sz <= 4:
            raw_v = val_raw[:sz]
        else:
            voff = struct.unpack_from(end + "I", val_raw, 0)[0]
            if voff + sz > len(data):
                raise ValueError(
                    f"DCP tag 0x{tag:04X} payload out of bounds: offset={voff}, size={sz}, len={len(data)}"
                )
            raw_v = data[voff : voff + sz]
        tags[tag] = (typ, count, raw_v)

    def get_str(t: int, default: str = "") -> str:
        if t not in tags:
            return default
        return tags[t][2].split(b"\x00", 1)[0].decode("utf-8", "replace").strip()

    def get_int(t: int, default: int = 0) -> int:
        if t not in tags:
            return default
        typ, cnt, rv = tags[t]
        fmt_map = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i"}
        if typ not in fmt_map:
            raise ValueError(f"Unsupported integer TIFF type {typ} for DCP tag 0x{t:04X}")
        need = struct.calcsize(end + fmt_map[typ])
        if cnt < 1 or len(rv) < need:
            raise ValueError(f"Empty or truncated integer DCP tag 0x{t:04X}: count={cnt}, bytes={len(rv)}")
        return int(struct.unpack_from(end + fmt_map[typ], rv, 0)[0])

    def get_uints(t: int) -> tuple[int, ...] | None:
        if t not in tags:
            return None
        typ, cnt, rv = tags[t]
        fmt = "H" if typ == 3 else "I"
        return tuple(int(v) for v in struct.unpack(end + str(cnt) + fmt, rv))

    def get_srat(t: int) -> list[float] | None:
        if t not in tags:
            return None
        _typ, cnt, rv = tags[t]
        nums = struct.unpack(end + str(2 * cnt) + "i", rv)
        out: list[float] = []
        for i in range(cnt):
            den = nums[2 * i + 1]
            if den == 0:
                raise ValueError(f"Zero denominator in SRATIONAL DCP tag 0x{t:04X} element {i}")
            out.append(nums[2 * i] / float(den))
        return out

    def get_floats(t: int) -> np.ndarray | None:
        if t not in tags:
            return None
        _typ, cnt, rv = tags[t]
        return np.asarray(struct.unpack(end + str(cnt) + "f", rv), dtype=np.float64)

    cm1 = get_srat(0xC621)
    cm2 = get_srat(0xC622)
    fm1 = get_srat(0xC714)
    fm2 = get_srat(0xC715)
    beo = get_srat(0xC7A5)
    hs_dims = get_uints(0xC6F9)
    lk_dims = get_uints(0xC725)
    tc = get_floats(0xC6FC)

    return DcpProfile(
        profile_name=get_str(0xC6F8) or Path(path).stem,
        camera_model=get_str(0xC614),
        illuminant1=get_int(0xC65A, 17),
        illuminant2=get_int(0xC65B, 21),
        color_matrix1=np.asarray(cm1, dtype=np.float64).reshape(3, 3) if cm1 else None,
        color_matrix2=np.asarray(cm2, dtype=np.float64).reshape(3, 3) if cm2 else None,
        forward_matrix1=np.asarray(fm1, dtype=np.float64).reshape(3, 3) if fm1 else None,
        forward_matrix2=np.asarray(fm2, dtype=np.float64).reshape(3, 3) if fm2 else None,
        hue_sat_dims=(hs_dims[0], hs_dims[1], hs_dims[2]) if hs_dims and len(hs_dims) == 3 else None,
        hue_sat_data1=get_floats(0xC6FA),
        hue_sat_data2=get_floats(0xC6FB),
        hue_sat_encoding=get_int(0xC7A3, 0),
        look_table_dims=(lk_dims[0], lk_dims[1], lk_dims[2]) if lk_dims and len(lk_dims) == 3 else None,
        look_table_data=get_floats(0xC726),
        look_table_encoding=get_int(0xC7A4, 0),
        tone_curve=tc.reshape(-1, 2) if tc is not None and tc.size >= 4 else None,
        baseline_exposure_offset=float(beo[0]) if beo else 0.0,
        default_black_render=get_int(0xC7A6, 0),
    )


def load_dcptool_xml(path: str | Path) -> DcpProfile:
    """Parse a dcpTool XML (<dcpData>) file into a DcpProfile."""
    root = ET.parse(path).getroot()
    if root.tag != "dcpData":
        raise ValueError(f"Expected <dcpData> root in dcpTool XML, got <{root.tag}>")

    def txt(tag: str, default: str = "") -> str:
        el = root.find(tag)
        return el.text.strip() if el is not None and el.text else default

    def parse_mat(tag: str) -> np.ndarray | None:
        el = root.find(tag)
        if el is None:
            return None
        m = np.zeros((3, 3), dtype=np.float64)
        for elem in el.findall("Element"):
            r = int(elem.attrib["Row"])
            c = int(elem.attrib["Col"])
            m[r, c] = float(elem.text.strip())
        return m

    def parse_hsv_table(tag: str) -> tuple[tuple[int, int, int], np.ndarray] | None:
        el = root.find(tag)
        if el is None:
            return None
        hd = int(el.attrib["hueDivisions"])
        sd = int(el.attrib["satDivisions"])
        vd = int(el.attrib["valDivisions"])
        arr = np.zeros((vd, hd, sd, 3), dtype=np.float64)
        arr[..., 1] = 1.0
        arr[..., 2] = 1.0
        for elem in el.findall("Element"):
            h = int(elem.attrib["HueDiv"])
            s = int(elem.attrib["SatDiv"])
            v = int(elem.attrib["ValDiv"])
            arr[v, h, s, 0] = float(elem.attrib["HueShift"])
            arr[v, h, s, 1] = float(elem.attrib["SatScale"])
            arr[v, h, s, 2] = float(elem.attrib["ValScale"])
        return (hd, sd, vd), arr.reshape(-1)

    hs1 = parse_hsv_table("HueSatDeltas1")
    hs2 = parse_hsv_table("HueSatDeltas2")
    lk = parse_hsv_table("LookTable")
    tc_el = root.find("ToneCurve")
    tc = None
    if tc_el is not None:
        pts = [(float(e.attrib["h"]), float(e.attrib["v"])) for e in tc_el.findall("Element")]
        if len(pts) >= 2:
            tc = np.asarray(pts, dtype=np.float64)

    beo_s = txt("BaselineExposureOffset")
    return DcpProfile(
        profile_name=txt("ProfileName") or Path(path).stem,
        camera_model=txt("UniqueCameraModelRestriction"),
        illuminant1=int(txt("CalibrationIlluminant1", "17")),
        illuminant2=int(txt("CalibrationIlluminant2", "21")),
        color_matrix1=parse_mat("ColorMatrix1"),
        color_matrix2=parse_mat("ColorMatrix2"),
        forward_matrix1=parse_mat("ForwardMatrix1"),
        forward_matrix2=parse_mat("ForwardMatrix2"),
        hue_sat_dims=hs1[0] if hs1 else (hs2[0] if hs2 else None),
        hue_sat_data1=hs1[1] if hs1 else None,
        hue_sat_data2=hs2[1] if hs2 else None,
        hue_sat_encoding=int(txt("ProfileHueSatMapEncoding", "0")),
        look_table_dims=lk[0] if lk else None,
        look_table_data=lk[1] if lk else None,
        look_table_encoding=int(txt("ProfileLookTableEncoding", "0")),
        tone_curve=tc,
        baseline_exposure_offset=float(beo_s) if beo_s else 0.0,
        default_black_render=int(txt("DefaultBlackRender", "0")),
    )


def export_dcptool_xml(prof: DcpProfile, out_path: str | Path) -> Path:
    """Export a DcpProfile into standard dcpTool <dcpData> XML format."""
    root = ET.Element("dcpData")
    ET.SubElement(root, "ProfileName").text = prof.profile_name
    if prof.camera_model:
        ET.SubElement(root, "UniqueCameraModelRestriction").text = prof.camera_model
    ET.SubElement(root, "CalibrationIlluminant1").text = str(prof.illuminant1)
    ET.SubElement(root, "CalibrationIlluminant2").text = str(prof.illuminant2)

    def add_mat(tag: str, m: np.ndarray | None) -> None:
        if m is None:
            return
        el = ET.SubElement(root, tag, Rows="3", Cols="3")
        for r in range(3):
            for c in range(3):
                e = ET.SubElement(el, "Element", Row=str(r), Col=str(c))
                e.text = f"{m[r, c]:.6f}"

    add_mat("ColorMatrix1", prof.color_matrix1)
    add_mat("ColorMatrix2", prof.color_matrix2)
    add_mat("ForwardMatrix1", prof.forward_matrix1)
    add_mat("ForwardMatrix2", prof.forward_matrix2)

    def add_hsv(tag: str, dims: tuple[int, int, int] | None, data: np.ndarray | None) -> None:
        if dims is None or data is None:
            return
        hd, sd, vd = dims
        arr = data.reshape(vd, hd, sd, 3)
        el = ET.SubElement(root, tag, hueDivisions=str(hd), satDivisions=str(sd), valDivisions=str(vd))
        for v in range(vd):
            for h in range(hd):
                for s in range(sd):
                    ET.SubElement(
                        el,
                        "Element",
                        HueDiv=str(h),
                        SatDiv=str(s),
                        ValDiv=str(v),
                        HueShift=f"{arr[v, h, s, 0]:.6f}",
                        SatScale=f"{arr[v, h, s, 1]:.6f}",
                        ValScale=f"{arr[v, h, s, 2]:.6f}",
                    )

    add_hsv("HueSatDeltas1", prof.hue_sat_dims, prof.hue_sat_data1)
    add_hsv("HueSatDeltas2", prof.hue_sat_dims, prof.hue_sat_data2)
    if prof.hue_sat_encoding:
        ET.SubElement(root, "ProfileHueSatMapEncoding").text = str(prof.hue_sat_encoding)
    add_hsv("LookTable", prof.look_table_dims, prof.look_table_data)
    if prof.look_table_encoding:
        ET.SubElement(root, "ProfileLookTableEncoding").text = str(prof.look_table_encoding)
    if prof.tone_curve is not None:
        tc_el = ET.SubElement(root, "ToneCurve", Size=str(prof.tone_curve.shape[0]))
        for i, (hx, vy) in enumerate(prof.tone_curve):
            ET.SubElement(tc_el, "Element", N=str(i), h=f"{hx:.6f}", v=f"{vy:.6f}")
    if abs(prof.baseline_exposure_offset) > 1e-9:
        ET.SubElement(root, "BaselineExposureOffset").text = f"{prof.baseline_exposure_offset:.6f}"
    if prof.default_black_render:
        ET.SubElement(root, "DefaultBlackRender").text = str(prof.default_black_render)

    ET.indent(root, space="  ")
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(p, encoding="utf-8", xml_declaration=True)
    return p


def save_dcp(prof: DcpProfile, out_path: str | Path, *, big_endian: bool = False) -> Path:
    """Write a spec-compliant Adobe binary .dcp (DNG 1.4 Camera Profile, II/MM 0x4352)."""
    end = ">" if big_endian else "<"
    entries: list[tuple[int, int, int, bytes]] = []

    def add_str(tag: int, s: str) -> None:
        b = s.encode("utf-8") + b"\x00"
        entries.append((tag, 2, len(b), b))

    def add_u16(tag: int, vals: list[int]) -> None:
        entries.append((tag, 3, len(vals), struct.pack(end + f"{len(vals)}H", *vals)))

    def add_u32(tag: int, vals: list[int]) -> None:
        entries.append((tag, 4, len(vals), struct.pack(end + f"{len(vals)}I", *vals)))

    def add_srat(tag: int, vals: list[float], denom: int = 10000) -> None:
        pairs: list[int] = []
        for v in vals:
            pairs.extend([int(round(float(v) * denom)), denom])
        entries.append((tag, 10, len(vals), struct.pack(end + f"{len(pairs)}i", *pairs)))

    def add_f32(tag: int, arr: np.ndarray) -> None:
        flat = np.asarray(arr, dtype=np.float32).ravel()
        entries.append((tag, 11, flat.size, struct.pack(end + f"{flat.size}f", *flat.tolist())))

    if prof.camera_model:
        add_str(0xC614, prof.camera_model)
    if prof.color_matrix1 is not None:
        add_srat(0xC621, prof.color_matrix1.ravel().tolist())
    if prof.color_matrix2 is not None:
        add_srat(0xC622, prof.color_matrix2.ravel().tolist())
    add_u16(0xC65A, [int(prof.illuminant1)])
    if prof.color_matrix2 is not None or prof.forward_matrix2 is not None or prof.hue_sat_data2 is not None:
        add_u16(0xC65B, [int(prof.illuminant2)])
    if abs(prof.baseline_exposure_offset) > 1e-9:
        add_srat(0xC7A5, [prof.baseline_exposure_offset])
    add_str(0xC6F8, prof.profile_name or "CustomDCP")
    if prof.hue_sat_dims is not None and prof.hue_sat_data1 is not None:
        add_u32(0xC6F9, [int(d) for d in prof.hue_sat_dims])
        add_f32(0xC6FA, prof.hue_sat_data1)
        if prof.hue_sat_data2 is not None:
            add_f32(0xC6FB, prof.hue_sat_data2)
    if prof.tone_curve is not None:
        add_f32(0xC6FC, prof.tone_curve)
    if prof.forward_matrix1 is not None:
        add_srat(0xC714, prof.forward_matrix1.ravel().tolist())
    if prof.forward_matrix2 is not None:
        add_srat(0xC715, prof.forward_matrix2.ravel().tolist())
    if prof.look_table_dims is not None and prof.look_table_data is not None:
        add_u32(0xC725, [int(d) for d in prof.look_table_dims])
        add_f32(0xC726, prof.look_table_data)
    if prof.hue_sat_encoding:
        add_u32(0xC7A3, [int(prof.hue_sat_encoding)])
    if prof.look_table_encoding:
        add_u32(0xC7A4, [int(prof.look_table_encoding)])
    if prof.default_black_render:
        add_u32(0xC7A6, [int(prof.default_black_render)])

    entries.sort(key=lambda e: e[0])
    header = (b"MM" if big_endian else b"II") + struct.pack(end + "HI", 0x4352, 8)
    ifd_size = 2 + 12 * len(entries) + 4
    data_off = 8 + ifd_size
    ifd = bytearray(struct.pack(end + "H", len(entries)))
    extra = bytearray()
    for tag, typ, cnt, raw in entries:
        if len(raw) <= 4:
            ifd.extend(struct.pack(end + "HHI", tag, typ, cnt) + raw.ljust(4, b"\x00"))
        else:
            if len(extra) & 1:
                extra.append(0)
            ifd.extend(struct.pack(end + "HHII", tag, typ, cnt, data_off + len(extra)))
            extra.extend(raw)
    ifd.extend(struct.pack(end + "I", 0))
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(bytes(header) + bytes(ifd) + bytes(extra))
    return p


def encode_adobe_base85_zlib(raw: bytes) -> str:
    """Encode raw binary table payload into Adobe DNG SDK / XMP XML-safe Base85 + zlib."""
    payload = struct.pack("<I", len(raw)) + zlib.compress(raw, level=6)
    chars: list[str] = []
    for i in range(0, len(payload), 4):
        blk = payload[i : i + 4]
        val = int.from_bytes(blk.ljust(4, b"\x00"), "little")
        n_chars = len(blk) + 1
        for _ in range(n_chars):
            chars.append(_ADOBE_B85_ALPHA[val % 85])
            val //= 85
    return "".join(chars)


# ---------------------------------------------------------------------------
# Format 3: Adobe Lightroom / ACR .xmp (Enhanced Profile RGBTable + Sliders)
# ---------------------------------------------------------------------------

_ADOBE_B85_ALPHA = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.-:+=^!/*?`'|()[]{}@%$#"
_ADOBE_B85_LUT = {c: i for i, c in enumerate(_ADOBE_B85_ALPHA)}
_CRS_NS = "{http://ns.adobe.com/camera-raw-settings/1.0/}"
_RDF_NS = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"

_HSL_BANDS = ("Red", "Orange", "Yellow", "Green", "Aqua", "Blue", "Purple", "Magenta")
_HSL_CENTERS_DEG = (0.0, 30.0, 60.0, 120.0, 180.0, 240.0, 275.0, 315.0)
_SPATIAL_WARNING_TAGS = (
    "Highlights2012",
    "Shadows2012",
    "Whites2012",
    "Blacks2012",
    "Clarity2012",
    "Texture",
    "Dehaze",
)
# Point-wise ACR/Lightroom parameters currently not modeled in parametric XMP evaluation.
# Maps tag -> neutral default value (so LR's default Parametric*Split=25/50/75 or ColorGradeBlending=50 won't false-alarm).
_UNSUPPORTED_POINT_WARNING_TAGS: dict[str, float] = {
    "Vibrance": 0.0,
    "GrayMixerRed": 0.0,
    "GrayMixerOrange": 0.0,
    "GrayMixerYellow": 0.0,
    "GrayMixerGreen": 0.0,
    "GrayMixerAqua": 0.0,
    "GrayMixerBlue": 0.0,
    "GrayMixerPurple": 0.0,
    "GrayMixerMagenta": 0.0,
    "ParametricShadows": 0.0,
    "ParametricDarks": 0.0,
    "ParametricLights": 0.0,
    "ParametricHighlights": 0.0,
    "ParametricShadowSplit": 25.0,
    "ParametricMidtoneSplit": 50.0,
    "ParametricHighlightSplit": 75.0,
    "RedHue": 0.0,
    "RedSaturation": 0.0,
    "GreenHue": 0.0,
    "GreenSaturation": 0.0,
    "BlueHue": 0.0,
    "BlueSaturation": 0.0,
    "ShadowTint": 0.0,
    "ColorGradeMidtoneHue": 0.0,
    "ColorGradeMidtoneSat": 0.0,
    "ColorGradeMidtoneLum": 0.0,
    "ColorGradeGlobalHue": 0.0,
    "ColorGradeGlobalSat": 0.0,
    "ColorGradeGlobalLum": 0.0,
    "ColorGradeShadowLum": 0.0,
    "ColorGradeHighlightLum": 0.0,
    "ColorGradeBlending": 50.0,
    "ColorGradeBalance": 0.0,
    "SplitToningBalance": 0.0,
}


def decode_adobe_base85_zlib(encoded: str) -> bytes:
    """Decode Adobe DNG SDK / XMP XML-safe Base85 + 4-byte LE length + zlib payload."""
    s = "".join(encoded.split())
    out = bytearray()
    for i in range(0, len(s), 5):
        blk = s[i : i + 5]
        val = 0
        for k, ch in enumerate(blk):
            val += _ADOBE_B85_LUT[ch] * (85 ** k)
        out.extend(struct.pack("<I", val)[: len(blk) - 1])
    if len(out) < 6:
        raise ValueError("Truncated Adobe Base85 zlib payload")
    uncomp_len = struct.unpack_from("<I", out, 0)[0]
    raw = zlib.decompress(bytes(out[4:]))
    if len(raw) != uncomp_len:
        raise ValueError(f"Decompressed length mismatch: {len(raw)} != {uncomp_len}")
    return raw


@dataclass
class XmpRgbTable:
    divisions: int
    table: np.ndarray  # shape (N, N, N, 3) float64 in [0, 1], indexed [R, G, B]
    primaries: int
    gamma: int
    gamut_clip: int
    min_amount: float
    max_amount: float

    def _eval_table_linear(self, sp_lin: np.ndarray) -> np.ndarray:
        sp_lin_c = np.clip(np.asarray(sp_lin, dtype=np.float64), 0.0, 1.0)
        u = _encode_gamma(sp_lin_c, self.gamma) * (self.divisions - 1)
        n = self.divisions
        i0 = np.minimum(np.floor(u).astype(np.int32), n - 2)
        f = u - i0
        r0, g0, b0 = i0[..., 0], i0[..., 1], i0[..., 2]
        fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]
        t = self.table
        c00 = t[r0, g0, b0] * (1.0 - fb) + t[r0, g0, b0 + 1] * fb
        c01 = t[r0, g0 + 1, b0] * (1.0 - fb) + t[r0, g0 + 1, b0 + 1] * fb
        c10 = t[r0 + 1, g0, b0] * (1.0 - fb) + t[r0 + 1, g0, b0 + 1] * fb
        c11 = t[r0 + 1, g0 + 1, b0] * (1.0 - fb) + t[r0 + 1, g0 + 1, b0 + 1] * fb
        y_enc = (c00 * (1.0 - fg) + c01 * fg) * (1.0 - fr) + (c10 * (1.0 - fg) + c11 * fg) * fr
        return _decode_gamma(y_enc, self.gamma)

    def evaluate_srgb(self, rgb_srgb: np.ndarray) -> np.ndarray:
        m_to, m_from = _srgb_to_space_matrix(self.primaries)
        lin_in = srgb_to_linear(rgb_srgb)
        sp_out_lin = self._eval_table_linear(lin_in @ m_to.T)
        srgb_lin_out = np.clip(sp_out_lin @ m_from.T, 0.0, 1.0)
        return linear_to_srgb(srgb_lin_out)

    def evaluate_from_prophoto_linear(self, pro_lin: np.ndarray) -> np.ndarray:
        """Evaluate directly from linear ProPhoto RGB without intermediate sRGB clipping."""
        m_to, m_from = _srgb_to_space_matrix(self.primaries)
        if self.primaries == 2:
            sp_lin = pro_lin
        else:
            sp_lin = pro_lin @ (m_to @ M_PROPHOTO_TO_SRGB).T
        sp_out_lin = self._eval_table_linear(sp_lin)
        srgb_lin_out = np.clip(sp_out_lin @ m_from.T, 0.0, 1.0)
        return linear_to_srgb(srgb_lin_out)


@dataclass
class XmpProfile:
    name: str
    camera_profile: str = ""
    camera_model_restriction: str = ""
    convert_to_grayscale: bool = False
    rgb_table: XmpRgbTable | None = None
    tone_curves: dict[str, np.ndarray] = field(default_factory=dict)  # master/red/green/blue
    exposure: float = 0.0
    contrast: float = 0.0
    saturation: float = 0.0
    hsl_hue: tuple[float, ...] = (0.0,) * 8
    hsl_sat: tuple[float, ...] = (0.0,) * 8
    hsl_lum: tuple[float, ...] = (0.0,) * 8
    split_shadow_hue: float = 0.0
    split_shadow_sat: float = 0.0
    split_highlight_hue: float = 0.0
    split_highlight_sat: float = 0.0
    warnings: list[str] = field(default_factory=list)

    def is_linear_base(self) -> bool:
        """Return True when this Enhanced XMP targets a Linear-Base DCP (bakes display tone curve in RGBTable)."""
        if self.rgb_table is None:
            return False
        cp = self.camera_profile or ""
        if _RE_NON_LINEAR_GUARD.search(cp):
            return False
        return bool(_RE_LINEAR_BASE.search(cp))

    def evaluate_srgb(self, rgb_srgb: np.ndarray, *, curve_mode: str = "auto") -> np.ndarray:
        if curve_mode not in _VALID_CURVE_MODES:
            raise ValueError(f"Unsupported curve_mode={curve_mode!r}; expected one of {_VALID_CURVE_MODES}")
        x = np.clip(np.asarray(rgb_srgb, dtype=np.float64), 0.0, 1.0)
        if self.rgb_table is not None:
            use_acr3_inv = (curve_mode == "raw_acr3") or (curve_mode == "auto" and self.is_linear_base())
            if use_acr3_inv:
                # Linear-Base Enhanced XMPs (e.g. 'SonyA7R6 Linear Base') bake a full RAW-to-display
                # tone curve inside RGBTable. Undo ACR3_DEFAULT_TONE_CURVE in linear ProPhoto RGB
                # (matching DNG/ACR working space) and feed directly into RGBTable without sRGB clipping.
                pro_in = np.maximum(srgb_to_linear(x) @ M_SRGB_TO_PROPHOTO.T, 0.0)
                pro_pre = invert_dng_tone_curve(pro_in, ACR3_DEFAULT_TONE_CURVE)
                x = self.rgb_table.evaluate_from_prophoto_linear(pro_pre)
            else:
                x = self.rgb_table.evaluate_srgb(x)

        # Exposure & Monochrome conversion in linear light (matches ACR/Lightroom pipeline order)
        if abs(self.exposure) > 1e-6 or self.convert_to_grayscale:
            lin = srgb_to_linear(x)
            if abs(self.exposure) > 1e-6:
                lin = np.clip(lin * (2.0 ** self.exposure), 0.0, 1.0)
            if self.convert_to_grayscale:
                y_lin = (0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2])[..., None]
                lin = np.repeat(y_lin, 3, axis=-1)
            x = linear_to_srgb(lin)

        # Contrast (smooth S-curve around 0.5)
        if abs(self.contrast) > 1e-6:
            p = 1.0 + 0.006 * self.contrast
            p = max(0.4, min(2.2, p))
            x = np.where(
                x < 0.5,
                0.5 * np.power(np.clip(2.0 * x, 0.0, 1.0), p),
                1.0 - 0.5 * np.power(np.clip(2.0 * (1.0 - x), 0.0, 1.0), p),
            )

        # ToneCurvePV2012 (master + per-channel RGB)
        if "master" in self.tone_curves:
            tc = self.tone_curves["master"]
            x = np.clip(eval_pchip_curve(x, tc[:, 0], tc[:, 1]), 0.0, 1.0)
        for ch, key in enumerate(("red", "green", "blue")):
            if key in self.tone_curves:
                tc = self.tone_curves[key]
                x = x.copy()
                x[..., ch] = np.clip(eval_pchip_curve(x[..., ch], tc[:, 0], tc[:, 1]), 0.0, 1.0)

        # 8-band HSL adjustments (skipped for pure monochrome)
        if not self.convert_to_grayscale and any(abs(v) > 1e-6 for v in (*self.hsl_hue, *self.hsl_sat, *self.hsl_lum)):
            h, s, v = rgb_to_hsv_dng(x)
            h_deg = h * 60.0
            dh_tot = np.zeros_like(h_deg)
            ds_tot = np.zeros_like(s)
            dl_tot = np.zeros_like(v)
            for idx, center in enumerate(_HSL_CENTERS_DEG):
                dist = np.abs(((h_deg - center + 180.0) % 360.0) - 180.0)
                w = np.clip(1.0 - dist / 45.0, 0.0, 1.0)
                w = w * w * (3.0 - 2.0 * w)
                dh_tot += w * (self.hsl_hue[idx] * 0.30)
                ds_tot += w * (self.hsl_sat[idx] / 100.0)
                dl_tot += w * (self.hsl_lum[idx] / 200.0)
            h = ((h_deg + dh_tot) % 360.0) / 60.0
            s = np.clip(s * (1.0 + ds_tot), 0.0, 1.0)
            v = np.clip(v * (1.0 + dl_tot * np.clip(s * 2.0, 0.0, 1.0)), 0.0, 1.0)
            x = hsv_to_rgb_dng(h, s, v)

        # Split Toning / Color Grading (shadows + highlights; works for color & toned B&W)
        if self.split_shadow_sat > 0.0 or self.split_highlight_sat > 0.0:
            luma = 0.299 * x[..., 0] + 0.587 * x[..., 1] + 0.114 * x[..., 2]
            if self.split_shadow_sat > 0.0:
                tint = hsv_to_rgb_dng(
                    np.full_like(luma, self.split_shadow_hue / 60.0),
                    np.ones_like(luma),
                    np.ones_like(luma),
                ) - 0.5
                w_sh = (np.clip(1.0 - luma / 0.55, 0.0, 1.0) ** 1.5) * (self.split_shadow_sat / 100.0) * 0.28
                x = np.clip(x + tint * w_sh[..., None], 0.0, 1.0)
            if self.split_highlight_sat > 0.0:
                tint = hsv_to_rgb_dng(
                    np.full_like(luma, self.split_highlight_hue / 60.0),
                    np.ones_like(luma),
                    np.ones_like(luma),
                ) - 0.5
                w_hi = (np.clip((luma - 0.45) / 0.55, 0.0, 1.0) ** 1.5) * (self.split_highlight_sat / 100.0) * 0.28
                x = np.clip(x + tint * w_hi[..., None], 0.0, 1.0)

        # Global Saturation (for color profiles)
        if not self.convert_to_grayscale and abs(self.saturation) > 1e-6:
            g = (0.299 * x[..., 0] + 0.587 * x[..., 1] + 0.114 * x[..., 2])[..., None]
            x = np.clip(g + (1.0 + self.saturation / 100.0) * (x - g), 0.0, 1.0)

        return np.clip(x, 0.0, 1.0)


def _parse_xmp_curve(desc: ET.Element, tag: str) -> np.ndarray | None:
    el = desc.find(_CRS_NS + tag)
    if el is None:
        return None
    pts = []
    for li in el.findall(f".//{_RDF_NS}li"):
        if li.text and "," in li.text:
            a, b = li.text.split(",", 1)
            pts.append((float(a.strip()) / 255.0, float(b.strip()) / 255.0))
    if len(pts) < 2:
        return None
    arr = np.asarray(pts, dtype=np.float64)
    if arr.shape[0] == 2 and np.allclose(arr, [[0.0, 0.0], [1.0, 1.0]]):
        return None
    return arr


def load_xmp(path: str | Path) -> XmpProfile:
    """Parse an Adobe Lightroom / ACR Enhanced Profile or Develop Preset .xmp file."""
    root = ET.parse(path).getroot()
    descs = root.findall(f".//{_RDF_NS}Description")
    if not descs:
        raise ValueError(f"Missing rdf:Description in XMP: {path}")

    def attr(key: str, default: str = "") -> str:
        full = _CRS_NS + key
        for d in descs:
            val = d.attrib.get(full)
            if val is not None and val != "":
                return val
        return default

    def fattr(key: str, default: float = 0.0) -> float:
        s = attr(key)
        return float(s) if s else default

    def fattr_opt(key: str) -> float | None:
        s = attr(key)
        return float(s) if s else None

    # Name from <crs:Name><rdf:Alt><rdf:li> or filename stem
    name = ""
    for d in descs:
        name_el = d.find(f".//{_CRS_NS}Name//{_RDF_NS}li")
        if name_el is not None and name_el.text:
            name = name_el.text.strip()
            break
    if not name:
        name = Path(path).stem

    warnings: list[str] = []
    rgb_table: XmpRgbTable | None = None
    tid = attr("RGBTable")
    if tid:
        blob_s = attr(f"Table_{tid}")
        if not blob_s:
            raise ValueError(f"XMP declares crs:RGBTable={tid} but missing crs:Table_{tid}")
        raw = decode_adobe_base85_zlib(blob_s)
        if len(raw) < 16:
            raise ValueError(f"Truncated dng_rgb_table header: {len(raw)} bytes < 16")
        tag, ver, dims, div = struct.unpack_from("<4I", raw, 0)
        if tag != 1 or dims != 3 or div < 2 or div > 128:
            raise ValueError(f"Unsupported dng_rgb_table header: tag={tag}, ver={ver}, dims={dims}, div={div}")
        nbytes = (div ** 3) * 3 * 2
        if len(raw) < 16 + nbytes:
            raise ValueError(
                f"Truncated dng_rgb_table payload for div={div}: got {len(raw)} bytes, need at least {16 + nbytes}"
            )
        deltas = np.frombuffer(raw[16 : 16 + nbytes], dtype="<u2").reshape(div, div, div, 3).astype(np.int32)
        ftr = raw[16 + nbytes :]
        primaries, gamma, gamut_clip = struct.unpack_from("<3I", ftr, 0) if len(ftr) >= 12 else (0, 1, 0)
        min_amt, max_amt = struct.unpack_from("<2d", ftr, 12) if len(ftr) >= 28 else (0.0, 2.0)
        if gamut_clip != 0:
            warnings.append(
                f"XMP dng_rgb_table specifies gamut_clip={gamut_clip}; wide-gamut boundary handling is approximated by sRGB clipping."
            )
        if min_amt > 1.0 + 1e-6 or max_amt < 1.0 - 1e-6:
            warnings.append(
                f"XMP dng_rgb_table amount bounds [{min_amt:g}, {max_amt:g}] exclude nominal 1.0; table was evaluated at 100% strength."
            )
        amt_attr = fattr_opt("RGBTableAmount")
        if amt_attr is not None and abs(amt_attr - 1.0) > 1e-4:
            warnings.append(
                f"XMP specifies crs:RGBTableAmount={amt_attr:g}; table was evaluated at nominal 1.0 strength."
            )
        grid = np.round(np.linspace(0, 65535, div)).astype(np.int32)
        r, g, b = np.meshgrid(grid, grid, grid, indexing="ij")
        table = ((np.stack([r, g, b], axis=-1) + deltas) & 0xFFFF) / 65535.0
        rgb_table = XmpRgbTable(
            divisions=div,
            table=table,
            primaries=primaries,
            gamma=gamma,
            gamut_clip=gamut_clip,
            min_amount=min_amt,
            max_amount=max_amt,
        )

    curves: dict[str, np.ndarray] = {}
    for key, tag in (
        ("master", "ToneCurvePV2012"),
        ("red", "ToneCurvePV2012Red"),
        ("green", "ToneCurvePV2012Green"),
        ("blue", "ToneCurvePV2012Blue"),
    ):
        for d in descs:
            c = _parse_xmp_curve(d, tag)
            if c is not None:
                curves[key] = c
                break

    for sp_tag in _SPATIAL_WARNING_TAGS:
        v = fattr(sp_tag, 0.0)
        if abs(v) > 1e-6:
            warnings.append(f"Spatial ACR parameter crs:{sp_tag}={v:g} cannot be represented exactly in a point-wise LUT")
    unsupported_present: list[str] = []
    for pt_tag, neutral_val in _UNSUPPORTED_POINT_WARNING_TAGS.items():
        if not attr(pt_tag):
            continue
        v = fattr(pt_tag, neutral_val)
        if abs(v - neutral_val) > 1e-6:
            unsupported_present.append(f"crs:{pt_tag}={v:g}")
    if unsupported_present:
        warnings.append(
            "Unsupported parametric ACR/Lightroom tags were ignored during conversion: "
            + ", ".join(unsupported_present)
        )

    hsl_h = tuple(fattr(f"HueAdjustment{b}") for b in _HSL_BANDS)
    hsl_s = tuple(fattr(f"SaturationAdjustment{b}") for b in _HSL_BANDS)
    hsl_l = tuple(fattr(f"LuminanceAdjustment{b}") for b in _HSL_BANDS)

    def _split_attr(primary_key: str, fallback_key: str) -> float:
        v = fattr_opt(primary_key)
        if v is not None:
            return v
        v_fb = fattr_opt(fallback_key)
        return v_fb if v_fb is not None else 0.0

    return XmpProfile(
        name=name,
        camera_profile=attr("CameraProfile"),
        camera_model_restriction=attr("CameraModelRestriction"),
        convert_to_grayscale=attr("ConvertToGrayscale").lower() == "true",
        rgb_table=rgb_table,
        tone_curves=curves,
        exposure=fattr("Exposure2012"),
        contrast=fattr("Contrast2012"),
        saturation=fattr("Saturation"),
        hsl_hue=hsl_h,
        hsl_sat=hsl_s,
        hsl_lum=hsl_l,
        split_shadow_hue=_split_attr("SplitToningShadowHue", "ColorGradeShadowHue"),
        split_shadow_sat=_split_attr("SplitToningShadowSaturation", "ColorGradeShadowSat"),
        split_highlight_hue=_split_attr("SplitToningHighlightHue", "ColorGradeHighlightHue"),
        split_highlight_sat=_split_attr("SplitToningHighlightSaturation", "ColorGradeHighlightSat"),
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Joint Multi-Illuminant Fitting & Extended Color-Accuracy Evaluation
# ---------------------------------------------------------------------------

def _skin_and_neutral_probes() -> tuple[np.ndarray, np.ndarray]:
    """Build representative neutral gray ramp (65 pts) & diverse skin-tone patch set (sRGB [0,1])."""
    gv = np.linspace(0.04, 0.96, 65, dtype=np.float64)
    neutral = np.stack([gv, gv, gv], axis=-1)
    # Diverse skin tones from light to deep + warm/cool undertones in sRGB
    skin = np.array([
        [0.45, 0.32, 0.26], [0.76, 0.58, 0.51], [0.85, 0.69, 0.60],
        [0.64, 0.45, 0.36], [0.33, 0.22, 0.17], [0.91, 0.78, 0.70],
        [0.54, 0.37, 0.28], [0.71, 0.52, 0.41], [0.80, 0.63, 0.50],
        [0.60, 0.44, 0.38], [0.40, 0.27, 0.21], [0.88, 0.72, 0.64],
    ], dtype=np.float64)
    return neutral, skin


def _detailed_metrics(
    target_fn: Callable[[np.ndarray], np.ndarray],
    recipe: ClkRecipe,
    *,
    illum: int = 0,
    eval_grid: int = 21,
) -> dict[str, object]:
    ev_srgb = build_training_grid(eval_grid, extra_gray=0)
    ev_tgt = np.clip(target_fn(ev_srgb), 0.0, 1.0)
    ev_pred = simulate_clk_on_st_srgb(ev_srgb, recipe, illum=illum)
    de = delta_e_2000(ev_pred, ev_tgt)
    rmse = float(np.sqrt(np.mean((ev_pred - ev_tgt) ** 2)) * 255.0)

    neutral, skin = _skin_and_neutral_probes()
    de_neut = delta_e_2000(simulate_clk_on_st_srgb(neutral, recipe, illum=illum), np.clip(target_fn(neutral), 0.0, 1.0))
    de_skin = delta_e_2000(simulate_clk_on_st_srgb(skin, recipe, illum=illum), np.clip(target_fn(skin), 0.0, 1.0))
    return {
        "eval_grid": f"{eval_grid}^3 ({ev_srgb.shape[0]} colors)",
        "de2000_mean": round(float(np.mean(de)), 4),
        "de2000_median": round(float(np.median(de)), 4),
        "de2000_p95": round(float(np.percentile(de, 95)), 4),
        "de2000_p99": round(float(np.percentile(de, 99)), 4),
        "de2000_max": round(float(np.max(de)), 4),
        "rgb8_rmse": round(rmse, 3),
        "neutral_gray_de2000_mean": round(float(np.mean(de_neut)), 4),
        "neutral_gray_de2000_max": round(float(np.max(de_neut)), 4),
        "skin_tone_de2000_mean": round(float(np.mean(de_skin)), 4),
        "skin_tone_de2000_max": round(float(np.max(de_skin)), 4),
    }


def fit_dcp_to_clk(
    prof: DcpProfile,
    *,
    name: str | None = None,
    base_dcp: DcpProfile | None = None,
    curve_mode: str = "auto",
    train_grid: int = 17,
    eval_grid: int = 21,
) -> tuple[ClkRecipe, dict[str, object]]:
    """Fit a .dcp / dcpTool .xml profile into a 2,560-byte .clk v1 recipe.

    Preserves dual-illuminant calibration (Illuminant 1 -> DevLmx bank 0 [B/warm],
    Illuminant 2 -> DevLmx banks 1 & 2 [A1/A2 daylight]) when present in the DCP.
    """
    if curve_mode not in _VALID_CURVE_MODES:
        raise ValueError(f"Unsupported curve_mode={curve_mode!r}; expected one of {_VALID_CURVE_MODES}")
    look_name = name or prof.profile_name or "CustomDCP"
    warm_idx, day_idx = prof.illuminant_indices()
    fn_day = lambda rgb: prof.eval_srgb(rgb, illum_idx=day_idx, base_dcp=base_dcp, curve_mode=curve_mode)
    fn_warm = lambda rgb: prof.eval_srgb(rgb, illum_idx=warm_idx, base_dcp=base_dcp, curve_mode=curve_mode)

    pts_srgb = build_training_grid(train_grid, extra_gray=65)
    st_y129 = np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.float64)
    st_raw8_day = cc1_3x8_to_raw8(CC1_ST_STILL_3X8, (0, 1024, 0, 0))
    st_lmx_day = np.asarray(DEVLMX_ST_STILL_3X16X6[1], dtype=np.float64)
    x_cam_day = st_srgb_to_camera_linear(pts_srgb, illum=1)
    pts_in_day = ycbcr_to_rgb_sony(
        rgb_to_ycbcr_cc1(apply_devgma(apply_devlmx(x_cam_day, st_lmx_day, sony_hue=True), st_y129), st_raw8_day)
    )

    y_tgt_day = np.clip(fn_day(pts_in_day), 0.0, 1.0)
    y129 = fit_devgma_129(fn_day, input_space="srgb", st_base=True)
    pre_cc1_day = invert_rgb_to_ycbcr_cc1(rgb_to_ycbcr_sony(y_tgt_day), st_raw8_day)

    # Fit Daylight DevLmx (banks 1 & 2) and Warm DevLmx (bank 0) independently if dual-illuminant!
    c6_day = fit_devlmx_16x6(
        x_cam_day,
        pre_cc1_day,
        y129,
        coeff_limit=2048,
        sony_hue=True,
        base_lmx=st_lmx_day,
    )
    c6_day_rel = np.round(relative_devlmx_16x6(c6_day, st_lmx_day)).astype(np.int16)
    lmx_a12 = compose_devlmx_3illum(c6_day_rel, DEVLMX_ST_STILL_3X16X6)
    lmx_a12[1] = c6_day

    dual = prof.has_dual_illuminant()
    if dual:
        st_raw8_warm = cc1_3x8_to_raw8(CC1_ST_STILL_3X8, (1024, 0, 0, 0))
        st_lmx_warm = np.asarray(DEVLMX_ST_STILL_3X16X6[0], dtype=np.float64)
        x_cam_warm = st_srgb_to_camera_linear(pts_srgb, illum=0)
        pts_in_warm = ycbcr_to_rgb_sony(
            rgb_to_ycbcr_cc1(apply_devgma(apply_devlmx(x_cam_warm, st_lmx_warm, sony_hue=True), st_y129), st_raw8_warm)
        )
        y_tgt_warm = np.clip(fn_warm(pts_in_warm), 0.0, 1.0)
        pre_cc1_warm = invert_rgb_to_ycbcr_cc1(rgb_to_ycbcr_sony(y_tgt_warm), st_raw8_warm)
        c6_warm = fit_devlmx_16x6(
            x_cam_warm,
            pre_cc1_warm,
            y129,
            coeff_limit=2048,
            sony_hue=True,
            base_lmx=st_lmx_warm,
        )
        lmx_b = c6_warm
    else:
        lmx_b = lmx_a12[0]

    lmx3 = np.stack([lmx_b, lmx_a12[1], lmx_a12[2]], axis=0).astype(np.int16)

    # Fit shared DevLut residual in post-CC1_ST hardware YCbCr space
    rgb_pre_day = apply_devgma(apply_devlmx(x_cam_day, lmx3[1], sony_hue=True), y129)
    ycc_in_day = rgb_to_ycbcr_cc1(rgb_pre_day, st_raw8_day)
    ycc_tgt_day = rgb_to_ycbcr_sony(y_tgt_day)
    if dual:
        rgb_pre_warm = apply_devgma(apply_devlmx(x_cam_warm, lmx3[0], sony_hue=True), y129)
        ycc_in_warm = rgb_to_ycbcr_cc1(rgb_pre_warm, st_raw8_warm)
        ycc_tgt_warm = rgb_to_ycbcr_sony(y_tgt_warm)
        # Weight daylight 2:1 over tungsten while preventing uncompensated warm-bank LUT drift
        lut, clipped = fit_devlut_3x405(
            rgb_pre_day,
            y_tgt_day,
            ycc_in_10b=np.concatenate([ycc_in_day, ycc_in_day, ycc_in_warm], axis=0),
            ycc_tgt_10b=np.concatenate([ycc_tgt_day, ycc_tgt_day, ycc_tgt_warm], axis=0),
        )
    else:
        lut, clipped = fit_devlut_3x405(
            rgb_pre_day,
            y_tgt_day,
            ycc_in_10b=ycc_in_day,
            ycc_tgt_10b=ycc_tgt_day,
        )

    flags = FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM | FLAG_ENABLE_DEVLUT
    recipe = ClkRecipe(
        name=look_name,
        flags=flags,
        devgma_y129=y129,
        devlmx_3x16x6=lmx3,
        devlut_3x405=lut,
    )

    notes: list[str] = []
    if base_dcp is None:
        if curve_mode != "display" and prof.has_identity_tone_curve():
            notes.append(
                "WARNING: DCP declares an explicit linear identity ProfileToneCurve (y=x) while standalone ACR3 "
                "display-curve inversion is active, which will darken display-referred sRGB inputs. Pass "
                "curve_mode='display' or supply a matching linear --base-dcp if a linear look delta is unintended."
            )
        elif curve_mode != "display":
            notes.append(
                "Standalone DCP normalized against Adobe ACR3 default display curve (dng_tone_curve_acr3_default) "
                "so ProfileToneCurve acts differentially on Sony A7M4 ST baseline without double-applying an S-curve."
            )
        if abs(prof.baseline_exposure_offset) > 1e-4:
            notes.append(
                f"DCP BaselineExposureOffset={prof.baseline_exposure_offset:+.2f} EV is applied in linear ProPhoto space."
            )
        if prof.forward_matrix1 is not None or prof.color_matrix1 is not None:
            notes.append(
                "Converted DCP standalone without a baseline camera profile; if this is a camera calibration DCP and you "
                "want pure look delta relative to Sony ST / Adobe Standard, provide a baseline DCP (Web: '基准相机配置', CLI: --base-dcp)."
            )
    day_code = prof.illuminant1 if day_idx == 1 else prof.illuminant2
    warm_code = prof.illuminant1 if warm_idx == 1 else prof.illuminant2
    if dual and day_idx == 1:
        notes.append(
            f"DCP illuminants were reversed (Illuminant1={prof.illuminant1} [{DNG_ILLUM_KELVIN.get(prof.illuminant1, '?')}K], "
            f"Illuminant2={prof.illuminant2} [{DNG_ILLUM_KELVIN.get(prof.illuminant2, '?')}K]); "
            "automatically mapped higher-K illuminant to daylight banks and lower-K illuminant to warm bank."
        )
    if dual and day_code not in _DNG_DAYLIGHT_ILLUMS:
        notes.append(
            f"DCP daylight calibration uses illuminant {day_code} ({DNG_ILLUM_KELVIN.get(day_code, '?')}K, non-D65/D55); "
            "neutral gray stays D50-adapted, with minor second-order metamerism possible versus D65 Sony ST."
        )

    report: dict[str, object] = {
        "source_type": "dcp",
        "profile_name": prof.profile_name,
        "camera_model": prof.camera_model,
        "base_dcp": base_dcp.profile_name if base_dcp else None,
        "dual_illuminant": dual,
        "illuminant1": f"{prof.illuminant1} ({DNG_ILLUM_KELVIN.get(prof.illuminant1, '?')}K)",
        "illuminant2": f"{prof.illuminant2} ({DNG_ILLUM_KELVIN.get(prof.illuminant2, '?')}K)",
        "day_illuminant": f"{day_code} ({DNG_ILLUM_KELVIN.get(day_code, '?')}K)",
        "warm_illuminant": f"{warm_code} ({DNG_ILLUM_KELVIN.get(warm_code, '?')}K)",
        "has_hue_sat_map": prof.hue_sat_dims is not None,
        "has_look_table": prof.look_table_dims is not None,
        "has_tone_curve": prof.tone_curve is not None,
        "notes": notes,
        "flags": hex(flags),
        "devlut_clipped_vertices": clipped,
        "metrics_daylight": _detailed_metrics(fn_day, recipe, illum=1, eval_grid=eval_grid),
    }
    if dual:
        report["metrics_warm"] = _detailed_metrics(fn_warm, recipe, illum=0, eval_grid=eval_grid)
    return recipe, report


def fit_xmp_to_clk(
    prof: XmpProfile,
    *,
    name: str | None = None,
    curve_mode: str = "auto",
    train_grid: int = 17,
    eval_grid: int = 21,
) -> tuple[ClkRecipe, dict[str, object]]:
    """Fit an Adobe Lightroom/ACR .xmp profile (Enhanced RGBTable or Preset) into a .clk v1 recipe."""
    if curve_mode not in _VALID_CURVE_MODES:
        raise ValueError(f"Unsupported curve_mode={curve_mode!r}; expected one of {_VALID_CURVE_MODES}")
    look_name = name or prof.name or "CustomXMP"
    pure_mono = (
        prof.convert_to_grayscale
        and prof.rgb_table is None
        and prof.split_shadow_sat <= 0.0
        and prof.split_highlight_sat <= 0.0
        and not any(k in prof.tone_curves for k in ("red", "green", "blue"))
    )
    eval_fn = lambda rgb: prof.evaluate_srgb(rgb, curve_mode=curve_mode)
    recipe, base_rep = fit_clk_recipe(
        eval_fn,
        name=look_name,
        input_space="srgb",
        train_grid=train_grid,
        eval_grid=eval_grid,
        use_devlut=not pure_mono,
        st_base=True,
    )
    if pure_mono:
        recipe.flags |= FLAG_MONOCHROME

    rgb_tbl_info = None
    if prof.rgb_table is not None:
        p_name = PRIMARIES_INFO.get(prof.rgb_table.primaries, (str(prof.rgb_table.primaries),))[0]
        g_name = GAMMA_NAMES.get(prof.rgb_table.gamma, str(prof.rgb_table.gamma))
        rgb_tbl_info = {
            "divisions": prof.rgb_table.divisions,
            "primaries": f"{prof.rgb_table.primaries} ({p_name})",
            "gamma": f"{prof.rgb_table.gamma} ({g_name})",
            "gamut_clip": prof.rgb_table.gamut_clip,
            "amount_range": [prof.rgb_table.min_amount, prof.rgb_table.max_amount],
        }

    notes: list[str] = []
    cp_low = prof.camera_profile.lower()
    use_acr3_inv = prof.rgb_table is not None and (
        (curve_mode == "raw_acr3") or (curve_mode == "auto" and prof.is_linear_base())
    )
    if use_acr3_inv:
        notes.append(
            f"XMP targets Linear-Base profile crs:CameraProfile='{prof.camera_profile}' (curve_mode={curve_mode}); "
            "automatically normalized against ACR3 default display curve in linear ProPhoto RGB so the LUT's "
            "embedded S-curve is not double-applied on Sony A7M4 ST baseline."
        )
        if prof.rgb_table is not None and (prof.rgb_table.primaries != 2 or prof.rgb_table.gamma != 2):
            notes.append(
                f"WARNING: Linear-Base ACR3 normalization triggered on non-ProPhoto/non-Gamma1.8 RGBTable "
                f"(primaries={prof.rgb_table.primaries}, gamma={prof.rgb_table.gamma}); pass curve_mode='display' "
                "if this LUT expects display-referred input."
            )
    elif cp_low and ("adobe" in cp_low or (cp_low not in ("st", "camera st", "sony st") and "standard" in cp_low)):
        notes.append(
            f"XMP targets crs:CameraProfile='{prof.camera_profile}'. Direct conversion fits the LUT accurately "
            "onto Sony A7M4 ST baseline; any residual vs Lightroom RAW reflects the Sony ST vs Adobe Standard base delta."
        )

    report: dict[str, object] = {
        "source_type": "xmp_enhanced" if prof.rgb_table is not None else "xmp_preset",
        "profile_name": prof.name,
        "camera_profile": prof.camera_profile,
        "camera_model_restriction": prof.camera_model_restriction,
        "rgb_table": rgb_tbl_info,
        "tone_curves": sorted(prof.tone_curves.keys()),
        "convert_to_grayscale": prof.convert_to_grayscale,
        "warnings": prof.warnings,
        "notes": notes,
        "flags": hex(recipe.flags),
        "devlut_clipped_vertices": base_rep["devlut_clipped_vertices"],
        "metrics": _detailed_metrics(eval_fn, recipe, illum=1, eval_grid=eval_grid),
    }
    return recipe, report


def load_and_fit_profile(
    input_path: str | Path,
    *,
    name: str | None = None,
    base_dcp_path: str | Path | None = None,
    curve_mode: str = "auto",
    train_grid: int = 17,
    eval_grid: int = 21,
) -> tuple[ClkRecipe, dict[str, object]]:
    """Auto-detect .dcp / dcpTool .xml / Adobe .xmp and fit to a 2,560 B .clk v1 recipe."""
    p = Path(input_path)
    ext = p.suffix.lower()
    base_dcp = None
    if base_dcp_path is not None:
        bp = Path(base_dcp_path)
        base_dcp = load_dcptool_xml(bp) if bp.suffix.lower() == ".xml" else load_dcp(bp)

    if ext == ".dcp":
        return fit_dcp_to_clk(load_dcp(p), name=name, base_dcp=base_dcp, curve_mode=curve_mode, train_grid=train_grid, eval_grid=eval_grid)
    if ext == ".xmp":
        return fit_xmp_to_clk(load_xmp(p), name=name, curve_mode=curve_mode, train_grid=train_grid, eval_grid=eval_grid)
    if ext == ".xml":
        # Auto-detect <dcpData> (dcpTool XML) vs <x:xmpmeta> (XMP saved as .xml)
        root_tag = ET.parse(p).getroot().tag
        if root_tag == "dcpData":
            return fit_dcp_to_clk(load_dcptool_xml(p), name=name, base_dcp=base_dcp, curve_mode=curve_mode, train_grid=train_grid, eval_grid=eval_grid)
        if root_tag.endswith("xmpmeta") or root_tag.endswith("RDF"):
            return fit_xmp_to_clk(load_xmp(p), name=name, curve_mode=curve_mode, train_grid=train_grid, eval_grid=eval_grid)
        raise ValueError(f"Unsupported XML root element <{root_tag}> in {p} (expected <dcpData> or <x:xmpmeta>)")
    raise ValueError(f"Unsupported profile extension {ext!r} (expected .dcp, .xml, or .xmp)")


# ---------------------------------------------------------------------------
# Reverse Export: .clk -> .xmp (Enhanced Profile), .dcp, dcpTool .xml, .cube
# ---------------------------------------------------------------------------

# Verified Sony ILCE-7M4 daylight ColorMatrix (XYZ_D50 -> Camera) from tools/raw_rec/host/decode_sraw.py
_DEFAULT_ILCE7M4_CM_D65 = np.array([
    [1.7382, -0.4917, -0.1473],
    [-0.4268, 1.1687, 0.2176],
    [-0.0971, 0.2286, 0.7932],
], dtype=np.float64)


def _clk_export_warnings(recipe: ClkRecipe) -> list[str]:
    notes: list[str] = []
    if recipe.flags & FLAG_HAS_SLIDERS:
        active_spatial = [
            SLIDER_NAMES[i] for i in (5, 6, 7) if (recipe.slider_mask & (1 << i))
        ]
        if active_spatial:
            notes.append(
                f"Spatial .clk sliders ({', '.join(active_spatial)}) cannot be baked into a point-wise LUT/DCP."
            )
    return notes


def _eval_calibration_metrics(
    ref_fn: Callable[[np.ndarray], np.ndarray],
    test_fn: Callable[[np.ndarray], np.ndarray],
    eval_grid: int = 21,
) -> dict[str, float]:
    """Compare exported profile/LUT against reference CamDev .clk simulation on 21^3 + neutral + skin."""
    grid = build_training_grid(eval_grid, extra_gray=65)
    y_ref = np.clip(ref_fn(grid), 0.0, 1.0)
    y_tst = np.clip(test_fn(grid), 0.0, 1.0)
    de = delta_e_2000(y_ref, y_tst)
    rmse = float(np.sqrt(np.mean((255.0 * (y_ref - y_tst)) ** 2)))

    neutral, skin = _skin_and_neutral_probes()
    de_skin = delta_e_2000(np.clip(ref_fn(skin), 0.0, 1.0), np.clip(test_fn(skin), 0.0, 1.0))
    de_neu = delta_e_2000(np.clip(ref_fn(neutral), 0.0, 1.0), np.clip(test_fn(neutral), 0.0, 1.0))
    neu_mean = round(float(np.mean(de_neu)), 4)
    neu_max = round(float(np.max(de_neu)), 4)
    skin_mean = round(float(np.mean(de_skin)), 4)
    skin_max = round(float(np.max(de_skin)), 4)
    return {
        "de2000_mean": round(float(np.mean(de)), 4),
        "de2000_median": round(float(np.median(de)), 4),
        "de2000_p95": round(float(np.percentile(de, 95)), 4),
        "de2000_max": round(float(np.max(de)), 4),
        "neutral_gray_de2000_mean": neu_mean,
        "neutral_gray_de2000_max": neu_max,
        "skin_tone_de2000_mean": skin_mean,
        "skin_tone_de2000_max": skin_max,
        "neutral_de2000_mean": neu_mean,
        "neutral_de2000_max": neu_max,
        "skin_de2000_mean": skin_mean,
        "skin_de2000_max": skin_max,
        "rgb8_rmse": round(rmse, 4),
    }


def _project_prophoto_to_srgb_boundary(p_pro: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Project out-of-sRGB-gamut ProPhoto linear colors onto the nearest point in the sRGB cube.

    Clamping linear sRGB directly to [0, 1]^3 maps wide-gamut ProPhoto primaries (e.g. ProPhoto
    blue [-0.025, -0.052, 0.787]) directly onto the corresponding pure sRGB boundary ([0, 0, 0.787])
    without injecting spurious neutral-gray luminance into monochrome or deep-hue lookups.
    """
    orig_shape = p_pro.shape
    flat = np.maximum(np.asarray(p_pro, dtype=np.float64).reshape(-1, 3), 0.0)
    s_proj = np.clip(flat @ M_PROPHOTO_TO_SRGB.T, 0.0, 1.0)
    p_proj = np.maximum(s_proj @ M_SRGB_TO_PROPHOTO.T, 0.0)
    return s_proj.reshape(orig_shape), p_proj.reshape(orig_shape)


def _solve_hsv_table_from_prophoto_map(
    pro_map_fn: Callable[[np.ndarray], np.ndarray],
    dims: tuple[int, int, int],
    *,
    encoding: int = 1,
    monochrome: bool = False,
) -> np.ndarray:
    """Solve an exact DNG 1.4 3D HSV table (LookTable / HueSatMap) for a ProPhoto linear transform.

    Evaluates pro_map_fn at every (v, h, s) grid node with smooth sRGB-gamut boundary projection
    for wide-gamut ProPhoto nodes, and enforces C^0 continuity along the s=0 neutral axis and v=0.
    """
    h_divs, s_divs, v_divs = dims
    h_vals = np.arange(h_divs, dtype=np.float64) * (6.0 / h_divs)
    s_vals = np.linspace(0.0, 1.0, s_divs, dtype=np.float64) if s_divs > 1 else np.array([0.5])
    if v_divs > 1:
        v_enc = np.linspace(0.0, 1.0, v_divs, dtype=np.float64)
        v_vals = srgb_to_linear(v_enc) if encoding == 1 else v_enc
    else:
        v_vals = np.array([0.5], dtype=np.float64)

    vv, hh, ss = np.meshgrid(v_vals, h_vals, s_vals, indexing="ij")
    p_nodes = hsv_to_rgb_dng(hh, ss, vv)

    # Smooth gamut-boundary evaluation prevents clipping kinks for wide-gamut ProPhoto nodes
    _s_proj, p_eval = _project_prophoto_to_srgb_boundary(p_nodes)
    p_out = np.maximum(pro_map_fn(p_eval), 0.0)

    h_in, s_in, v_in = rgb_to_hsv_dng(p_eval)
    h_out, s_out, v_out = rgb_to_hsv_dng(p_out)

    # Exact wrapped hue delta in degrees [-180, +180], sat_scale, val_scale
    dh_deg = (((h_out - h_in + 3.0) % 6.0) - 3.0) * 60.0
    sat_scale = np.where(s_in > 1e-3, np.clip(s_out / np.maximum(s_in, 1e-3), 0.0, 2.5), 1.0)
    if encoding == 1:
        v_in_enc = _dng_srgb_encode_v(v_in)
        v_out_enc = _dng_srgb_encode_v(v_out)
        val_scale = np.where(v_in_enc > 1e-3, np.clip(v_out_enc / np.maximum(v_in_enc, 1e-3), 0.0005, 4.0), 1.0)
    else:
        val_scale = np.where(v_in > 1e-3, np.clip(v_out / np.maximum(v_in, 1e-3), 0.0005, 4.0), 1.0)

    if monochrome:
        dh_deg = np.zeros_like(dh_deg)
        sat_scale = np.zeros_like(sat_scale)

    tbl = np.stack([dh_deg, sat_scale, val_scale], axis=-1).astype(np.float64)

    # Neutral axis s=0 continuity: DNG multiplies s*sat_scale (0*k=0), so copying s=1's
    # hue/sat factors avoids an artificial saturation dip for near-neutral colors.
    if s_divs > 1:
        tbl[:, :, 0, 0] = tbl[:, :, 1, 0]
        tbl[:, :, 0, 1] = tbl[:, :, 1, 1]
    # Black v=0 continuity
    if v_divs > 1:
        tbl[0, :, :, :] = tbl[1, :, :, :]

    return tbl.astype(np.float32)


def clk_to_dcp_profile(
    recipe: ClkRecipe,
    *,
    base_dcp: DcpProfile | None = None,
    camera_model: str = "Sony ILCE-7M4",
    look_dims: tuple[int, int, int] = (36, 16, 24),
    hue_sat_dims: tuple[int, int, int] = (36, 16, 8),
    tone_knots: int = 65,
    eval_grid: int = 21,
) -> tuple[DcpProfile, dict[str, object]]:
    """Convert an ILCE-7M4 .clk recipe into a calibrated DNG 1.4 DcpProfile (.dcp / dcpTool .xml).

    Mathematical pipeline decomposition:
      1. Neutral 1D ProfileToneCurve (65 monotone knots in sRGB-encoded ProPhoto) extracted from
         the daylight .clk neutral gray response (preserving exact DNG black/white & gamma).
      2. 3D ProfileLookTable (36x16x16 ProPhoto HSV, encoding=1 sRGB-V) analytically solved via
         exact ToneCurve^-1(T_clk(p)) with smooth sRGB-boundary extrapolation for wide-gamut nodes.
      3. Dual-illuminant ProfileHueSatMap1 (warm StdA) solved via exact LookTable^-1(ToneCurve^-1(T_warm))
         whenever FLAG_LMX_3ILLUM carries distinct warm vs daylight DevLmx banks.
    """
    # Detect genuine dual-illuminant look by comparing RELATIVE DevLmx vs Sony ST across warm/daylight
    if (recipe.flags & FLAG_LMX_3ILLUM) and (recipe.flags & FLAG_ENABLE_DEVLMX):
        rel_warm = relative_devlmx_16x6(recipe.devlmx_3x16x6[0], DEVLMX_ST_STILL_3X16X6[0])
        rel_day = relative_devlmx_16x6(recipe.devlmx_3x16x6[1], DEVLMX_ST_STILL_3X16X6[1])
        is_dual = bool(np.max(np.abs(rel_warm - rel_day)) > 3.0)
    else:
        is_dual = False
    day_illum = default_daylight_illum(recipe.flags)
    is_mono = bool(recipe.flags & FLAG_MONOCHROME)
    # Check whether simulated output is truly achromatic or toned-monochrome (e.g. sepia B&W)
    # using equal-luma saturated probes so wide-gamut ProPhoto extrapolation never leaks input chroma.
    _probe_rgb = np.array([[0.85, 0.29, 0.29], [0.22, 0.56, 0.22], [0.35, 0.35, 0.95]], dtype=np.float64)
    _probe_out = simulate_clk_on_st_srgb(_probe_rgb, recipe, illum=day_illum)
    force_zero_sat = is_mono and float(np.max(np.max(_probe_out, axis=-1) - np.min(_probe_out, axis=-1))) < 0.01
    _probe_sum = np.maximum(np.sum(_probe_out, axis=-1, keepdims=True), 1e-6)
    _probe_rg = _probe_out[:, :2] / _probe_sum
    _chroma_spread = float(np.max(np.linalg.norm(_probe_rg - _probe_rg.mean(axis=0, keepdims=True), axis=-1)))
    is_toned_mono = is_mono or (_chroma_spread < 0.025)

    def _extrapolate_clk_prophoto(p_base: np.ndarray, p_base_clipped: np.ndarray, p_clk_out: np.ndarray) -> np.ndarray:
        """Extrapolate out-of-sRGB-gamut ProPhoto deltas via luminance gain + local chroma retention."""
        delta = p_base - p_base_clipped
        y_bc = (p_base_clipped @ _PROPHOTO_LUMA_WEIGHTS)[..., None]
        y_out = (p_clk_out @ _PROPHOTO_LUMA_WEIGHTS)[..., None]
        d_y = (delta @ _PROPHOTO_LUMA_WEIGHTS)[..., None]
        if force_zero_sat or is_toned_mono:
            # Preserve exact neutral/sepia chromaticity while scaling luminance smoothly for wide-gamut highlights
            luma_scale = np.clip(1.0 + d_y / np.maximum(y_bc, 1e-4), 0.0, 2.0)
            return np.maximum(p_clk_out * luma_scale, 0.0)
        d_c = delta - d_y
        g_y = np.clip(y_out / np.maximum(y_bc, 1e-4), 0.0, 2.0)
        c_bc = np.linalg.norm(p_base_clipped - y_bc, axis=-1, keepdims=True)
        c_out = np.linalg.norm(p_clk_out - y_out, axis=-1, keepdims=True)
        k_c = np.clip(c_out / np.maximum(c_bc, 1e-4), 0.0, 1.0)
        return np.maximum(p_clk_out + g_y * d_y + k_c * d_c, 0.0)

    def _clk_prophoto_from_srgb_base(p_pro: np.ndarray, clk_illum: int, base_illum_idx: int) -> np.ndarray:
        if base_dcp is not None:
            p_base = base_dcp.eval_prophoto_look(p_pro, illum_idx=base_illum_idx)
        else:
            p_base = apply_dng_tone_curve(p_pro, ACR3_DEFAULT_TONE_CURVE)
        s_lin_in = np.clip(p_base @ M_PROPHOTO_TO_SRGB.T, 0.0, 1.0)
        p_base_clipped = np.maximum(s_lin_in @ M_SRGB_TO_PROPHOTO.T, 0.0)
        s_in = linear_to_srgb(s_lin_in)
        s_out = simulate_clk_on_st_srgb(s_in, recipe, illum=clk_illum)
        p_clk_out = np.maximum(srgb_to_linear(s_out) @ M_SRGB_TO_PROPHOTO.T, 0.0)
        return _extrapolate_clk_prophoto(p_base, p_base_clipped, p_clk_out)

    # 1. Extract strictly monotone linear-domain 1D ProfileToneCurve (Tag 50940) from neutral gray ramp
    # Keep sRGB-spaced input knots for high shadow precision while storing linear ProPhoto (x, y) pairs.
    g_enc = np.linspace(0.0, 1.0, tone_knots, dtype=np.float64)
    g_lin = srgb_to_linear(g_enc)
    p_gray_in = np.repeat(g_lin[:, None], 3, axis=-1)
    p_gray_out = _clk_prophoto_from_srgb_base(p_gray_in, clk_illum=day_illum, base_illum_idx=2)
    # Neutral luminance in ProPhoto linear (Y_ProPhoto = 0.28804*R + 0.71187*G + 0.00009*B)
    y_gray_lin = np.clip(p_gray_out @ _PROPHOTO_LUMA_WEIGHTS, 0.0, 1.0)
    y_gray_lin = np.maximum.accumulate(y_gray_lin)
    # Ensure slight strict monotonicity for well-conditioned PCHIP & inverse lookup
    for i in range(1, y_gray_lin.size):
        if y_gray_lin[i] <= y_gray_lin[i - 1]:
            y_gray_lin[i] = min(1.0, y_gray_lin[i - 1] + 1e-6)
    tone_curve = np.stack([g_lin, y_gray_lin], axis=-1).astype(np.float32)

    # 2. Solve daylight 3D ProfileLookTable in pre-ToneCurve ProPhoto space
    base_exp = base_dcp.baseline_exposure_offset if base_dcp is not None else 0.0

    def _daylight_pre_tc(p_after_hs_exp: np.ndarray) -> np.ndarray:
        if base_dcp is not None:
            p_b = p_after_hs_exp
            if base_dcp.look_table_dims is not None and base_dcp.look_table_data is not None:
                p_b = apply_dng_hsv_table(p_b, base_dcp.look_table_dims, base_dcp.look_table_data, encoding=base_dcp.look_table_encoding)
            p_b = apply_dng_tone_curve(p_b, base_dcp.effective_tone_curve())
        else:
            p_b = apply_dng_tone_curve(p_after_hs_exp, ACR3_DEFAULT_TONE_CURVE)
        s_lin_in = np.clip(p_b @ M_PROPHOTO_TO_SRGB.T, 0.0, 1.0)
        p_b_clipped = np.maximum(s_lin_in @ M_SRGB_TO_PROPHOTO.T, 0.0)
        s_in = linear_to_srgb(s_lin_in)
        s_out = simulate_clk_on_st_srgb(s_in, recipe, illum=day_illum)
        p_clk_out = np.maximum(srgb_to_linear(s_out) @ M_SRGB_TO_PROPHOTO.T, 0.0)
        p_tgt = _extrapolate_clk_prophoto(p_b, p_b_clipped, p_clk_out)
        return invert_dng_tone_curve(p_tgt, tone_curve)

    look_data = _solve_hsv_table_from_prophoto_map(
        _daylight_pre_tc,
        look_dims,
        encoding=1,
        monochrome=force_zero_sat,
    )

    # 3. Dual-illuminant HueSatMap1/2: preserve base_dcp HueSatMap or solve warm differential
    hs_dims: tuple[int, int, int] | None = None
    hs_data1: np.ndarray | None = None
    hs_data2: np.ndarray | None = None
    hs_enc = 0

    if is_dual and not force_zero_sat:
        hs_dims = hue_sat_dims
        hs_enc = 1
        # Daylight HueSatMap2: preserve base_dcp.hue_sat_data2 (resampled if needed) or exact identity
        if base_dcp is not None and base_dcp.hue_sat_dims is not None and base_dcp.hue_sat_data2 is not None:
            hs_data2 = _solve_hsv_table_from_prophoto_map(
                lambda p: apply_dng_hsv_table(p, base_dcp.hue_sat_dims, base_dcp.hue_sat_data2, encoding=base_dcp.hue_sat_encoding),
                hs_dims,
                encoding=hs_enc,
                monochrome=False,
            )
        else:
            hd, sd, vd = hs_dims
            id_tbl = np.zeros((vd, hd, sd, 3), dtype=np.float32)
            id_tbl[..., 1] = 1.0
            id_tbl[..., 2] = 1.0
            hs_data2 = id_tbl

        # Warm HueSatMap1: exact inverse LookTable^-1(ToneCurve^-1(T_warm(p))) * 2^(-base_exp)
        def _warm_pre_look(p_in: np.ndarray) -> np.ndarray:
            p_tgt_warm = _clk_prophoto_from_srgb_base(p_in, clk_illum=0, base_illum_idx=1)
            p_pre_tc = invert_dng_tone_curve(p_tgt_warm, tone_curve)
            p_pre_lt = invert_dng_hsv_table(p_pre_tc, look_dims, look_data, encoding=1, iters=10)
            if abs(base_exp) > 1e-6:
                p_pre_lt = p_pre_lt * (2.0 ** (-base_exp))
            return np.maximum(p_pre_lt, 0.0)

        hs_data1 = _solve_hsv_table_from_prophoto_map(
            _warm_pre_look,
            hs_dims,
            encoding=hs_enc,
            monochrome=False,
        )
    elif base_dcp is not None and base_dcp.hue_sat_dims is not None:
        hs_dims = base_dcp.hue_sat_dims
        hs_data1 = base_dcp.hue_sat_data1.copy() if base_dcp.hue_sat_data1 is not None else None
        hs_data2 = base_dcp.hue_sat_data2.copy() if base_dcp.hue_sat_data2 is not None else None
        hs_enc = base_dcp.hue_sat_encoding

    # Camera matrices: inherit from base_dcp or populate verified Sony ILCE-7M4 default ColorMatrix
    if base_dcp is not None:
        cam_model = base_dcp.camera_model or camera_model
        illum1, illum2 = base_dcp.illuminant1, base_dcp.illuminant2
        cm1 = base_dcp.color_matrix1.copy() if base_dcp.color_matrix1 is not None else None
        cm2 = base_dcp.color_matrix2.copy() if base_dcp.color_matrix2 is not None else None
        fm1 = base_dcp.forward_matrix1.copy() if base_dcp.forward_matrix1 is not None else None
        fm2 = base_dcp.forward_matrix2.copy() if base_dcp.forward_matrix2 is not None else None
        black_render = base_dcp.default_black_render
    else:
        cam_model = camera_model
        illum1, illum2 = 17, 21
        cm1 = _DEFAULT_ILCE7M4_CM_D65.copy()
        cm2 = _DEFAULT_ILCE7M4_CM_D65.copy()
        fm1, fm2 = None, None
        black_render = 0

    prof = DcpProfile(
        profile_name=recipe.name or "CustomCLK",
        camera_model=cam_model,
        illuminant1=illum1,
        illuminant2=illum2,
        color_matrix1=cm1,
        color_matrix2=cm2,
        forward_matrix1=fm1,
        forward_matrix2=fm2,
        hue_sat_dims=hs_dims,
        hue_sat_data1=hs_data1,
        hue_sat_data2=hs_data2,
        hue_sat_encoding=hs_enc,
        look_table_dims=look_dims,
        look_table_data=look_data,
        look_table_encoding=1,
        tone_curve=tone_curve,
        baseline_exposure_offset=base_exp,
        default_black_render=black_render,
    )

    notes = _clk_export_warnings(recipe)
    if base_dcp is None:
        notes.append(
            f"Exported DCP without a baseline DCP uses the default Sony ILCE-7M4 D65 ColorMatrix for both StdA "
            f"and D65 illuminants (CameraModel='{cam_model}'). For exact tungsten calibration or other camera bodies, "
            "provide a matching baseline DCP."
        )
    # Detect neutral split-toning (cannot be represented by DNG 1.4 multiplicative HSV tables)
    neu_srgb = np.repeat(np.linspace(0.05, 0.95, 19, dtype=np.float64)[:, None], 3, axis=-1)
    neu_out = simulate_clk_on_st_srgb(neu_srgb, recipe, illum=day_illum)
    max_neu_chroma = float(np.max(np.max(neu_out, axis=-1) - np.min(neu_out, axis=-1)))
    if max_neu_chroma > 0.015:
        notes.append(
            f"Recipe tints neutral gray (max RGB channel spread={max_neu_chroma:.3f}); DNG 1.4 "
            "multiplicative HSV LookTable preserves exact S=0 neutrality. For exact neutral split-toning, "
            "prefer exporting Enhanced .xmp or .cube 3D LUT."
        )

    report: dict[str, object] = {
        "target_format": "dcp",
        "recipe_name": recipe.name,
        "camera_model": cam_model,
        "base_dcp": base_dcp.profile_name if base_dcp is not None else None,
        "dual_illuminant": is_dual,
        "look_table_dims": list(look_dims),
        "hue_sat_dims": list(hs_dims) if hs_dims is not None else None,
        "tone_curve_knots": int(tone_curve.shape[0]),
        "warnings": notes,
        "metrics_daylight": _eval_calibration_metrics(
            lambda x: simulate_clk_on_st_srgb(x, recipe, illum=day_illum),
            lambda x: prof.eval_srgb(x, illum_idx=2, base_dcp=base_dcp),
            eval_grid=eval_grid,
        ),
    }
    if is_dual:
        report["metrics_warm"] = _eval_calibration_metrics(
            lambda x: simulate_clk_on_st_srgb(x, recipe, illum=0),
            lambda x: prof.eval_srgb(x, illum_idx=1, base_dcp=base_dcp),
            eval_grid=eval_grid,
        )
    return prof, report


def export_clk_to_dcp(
    recipe: ClkRecipe,
    out_path: str | Path,
    *,
    base_dcp: DcpProfile | None = None,
    camera_model: str = "Sony ILCE-7M4",
    look_dims: tuple[int, int, int] = (36, 16, 24),
    hue_sat_dims: tuple[int, int, int] = (36, 16, 8),
    eval_grid: int = 21,
) -> tuple[Path, dict[str, object]]:
    """Export a .clk recipe to binary Adobe .dcp and verify by reloading via load_dcp()."""
    prof, report = clk_to_dcp_profile(
        recipe,
        base_dcp=base_dcp,
        camera_model=camera_model,
        look_dims=look_dims,
        hue_sat_dims=hue_sat_dims,
        eval_grid=eval_grid,
    )
    saved = save_dcp(prof, out_path)
    # Reload binary .dcp to guarantee on-disk calibration metrics reflect exact TIFF/float32 serialization
    reloaded = load_dcp(saved)
    day_illum = default_daylight_illum(recipe.flags)
    report["saved_path"] = str(saved)
    report["saved_bytes"] = saved.stat().st_size
    report["metrics_daylight"] = _eval_calibration_metrics(
        lambda x: simulate_clk_on_st_srgb(x, recipe, illum=day_illum),
        lambda x: reloaded.eval_srgb(x, illum_idx=2, base_dcp=base_dcp),
        eval_grid=eval_grid,
    )
    if report["dual_illuminant"]:
        report["metrics_warm"] = _eval_calibration_metrics(
            lambda x: simulate_clk_on_st_srgb(x, recipe, illum=0),
            lambda x: reloaded.eval_srgb(x, illum_idx=1, base_dcp=base_dcp),
            eval_grid=eval_grid,
        )
    return saved, report


def export_clk_to_xml(
    recipe: ClkRecipe,
    out_path: str | Path,
    *,
    base_dcp: DcpProfile | None = None,
    camera_model: str = "Sony ILCE-7M4",
    look_dims: tuple[int, int, int] = (36, 16, 24),
    hue_sat_dims: tuple[int, int, int] = (36, 16, 8),
    eval_grid: int = 21,
) -> tuple[Path, dict[str, object]]:
    """Export a .clk recipe to dcpTool <dcpData> .xml and verify by reloading via load_dcptool_xml()."""
    prof, report = clk_to_dcp_profile(
        recipe,
        base_dcp=base_dcp,
        camera_model=camera_model,
        look_dims=look_dims,
        hue_sat_dims=hue_sat_dims,
        eval_grid=eval_grid,
    )
    saved = export_dcptool_xml(prof, out_path)
    reloaded = load_dcptool_xml(saved)
    day_illum = default_daylight_illum(recipe.flags)
    report["target_format"] = "xml"
    report["saved_path"] = str(saved)
    report["saved_bytes"] = saved.stat().st_size
    report["metrics_daylight"] = _eval_calibration_metrics(
        lambda x: simulate_clk_on_st_srgb(x, recipe, illum=day_illum),
        lambda x: reloaded.eval_srgb(x, illum_idx=2, base_dcp=base_dcp),
        eval_grid=eval_grid,
    )
    if report["dual_illuminant"]:
        report["metrics_warm"] = _eval_calibration_metrics(
            lambda x: simulate_clk_on_st_srgb(x, recipe, illum=0),
            lambda x: reloaded.eval_srgb(x, illum_idx=1, base_dcp=base_dcp),
            eval_grid=eval_grid,
        )
    return saved, report


def export_clk_to_xmp(
    recipe: ClkRecipe,
    out_path: str | Path,
    *,
    divisions: int = 33,
    illum: int | None = None,
    camera_model: str = "Sony ILCE-7M4",
    camera_profile: str = "Camera ST",
    group: str = "A7M4 Creative Look+",
    primaries: int = 0,
    gamma: int = 1,
    min_amount: float = 0.0,
    max_amount: float = 2.0,
    eval_grid: int = 21,
) -> tuple[Path, dict[str, object]]:
    """Export a .clk recipe to an Adobe Lightroom / ACR Enhanced Camera Profile (.xmp).

    Samples simulate_clk_on_st_srgb() on an N^3 uniform grid in (primaries, gamma) space,
    packs a 16-bit delta-encoded DNG 1.6 dng_rgb_table with MD5 table key and XML-safe
    Adobe Base85+zlib compression, and verifies by reloading via load_xmp().
    """
    if not (2 <= divisions <= 65):
        raise ValueError(f"divisions must be in 2..65, got {divisions}")
    use_illum = illum if illum is not None else default_daylight_illum(recipe.flags)

    m_to, m_from = _srgb_to_space_matrix(primaries)
    axis = np.linspace(0.0, 1.0, divisions, dtype=np.float64)
    rr, gg, bb = np.meshgrid(axis, axis, axis, indexing="ij")
    sp_in_enc = np.stack([rr, gg, bb], axis=-1)

    # Convert working-space encoded node -> sRGB -> CamDev .clk -> working-space encoded output
    if primaries == 0 and gamma == 1:
        y_enc = np.clip(simulate_clk_on_st_srgb(sp_in_enc, recipe, illum=use_illum), 0.0, 1.0)
    else:
        sp_in_lin = _decode_gamma(sp_in_enc, gamma)
        srgb_in = linear_to_srgb(np.clip(sp_in_lin @ m_from.T, 0.0, 1.0))
        srgb_out = np.clip(simulate_clk_on_st_srgb(srgb_in, recipe, illum=use_illum), 0.0, 1.0)
        sp_out_lin = np.clip(srgb_to_linear(srgb_out) @ m_to.T, 0.0, 1.0)
        y_enc = _encode_gamma(sp_out_lin, gamma)

    # Exact DNG 1.6 16-bit modulo-65536 delta encoding: delta = (out_u16 - base_u16) & 0xFFFF
    base_axis_u16 = np.round(np.linspace(0, 65535, divisions)).astype(np.int32)
    br, bg, b_b = np.meshgrid(base_axis_u16, base_axis_u16, base_axis_u16, indexing="ij")
    base_u16 = np.stack([br, bg, b_b], axis=-1)
    out_u16 = np.clip(np.round(y_enc * 65535.0), 0, 65535).astype(np.int32)
    deltas_u16 = ((out_u16 - base_u16) & 0xFFFF).astype("<u2")

    raw_tbl = (
        struct.pack("<4I", 1, 1, 3, divisions)
        + deltas_u16.tobytes()
        + struct.pack("<3I2d", primaries, gamma, 0, float(min_amount), float(max_amount))
    )
    tid = hashlib.md5(raw_tbl).hexdigest().upper()
    blob_b85 = encode_adobe_base85_zlib(raw_tbl)

    # Deterministic UUID derived from recipe name + table MD5
    prof_uuid = uuid.uuid5(uuid.NAMESPACE_OID, f"a7m4-clk:{recipe.name}:{tid}").hex.upper()
    prof_name = recipe.name or Path(out_path).stem

    # Pure monochrome detection (tinted sepia/split-tone B&W keeps ConvertToGrayscale=False so tint stays intact)
    pure_mono = bool(recipe.flags & FLAG_MONOCHROME) and float(
        np.max(np.max(y_enc, axis=-1) - np.min(y_enc, axis=-1))
    ) < 0.005

    xmp_ns = "adobe:ns:meta/"
    rdf_ns = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
    crs_ns = "http://ns.adobe.com/camera-raw-settings/1.0/"
    xml_lang = "{http://www.w3.org/XML/1998/namespace}lang"
    ET.register_namespace("x", xmp_ns)
    ET.register_namespace("rdf", rdf_ns)
    ET.register_namespace("crs", crs_ns)

    xmpmeta = ET.Element(f"{{{xmp_ns}}}xmpmeta")
    rdf = ET.SubElement(xmpmeta, f"{{{rdf_ns}}}RDF")
    desc_attrs = {
        f"{{{rdf_ns}}}about": "",
        f"{{{crs_ns}}}PresetType": "Look",
        f"{{{crs_ns}}}Cluster": "",
        f"{{{crs_ns}}}UUID": prof_uuid,
        f"{{{crs_ns}}}SupportsAmount": "True",
        f"{{{crs_ns}}}SupportsColor": "True",
        f"{{{crs_ns}}}SupportsMonochrome": "True",
        f"{{{crs_ns}}}SupportsHighDynamicRange": "True",
        f"{{{crs_ns}}}SupportsNormalDynamicRange": "True",
        f"{{{crs_ns}}}SupportsSceneReferred": "True",
        f"{{{crs_ns}}}SupportsOutputReferred": "True",
        f"{{{crs_ns}}}RequiresRGBTables": "False",
        f"{{{crs_ns}}}CameraModelRestriction": camera_model,
        f"{{{crs_ns}}}CameraProfile": camera_profile,
        f"{{{crs_ns}}}ConvertToGrayscale": "True" if pure_mono else "False",
        f"{{{crs_ns}}}RGBTable": tid,
        f"{{{crs_ns}}}Table_{tid}": blob_b85,
        f"{{{crs_ns}}}RGBTableAmount": "1.0",
        f"{{{crs_ns}}}Version": "15.0",
        f"{{{crs_ns}}}ProcessVersion": "11.0",
    }
    desc = ET.SubElement(rdf, f"{{{rdf_ns}}}Description", desc_attrs)

    name_el = ET.SubElement(desc, f"{{{crs_ns}}}Name")
    name_alt = ET.SubElement(name_el, f"{{{rdf_ns}}}Alt")
    ET.SubElement(name_alt, f"{{{rdf_ns}}}li", {xml_lang: "x-default"}).text = prof_name

    grp_el = ET.SubElement(desc, f"{{{crs_ns}}}Group")
    grp_alt = ET.SubElement(grp_el, f"{{{rdf_ns}}}Alt")
    ET.SubElement(grp_alt, f"{{{rdf_ns}}}li", {xml_lang: "x-default"}).text = group

    ET.indent(xmpmeta, space="  ")
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(xmpmeta).write(p, encoding="utf-8", xml_declaration=False)

    reloaded = load_xmp(p)
    metrics = _eval_calibration_metrics(
        lambda x: simulate_clk_on_st_srgb(x, recipe, illum=use_illum),
        reloaded.evaluate_srgb,
        eval_grid=eval_grid,
    )
    report: dict[str, object] = {
        "target_format": "xmp",
        "recipe_name": recipe.name,
        "saved_path": str(p),
        "saved_bytes": p.stat().st_size,
        "table_md5": tid,
        "divisions": divisions,
        "primaries": f"{primaries} ({PRIMARIES_INFO[primaries][0]})",
        "gamma": f"{gamma} ({GAMMA_NAMES[gamma]})",
        "illum": use_illum,
        "camera_model": camera_model,
        "camera_profile": camera_profile,
        "convert_to_grayscale": pure_mono,
        "warnings": _clk_export_warnings(recipe),
        "metrics": metrics,
    }
    return p, report


def export_clk_to_cube(
    recipe: ClkRecipe,
    out_path: str | Path,
    *,
    size: int = 33,
    illum: int | None = None,
    eval_grid: int = 21,
) -> tuple[Path, dict[str, object]]:
    """Export a .clk recipe to a standard Adobe .cube 1.0 3D LUT (R-fastest order)."""
    from tools.clk.clk_fit import load_cube_3d

    if not (2 <= size <= 65):
        raise ValueError(f"LUT size must be in 2..65, got {size}")
    use_illum = illum if illum is not None else default_daylight_illum(recipe.flags)

    axis = np.linspace(0.0, 1.0, size, dtype=np.float64)
    # Adobe .cube 3D LUT order: R varies fastest, then G, then B (outer loop B, mid G, inner R)
    bb, gg, rr = np.meshgrid(axis, axis, axis, indexing="ij")
    pts = np.stack([rr, gg, bb], axis=-1).reshape(-1, 3)
    out = np.clip(simulate_clk_on_st_srgb(pts, recipe, illum=use_illum), 0.0, 1.0)

    title = (recipe.name or Path(out_path).stem).replace('"', "'")
    lines = [
        f'TITLE "{title}"',
        f"LUT_3D_SIZE {size}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
    ]
    lines.extend(f"{r:.6f} {g:.6f} {b:.6f}" for r, g, b in out)

    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    reloaded = load_cube_3d(p)
    metrics = _eval_calibration_metrics(
        lambda x: simulate_clk_on_st_srgb(x, recipe, illum=use_illum),
        reloaded.evaluate,
        eval_grid=eval_grid,
    )
    report: dict[str, object] = {
        "target_format": "cube",
        "recipe_name": recipe.name,
        "saved_path": str(p),
        "saved_bytes": p.stat().st_size,
        "size": size,
        "illum": use_illum,
        "warnings": _clk_export_warnings(recipe),
        "metrics": metrics,
    }
    return p, report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_conv = sub.add_parser("convert", help="Convert .dcp / .xml / .xmp to .clk with ΔE00 report")
    p_conv.add_argument("input", type=Path, help="Input .dcp, .xml, or .xmp file")
    p_conv.add_argument("-o", "--out", type=Path, required=True, help="Output .clk path")
    p_conv.add_argument("--name", default=None, help="Override display name (max 24 UTF-8 bytes)")
    p_conv.add_argument("--base-dcp", type=Path, default=None, help="Optional baseline camera .dcp/.xml for camera-matched DCP bridging")
    p_conv.add_argument("--curve-mode", choices=_VALID_CURVE_MODES, default="auto", help="Standalone curve normalization mode: auto (default), raw_acr3, or display")
    p_conv.add_argument("--icon", type=Path, default=None, help="Custom normal-state PNG icon (scaled to 70x35)")
    p_conv.add_argument("--icon-sel", type=Path, default=None, help="Optional selected-state PNG icon")
    p_conv.add_argument("--icon-label", default=None, help="Override 1-3 char Sony box badge label")
    p_conv.add_argument("--no-icon", action="store_true", help="Omit CLKI icon chunk and emit legacy 2,560 B .clk")
    p_conv.add_argument("--preview-in", type=Path, default=None, help="Optional input photo for offline CamDev preview")
    p_conv.add_argument("--preview-out", type=Path, default=None, help="Optional output preview photo")

    p_xml = sub.add_parser("dcp-to-xml", help="Export a binary .dcp to lossless dcpTool <dcpData> .xml")
    p_xml.add_argument("input", type=Path, help="Input binary .dcp file")
    p_xml.add_argument("-o", "--out", type=Path, required=True, help="Output .xml path")

    p_exp = sub.add_parser("export", help="Reverse-export a .clk recipe to .xmp / .dcp / .xml / .cube with calibration report")
    p_exp.add_argument("input", type=Path, help="Input .clk file (2,560 B or 3,872 B)")
    p_exp.add_argument("-o", "--out", type=Path, required=True, help="Output .xmp, .dcp, .xml, or .cube path")
    p_exp.add_argument("--format", choices=("xmp", "dcp", "xml", "cube"), default=None, help="Override target format (default: infer from extension)")
    p_exp.add_argument("--base-dcp", type=Path, default=None, help="Optional baseline camera .dcp/.xml for camera-matched DCP/XML export")
    p_exp.add_argument("--camera-model", default="Sony ILCE-7M4", help="CameraModelRestriction metadata (default: Sony ILCE-7M4)")
    p_exp.add_argument("--camera-profile", default="Camera ST", help="Base CameraProfile for Enhanced .xmp (default: Camera ST)")
    p_exp.add_argument("--group", default="A7M4 Creative Look+", help="Profile group name for Enhanced .xmp")
    p_exp.add_argument("--lut-size", type=int, default=33, help="3D LUT grid size for .xmp / .cube (default: 33)")
    p_exp.add_argument("--illum", type=int, choices=(0, 1, 2), default=None, help="Override DevLmx illuminant bank for .xmp/.cube (default: 1 daylight if 3-illum else 0)")

    args = ap.parse_args(argv)

    if args.cmd == "dcp-to-xml":
        prof = load_dcp(args.input)
        saved = export_dcptool_xml(prof, args.out)
        print(f"Exported DCP -> dcpTool XML: {saved} ({prof.profile_name}, camera={prof.camera_model})")
        return 0

    if args.cmd == "export":
        rec = ClkRecipe.load(args.input)
        fmt = args.format or args.out.suffix.lower().lstrip(".")
        base_dcp = None
        if args.base_dcp is not None:
            bp = args.base_dcp
            base_dcp = load_dcptool_xml(bp) if bp.suffix.lower() == ".xml" else load_dcp(bp)
        if fmt == "xmp":
            _saved, rep = export_clk_to_xmp(
                rec, args.out,
                divisions=args.lut_size, illum=args.illum,
                camera_model=args.camera_model, camera_profile=args.camera_profile,
                group=args.group,
            )
        elif fmt == "dcp":
            _saved, rep = export_clk_to_dcp(
                rec, args.out, base_dcp=base_dcp, camera_model=args.camera_model,
            )
        elif fmt == "xml":
            _saved, rep = export_clk_to_xml(
                rec, args.out, base_dcp=base_dcp, camera_model=args.camera_model,
            )
        elif fmt == "cube":
            _saved, rep = export_clk_to_cube(
                rec, args.out, size=args.lut_size, illum=args.illum,
            )
        else:
            raise ValueError(f"Unsupported export format {fmt!r} (expected xmp, dcp, xml, or cube)")
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0

    recipe, report = load_and_fit_profile(args.input, name=args.name, base_dcp_path=args.base_dcp, curve_mode=args.curve_mode)
    if args.no_icon:
        recipe.icon = None
    elif args.icon is not None:
        recipe.with_png_icon(args.icon, sel_png=args.icon_sel)
    else:
        recipe.with_default_icon(label=args.icon_label)
    saved = recipe.save(args.out)
    saved_bytes = saved.read_bytes()
    report["saved_path"] = str(saved)
    report["saved_bytes"] = len(saved_bytes)
    report["has_icon"] = recipe.icon is not None
    report["crc32"] = f"0x{struct.unpack_from('<I', saved_bytes, 0x3C)[0]:08X}"
    if recipe.icon is not None:
        report["icon_crc32"] = f"0x{recipe.icon.crc32:08X}"

    if args.preview_in:
        if not args.preview_out:
            raise ValueError("--preview-in requires --preview-out")
        out_img = apply_clk_to_image(args.preview_in, args.preview_out, recipe)
        report["preview_out"] = str(out_img)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
