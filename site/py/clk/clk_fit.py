"""Joint optimizer converting .cube 3D-LUTs or LR/PS HALD CLUTs to 2 KB .clk recipes.

Optimization pipeline (pure NumPy, ~50 ms per recipe):
  Stage 1 (DevGma): Exact 129-knot neutral luminance curve in [0, 1.0] + smooth +1 EV
                    highlight roll-off shoulder in (1.0, 2.0] matching hardware x=32768..65536.
  Stage 2 (DevLmx): Perceptually weighted 16-sector Q10 regularized least squares
                    (3 decoupled 32x32 linear systems with circular smoothness + 2-step
                    Gauss-Newton refinement in display-RGB space).
  Stage 3 (DevLut): Global 5x9x9 nonlinear chroma-companded residual least squares
                    (3 decoupled 405x405 linear systems with 3D Laplacian smoothness).

CLI examples:
  python -B -m tools.clk.clk_fit --gen-hald hald8.png --level 8
  python -B -m tools.clk.clk_fit --cube film.cube --out film.clk --name Film01
  python -B -m tools.clk.clk_fit --hald lr_exported.png --out lr_look.clk --name LRLook
  python -B -m tools.clk.clk_fit --clk film.clk --preview-in test.jpg --preview-out out.jpg
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import Callable

import numpy as np
from PIL import Image

from .camdev_sim import (
    apply_devgma,
    apply_devlmx,
    cc1_3x8_to_raw8,
    compose_devlmx_3illum,
    default_daylight_illum,
    delta_e_2000,
    devlmx_sector_weights,
    devlut_compand_chroma,
    invert_rgb_to_ycbcr_cc1,
    linear_to_srgb,
    relative_devlmx_16x6,
    rgb_to_ycbcr_bt601,
    rgb_to_ycbcr_cc1,
    rgb_to_ycbcr_sony,
    simulate_clk,
    simulate_clk_on_st_srgb,
    sony_devlmx_hue_sector_pos,
    srgb_to_linear,
    st_col6_to_linear,
    st_srgb_to_camera_linear,
    ycbcr_to_rgb_sony,
)
from .clk_format import (
    ClkRecipe,
    FLAG_ENABLE_DEVGMA,
    FLAG_ENABLE_DEVLMX,
    FLAG_ENABLE_DEVLUT,
    FLAG_LMX_3ILLUM,
    FLAG_MONOCHROME,
)
from .rom_tables import (
    CC1_ST_STILL_3X8,
    DEVGMA_FL_STILL_COL6_Y129,
    DEVGMA_SHIFT_STILL,
    DEVGMA_ST_STILL_COL6_Y129,
    DEVGMA_UNIT_Q17,
    DEVGMA_WHITE_X,
    DEVLMX_ST_STILL_3X16X6,
    DEVYC_BT601_Q11,
    devgma_knots_x,
)

_KR_601, _KG_601, _KB_601 = (w / 2048.0 for w in DEVYC_BT601_Q11)


# ---------------------------------------------------------------------------
# .cube 3D-LUT parser & evaluator
# ---------------------------------------------------------------------------

@dataclass
class CubeLut3D:
    size: int
    table: np.ndarray  # shape (N, N, N, 3) indexed [r, g, b]
    domain_min: np.ndarray
    domain_max: np.ndarray
    title: str = ""

    def evaluate(self, rgb: np.ndarray) -> np.ndarray:
        """Trilinear evaluation of 3D .cube LUT on rgb [..., 3]."""
        x = np.asarray(rgb, dtype=np.float64)
        span = np.maximum(self.domain_max - self.domain_min, 1e-12)
        u = np.clip((x - self.domain_min) / span, 0.0, 1.0) * (self.size - 1)
        i0 = np.minimum(np.floor(u).astype(np.int32), self.size - 2)
        f = u - i0
        r0, g0, b0 = i0[..., 0], i0[..., 1], i0[..., 2]
        fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]

        t = self.table
        c000 = t[r0, g0, b0]
        c001 = t[r0, g0, b0 + 1]
        c010 = t[r0, g0 + 1, b0]
        c011 = t[r0, g0 + 1, b0 + 1]
        c100 = t[r0 + 1, g0, b0]
        c101 = t[r0 + 1, g0, b0 + 1]
        c110 = t[r0 + 1, g0 + 1, b0]
        c111 = t[r0 + 1, g0 + 1, b0 + 1]

        c00 = c000 * (1.0 - fb) + c001 * fb
        c01 = c010 * (1.0 - fb) + c011 * fb
        c10 = c100 * (1.0 - fb) + c101 * fb
        c11 = c110 * (1.0 - fb) + c111 * fb
        c0 = c00 * (1.0 - fg) + c01 * fg
        c1 = c10 * (1.0 - fg) + c11 * fg
        return np.clip(c0 * (1.0 - fr) + c1 * fr, 0.0, 1.0)


def load_cube_3d(path: str | Path) -> CubeLut3D:
    """Parse standard Adobe/Resolve 3D .cube file (R fastest -> [r, g, b] array)."""
    title = ""
    size = 0
    domain_min = np.array([0.0, 0.0, 0.0], dtype=np.float64)
    domain_max = np.array([1.0, 1.0, 1.0], dtype=np.float64)
    rows: list[tuple[float, float, float]] = []

    for raw in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # Parse TITLE before stripping trailing '#' comments so quoted titles like "Kodak #1" stay intact
        if stripped.upper().startswith("TITLE") and (len(stripped) == 5 or stripped[5].isspace()):
            rest = stripped[5:].strip()
            if rest.startswith('"'):
                end_q = rest.find('"', 1)
                title = rest[1:end_q] if end_q != -1 else rest[1:]
            else:
                title = rest.split("#", 1)[0].strip()
            continue
        line = stripped.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        key = parts[0].upper()
        if key == "LUT_3D_SIZE":
            if len(parts) < 2:
                raise ValueError(f"Malformed LUT_3D_SIZE line: {raw!r}")
            size = int(parts[1])
        elif key == "LUT_1D_SIZE":
            raise ValueError("1D .cube LUTs are not supported directly; provide a 3D .cube or HALD CLUT")
        elif key == "DOMAIN_MIN":
            if len(parts) < 4:
                raise ValueError(f"Malformed DOMAIN_MIN line: {raw!r}")
            domain_min = np.array([float(v) for v in parts[1:4]], dtype=np.float64)
        elif key == "DOMAIN_MAX":
            if len(parts) < 4:
                raise ValueError(f"Malformed DOMAIN_MAX line: {raw!r}")
            domain_max = np.array([float(v) for v in parts[1:4]], dtype=np.float64)
        elif key == "LUT_3D_INPUT_RANGE":
            if len(parts) < 3:
                raise ValueError(f"Malformed LUT_3D_INPUT_RANGE line: {raw!r}")
            lo, hi = float(parts[1]), float(parts[2])
            domain_min = np.array([lo, lo, lo], dtype=np.float64)
            domain_max = np.array([hi, hi, hi], dtype=np.float64)
        elif len(parts) == 3:
            try:
                rows.append((float(parts[0]), float(parts[1]), float(parts[2])))
            except ValueError:
                pass

    if size < 2 or size > 256 or len(rows) != size ** 3:
        raise ValueError(f"Invalid 3D .cube {path}: size={size}, entries={len(rows)}")
    if not (np.all(np.isfinite(domain_min)) and np.all(np.isfinite(domain_max)) and np.all(domain_max > domain_min)):
        raise ValueError(f"Invalid DOMAIN_MIN/DOMAIN_MAX in {path}: min={domain_min}, max={domain_max}")
    # Standard .cube order: R varies fastest, then G, then B -> reshape (B, G, R, 3) then transpose
    arr = np.asarray(rows, dtype=np.float64).reshape(size, size, size, 3)
    table = np.transpose(arr, (2, 1, 0, 3)).copy()
    return CubeLut3D(size=size, table=table, domain_min=domain_min, domain_max=domain_max, title=title)


# ---------------------------------------------------------------------------
# HALD CLUT generator & loader (Adobe Lightroom / Photoshop / Camera Raw)
# ---------------------------------------------------------------------------

def generate_hald_array(level: int = 8) -> np.ndarray:
    """Generate identity Hald CLUT RGB float64 array of shape (level^3, level^3, 3)."""
    if level < 2 or level > 16:
        raise ValueError(f"HALD level must be in 2..16, got {level}")
    n = level * level  # grid size per channel (e.g. level=8 -> 64^3)
    side = level ** 3  # image width/height (e.g. 512x512)
    vals = np.linspace(0.0, 1.0, n, dtype=np.float64)
    # Standard Hald CLUT order: R fastest, then G, then B
    b, g, r = np.meshgrid(vals, vals, vals, indexing="ij")
    rgb = np.stack([r, g, b], axis=-1).reshape(side, side, 3)
    return rgb


def save_hald_image(path: str | Path, level: int = 8) -> Path:
    """Save an identity sRGB HALD CLUT PNG for Lightroom / Photoshop processing."""
    rgb = generate_hald_array(level)
    img8 = np.clip(np.round(rgb * 255.0), 0, 255).astype(np.uint8)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(img8, mode="RGB").save(out)
    return out


def load_hald_as_cube(path: str | Path) -> CubeLut3D:
    """Load an LR/PS-exported square HALD CLUT image (PNG/TIFF/JPG) into a CubeLut3D."""
    with Image.open(path) as raw_im:
        im = raw_im.convert("RGB")
        w, h = im.size
        if w != h:
            raise ValueError(f"HALD CLUT image must be square, got {w}x{h}")
        level = int(round(w ** (1.0 / 3.0)))
        if level ** 3 != w or level < 2:
            raise ValueError(f"Image size {w}x{h} is not a valid Hald CLUT (level^3)")
        n = level * level
        arr = np.asarray(im, dtype=np.float64) / 255.0
    # Reshape (B, G, R, 3) -> transpose to (R, G, B, 3)
    table = np.transpose(arr.reshape(n, n, n, 3), (2, 1, 0, 3)).copy()
    return CubeLut3D(
        size=n,
        table=table,
        domain_min=np.zeros(3, dtype=np.float64),
        domain_max=np.ones(3, dtype=np.float64),
        title=Path(path).stem,
    )


# ---------------------------------------------------------------------------
# Stage 1: DevGma 129-knot tone curve fit
# ---------------------------------------------------------------------------

def _validate_monotonic_tone_response(y_raw: np.ndarray) -> None:
    """Reject inverted/negative or completely flat tone curves that Sony monotonic DevGma cannot represent."""
    y = np.clip(np.asarray(y_raw, dtype=np.float64), 0.0, 1.0)
    if y.size < 2:
        return
    max_drop = float(np.max(np.maximum.accumulate(y) - y))
    if float(y[0]) > float(y[-1]) + 0.05 or max_drop > 0.35:
        raise ValueError(
            "Inverted or strongly non-monotonic tone curves (e.g. negative-to-positive inversion) "
            "are not supported by Sony hardware monotonic DevGma."
        )
    if float(np.max(y) - np.min(y)) < 1e-4:
        raise ValueError(
            "Flat/constant tone curve (zero luminance span) cannot be fitted to Sony hardware DevGma."
        )


def fit_devgma_129(
    target_fn: Callable[[np.ndarray], np.ndarray],
    *,
    input_space: str = "srgb",
    shift12: tuple[int, ...] = DEVGMA_SHIFT_STILL,
    st_base: bool | None = None,
) -> np.ndarray:
    """Fit 129-knot Q17 DevGma curve calibrated to A7M4 Still col=6 exposure scale.

    When input_space == "srgb" and st_base is True (default), evaluates target_fn
    directly on top of Sony ST Still col=6 (0xCB09E8) across all 129 hardware knots:
    an identity .cube reproduces ST col=6 bit-for-bit with 0.0 EV shift and full
    +2 EV highlight roll-off headroom.
    """
    if st_base is None:
        st_base = input_space == "srgb"

    knots_x = np.asarray(devgma_knots_x(shift12), dtype=np.float64)

    if st_base and input_space == "srgb":
        st_kx = np.asarray(devgma_knots_x(DEVGMA_SHIFT_STILL), dtype=np.float64)
        st_ky = np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.float64) / float(DEVGMA_UNIT_Q17)
        probe = np.clip(np.interp(knots_x, st_kx, st_ky), 0.0, 1.0)
        gray_rgb = np.stack([probe, probe, probe], axis=-1)
        out_rgb = np.clip(target_fn(gray_rgb), 0.0, 1.0)
        y_all = _KR_601 * out_rgb[:, 0] + _KG_601 * out_rgb[:, 1] + _KB_601 * out_rgb[:, 2]
        _validate_monotonic_tone_response(y_all)
        y_all = np.maximum.accumulate(np.clip(y_all, 0.0, 1.0))
        # Preserve exact ST_col6 Q17 peak cap (130946) when input hits plateau so identity is exact
        return np.clip(np.round(y_all * DEVGMA_UNIT_Q17), 0, 0x3FFFF).astype(np.uint32)

    x_lin = knots_x / float(DEVGMA_WHITE_X)  # 0.0 .. 4.0 (1.0 at x=16384 in col=6)
    in_range = x_lin <= 1.0 + 1e-12
    x_in = np.clip(x_lin[in_range], 0.0, 1.0)
    if input_space == "srgb":
        probe = linear_to_srgb(x_in)
    elif input_space == "linear":
        probe = x_in
    else:
        raise ValueError(f"Unsupported input_space: {input_space}")

    gray_rgb = np.stack([probe, probe, probe], axis=-1)
    out_rgb = np.clip(target_fn(gray_rgb), 0.0, 1.0)
    y_in_range = _KR_601 * out_rgb[:, 0] + _KG_601 * out_rgb[:, 1] + _KB_601 * out_rgb[:, 2]
    _validate_monotonic_tone_response(y_in_range)
    y_in_range = np.maximum.accumulate(np.clip(y_in_range, 0.0, 1.0))

    fl_norm = np.asarray(DEVGMA_FL_STILL_COL6_Y129, dtype=np.float64) / float(DEVGMA_UNIT_Q17)
    idx_white = int(np.sum(in_range)) - 1
    y_white = float(y_in_range[idx_white])
    y_peak = max(y_white, float(fl_norm[-1]))

    y_all = np.empty(129, dtype=np.float64)
    y_all[in_range] = y_in_range

    over_mask = ~in_range
    if np.any(over_mask):
        fl_over = fl_norm[over_mask]
        fl_w = float(fl_norm[idx_white])
        fl_span = max(float(fl_norm[-1]) - fl_w, 1e-6)
        t = np.clip((fl_over - fl_w) / fl_span, 0.0, 1.0)
        y_all[over_mask] = y_white + (y_peak - y_white) * t

    return np.clip(np.round(y_all * DEVGMA_UNIT_Q17), 0, 0x3FFFF).astype(np.uint32)


# ---------------------------------------------------------------------------
# Stage 2: DevLmx 16-sector linear-RGB Q10 matrix fit
# ---------------------------------------------------------------------------

def _invert_devgma_monotone(
    rgb_disp: np.ndarray,
    y129: np.ndarray,
    shift12: tuple[int, ...] = DEVGMA_SHIFT_STILL,
) -> tuple[np.ndarray, np.ndarray]:
    """Invert DevGma over active rising knots and compute local slope dy/dx for perceptual weighting."""
    knots_x = np.asarray(devgma_knots_x(shift12), dtype=np.float64) / float(DEVGMA_WHITE_X)
    knots_y = np.asarray(y129, dtype=np.float64) / float(DEVGMA_UNIT_Q17)
    plateau_idx = int(np.argmax(knots_y))
    if plateau_idx <= 0:
        # Degenerate flat/inverted curve guard: never index an empty slopes array
        x_safe = np.clip(np.asarray(rgb_disp, dtype=np.float64), 0.0, 1.0)
        return x_safe, np.full_like(x_safe, 0.15)
    kx = knots_x[: plateau_idx + 1]
    ky = knots_y[: plateau_idx + 1]
    # Strictly increasing tie-breaker for np.interp inversion
    ky_strict = ky + np.linspace(0.0, 1e-7, ky.size)
    y_clamped = np.clip(rgb_disp, ky_strict[0], ky_strict[-1])
    x_inv = np.interp(y_clamped.ravel(), ky_strict, kx).reshape(rgb_disp.shape)

    # Local derivative dy/dx at x_inv (caps extreme low-end gain)
    slopes = np.diff(ky) / np.maximum(np.diff(kx), 1e-6)
    if slopes.size == 0:
        return x_inv, np.full_like(x_inv, 0.15)
    seg_idx = np.clip(np.searchsorted(kx, x_inv, side="right") - 1, 0, slopes.size - 1)
    dydx = np.clip(slopes[seg_idx], 0.15, 8.0)
    return x_inv, dydx


def _circular_diff2_matrix(n: int = 16) -> np.ndarray:
    """First-order circular smoothness matrix D of shape (n, n): (D x)[i] = x[(i+1)%n] - x[i]."""
    D = np.zeros((n, n), dtype=np.float64)
    for i in range(n):
        D[i, i] = -1.0
        D[i, (i + 1) % n] = 1.0
    return D


def _sony_sector_weights(rgb_lin: np.ndarray) -> np.ndarray:
    pos = sony_devlmx_hue_sector_pos(rgb_lin)
    s0 = np.floor(pos).astype(np.int32) & 15
    s1 = (s0 + 1) & 15
    frac = pos - np.floor(pos)
    flat_n = s0.size
    w = np.zeros((flat_n, 16), dtype=np.float64)
    idx = np.arange(flat_n)
    w[idx, s0.ravel()] = 1.0 - frac.ravel()
    w[idx, s1.ravel()] += frac.ravel()
    return w.reshape(rgb_lin.shape[:-1] + (16,))


def fit_devlmx_16x6(
    rgb_lin_in: np.ndarray,
    rgb_disp_target: np.ndarray,
    y129: np.ndarray,
    *,
    shift12: tuple[int, ...] = DEVGMA_SHIFT_STILL,
    lam_smooth: float = 2e-3,
    lam_ridge: float = 5e-5,
    coeff_limit: int = 1024,
    gn_iters: int = 3,
    sony_hue: bool = False,
    base_lmx: np.ndarray | None = None,
    valid_mask: np.ndarray | None = None,
) -> np.ndarray:
    """Fit 16x6 Q10 DevLmx coefficients via perceptually weighted regularized least squares
    followed by Gauss-Newton refinement directly in display-RGB space.

    When base_lmx is provided, solves for delta_c6 = c6 - base_lmx with smoothness/ridge
    regularization centered at base_lmx so an identity target reproduces base_lmx bit-for-bit.
    """
    x_in = np.asarray(rgb_lin_in, dtype=np.float64).reshape(-1, 3)
    y_tgt = np.asarray(rgb_disp_target, dtype=np.float64).reshape(-1, 3)

    x_des, dydx_init = _invert_devgma_monotone(y_tgt, y129, shift12)

    # Weight down near-black or clipped channels where inversion is poorly conditioned
    y_min = float(y129[0]) / DEVGMA_UNIT_Q17
    y_max = float(np.max(y129)) / DEVGMA_UNIT_Q17
    in_interior = (y_tgt > y_min + 0.008) & (y_tgt < y_max - 0.008)
    base_w = np.where(in_interior, 1.0, 0.15)
    if valid_mask is not None:
        vm = np.asarray(valid_mask, dtype=bool).reshape(-1, 1)
        if int(np.sum(vm)) >= 256:
            base_w = np.where(vm, base_w, 0.0)
        else:
            base_w = np.where(vm, base_w, base_w * 0.05)

    w_sec = _sony_sector_weights(x_in) if sony_hue else devlmx_sector_weights(x_in)  # (N, 16)
    R, G, B = x_in[:, 0], x_in[:, 1], x_in[:, 2]
    rg = R - G
    rb = R - B
    gb = G - B
    scale = 1.0 / 1024.0

    # Design matrices A_ch of shape (N, 32) for each channel's 16x2 off-diagonal coeffs
    A_list = [
        np.hstack([w_sec * (scale * rg[:, None]),  w_sec * (scale * rb[:, None])]),   # R: c0*(R-G) + c1*(R-B)
        np.hstack([w_sec * (-scale * rg[:, None]), w_sec * (scale * gb[:, None])]),   # G: -c2*(R-G) + c3*(G-B)
        np.hstack([w_sec * (-scale * rb[:, None]), w_sec * (-scale * gb[:, None])]),  # B: -c4*(R-B) - c5*(G-B)
    ]

    D1 = _circular_diff2_matrix(16)
    # Camera-RGB (pre-CC1_ST) has ~0.5x chroma spread on both input x_cam and target pre_cc1,
    # so J^T J scales by ~(0.5^2 * 0.5^2) = 0.0625x relative to post-CC1 sRGB space.
    eff_lam_smooth = lam_smooth * (0.0625 if base_lmx is not None else 1.0)
    eff_lam_ridge = lam_ridge * (0.0625 if base_lmx is not None else 1.0)
    # Scale regularization to normalized Q10 units (1/1024)^2
    R_16 = (eff_lam_smooth * (D1.T @ D1) + eff_lam_ridge * np.eye(16)) * (scale * scale)
    Reg = np.block([[R_16, np.zeros((16, 16))], [np.zeros((16, 16)), R_16]])

    c6_base = np.zeros((16, 6), dtype=np.float64) if base_lmx is None else np.asarray(base_lmx, dtype=np.float64)
    x_base = apply_devlmx(x_in, c6_base, sony_hue=sony_hue) if base_lmx is not None else x_in
    dc6 = np.zeros((16, 6), dtype=np.float64)

    # Initial closed-form solution in gamma-inverted linear space weighted by dy/dx
    for ch in range(3):
        A = A_list[ch]
        wt = (base_w[:, ch] * (dydx_init[:, ch] ** 2))
        rhs_vec = x_des[:, ch] - x_base[:, ch]
        Aw = A * wt[:, None]
        H = A.T @ Aw + Reg * x_in.shape[0]
        g = A.T @ (wt * rhs_vec)
        sol = np.linalg.solve(H, g)
        dc6[:, 2 * ch] = sol[:16]
        dc6[:, 2 * ch + 1] = sol[16:]

    c6 = np.clip(c6_base + dc6, -coeff_limit, coeff_limit)
    dc6 = c6 - c6_base

    # Gauss-Newton refinement directly minimizing display-RGB error ||DevGma(DevLmx(x)) - y_tgt||^2
    knots_x = np.asarray(devgma_knots_x(shift12), dtype=np.float64) / float(DEVGMA_WHITE_X)
    knots_y = np.asarray(y129, dtype=np.float64) / float(DEVGMA_UNIT_Q17)
    slopes = np.diff(knots_y) / np.maximum(np.diff(knots_x), 1e-6)

    for _ in range(gn_iters):
        x_cur = apply_devlmx(x_in, c6, sony_hue=sony_hue)
        y_cur = apply_devgma(x_cur, y129, shift12)
        seg = np.clip(np.searchsorted(knots_x, x_cur, side="right") - 1, 0, slopes.size - 1)
        J_gma = slopes[seg]  # dy_disp / dx_lin
        # Zero Jacobian where x_cur is clipped outside [0, 4]
        J_gma = np.where((x_cur > 1e-5) & (x_cur < 3.999), J_gma, 0.0)
        res = y_tgt - y_cur  # (N, 3)
        for ch in range(3):
            A = A_list[ch]
            w_gn = np.sqrt(base_w[:, ch : ch + 1])
            J = A * (J_gma[:, ch : ch + 1] * w_gn)
            cur_dp = np.concatenate([dc6[:, 2 * ch], dc6[:, 2 * ch + 1]])
            H = J.T @ J + Reg * x_in.shape[0]
            g = J.T @ (res[:, ch] * w_gn[:, 0]) - (Reg * x_in.shape[0]) @ cur_dp
            step = np.linalg.solve(H, g)
            base_p = np.concatenate([c6_base[:, 2 * ch], c6_base[:, 2 * ch + 1]])
            new_p = np.clip(base_p + cur_dp + 0.8 * step, -coeff_limit, coeff_limit)
            c6[:, 2 * ch] = new_p[:16]
            c6[:, 2 * ch + 1] = new_p[16:]
            dc6[:, 2 * ch] = c6[:, 2 * ch] - c6_base[:, 2 * ch]
            dc6[:, 2 * ch + 1] = c6[:, 2 * ch + 1] - c6_base[:, 2 * ch + 1]

    return np.clip(np.round(c6), -coeff_limit, coeff_limit).astype(np.int16)


# ---------------------------------------------------------------------------
# Stage 3: DevLut 5x9x9 nonlinear chroma-companded residual 3D-LUT fit
# ---------------------------------------------------------------------------

def _build_5x9x9_laplacian() -> np.ndarray:
    """Build 3D finite-difference smoothness penalty matrix (405, 405) for 5x9x9 grid."""
    P = np.zeros((405, 405), dtype=np.float64)

    def add_edge(i: int, j: int, weight: float = 1.0) -> None:
        P[i, i] += weight
        P[j, j] += weight
        P[i, j] -= weight
        P[j, i] -= weight

    for y in range(5):
        for cb in range(9):
            for cr in range(9):
                idx = 81 * y + 9 * cb + cr
                if y + 1 < 5:
                    add_edge(idx, 81 * (y + 1) + 9 * cb + cr, 1.0)
                if cb + 1 < 9:
                    add_edge(idx, 81 * y + 9 * (cb + 1) + cr, 1.0)
                if cr + 1 < 9:
                    add_edge(idx, 81 * y + 9 * cb + (cr + 1), 1.0)
    return P


_LAPLACIAN_405 = _build_5x9x9_laplacian()


def _trilinear_basis_5x9x9(u_y: np.ndarray, u_cb: np.ndarray, u_cr: np.ndarray) -> np.ndarray:
    """Build dense trilinear interpolation weight matrix B of shape (N, 405)."""
    n = u_y.size
    gy = np.clip(u_y.ravel() / 64.0, 0.0, 4.0)
    gcb = np.clip((u_cb.ravel() + 128.0) / 32.0, 0.0, 8.0)
    gcr = np.clip((u_cr.ravel() + 128.0) / 32.0, 0.0, 8.0)

    y0 = np.minimum(np.floor(gy).astype(np.int32), 3)
    cb0 = np.minimum(np.floor(gcb).astype(np.int32), 7)
    cr0 = np.minimum(np.floor(gcr).astype(np.int32), 7)
    fy = gy - y0
    fcb = gcb - cb0
    fcr = gcr - cr0

    B = np.zeros((n, 405), dtype=np.float64)
    rows = np.arange(n)
    for dy, wy in ((0, 1.0 - fy), (1, fy)):
        for dcb, wcb in ((0, 1.0 - fcb), (1, fcb)):
            for dcr, wcr in ((0, 1.0 - fcr), (1, fcr)):
                col = 81 * (y0 + dy) + 9 * (cb0 + dcb) + (cr0 + dcr)
                B[rows, col] += wy * wcb * wcr
    return B


def fit_devlut_3x405(
    rgb_disp_pre_lut: np.ndarray,
    rgb_disp_target: np.ndarray,
    *,
    lam_smooth: float = 0.02,
    lam_ridge: float = 1e-4,
    gain_y: int = 128,
    gain_c: int = 128,
    cc1_raw8: tuple[int, ...] | list[int] | None = None,
    ycc_in_10b: np.ndarray | None = None,
    ycc_tgt_10b: np.ndarray | None = None,
) -> tuple[np.ndarray, dict[str, int]]:
    """Globally solve the 3 x 405 signed 7-bit DevLut residual vertices."""
    if ycc_in_10b is not None and ycc_tgt_10b is not None:
        ycc_in = np.asarray(ycc_in_10b, dtype=np.float64).reshape(-1, 3)
        ycc_tgt = np.asarray(ycc_tgt_10b, dtype=np.float64).reshape(-1, 3)
        rgb_in_disp = ycbcr_to_rgb_sony(ycc_in)
        rgb_tgt_disp = ycbcr_to_rgb_sony(ycc_tgt)
    elif cc1_raw8 is not None:
        ycc_in = rgb_to_ycbcr_cc1(rgb_disp_pre_lut.reshape(-1, 3), cc1_raw8)
        rgb_tgt_disp = np.clip(rgb_disp_target.reshape(-1, 3), 0.0, 1.0)
        ycc_tgt = rgb_to_ycbcr_sony(rgb_tgt_disp)
        rgb_in_disp = ycbcr_to_rgb_sony(ycc_in)
    else:
        ycc_in = rgb_to_ycbcr_bt601(rgb_disp_pre_lut.reshape(-1, 3))
        rgb_tgt_disp = np.clip(rgb_disp_target.reshape(-1, 3), 0.0, 1.0)
        ycc_tgt = rgb_to_ycbcr_bt601(rgb_tgt_disp)
        rgb_in_disp = None

    # Exclude points where both pre-LUT RGB and target RGB clip on the same channel boundary:
    # computing YCbCr from clipped RGB loses the true unclipped Y/Cb/Cr coordinates and injects
    # huge spurious residuals that distort neighboring interior LUT vertices.
    if rgb_in_disp is not None:
        both_clipped = np.any(
            ((rgb_tgt_disp <= 1e-4) & (rgb_in_disp <= 1e-4))
            | ((rgb_tgt_disp >= 1.0 - 1e-4) & (rgb_in_disp >= 1.0 - 1e-4)),
            axis=-1,
        )
        keep = ~both_clipped
        if int(np.sum(keep)) >= 256:
            ycc_in = ycc_in[keep]
            ycc_tgt = ycc_tgt[keep]

    u_y = np.clip(ycc_in[:, 0] * 0.25, 0.0, 256.0)
    u_cb = devlut_compand_chroma(ycc_in[:, 1])
    u_cr = devlut_compand_chroma(ycc_in[:, 2])

    u_cb_t = devlut_compand_chroma(ycc_tgt[:, 1])
    u_cr_t = devlut_compand_chroma(ycc_tgt[:, 2])

    if gain_y <= 0 or gain_c <= 0:
        raise ValueError(f"gain_y and gain_c must be positive for DevLut fitting (got gain_y={gain_y}, gain_c={gain_c})")
    sy = 4.0 * (gain_y / 128.0)
    sc = 0.75 * (gain_c / 128.0)
    targets = [
        (ycc_tgt[:, 0] - ycc_in[:, 0]) / sy,
        (u_cb_t - u_cb) / sc,
        (u_cr_t - u_cr) / sc,
    ]

    B = _trilinear_basis_5x9x9(u_y, u_cb, u_cr)
    BtB = B.T @ B
    # Scale Laplacian smoothly relative to average vertex occupancy
    avg_occ = max(float(B.shape[0]) / 405.0, 1.0)
    H = BtB + (lam_smooth * avg_occ) * _LAPLACIAN_405 + (lam_ridge * avg_occ) * np.eye(405)

    lut = np.zeros((3, 405), dtype=np.int8)
    clipped_counts = {}
    for ch, name in enumerate(("dY", "dCb", "dCr")):
        raw = np.linalg.solve(H, B.T @ targets[ch])
        rounded = np.round(raw)
        clipped_counts[name] = int(np.sum((rounded < -64) | (rounded > 63)))
        lut[ch] = np.clip(rounded, -64, 63).astype(np.int8)

    return lut, clipped_counts


# ---------------------------------------------------------------------------
# End-to-end Joint Fitter + Evaluation Metrics
# ---------------------------------------------------------------------------

def build_training_grid(grid_size: int = 17, extra_gray: int = 65) -> np.ndarray:
    """Build sRGB [0, 1] training sample grid + extra neutral gray ramp."""
    lin = np.linspace(0.0, 1.0, grid_size, dtype=np.float64)
    r, g, b = np.meshgrid(lin, lin, lin, indexing="ij")
    pts = np.stack([r, g, b], axis=-1).reshape(-1, 3)
    if extra_gray > 0:
        gv = np.linspace(0.0, 1.0, extra_gray, dtype=np.float64)
        gray = np.stack([gv, gv, gv], axis=-1)
        pts = np.vstack([pts, gray])
    return pts


_NEUTRAL65_SRGB = np.repeat(np.linspace(0.04, 0.96, 65, dtype=np.float64)[:, None], 3, axis=-1)

_SKIN12_SRGB = np.array([
    [0.45, 0.32, 0.26], [0.76, 0.58, 0.51], [0.85, 0.69, 0.60],
    [0.64, 0.45, 0.36], [0.33, 0.22, 0.17], [0.91, 0.78, 0.70],
    [0.54, 0.37, 0.28], [0.71, 0.52, 0.41], [0.80, 0.63, 0.50],
    [0.60, 0.44, 0.38], [0.40, 0.27, 0.21], [0.88, 0.72, 0.64],
], dtype=np.float64)


def evaluate_fit(
    rgb_eval: np.ndarray,
    rgb_tgt_eval: np.ndarray,
    recipe: ClkRecipe,
    *,
    st_base: bool = True,
    illum: int = 1,
    pre_x_cam: np.ndarray | None = None,
    target_fn: Callable[[np.ndarray], np.ndarray] | None = None,
    input_space: str = "srgb",
) -> dict[str, float]:
    """Compute CIEDE2000 & RGB RMSE metrics (including neutral gray & skin-tone probes)."""
    if st_base:
        pred = simulate_clk_on_st_srgb(rgb_eval, recipe, illum=illum, pre_x_cam=pre_x_cam)
    else:
        pred = simulate_clk(rgb_eval, recipe, illum=illum)
    de = delta_e_2000(pred, rgb_tgt_eval)
    rgb_err = np.sqrt(np.mean((pred - rgb_tgt_eval) ** 2)) * 255.0
    out: dict[str, float] = {
        "de2000_mean": round(float(np.mean(de)), 4),
        "de2000_median": round(float(np.median(de)), 4),
        "de2000_p95": round(float(np.percentile(de, 95)), 4),
        "de2000_p99": round(float(np.percentile(de, 99)), 4),
        "de2000_max": round(float(np.max(de)), 4),
        "rgb8_rmse": round(float(rgb_err), 3),
    }
    if target_fn is not None:
        if st_base:
            neu_in = _NEUTRAL65_SRGB if input_space == "srgb" else st_col6_to_linear(_NEUTRAL65_SRGB)
            sk_in = _SKIN12_SRGB if input_space == "srgb" else st_col6_to_linear(_SKIN12_SRGB)
            de_neu = delta_e_2000(
                simulate_clk_on_st_srgb(_NEUTRAL65_SRGB, recipe, illum=illum),
                np.clip(target_fn(neu_in), 0.0, 1.0),
            )
            de_sk = delta_e_2000(
                simulate_clk_on_st_srgb(_SKIN12_SRGB, recipe, illum=illum),
                np.clip(target_fn(sk_in), 0.0, 1.0),
            )
        else:
            neu_lin = srgb_to_linear(_NEUTRAL65_SRGB)
            sk_lin = srgb_to_linear(_SKIN12_SRGB)
            neu_in = _NEUTRAL65_SRGB if input_space == "srgb" else neu_lin
            sk_in = _SKIN12_SRGB if input_space == "srgb" else sk_lin
            de_neu = delta_e_2000(
                simulate_clk(neu_lin, recipe, illum=illum),
                np.clip(target_fn(neu_in), 0.0, 1.0),
            )
            de_sk = delta_e_2000(
                simulate_clk(sk_lin, recipe, illum=illum),
                np.clip(target_fn(sk_in), 0.0, 1.0),
            )
        out["neutral_gray_de2000_mean"] = round(float(np.mean(de_neu)), 4)
        out["neutral_gray_de2000_max"] = round(float(np.max(de_neu)), 4)
        out["skin_tone_de2000_mean"] = round(float(np.mean(de_sk)), 4)
        out["skin_tone_de2000_max"] = round(float(np.max(de_sk)), 4)
    else:
        spread = np.max(rgb_eval, axis=-1) - np.min(rgb_eval, axis=-1)
        neu_mask = spread < 1e-6
        if np.any(neu_mask):
            out["neutral_gray_de2000_mean"] = round(float(np.mean(de[neu_mask])), 4)
            out["neutral_gray_de2000_max"] = round(float(np.max(de[neu_mask])), 4)
    return out


def fit_clk_recipe(
    target_fn: Callable[[np.ndarray], np.ndarray],
    *,
    name: str = "CustomLook",
    input_space: str = "srgb",
    train_grid: int = 17,
    eval_grid: int = 21,
    use_devlmx: bool = True,
    use_devlut: bool = True,
    lmx_smooth: float = 2e-3,
    lut_smooth: float = 0.02,
    st_base: bool | None = None,
) -> tuple[ClkRecipe, dict[str, object]]:
    """Fit a complete 2,560 B ClkRecipe from any RGB->RGB target mapping.

    When input_space == "srgb" and st_base is True (default), fits the target LUT
    through Sony A7M4's verified ST Still hardware chain (DevLmx_ST + col=6 DevGma
    + stock ST CC1_ST_STILL_3X8 + DevLut) so an identity .cube matches native ST
    bit-for-bit and fitted .clk files account for hardware ST CC1 chroma gain/shear.
    """
    if st_base is None:
        st_base = input_space == "srgb"

    pts_srgb = build_training_grid(train_grid, extra_gray=65)

    # Stage 1: DevGma 129-knot curve (neutral gray axis is CC1/DevLmx-invariant)
    y129 = fit_devgma_129(target_fn, input_space=input_space, st_base=st_base)
    flags = FLAG_ENABLE_DEVGMA

    if st_base and input_space == "srgb":
        st_raw8 = cc1_3x8_to_raw8(CC1_ST_STILL_3X8, (0, 1024, 0, 0))
        st_lmx_day = np.asarray(DEVLMX_ST_STILL_3X16X6[1], dtype=np.float64)
        st_y129 = np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.float64)
        # Round-trip pts_srgb through x_cam -> exact ST forward pass so every training pair
        # is physically realizable in positive camera RGB and an identity LUT yields exact zero delta.
        x_cam = st_srgb_to_camera_linear(pts_srgb, illum=1)
        pre_cc1_st = apply_devgma(apply_devlmx(x_cam, st_lmx_day, sony_hue=True), st_y129)
        pts_in = ycbcr_to_rgb_sony(rgb_to_ycbcr_cc1(pre_cc1_st, st_raw8))
        y_tgt = np.clip(target_fn(pts_in), 0.0, 1.0)
        pre_cc1_tgt = invert_rgb_to_ycbcr_cc1(rgb_to_ycbcr_sony(y_tgt), st_raw8)
        unclipped_tgt = np.all((y_tgt > 0.005) & (y_tgt < 0.995), axis=-1)

        # Stage 2: DevLmx 16x6 in pre-CC1 hardware camera-RGB space
        if use_devlmx:
            c6_day = fit_devlmx_16x6(
                x_cam,
                pre_cc1_tgt,
                y129,
                lam_smooth=lmx_smooth,
                coeff_limit=2048,
                sony_hue=True,
                base_lmx=st_lmx_day,
                valid_mask=unclipped_tgt,
            )
            c6_rel = np.round(relative_devlmx_16x6(c6_day, st_lmx_day)).astype(np.int16)
            lmx3 = compose_devlmx_3illum(c6_rel, DEVLMX_ST_STILL_3X16X6)
            lmx3[1] = c6_day
            x_after_lmx = apply_devlmx(x_cam, c6_day, sony_hue=True)
            flags |= FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM
        else:
            c6_rel = np.zeros((16, 6), dtype=np.int16)
            lmx3 = np.asarray(DEVLMX_ST_STILL_3X16X6, dtype=np.int16).copy()
            x_after_lmx = apply_devlmx(x_cam, st_lmx_day, sony_hue=True)

        rgb_pre_cc1 = apply_devgma(x_after_lmx, y129)

        # Stage 3: DevLut 5x9x9 in post-CC1_ST hardware YCbCr space
        clipped = {"dY": 0, "dCb": 0, "dCr": 0}
        if use_devlut:
            lut, clipped = fit_devlut_3x405(rgb_pre_cc1, y_tgt, lam_smooth=lut_smooth, cc1_raw8=st_raw8)
            flags |= FLAG_ENABLE_DEVLUT
        else:
            lut = np.zeros((3, 405), dtype=np.int8)

        # Auto-enable hardware FLAG_MONOCHROME when the target LUT is strictly achromatic
        is_pure_mono = float(np.max(np.max(y_tgt, axis=-1) - np.min(y_tgt, axis=-1))) < 0.005
        if is_pure_mono:
            flags |= FLAG_MONOCHROME
    else:
        pts_lin = st_col6_to_linear(pts_srgb) if st_base else srgb_to_linear(pts_srgb)
        pts_in = pts_srgb if input_space == "srgb" else pts_lin
        y_tgt = np.clip(target_fn(pts_in), 0.0, 1.0)

        if use_devlmx:
            c6_rel = fit_devlmx_16x6(pts_lin, y_tgt, y129, lam_smooth=lmx_smooth)
            x_after_lmx = apply_devlmx(pts_lin, c6_rel)
            lmx3 = np.broadcast_to(c6_rel[None, :, :], (3, 16, 6)).copy()
            flags |= FLAG_ENABLE_DEVLMX
        else:
            c6_rel = np.zeros((16, 6), dtype=np.int16)
            lmx3 = np.zeros((3, 16, 6), dtype=np.int16)
            x_after_lmx = pts_lin

        rgb_pre_lut = apply_devgma(x_after_lmx, y129)
        clipped = {"dY": 0, "dCb": 0, "dCr": 0}
        if use_devlut:
            lut, clipped = fit_devlut_3x405(rgb_pre_lut, y_tgt, lam_smooth=lut_smooth)
            flags |= FLAG_ENABLE_DEVLUT
        else:
            lut = np.zeros((3, 405), dtype=np.int8)

        is_pure_mono = float(np.max(np.max(y_tgt, axis=-1) - np.min(y_tgt, axis=-1))) < 0.005
        if is_pure_mono:
            flags |= FLAG_MONOCHROME

    recipe = ClkRecipe(
        name=name,
        flags=flags,
        devgma_y129=y129,
        devlmx_3x16x6=lmx3,
        devlut_3x405=lut,
    )

    # Evaluate on an independent denser hold-out grid
    ev_srgb = build_training_grid(eval_grid, extra_gray=0)
    ev_lin = st_col6_to_linear(ev_srgb) if st_base else srgb_to_linear(ev_srgb)
    ev_in = ev_srgb if input_space == "srgb" else ev_lin
    ev_tgt = np.clip(target_fn(ev_in), 0.0, 1.0)

    ev_x_cam = st_srgb_to_camera_linear(ev_srgb, illum=1) if st_base else None
    metrics = evaluate_fit(
        ev_srgb if st_base else ev_lin,
        ev_tgt,
        recipe,
        st_base=st_base,
        illum=1,
        pre_x_cam=ev_x_cam,
    )

    # Multi-candidate validation selection (P1-1): compare initial lmx_smooth against strongly
    # regularized DevLmx (0.5 / 1.0) and stock-ST fallback (no custom DevLmx) using hold-out
    # full-gamut error + skin-tone accuracy so high-saturation LUTs never oscillate into skin
    # tones while clean matrix/native Sony looks keep full DevLmx precision.
    if (
        st_base
        and input_space == "srgb"
        and use_devlmx
        and use_devlut
        and not is_pure_mono
        and int(np.max(np.abs(c6_rel))) > 0
    ):
        skin_tgt = np.clip(target_fn(_SKIN12_SRGB), 0.0, 1.0)
        skin_x_cam = st_srgb_to_camera_linear(_SKIN12_SRGB, illum=1)

        def _cand_score(rec_c: ClkRecipe, m_c: dict[str, float]) -> tuple[float, float]:
            skin_pred = simulate_clk_on_st_srgb(_SKIN12_SRGB, rec_c, illum=1, pre_x_cam=skin_x_cam)
            skin_de = float(np.mean(delta_e_2000(skin_pred, skin_tgt)))
            return m_c["de2000_mean"] + 0.35 * skin_de + 0.04 * m_c["de2000_max"], skin_de

        base_score, best_skin = _cand_score(recipe, metrics)
        candidates: list[tuple[ClkRecipe, int, np.ndarray, np.ndarray, np.ndarray, dict[str, int], dict[str, float]]] = []

        # Strongly regularized DevLmx candidates prevent high-leverage sector 4..6 oscillation.
        # Fast-path skip when initial fit already achieves clean skin accuracy & smooth coefficients
        # (avoids 2 extra DevLmx+DevLut rounds in browser Pyodide WASM on well-behaved LUTs).
        if best_skin > 1.0 or int(np.max(np.abs(c6_rel))) > 150:
            extra_lams = [lam for lam in (0.5, 1.0) if lmx_smooth < lam * 0.5]
        else:
            extra_lams = []
        for lam_cand in extra_lams:
            c6_d = fit_devlmx_16x6(
                x_cam,
                pre_cc1_tgt,
                y129,
                lam_smooth=lam_cand,
                coeff_limit=2048,
                sony_hue=True,
                base_lmx=st_lmx_day,
                valid_mask=unclipped_tgt,
            )
            c6_r = np.round(relative_devlmx_16x6(c6_d, st_lmx_day)).astype(np.int16)
            lmx_c = compose_devlmx_3illum(c6_r, DEVLMX_ST_STILL_3X16X6)
            lmx_c[1] = c6_d
            rgb_pre_c = apply_devgma(apply_devlmx(x_cam, c6_d, sony_hue=True), y129)
            lut_c, clip_c = fit_devlut_3x405(rgb_pre_c, y_tgt, lam_smooth=lut_smooth, cc1_raw8=st_raw8)
            rec_c = ClkRecipe(
                name=name,
                flags=flags,
                devgma_y129=y129,
                devlmx_3x16x6=lmx_c,
                devlut_3x405=lut_c,
            )
            m_c = evaluate_fit(ev_srgb, ev_tgt, rec_c, st_base=True, illum=1, pre_x_cam=ev_x_cam)
            candidates.append((rec_c, flags, c6_r, lmx_c, lut_c, clip_c, m_c))

        # No-DevLmx (stock ST DevLmx + DevLut) fallback candidate
        rgb_pre_st = apply_devgma(apply_devlmx(x_cam, st_lmx_day, sony_hue=True), y129)
        lut_no_lmx, clipped_no_lmx = fit_devlut_3x405(
            rgb_pre_st, y_tgt, lam_smooth=lut_smooth, cc1_raw8=st_raw8
        )
        flags_no_lmx = flags & ~(FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM)
        lmx_no = np.asarray(DEVLMX_ST_STILL_3X16X6, dtype=np.int16).copy()
        rec_no_lmx = ClkRecipe(
            name=name,
            flags=flags_no_lmx,
            devgma_y129=y129,
            devlmx_3x16x6=lmx_no,
            devlut_3x405=lut_no_lmx,
        )
        metrics_no_lmx = evaluate_fit(ev_srgb, ev_tgt, rec_no_lmx, st_base=True, illum=1, pre_x_cam=ev_x_cam)
        candidates.append((
            rec_no_lmx,
            flags_no_lmx,
            np.zeros((16, 6), dtype=np.int16),
            lmx_no,
            lut_no_lmx,
            clipped_no_lmx,
            metrics_no_lmx,
        ))

        # Order-independent global argmin over candidates, compared once against baseline with hysteresis
        scored = [(_cand_score(c[0], c[6])[0], c) for c in candidates]
        best_cand_score, best_cand = min(scored, key=lambda pair: pair[0])
        if best_cand_score + 0.02 < base_score:
            recipe, flags, c6_rel, lmx3, lut, clipped, metrics = best_cand

    # Populate full neutral gray & skin-tone metrics on the final selected recipe (P0-2)
    metrics = evaluate_fit(
        ev_srgb if st_base else ev_lin,
        ev_tgt,
        recipe,
        st_base=st_base,
        illum=1,
        pre_x_cam=ev_x_cam,
        target_fn=target_fn,
        input_space=input_space,
    )
    report: dict[str, object] = {
        "name": name,
        "input_space": input_space,
        "st_base": st_base,
        "flags": hex(flags),
        "devlmx_rel_range": [int(c6_rel.min()), int(c6_rel.max())],
        "devlmx_range": [int(lmx3.min()), int(lmx3.max())],
        "devlut_range": {
            "dY": [int(lut[0].min()), int(lut[0].max())],
            "dCb": [int(lut[1].min()), int(lut[1].max())],
            "dCr": [int(lut[2].min()), int(lut[2].max())],
        },
        "devlut_clipped_vertices": clipped,
        "eval_grid": f"{eval_grid}^3 ({ev_srgb.shape[0]} colors)",
        "metrics": metrics,
    }
    return recipe, report


def apply_clk_to_image(in_path: str | Path, out_path: str | Path, recipe: ClkRecipe, *, st_base: bool = True) -> Path:
    """Apply a .clk recipe to an sRGB image using the CamDev hardware simulator."""
    with Image.open(in_path) as raw_im:
        im = raw_im.convert("RGB")
        arr = np.asarray(im, dtype=np.float64) / 255.0
    day_illum = default_daylight_illum(recipe.flags)
    out = (
        simulate_clk_on_st_srgb(arr, recipe, illum=day_illum)
        if st_base
        else simulate_clk(srgb_to_linear(arr), recipe, illum=day_illum)
    )
    out8 = np.clip(np.round(out * 255.0), 0, 255).astype(np.uint8)
    dst = Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(out8, mode="RGB").save(dst)
    return dst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gen-hald", help="Generate identity sRGB HALD CLUT PNG at this path")
    parser.add_argument("--level", type=int, default=8, help="HALD level (default 8 -> 512x512, 64^3)")
    parser.add_argument("--cube", help="Input 3D .cube LUT path")
    parser.add_argument("--hald", help="Input LR/PS-processed HALD CLUT image path")
    parser.add_argument("--out", help="Output .clk recipe path (2,048 bytes)")
    parser.add_argument("--name", default="", help="Recipe display name (max 24 UTF-8 bytes)")
    parser.add_argument("--input-space", choices=("srgb", "linear"), default="srgb")
    parser.add_argument("--no-devlmx", action="store_true", help="Disable DevLmx stage (ablation)")
    parser.add_argument("--no-devlut", action="store_true", help="Disable DevLut stage (ablation)")
    parser.add_argument("--clk", help="Existing .clk recipe path for --preview-in")
    parser.add_argument("--preview-in", help="Input photo path for offline CamDev simulation")
    parser.add_argument("--preview-out", help="Output simulated photo path")
    args = parser.parse_args(argv)

    if args.gen_hald:
        p = save_hald_image(args.gen_hald, level=args.level)
        print(f"Generated identity HALD CLUT (level={args.level}, {args.level**3}x{args.level**3}): {p}")
        return 0

    recipe: ClkRecipe | None = None
    if args.cube or args.hald:
        if args.cube:
            lut3d = load_cube_3d(args.cube)
            src_name = args.name or lut3d.title or Path(args.cube).stem
        else:
            lut3d = load_hald_as_cube(args.hald)
            src_name = args.name or Path(args.hald).stem

        recipe, report = fit_clk_recipe(
            lut3d.evaluate,
            name=src_name,
            input_space=args.input_space,
            use_devlmx=not args.no_devlmx,
            use_devlut=not args.no_devlut,
        )
        if args.out:
            saved = recipe.save(args.out)
            report["saved_path"] = str(saved)
            report["saved_bytes"] = saved.stat().st_size
        print(json.dumps(report, ensure_ascii=False, indent=2))

    if args.preview_in:
        if recipe is None:
            if not args.clk:
                raise ValueError("--preview-in requires --clk or --cube/--hald")
            recipe = ClkRecipe.load(args.clk)
        if not args.preview_out:
            raise ValueError("--preview-in requires --preview-out")
        out_p = apply_clk_to_image(args.preview_in, args.preview_out, recipe)
        print(f"Simulated preview saved to: {out_p}")

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
