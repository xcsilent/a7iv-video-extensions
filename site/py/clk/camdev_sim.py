"""Hardware-accurate forward simulator for ILCE-7M4 CamDev Creative Look pipeline.

Implements the verified CXD90057 ISP color chain:
  Linear sRGB (1.0 = 100% diffuse white, hardware x=32768; 2.0 = +1 EV x=65536)
    -> DevLmx (16-sector linear RGB Q10 matrix, row-sum=1.0, optional sRGB->AdobeRGB Q16)
    -> DevGma (12-segment 129-knot Q17 tone curve, 131072=1.0)
    -> DevYc  (BT.601 Q11 Full-Range RGB -> 10-bit YCbCr)
    -> DevLut (5x9x9 nonlinear chroma-companded 7-bit residual 3D-LUT)
    -> BT.601 Full-Range YCbCr -> display sRGB [0, 1]

Also provides sRGB EOTF/OETF, CIE Lab, and CIEDE2000 (Delta-E 2000) metrics.
"""
from __future__ import annotations

import warnings

import numpy as np

from .clk_format import (
    ClkRecipe,
    FLAG_DEVLUT_CONV_SD,
    FLAG_ENABLE_CC1,
    FLAG_ENABLE_DEVGMA,
    FLAG_ENABLE_DEVLMX,
    FLAG_ENABLE_DEVLUT,
    FLAG_LMX_3ILLUM,
    FLAG_MONOCHROME,
)
from .rom_tables import (
    CC1_ST_STILL_3X8,
    DEVGMA_SHIFT_STILL,
    DEVGMA_ST_STILL_COL6_Y129,
    DEVGMA_UNIT_Q17,
    DEVGMA_WHITE_X,
    DEVLMX_SRGB_TO_ADOBERGB_Q16,
    DEVLMX_ST_STILL_3X16X6,
    DEVLUT_AXIS_CBCR,
    DEVLUT_AXIS_Y,
    DEVLUT_CHROMA_COMPAND_513,
    DEVLUT_CHROMA_EXPAND_129,
    DEVYC_BT601_Q11,
    devgma_knots_x,
)

_EXPAND_TBL = np.asarray(DEVLUT_CHROMA_EXPAND_129, dtype=np.float64)
_EXPAND_TBL_I32 = np.asarray(DEVLUT_CHROMA_EXPAND_129, dtype=np.int32)
_COMPAND_TBL_I32 = np.asarray(DEVLUT_CHROMA_COMPAND_513, dtype=np.int32)
_AXIS_Y_I32 = np.asarray(DEVLUT_AXIS_Y, dtype=np.int32)
_AXIS_CBCR_I32 = np.asarray(DEVLUT_AXIS_CBCR, dtype=np.int32)
_EXPAND_X = np.arange(129, dtype=np.float64)
_M_ADOBERGB = np.asarray(DEVLMX_SRGB_TO_ADOBERGB_Q16, dtype=np.float64) / 65536.0
_KR_601, _KG_601, _KB_601 = (w / 2048.0 for w in DEVYC_BT601_Q11)
_ATAN_1024_TBL = np.arctan(np.arange(512, dtype=np.float64) / 512.0) * (1024.0 / (2.0 * np.pi))
# Exact Sony ZcTaskYCC2RGB (0x1000fb500) BT.601 inverse matrix and its forward inverse
_M_SONY_YCC2RGB = np.array([
    [1.0,  0.0,     1.4020],
    [1.0, -0.3441, -0.7141],
    [1.0,  1.7720,  0.0],
], dtype=np.float64)
_M_SONY_RGB2YCC = np.linalg.inv(_M_SONY_YCC2RGB)
_CC1_JSON_TO_RAW: tuple[int, ...] = (3, 0, 1, 2, 7, 4, 5, 6)
_CC1_RAW_SCALES: tuple[int, ...] = (1, 1, 1, 1, 2, 2, 2, 2)


# ---------------------------------------------------------------------------
# Color space & CIEDE2000 utilities
# ---------------------------------------------------------------------------

def srgb_to_linear(rgb: np.ndarray) -> np.ndarray:
    """Standard IEC 61966-2-1 sRGB [0, 1] -> linear sRGB [0, 1]."""
    x = np.clip(np.asarray(rgb, dtype=np.float64), 0.0, 1.0)
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(rgb_lin: np.ndarray) -> np.ndarray:
    """Linear sRGB [0, 1] -> standard IEC 61966-2-1 sRGB [0, 1]."""
    x = np.clip(np.asarray(rgb_lin, dtype=np.float64), 0.0, 1.0)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1.0 / 2.4) - 0.055)


def srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """Convert display sRGB [..., 3] in [0, 1] to CIE L*a*b* (D65)."""
    lin = srgb_to_linear(rgb)
    # sRGB -> XYZ (D65)
    m = np.array([
        [0.4124564, 0.3575761, 0.1804375],
        [0.2126729, 0.7151522, 0.0721750],
        [0.0193339, 0.1191920, 0.9503041],
    ], dtype=np.float64)
    xyz = lin @ m.T
    # Normalize by D65 white point
    xyz = xyz / np.array([0.95047, 1.00000, 1.08883], dtype=np.float64)
    eps = 216.0 / 24389.0
    kappa = 24389.0 / 27.0
    f = np.where(xyz > eps, np.cbrt(np.maximum(xyz, 0.0)), (kappa * xyz + 16.0) / 116.0)
    L = 116.0 * f[..., 1] - 16.0
    a = 500.0 * (f[..., 0] - f[..., 1])
    b = 200.0 * (f[..., 1] - f[..., 2])
    return np.stack([L, a, b], axis=-1)


def delta_e_2000(rgb1: np.ndarray, rgb2: np.ndarray) -> np.ndarray:
    """Exact CIEDE2000 color difference between two sRGB [..., 3] arrays in [0, 1]."""
    lab1 = srgb_to_lab(rgb1)
    lab2 = srgb_to_lab(rgb2)
    L1, a1, b1 = lab1[..., 0], lab1[..., 1], lab1[..., 2]
    L2, a2, b2 = lab2[..., 0], lab2[..., 1], lab2[..., 2]

    C1 = np.sqrt(a1 * a1 + b1 * b1)
    C2 = np.sqrt(a2 * a2 + b2 * b2)
    C_bar = 0.5 * (C1 + C2)
    C_bar7 = C_bar ** 7
    G = 0.5 * (1.0 - np.sqrt(C_bar7 / (C_bar7 + 25.0 ** 7)))

    a1p = (1.0 + G) * a1
    a2p = (1.0 + G) * a2
    C1p = np.sqrt(a1p * a1p + b1 * b1)
    C2p = np.sqrt(a2p * a2p + b2 * b2)

    h1p = np.degrees(np.arctan2(b1, a1p)) % 360.0
    h2p = np.degrees(np.arctan2(b2, a2p)) % 360.0

    dLp = L2 - L1
    dCp = C2p - C1p

    prod_C = C1p * C2p
    dhp_raw = h2p - h1p
    dhp = np.where(
        prod_C == 0.0,
        0.0,
        np.where(
            np.abs(dhp_raw) <= 180.0,
            dhp_raw,
            np.where(dhp_raw > 180.0, dhp_raw - 360.0, dhp_raw + 360.0),
        ),
    )
    dHp = 2.0 * np.sqrt(np.maximum(prod_C, 0.0)) * np.sin(np.radians(0.5 * dhp))

    Lp_bar = 0.5 * (L1 + L2)
    Cp_bar = 0.5 * (C1p + C2p)

    h_sum = h1p + h2p
    hp_bar = np.where(
        prod_C == 0.0,
        h_sum,
        np.where(
            np.abs(h1p - h2p) <= 180.0,
            0.5 * h_sum,
            np.where(h_sum < 360.0, 0.5 * (h_sum + 360.0), 0.5 * (h_sum - 360.0)),
        ),
    )

    T = (
        1.0
        - 0.17 * np.cos(np.radians(hp_bar - 30.0))
        + 0.24 * np.cos(np.radians(2.0 * hp_bar))
        + 0.32 * np.cos(np.radians(3.0 * hp_bar + 6.0))
        - 0.20 * np.cos(np.radians(4.0 * hp_bar - 63.0))
    )

    d_theta = 30.0 * np.exp(-(((hp_bar - 275.0) / 25.0) ** 2))
    Cp_bar7 = Cp_bar ** 7
    R_C = 2.0 * np.sqrt(Cp_bar7 / (Cp_bar7 + 25.0 ** 7))
    Lp_50_sq = (Lp_bar - 50.0) ** 2
    S_L = 1.0 + (0.015 * Lp_50_sq) / np.sqrt(20.0 + Lp_50_sq)
    S_C = 1.0 + 0.045 * Cp_bar
    S_H = 1.0 + 0.015 * Cp_bar * T
    R_T = -np.sin(np.radians(2.0 * d_theta)) * R_C

    term_L = dLp / S_L
    term_C = dCp / S_C
    term_H = dHp / S_H
    return np.sqrt(
        np.maximum(term_L * term_L + term_C * term_C + term_H * term_H + R_T * term_C * term_H, 0.0)
    )


# ---------------------------------------------------------------------------
# Module 1: DevLmx (16-sector linear RGB Q10 matrix)
# ---------------------------------------------------------------------------

def c6_to_mat3x3(c6: np.ndarray) -> np.ndarray:
    """Expand (..., 6) Q10 off-diagonal coefficients into (..., 3, 3) float matrices."""
    c = np.asarray(c6, dtype=np.float64)
    c0, c1, c2, c3, c4, c5 = (c[..., i] for i in range(6))
    m = np.empty(c.shape[:-1] + (3, 3), dtype=np.float64)
    m[..., 0, 0] = 1024.0 + c0 + c1
    m[..., 0, 1] = -c0
    m[..., 0, 2] = -c1
    m[..., 1, 0] = -c2
    m[..., 1, 1] = 1024.0 + c2 + c3
    m[..., 1, 2] = -c3
    m[..., 2, 0] = -c4
    m[..., 2, 1] = -c5
    m[..., 2, 2] = 1024.0 + c4 + c5
    return m / 1024.0


def mat3x3_to_c6(m: np.ndarray) -> np.ndarray:
    """Pack row-sum-1 (..., 3, 3) matrices back into (..., 6) Q10 off-diagonal coefficients."""
    mat = np.asarray(m, dtype=np.float64)
    c = np.empty(mat.shape[:-2] + (6,), dtype=np.float64)
    c[..., 0] = -mat[..., 0, 1] * 1024.0
    c[..., 1] = -mat[..., 0, 2] * 1024.0
    c[..., 2] = -mat[..., 1, 0] * 1024.0
    c[..., 3] = -mat[..., 1, 2] * 1024.0
    c[..., 4] = -mat[..., 2, 0] * 1024.0
    c[..., 5] = -mat[..., 2, 1] * 1024.0
    return c


def compose_devlmx_3illum(
    c6_rel_16x6: np.ndarray,
    base_3x16x6: np.ndarray | tuple = DEVLMX_ST_STILL_3X16X6,
    *,
    coeff_limit: int = 2048,
) -> np.ndarray:
    """Compose a relative 16x6 DevLmx onto a 3-illuminant Sony baseline (M_rel @ M_base).

    Row-sum=1 is preserved algebraically so neutral gray invariance holds exactly,
    and c6_rel == 0 reproduces base_3x16x6 bit-for-bit across all 3 illuminants.
    """
    m_rel = c6_to_mat3x3(np.asarray(c6_rel_16x6, dtype=np.float64))  # (16, 3, 3)
    m_base = c6_to_mat3x3(np.asarray(base_3x16x6, dtype=np.float64))  # (3, 16, 3, 3)
    m_out = np.einsum("sab,lsbc->lsac", m_rel, m_base)
    c6_out = np.round(mat3x3_to_c6(m_out))
    return np.clip(c6_out, -coeff_limit, coeff_limit).astype(np.int16)


def relative_devlmx_16x6(
    c6_abs_16x6: np.ndarray,
    base_16x6: np.ndarray | tuple = DEVLMX_ST_STILL_3X16X6[0],
) -> np.ndarray:
    """Extract relative 16x6 DevLmx (M_abs @ inv(M_base)) against a Sony baseline."""
    m_abs = c6_to_mat3x3(np.asarray(c6_abs_16x6, dtype=np.float64))
    m_base = c6_to_mat3x3(np.asarray(base_16x6, dtype=np.float64))
    m_rel = np.einsum("sij,sjk->sik", m_abs, np.linalg.inv(m_base))
    return mat3x3_to_c6(m_rel)


def st_col6_to_linear(
    rgb_srgb: np.ndarray,
    *,
    white_x: int = DEVGMA_WHITE_X,
    shift12: tuple[int, ...] = DEVGMA_SHIFT_STILL,
) -> np.ndarray:
    """Invert Sony ST Still col=6 DevGma (0xCB09E8): display sRGB [0,1] -> hardware linear (x/white_x)."""
    kx = np.asarray(devgma_knots_x(shift12), dtype=np.float64) / float(white_x)
    ky = np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.float64) / float(DEVGMA_UNIT_Q17)
    # Use the strictly increasing active segment up to plateau (idx 0..120, x=0..32768)
    plateau_idx = int(np.argmax(ky))
    kx_act = kx[: plateau_idx + 1]
    ky_act = ky[: plateau_idx + 1]
    y_in = np.clip(np.asarray(rgb_srgb, dtype=np.float64), 0.0, float(ky_act[-1]))
    return np.interp(y_in.ravel(), ky_act, kx_act).reshape(y_in.shape)


def devlmx_hue_sector_pos(rgb_lin: np.ndarray) -> np.ndarray:
    """Compute continuous 16-sector position in [0, 16) from linear RGB.

    Hardware hue angle verified on real ILCE-7M4 silicon (DSC05227..DSC05233 multi-look
    5500K/2800K shoots, matching DevYc hardware difference rows [R-G, B-G] and official
    VV/ST s06=Orange / s14=SkyBlue & VV2/ST s10=Green):
      theta = atan2(R - G, B - G) mod 2*pi, uniformly divided into 16 sectors (0..960 step 64).
      s0=Blue, s2=Magenta, s4=Red, s6=Orange, s8=Yellow, s10=Green, s12=Cyan, s14=SkyBlue.
    """
    R = rgb_lin[..., 0]
    G = rgb_lin[..., 1]
    B = rgb_lin[..., 2]
    angle = np.arctan2(R - G, B - G) % (2.0 * np.pi)
    return angle * (16.0 / (2.0 * np.pi))


def devlmx_sector_weights(rgb_lin: np.ndarray) -> np.ndarray:
    """Return (..., 16) linear interpolation weights over the 16 hue sectors."""
    pos = devlmx_hue_sector_pos(rgb_lin)
    s0 = np.floor(pos).astype(np.int32) & 15
    s1 = (s0 + 1) & 15
    frac = pos - np.floor(pos)
    flat_n = s0.size
    w = np.zeros((flat_n, 16), dtype=np.float64)
    idx = np.arange(flat_n)
    w[idx, s0.ravel()] = 1.0 - frac.ravel()
    w[idx, s1.ravel()] += frac.ravel()
    return w.reshape(rgb_lin.shape[:-1] + (16,))


def sony_devlmx_hue_sector_pos(rgb_lin: np.ndarray) -> np.ndarray:
    """Compute Sony ZcTaskLinearMatrix16 (0x1000abe38) 16-sector position in [0, 16).

    Uses hardware luma Y = (109*R + 366*G + 37*B)/512 and octant atan(R-Y, B-Y).
    """
    R = rgb_lin[..., 0]
    G = rgb_lin[..., 1]
    B = rgb_lin[..., 2]
    y = (109.0 * R + 366.0 * G + 37.0 * B) / 512.0
    a = R - y
    bb = B - y
    fa = np.abs(a)
    fb = np.abs(bb)
    big_a = fa > fb
    a_pos = ~(a < 0.0)
    b_pos = ~(bb < 0.0)
    off = np.where(
        big_a,
        np.where(a_pos, np.where(b_pos, -256.0, 256.0), np.where(b_pos, 768.0, -768.0)),
        np.where(a_pos, np.where(b_pos, 0.0, -512.0), np.where(b_pos, -1024.0, 512.0)),
    )
    num = np.where(big_a, fb, fa)
    den = np.where(big_a, np.where(a == 0.0, 1.0, fa), np.where(bb == 0.0, 1.0, fb))
    idx = np.clip(np.trunc(num * 512.0 / den + 0.5).astype(np.int64), 0, 511)
    return (np.abs(_ATAN_1024_TBL[idx] + off) / 64.0) % 16.0


def apply_devlmx(
    rgb_lin: np.ndarray,
    c6_16x6: np.ndarray,
    *,
    adobe_rgb: bool = False,
    sony_hue: bool = False,
) -> np.ndarray:
    """Apply 16-sector linear RGB Q10 matrix (and optional Q16 sRGB->AdobeRGB)."""
    x = np.asarray(rgb_lin, dtype=np.float64)
    orig_shape = x.shape
    x_flat = x.reshape(-1, 3)

    c6 = np.asarray(c6_16x6, dtype=np.float64)
    if c6.shape != (16, 6):
        raise ValueError(f"Expected c6_16x6 shape (16, 6), got {c6.shape}")

    pos = sony_devlmx_hue_sector_pos(x_flat) if sony_hue else devlmx_hue_sector_pos(x_flat)
    s0 = np.floor(pos).astype(np.int32) & 15
    s1 = (s0 + 1) & 15
    frac = (pos - np.floor(pos))[:, None]

    # Interpolating 6 off-diag coeffs is algebraically identical to interpolating M_s
    c_interp = (1.0 - frac) * c6[s0] + frac * c6[s1]
    R, G, B = x_flat[:, 0], x_flat[:, 1], x_flat[:, 2]
    rg = R - G
    rb = R - B
    gb = G - B
    scale = 1.0 / 1024.0
    out_r = R + scale * (c_interp[:, 0] * rg + c_interp[:, 1] * rb)
    out_g = G + scale * (-c_interp[:, 2] * rg + c_interp[:, 3] * gb)
    out_b = B + scale * (-c_interp[:, 4] * rb - c_interp[:, 5] * gb)
    out = np.stack([out_r, out_g, out_b], axis=-1)

    if adobe_rgb:
        out = out @ _M_ADOBERGB.T
    return np.clip(out, 0.0, 4.0).reshape(orig_shape)


def _solve_3x3_batch(m: np.ndarray, rhs: np.ndarray) -> np.ndarray:
    """Vectorized analytic 3x3 solve m @ x = rhs without LAPACK per-element overhead."""
    a00, a01, a02 = m[:, 0, 0], m[:, 0, 1], m[:, 0, 2]
    a10, a11, a12 = m[:, 1, 0], m[:, 1, 1], m[:, 1, 2]
    a20, a21, a22 = m[:, 2, 0], m[:, 2, 1], m[:, 2, 2]

    c00 = a11 * a22 - a12 * a21
    c01 = a12 * a20 - a10 * a22
    c02 = a10 * a21 - a11 * a20
    det = a00 * c00 + a01 * c01 + a02 * c02
    safe_det = np.where(np.abs(det) > 1e-9, det, 1.0)
    inv_det = 1.0 / safe_det

    c10 = a02 * a21 - a01 * a22
    c11 = a00 * a22 - a02 * a20
    c12 = a01 * a20 - a00 * a21
    c20 = a01 * a12 - a02 * a11
    c21 = a02 * a10 - a00 * a12
    c22 = a00 * a11 - a01 * a10

    r0, r1, r2 = rhs[:, 0], rhs[:, 1], rhs[:, 2]
    x0 = (c00 * r0 + c10 * r1 + c20 * r2) * inv_det
    x1 = (c01 * r0 + c11 * r1 + c21 * r2) * inv_det
    x2 = (c02 * r0 + c12 * r1 + c22 * r2) * inv_det
    return np.stack([x0, x1, x2], axis=-1)


def invert_devlmx(
    rgb_post: np.ndarray,
    c6_16x6: np.ndarray,
    *,
    sony_hue: bool = True,
    n_iter: int = 12,
) -> np.ndarray:
    """Invert 16-sector DevLmx iteratively: post-DevLmx linear RGB -> pre-DevLmx camera RGB."""
    arr = np.asarray(rgb_post, dtype=np.float64)
    orig_shape = arr.shape
    rhs = arr.reshape(-1, 3)
    m_all = c6_to_mat3x3(np.asarray(c6_16x6, dtype=np.float64))
    x = rhs.copy()
    for _ in range(n_iter):
        pos = sony_devlmx_hue_sector_pos(x) if sony_hue else devlmx_hue_sector_pos(x)
        s0 = np.floor(pos).astype(np.int32) & 15
        s1 = (s0 + 1) & 15
        frac = (pos - np.floor(pos))[:, None, None]
        ms = (1.0 - frac) * m_all[s0] + frac * m_all[s1]
        x_new = np.clip(_solve_3x3_batch(ms, rhs), 0.0, 4.0)
        x = 0.25 * x + 0.75 * x_new
    return x.reshape(orig_shape)


# ---------------------------------------------------------------------------
# Module 2: DevGma (12-segment 129-knot Q17 tone curve)
# ---------------------------------------------------------------------------

def apply_devgma(
    rgb_lin: np.ndarray,
    y129: np.ndarray,
    shift12: tuple[int, ...] = DEVGMA_SHIFT_STILL,
    *,
    white_x: int = DEVGMA_WHITE_X,
) -> np.ndarray:
    """Apply hardware 129-knot piecewise-linear DevGma curve.

    Input rgb_lin: 1.0 = 100% diffuse white (hardware x=white_x=16384 in col=6), up to 4.0 (x=65536).
    Output: display RGB in [0, 1] (hardware y / 131072.0).
    """
    x_hw = np.clip(np.asarray(rgb_lin, dtype=np.float64) * float(white_x), 0.0, 65536.0)
    knots_x = np.asarray(devgma_knots_x(shift12), dtype=np.float64)
    knots_y = np.asarray(y129, dtype=np.float64) / float(DEVGMA_UNIT_Q17)
    out = np.interp(x_hw.ravel(), knots_x, knots_y).reshape(x_hw.shape)
    return np.clip(out, 0.0, 1.0)


# ---------------------------------------------------------------------------
# Module 3: DevYc (BT.601 Q11 Full-Range RGB <-> 10-bit YCbCr)
# ---------------------------------------------------------------------------

def rgb_to_ycbcr_bt601(rgb: np.ndarray) -> np.ndarray:
    """Convert display RGB [0, 1] to hardware 10-bit BT.601 Full-Range YCbCr.

    Y in [0, 1024], Cb/Cr in [-512, +512].
    """
    x = np.clip(np.asarray(rgb, dtype=np.float64), 0.0, 1.0)
    R, G, B = x[..., 0], x[..., 1], x[..., 2]
    Y = _KR_601 * R + _KG_601 * G + _KB_601 * B
    Cb = (B - Y) / (2.0 * (1.0 - _KB_601))
    Cr = (R - Y) / (2.0 * (1.0 - _KR_601))
    return np.stack([Y * 1024.0, Cb * 1024.0, Cr * 1024.0], axis=-1)


def ycbcr_to_rgb_bt601(ycbcr_10b: np.ndarray) -> np.ndarray:
    """Inverse of rgb_to_ycbcr_bt601: 10-bit YCbCr -> display RGB [0, 1]."""
    ycc = np.asarray(ycbcr_10b, dtype=np.float64)
    Y = ycc[..., 0] / 1024.0
    Cb = ycc[..., 1] / 1024.0
    Cr = ycc[..., 2] / 1024.0
    R = Y + 2.0 * (1.0 - _KR_601) * Cr
    B = Y + 2.0 * (1.0 - _KB_601) * Cb
    G = (Y - _KR_601 * R - _KB_601 * B) / _KG_601
    return np.clip(np.stack([R, G, B], axis=-1), 0.0, 1.0)


# ---------------------------------------------------------------------------
# Module 3b: Hardware CC1 / DevYc (ZcTaskRGB2YCC 0x7841..0x7848 + ZcTaskYCC2RGB)
# ---------------------------------------------------------------------------

def _illum_to_cc1_weights(illum: int) -> tuple[int, int, int, int]:
    if illum == 0:
        return (1024, 0, 0, 0)
    if illum == 1:
        return (0, 1024, 0, 0)
    return (0, 0, 1024, 0)


def cc1_3x8_to_raw8(
    cc1_3x8: np.ndarray | tuple,
    weights: tuple[int, int, int, int] = (0, 1024, 0, 0),
) -> tuple[int, ...]:
    """Map CLK/JSON 3x8 CC1 storage [Base, dA1, dA2] into effective SR2 8-short parameters.

    Follows verified ILCE-7M4 hardware layout (cc1_effective.py): reorders via (3,0,1,2,7,4,5,6),
    interpolates in native units with Q10 ASR10, then doubles the four chroma gains [4..7].
    """
    arr = np.asarray(cc1_3x8, dtype=np.int64)
    if arr.shape != (3, 8):
        raise ValueError(f"Expected cc1_3x8 shape (3, 8), got {arr.shape}")
    w1, w2 = int(weights[1]), int(weights[2])
    out: list[int] = []
    for raw_i, (json_k, scale) in enumerate(zip(_CC1_JSON_TO_RAW, _CC1_RAW_SCALES)):
        base = int(arr[0, json_k])
        d1 = int(arr[1, json_k])
        d2 = int(arr[2, json_k])
        native = base + ((d1 * w1 + d2 * w2) >> 10)
        out.append(native * scale)
    return tuple(out)


def _cc1_shear_f(v: int) -> float:
    s = ((int(v) & 0xFFFF) >> 2) & 0x1FF
    if s >= 0x100:
        s -= 0x200
    return s / 256.0


def _cc1_gain_f(v: int) -> float:
    return (((int(v) & 0xFFFF) >> 3) & 0xFF) / 64.0


def rgb_to_ycbcr_cc1(rgb: np.ndarray, raw8: tuple[int, ...] | list[int]) -> np.ndarray:
    """Hardware DevYc RGB2YCC (ZcTaskRGB2YCC) with 8-short CC1 quadrant shear & chroma gain.

    Input: post-DevGma RGB [0, 1]. Output: 10-bit YCbCr (Y in [0, 1024], Cb/Cr in [-512, +512]).
    """
    x = np.clip(np.asarray(rgb, dtype=np.float64), 0.0, 1.0)
    R, G, B = x[..., 0], x[..., 1], x[..., 2]
    Y = (19.0 * R + 38.0 * G + 7.0 * B) / 64.0
    rg = R - G
    bg = B - G
    d8, d9, d10, d11 = (
        _cc1_shear_f(raw8[1]),
        _cc1_shear_f(raw8[3]),
        _cc1_shear_f(raw8[0]),
        _cc1_shear_f(raw8[2]),
    )
    cb = bg + np.where(rg < 0.0, d9, d8) * rg
    cr = rg + np.where(bg < 0.0, d11, d10) * bg
    g_cr = np.where(cr < 0.0, _cc1_gain_f(raw8[7]), _cc1_gain_f(raw8[5]))
    g_cb = np.where(cb < 0.0, _cc1_gain_f(raw8[6]), _cc1_gain_f(raw8[4]))
    cb_out = np.clip(cb * 0.5 * g_cb, -0.5, 0.5)
    cr_out = np.clip(cr * 0.5 * g_cr, -0.5, 0.5)
    return np.stack([Y * 1024.0, cb_out * 1024.0, cr_out * 1024.0], axis=-1)


def invert_rgb_to_ycbcr_cc1(ycbcr_10b: np.ndarray, raw8: tuple[int, ...] | list[int]) -> np.ndarray:
    """Exact piecewise-linear 4-quadrant inverse of rgb_to_ycbcr_cc1: 10-bit YCbCr -> pre-CC1 RGB [0, 1]."""
    ycc = np.asarray(ycbcr_10b, dtype=np.float64) / 1024.0
    Y, cb, cr = ycc[..., 0], ycc[..., 1], ycc[..., 2]
    g_cr = np.where(cr < 0.0, _cc1_gain_f(raw8[7]), _cc1_gain_f(raw8[5]))
    g_cb = np.where(cb < 0.0, _cc1_gain_f(raw8[6]), _cc1_gain_f(raw8[4]))
    cb_raw = cb / np.maximum(0.5 * g_cb, 1e-6)
    cr_raw = cr / np.maximum(0.5 * g_cr, 1e-6)
    d8, d9, d10, d11 = (
        _cc1_shear_f(raw8[1]),
        _cc1_shear_f(raw8[3]),
        _cc1_shear_f(raw8[0]),
        _cc1_shear_f(raw8[2]),
    )
    rg_out = np.zeros_like(Y)
    bg_out = np.zeros_like(Y)
    best_err = np.full_like(Y, 1e9)
    for s_rg in (1.0, -1.0):
        for s_bg in (1.0, -1.0):
            k_cb = d8 if s_rg > 0.0 else d9
            k_cr = d10 if s_bg > 0.0 else d11
            det = 1.0 - k_cr * k_cb
            if abs(det) < 1e-6:
                continue
            rg = (cr_raw - k_cr * cb_raw) / det
            bg = (cb_raw - k_cb * cr_raw) / det
            ok = ((rg >= -1e-7) if s_rg > 0.0 else (rg <= 1e-7)) & (
                (bg >= -1e-7) if s_bg > 0.0 else (bg <= 1e-7)
            )
            err = np.where(ok, 0.0, np.maximum(0.0, -s_rg * rg) + np.maximum(0.0, -s_bg * bg))
            better = err < best_err
            rg_out = np.where(better, rg, rg_out)
            bg_out = np.where(better, bg, bg_out)
            best_err = np.where(better, err, best_err)
    G = Y - (19.0 * rg_out + 7.0 * bg_out) / 64.0
    return np.clip(np.stack([G + rg_out, G, G + bg_out], axis=-1), 0.0, 1.0)


def rgb_to_ycbcr_sony(rgb: np.ndarray) -> np.ndarray:
    """Inverse of Sony ZcTaskYCC2RGB: display sRGB [0, 1] -> 10-bit YCbCr."""
    x = np.clip(np.asarray(rgb, dtype=np.float64), 0.0, 1.0)
    return (x @ _M_SONY_RGB2YCC.T) * 1024.0


def ycbcr_to_rgb_sony(ycbcr_10b: np.ndarray) -> np.ndarray:
    """Sony ZcTaskYCC2RGB (0x1000fb500): 10-bit YCbCr -> display sRGB [0, 1]."""
    ycc = np.asarray(ycbcr_10b, dtype=np.float64) / 1024.0
    return np.clip(ycc @ _M_SONY_YCC2RGB.T, 0.0, 1.0)


# ---------------------------------------------------------------------------
# Module 4: DevLut (5x9x9 nonlinear chroma-companded 7-bit residual 3D-LUT)
# ---------------------------------------------------------------------------

def devlut_compand_chroma(c_lin_10b: np.ndarray) -> np.ndarray:
    """Map linear 10-bit Cb/Cr in [-512, +512] to companded [-128, +128].

    Uses the exact piecewise-linear inverse of ROM 0xD7DEA2 (_EXPAND_TBL), which matches
    integer ROM 0xDF018F within <= 0.5 LSB while ensuring zero round-trip quantization drift.
    """
    c = np.clip(np.asarray(c_lin_10b, dtype=np.float64), -512.0, 512.0)
    sign = np.sign(c)
    mag = np.abs(c)
    comp_mag = np.interp(mag, _EXPAND_TBL, _EXPAND_X)
    return sign * comp_mag


def devlut_expand_chroma(c_comp: np.ndarray) -> np.ndarray:
    """Map companded Cb/Cr in [-128, +128] back to linear 10-bit [-512, +512] via ROM 0xD7DEA2."""
    c = np.clip(np.asarray(c_comp, dtype=np.float64), -128.0, 128.0)
    sign = np.sign(c)
    mag = np.abs(c)
    idx0 = np.floor(mag).astype(np.int32)
    idx1 = np.minimum(idx0 + 1, 128)
    frac = mag - idx0
    lin_mag = (1.0 - frac) * _EXPAND_TBL[idx0] + frac * _EXPAND_TBL[idx1]
    return sign * lin_mag


def trilinear_5x9x9(lut_3x5x9x9: np.ndarray, u_y: np.ndarray, u_cb: np.ndarray, u_cr: np.ndarray) -> np.ndarray:
    """Evaluate 5x9x9 3D-LUT by trilinear interpolation.

    Coordinates: u_y in [0, 256] (step 64 -> 0..4), u_cb/u_cr in [-128, +128] (step 32 -> 0..8).
    Returns array of shape (*u_y.shape, 3).
    """
    gy = np.clip(u_y / 64.0, 0.0, 4.0)
    gcb = np.clip((u_cb + 128.0) / 32.0, 0.0, 8.0)
    gcr = np.clip((u_cr + 128.0) / 32.0, 0.0, 8.0)

    y0 = np.minimum(np.floor(gy).astype(np.int32), 3)
    cb0 = np.minimum(np.floor(gcb).astype(np.int32), 7)
    cr0 = np.minimum(np.floor(gcr).astype(np.int32), 7)
    fy = (gy - y0)[..., None]
    fcb = (gcb - cb0)[..., None]
    fcr = (gcr - cr0)[..., None]

    # lut_t shape: (5, 9, 9, 3)
    lt = np.moveaxis(np.asarray(lut_3x5x9x9, dtype=np.float64), 0, -1)

    c000 = lt[y0, cb0, cr0]
    c001 = lt[y0, cb0, cr0 + 1]
    c010 = lt[y0, cb0 + 1, cr0]
    c011 = lt[y0, cb0 + 1, cr0 + 1]
    c100 = lt[y0 + 1, cb0, cr0]
    c101 = lt[y0 + 1, cb0, cr0 + 1]
    c110 = lt[y0 + 1, cb0 + 1, cr0]
    c111 = lt[y0 + 1, cb0 + 1, cr0 + 1]

    c00 = c000 * (1.0 - fcr) + c001 * fcr
    c01 = c010 * (1.0 - fcr) + c011 * fcr
    c10 = c100 * (1.0 - fcr) + c101 * fcr
    c11 = c110 * (1.0 - fcr) + c111 * fcr

    c0 = c00 * (1.0 - fcb) + c01 * fcb
    c1 = c10 * (1.0 - fcb) + c11 * fcb
    return c0 * (1.0 - fy) + c1 * fy


def conv_sd_devlut(devlut_3x405: np.ndarray) -> np.ndarray:
    """Bit-exact BT.709->BT.601 ConvSD pre-transform from cp_CC_PackDevLut5x9x9Sram (0x223CB6..0x223ED6).

    Matches Sony 6.02 CP fixed-point arithmetic (Q14 matrix, ROM 0xD7DEA2 expand, ROM 0xDF018F compand,
    0x1555/4096 residual rescale, [-64, +63] saturation) across all 5x9x9 vertices.
    """
    arr = np.asarray(devlut_3x405, dtype=np.int8)
    orig_shape = arr.shape
    if arr.shape == (3, 405):
        lut = arr.reshape(3, 5, 9, 9).astype(np.int32)
    elif arr.shape == (3, 5, 9, 9):
        lut = arr.astype(np.int32)
    else:
        raise ValueError(f"Expected devlut shape (3, 405) or (3, 5, 9, 9), got {arr.shape}")

    dy = lut[0]
    dcb = lut[1]
    dcr = lut[2]

    ay = _AXIS_Y_I32[:, None, None]
    acb = _AXIS_CBCR_I32[None, :, None]
    acr = _AXIS_CBCR_I32[None, None, :]

    cb_c = acb + ((3 * dcb) >> 2)
    cr_c = acr + ((3 * dcr) >> 2)
    active = (cb_c | cr_c) != 0

    def _expand_i32(v: np.ndarray) -> np.ndarray:
        vc = np.clip(v, -128, 128)
        mag = _EXPAND_TBL_I32[np.abs(vc)]
        return np.where(vc < 0, -mag, mag)

    def _compand_i32(v: np.ndarray) -> np.ndarray:
        vc = np.clip(v, -512, 512)
        mag = _COMPAND_TBL_I32[np.abs(vc)]
        return np.where(vc < 0, -mag, mag)

    cb_lin = _expand_i32(cb_c)
    cr_lin = _expand_i32(cr_c)

    y_sum = ay + dy
    y_q16 = np.clip(y_sum, 0, 256) << 16
    y_10b = (y_q16 + 1771 * cb_lin + 3351 * cr_lin) >> 14
    y_8b = np.clip(y_10b >> 2, 0, 256)

    cb_10b = (16197 * cb_lin - 1822 * cr_lin) >> 14
    cr_10b = (-1201 * cb_lin + 16114 * cr_lin) >> 14

    cb_out_c = _compand_i32(cb_10b)
    cr_out_c = _compand_i32(cr_10b)

    dy_new = np.clip(y_8b - ay, -64, 63)
    dcb_new = np.clip((5461 * (cb_out_c - acb)) >> 12, -64, 63)
    dcr_new = np.clip((5461 * (cr_out_c - acr)) >> 12, -64, 63)

    out = np.stack([
        np.where(active, dy_new, dy),
        np.where(active, dcb_new, dcb),
        np.where(active, dcr_new, dcr),
    ], axis=0).astype(np.int8)
    return out.reshape(orig_shape)


def apply_devlut(
    ycbcr_10b: np.ndarray,
    devlut_3x405: np.ndarray,
    *,
    gain_y: int = 128,
    gain_c: int = 128,
    conv_sd: bool = False,
) -> np.ndarray:
    """Apply hardware 5x9x9 nonlinear chroma-companded residual 3D-LUT."""
    ycc = np.asarray(ycbcr_10b, dtype=np.float64)
    src_lut = conv_sd_devlut(devlut_3x405) if conv_sd else np.clip(np.asarray(devlut_3x405, dtype=np.int16), -64, 63)
    lut = np.asarray(src_lut, dtype=np.float64).reshape(3, 5, 9, 9)

    y_in = ycc[..., 0]
    cb_in = ycc[..., 1]
    cr_in = ycc[..., 2]

    u_y = np.clip(y_in * 0.25, 0.0, 256.0)
    u_cb = devlut_compand_chroma(cb_in)
    u_cr = devlut_compand_chroma(cr_in)

    deltas = trilinear_5x9x9(lut, u_y, u_cb, u_cr)
    sy = 4.0 * (gain_y / 128.0)
    sc = 0.75 * (gain_c / 128.0)

    y_out = np.clip(y_in + sy * deltas[..., 0], 0.0, 1024.0)
    cb_out = devlut_expand_chroma(np.clip(u_cb + sc * deltas[..., 1], -128.0, 128.0))
    cr_out = devlut_expand_chroma(np.clip(u_cr + sc * deltas[..., 2], -128.0, 128.0))
    return np.stack([y_out, cb_out, cr_out], axis=-1)


# ---------------------------------------------------------------------------
# Full CamDev Creative Look Forward Pass
# ---------------------------------------------------------------------------

def default_daylight_illum(flags: int) -> int:
    """Return canonical scene daylight illuminant index (1).

    Matches CXD90057 CP firmware (cp_clk.c:408): the scene illuminant stays at daylight (1)
    for ST inversion and post-DevGma CC1 weights, while single-bank custom DevLmx recipes
    (FLAG_ENABLE_DEVLMX=1, FLAG_LMX_3ILLUM=0) fold only the DevLmx bank lookup to bank 0
    inside simulate_clk_from_camera_linear() / simulate_clk().
    """
    _ = flags
    return 1


def _has_active_cc1(recipe: ClkRecipe) -> bool:
    return bool((recipe.flags & FLAG_ENABLE_CC1) and np.any(recipe.cc1_3x8 != 0))


def _apply_devgma_and_post_cc1(
    rgb_lin: np.ndarray,
    recipe: ClkRecipe,
    *,
    illum: int = 1,
    white_x: int = DEVGMA_WHITE_X,
    cc1_weights: tuple[int, int, int, int] | None = None,
) -> np.ndarray:
    """Run DevGma -> hardware CC1 DevYc -> DevLut -> Sony YCC2RGB."""
    if recipe.flags & FLAG_ENABLE_DEVGMA:
        rgb_disp = apply_devgma(rgb_lin, recipe.devgma_y129, recipe.devgma_shift12, white_x=white_x)
    else:
        rgb_disp = apply_devgma(rgb_lin, np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.float64), white_x=white_x)

    weights = _illum_to_cc1_weights(illum) if cc1_weights is None else cc1_weights
    eff_cc1 = recipe.cc1_3x8 if _has_active_cc1(recipe) else CC1_ST_STILL_3X8
    raw8 = cc1_3x8_to_raw8(eff_cc1, weights)
    ycc = rgb_to_ycbcr_cc1(rgb_disp, raw8)

    if recipe.flags & FLAG_ENABLE_DEVLUT:
        ycc = apply_devlut(
            ycc,
            recipe.devlut_3x405,
            gain_y=recipe.gain_y,
            gain_c=recipe.gain_c,
            conv_sd=bool(recipe.flags & FLAG_DEVLUT_CONV_SD),
        )
    if recipe.flags & FLAG_MONOCHROME:
        ycc = ycc.copy()
        ycc[..., 1] = 0.0
        ycc[..., 2] = 0.0
    return ycbcr_to_rgb_sony(ycc)


def st_srgb_to_camera_linear(
    rgb_srgb: np.ndarray,
    *,
    illum: int = 1,
    cc1_weights: tuple[int, int, int, int] | None = None,
) -> np.ndarray:
    """Invert Sony ST Still hardware chain (YCC2RGB -> CC1_ST -> DevGma_ST -> DevLmx_ST) -> camera linear RGB."""
    weights = _illum_to_cc1_weights(illum) if cc1_weights is None else cc1_weights
    st_raw8 = cc1_3x8_to_raw8(CC1_ST_STILL_3X8, weights)
    st_lmx = np.asarray(DEVLMX_ST_STILL_3X16X6[illum], dtype=np.float64)
    ycc_st = rgb_to_ycbcr_sony(rgb_srgb)
    pre_cc1 = invert_rgb_to_ycbcr_cc1(ycc_st, st_raw8)
    lin_post_st = st_col6_to_linear(pre_cc1)
    return invert_devlmx(lin_post_st, st_lmx, sony_hue=True)


def linear_srgb_to_camera_linear(
    rgb_lin_srgb: np.ndarray,
    *,
    illum: int = 1,
    cc1_weights: tuple[int, int, int, int] | None = None,
) -> np.ndarray:
    """Map scene-linear sRGB (1.0=diffuse white, up to 4.0+ HDR) to Sony ST camera linear RGB."""
    x_in = np.maximum(np.asarray(rgb_lin_srgb, dtype=np.float64), 0.0)
    weights = _illum_to_cc1_weights(illum) if cc1_weights is None else cc1_weights
    st_raw8 = cc1_3x8_to_raw8(CC1_ST_STILL_3X8, weights)
    st_lmx = np.asarray(DEVLMX_ST_STILL_3X16X6[illum], dtype=np.float64)

    peak = np.max(x_in, axis=-1, keepdims=True)
    hdr_scale = np.where(peak > 1.8, peak / 1.8, 1.0)
    x_norm = x_in / hdr_scale

    srgb_st = apply_devgma(x_norm, np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.float64))
    pre_cc1 = invert_rgb_to_ycbcr_cc1(rgb_to_ycbcr_sony(srgb_st), st_raw8)
    lin_post_st = st_col6_to_linear(pre_cc1)
    return np.clip(invert_devlmx(lin_post_st, st_lmx, sony_hue=True) * hdr_scale, 0.0, 4.0)


def simulate_clk_from_camera_linear(
    x_cam: np.ndarray,
    recipe: ClkRecipe,
    *,
    illum: int = 1,
    adobe_rgb: bool = False,
    cc1_weights: tuple[int, int, int, int] | None = None,
) -> np.ndarray:
    """Run full ILCE-7M4 hardware CamDev pipeline from white-balanced camera linear RGB.

    Always applies hardware CC1 (recipe.cc1_3x8 if FLAG_ENABLE_CC1 is active and non-zero,
    otherwise Sony ST's native CC1_ST_STILL_3X8 which remains active on camera hardware).
    """
    weights = _illum_to_cc1_weights(illum) if cc1_weights is None else cc1_weights
    if recipe.flags & FLAG_ENABLE_DEVLMX:
        if recipe.devlmx_3x16x6.ndim == 3:
            bank = illum if (recipe.flags & FLAG_LMX_3ILLUM) else 0
            c6 = recipe.devlmx_3x16x6[bank]
        else:
            c6 = recipe.devlmx_16x6
    else:
        c6 = np.asarray(DEVLMX_ST_STILL_3X16X6[illum], dtype=np.float64)
    x_rec = apply_devlmx(x_cam, c6, adobe_rgb=adobe_rgb, sony_hue=True)
    return _apply_devgma_and_post_cc1(x_rec, recipe, illum=illum, cc1_weights=weights)


def simulate_clk(
    rgb_lin: np.ndarray,
    recipe: ClkRecipe,
    *,
    adobe_rgb: bool = False,
    illum: int = 0,
    white_x: int = DEVGMA_WHITE_X,
    cc1_weights: tuple[int, int, int, int] | None = None,
) -> np.ndarray:
    """Simulate full CamDev Creative Look pipeline: linear RGB (1.0=white_x) -> display sRGB [0, 1].

    When FLAG_ENABLE_CC1 is active with non-zero CC1 coefficients, models the hardware
    DevYc (ZcTaskRGB2YCC) quadrant shear & chroma gain stage before DevLut.
    """
    use_cc1 = _has_active_cc1(recipe)
    x = np.asarray(rgb_lin, dtype=np.float64)
    if recipe.flags & FLAG_ENABLE_DEVLMX:
        if recipe.devlmx_3x16x6.ndim == 3:
            bank = illum if (recipe.flags & FLAG_LMX_3ILLUM) else 0
            c6 = recipe.devlmx_3x16x6[bank]
        else:
            c6 = recipe.devlmx_16x6
        x = apply_devlmx(x, c6, adobe_rgb=adobe_rgb, sony_hue=True)
    elif adobe_rgb:
        x = np.clip(x @ _M_ADOBERGB.T, 0.0, 4.0)

    if use_cc1:
        return _apply_devgma_and_post_cc1(
            x, recipe, illum=illum, white_x=white_x, cc1_weights=cc1_weights
        )

    if recipe.flags & FLAG_ENABLE_DEVGMA:
        rgb_disp = apply_devgma(x, recipe.devgma_y129, recipe.devgma_shift12, white_x=white_x)
    else:
        rgb_disp = apply_devgma(x, np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.float64), white_x=white_x)

    if recipe.flags & FLAG_ENABLE_DEVLUT:
        ycc = rgb_to_ycbcr_bt601(rgb_disp)
        ycc = apply_devlut(
            ycc,
            recipe.devlut_3x405,
            gain_y=recipe.gain_y,
            gain_c=recipe.gain_c,
            conv_sd=bool(recipe.flags & FLAG_DEVLUT_CONV_SD),
        )
        if recipe.flags & FLAG_MONOCHROME:
            ycc = ycc.copy()
            ycc[..., 1] = 0.0
            ycc[..., 2] = 0.0
        rgb_disp = ycbcr_to_rgb_bt601(ycc)
    elif recipe.flags & FLAG_MONOCHROME:
        y = 0.299 * rgb_disp[..., 0] + 0.587 * rgb_disp[..., 1] + 0.114 * rgb_disp[..., 2]
        rgb_disp = np.stack([y, y, y], axis=-1)

    return np.clip(rgb_disp, 0.0, 1.0)


def simulate_clk_on_st_srgb(
    rgb_srgb: np.ndarray,
    recipe: ClkRecipe,
    *,
    illum: int = 1,
    adobe_rgb: bool = False,
    cc1_weights: tuple[int, int, int, int] | None = None,
    pre_x_cam: np.ndarray | None = None,
) -> np.ndarray:
    """Simulate applying a hardware .clk recipe on top of a Sony ST sRGB image.

    Uses the unified ILCE-7M4 hardware ISP model: inverts Sony ST's full chain
    (YCC2RGB -> CC1_ST -> DevGma_ST -> DevLmx_ST) into white-balanced camera linear RGB,
    then runs the target recipe's DevLmx -> DevGma -> CC1 (recipe or stock ST) -> DevLut -> YCC2RGB.
    """
    x_cam = (
        pre_x_cam
        if pre_x_cam is not None
        else st_srgb_to_camera_linear(rgb_srgb, illum=illum, cc1_weights=cc1_weights)
    )
    return simulate_clk_from_camera_linear(
        x_cam, recipe, illum=illum, adobe_rgb=adobe_rgb, cc1_weights=cc1_weights
    )


def simulate_clk_on_linear_srgb(
    rgb_lin_srgb: np.ndarray,
    recipe: ClkRecipe,
    *,
    illum: int = 1,
    adobe_rgb: bool = False,
    cc1_weights: tuple[int, int, int, int] | None = None,
    pre_x_cam: np.ndarray | None = None,
) -> np.ndarray:
    """Simulate a .clk recipe on scene-linear sRGB (1.0 = 100% diffuse white, up to 4.0+ HDR).

    Intended for S-Log3/S-Gamut3.Cine -> Rec.709 3D-LUT export and F-Log2 verification:
    maps scene-linear sRGB through Sony ST's inverse into camera linear RGB while preserving
    HDR highlight headroom above 1.0, then runs the unified hardware CamDev pipeline.
    """
    x_cam = (
        pre_x_cam
        if pre_x_cam is not None
        else linear_srgb_to_camera_linear(rgb_lin_srgb, illum=illum, cc1_weights=cc1_weights)
    )
    return simulate_clk_from_camera_linear(
        x_cam, recipe, illum=illum, adobe_rgb=adobe_rgb, cc1_weights=cc1_weights
    )
