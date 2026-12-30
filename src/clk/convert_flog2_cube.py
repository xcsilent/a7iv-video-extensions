#!/usr/bin/env python3
"""Convert Fujifilm F-Log2 / F-Gamut .cube LUTs (single file, folder, or F-Log2.zip) into:
  1. Sony ILCE-7M4 in-camera Creative Look+ (.clk v1, 2,560 B) with 3-illuminant Sony ST matrix
     and full scene-linear highlight roll-off (x_lin in [0, 4.0]).
  2. Sony S-Log3 / S-Gamut3.Cine -> Rec.709 .cube LUTs (both 17^3 native A7 IV VFX MLUT and 33^3 post).

Usage:
  python -B tools/clk/convert_flog2_cube.py path/to/F-Log2.zip --out-dir out_flog2
  python -B tools/clk/convert_flog2_cube.py path/to/FLog2_to_CLASSIC-Neg._65grid_V.1.00.cube --out-dir out_flog2
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
import zipfile

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.clk.camdev_sim import (  # noqa: E402
    apply_devgma,
    apply_devlmx,
    cc1_3x8_to_raw8,
    compose_devlmx_3illum,
    delta_e_2000,
    invert_rgb_to_ycbcr_cc1,
    linear_srgb_to_camera_linear,
    relative_devlmx_16x6,
    rgb_to_ycbcr_sony,
    simulate_clk_on_linear_srgb,
)
from tools.clk.clk_fit import (  # noqa: E402
    CubeLut3D,
    build_training_grid,
    fit_devlmx_16x6,
    fit_devlut_3x405,
    load_cube_3d,
)
from tools.clk.clk_format import (  # noqa: E402
    ClkRecipe,
    FLAG_ENABLE_DEVGMA,
    FLAG_ENABLE_DEVLMX,
    FLAG_ENABLE_DEVLUT,
    FLAG_LMX_3ILLUM,
    FLAG_MONOCHROME,
)
from tools.clk.rom_tables import (  # noqa: E402
    CC1_ST_STILL_3X8,
    DEVGMA_SHIFT_STILL,
    DEVGMA_UNIT_Q17,
    DEVGMA_WHITE_X,
    DEVLMX_ST_STILL_3X16X6,
    DEVYC_BT601_Q11,
    devgma_knots_x,
)

_KR_601, _KG_601, _KB_601 = (w / 2048.0 for w in DEVYC_BT601_Q11)


def _rgb_to_xyz(r_xy, g_xy, b_xy, w_xy=(0.3127, 0.3290)) -> np.ndarray:
    def xy2XYZ(x: float, y: float) -> np.ndarray:
        return np.array([x / y, 1.0, (1.0 - x - y) / y], dtype=np.float64)
    P = np.column_stack([xy2XYZ(*r_xy), xy2XYZ(*g_xy), xy2XYZ(*b_xy)])
    W = xy2XYZ(*w_xy)
    return P * np.linalg.solve(P, W)[None, :]


M_SRGB_TO_XYZ = _rgb_to_xyz((0.640, 0.330), (0.300, 0.600), (0.150, 0.060))
M_BT2020_TO_XYZ = _rgb_to_xyz((0.708, 0.292), (0.170, 0.797), (0.131, 0.046))
M_SG3C_TO_XYZ = _rgb_to_xyz((0.766, 0.275), (0.225, 0.800), (0.089, -0.087))

M_SRGB_TO_BT2020 = np.linalg.inv(M_BT2020_TO_XYZ) @ M_SRGB_TO_XYZ
M_SG3C_TO_BT2020 = np.linalg.inv(M_BT2020_TO_XYZ) @ M_SG3C_TO_XYZ


def slog3_to_linear(x: np.ndarray) -> np.ndarray:
    c = np.asarray(x, dtype=np.float64) * 1023.0
    hi = np.power(10.0, (c - 420.0) / 261.5) * 0.19 - 0.01
    lo = (c - 95.0) * 0.01125 / (171.2102946929 - 95.0)
    return np.where(c >= 171.2102946929, hi, lo)


def linear_to_flog2(x: np.ndarray) -> np.ndarray:
    """Fujifilm official F-Log2 Data Sheet Ver. 1.1 (Scene Linear Reflection -> F-Log2)."""
    x = np.asarray(x, dtype=np.float64)
    a, b, c, d = 5.555556, 0.064829, 0.245281, 0.384316
    e, f, cut1 = 8.799461, 0.092864, 0.000889
    return np.where(x >= cut1, c * np.log10(np.maximum(a * x + b, 1e-12)) + d, e * x + f)


def parse_cube_text(text: str, title_fallback: str = "") -> CubeLut3D:
    title = title_fallback
    size = 0
    domain_min = np.zeros(3, dtype=np.float64)
    domain_max = np.ones(3, dtype=np.float64)
    rows: list[tuple[float, float, float]] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        p = line.split()
        k = p[0].upper()
        if k == "TITLE":
            title = line[5:].strip().strip('"')
        elif k == "LUT_3D_SIZE":
            size = int(p[1])
        elif k == "DOMAIN_MIN":
            domain_min = np.array([float(v) for v in p[1:4]], dtype=np.float64)
        elif k == "DOMAIN_MAX":
            domain_max = np.array([float(v) for v in p[1:4]], dtype=np.float64)
        elif len(p) == 3:
            try:
                rows.append((float(p[0]), float(p[1]), float(p[2])))
            except ValueError:
                pass
    arr = np.asarray(rows, dtype=np.float64).reshape(size, size, size, 3)
    table = np.transpose(arr, (2, 1, 0, 3)).copy()
    return CubeLut3D(size=size, table=table, domain_min=domain_min, domain_max=domain_max, title=title)


def eval_flog2_from_linear_srgb(lut: CubeLut3D, rgb_lin_srgb: np.ndarray) -> np.ndarray:
    """Evaluate a Fujifilm F-Log2 / F-Gamut LUT from scene-linear sRGB/Rec.709."""
    lin_2020 = np.asarray(rgb_lin_srgb, dtype=np.float64) @ M_SRGB_TO_BT2020.T
    flog2 = np.clip(linear_to_flog2(lin_2020), 0.0, 1.0)
    return lut.evaluate(flog2)


def fit_flog2_to_clk(lut: CubeLut3D, name: str) -> tuple[ClkRecipe, dict[str, float]]:
    """Fit an F-Log2 / F-Gamut -> Rec.709 LUT directly onto Sony A7 IV CamDev hardware
    (accounting for active Sony ST CC1 DevYc chroma gain & quadrant shear).
    """
    knots_x = np.asarray(devgma_knots_x(DEVGMA_SHIFT_STILL), dtype=np.float64)
    x_lin_knots = knots_x / float(DEVGMA_WHITE_X)
    gray_lin = np.stack([x_lin_knots, x_lin_knots, x_lin_knots], axis=-1)
    gray_out = eval_flog2_from_linear_srgb(lut, gray_lin)
    y_all = _KR_601 * gray_out[:, 0] + _KG_601 * gray_out[:, 1] + _KB_601 * gray_out[:, 2]
    y_all = np.maximum.accumulate(np.clip(y_all, 0.0, 1.0))
    y129 = np.clip(np.round(y_all * DEVGMA_UNIT_Q17), 0, 0x3FFFF).astype(np.uint32)

    pts_u = build_training_grid(17, extra_gray=65)
    pts_lin = np.power(pts_u, 2.2) * 1.6
    y_tgt = eval_flog2_from_linear_srgb(lut, pts_lin)

    chroma_max = float(np.max(np.abs(y_tgt - np.mean(y_tgt, axis=-1, keepdims=True))))
    is_mono = chroma_max < 0.015

    st_raw8 = cc1_3x8_to_raw8(CC1_ST_STILL_3X8, (0, 1024, 0, 0))
    st_lmx_day = np.asarray(DEVLMX_ST_STILL_3X16X6[1], dtype=np.float64)
    x_cam = linear_srgb_to_camera_linear(pts_lin, illum=1)
    pre_cc1_tgt = invert_rgb_to_ycbcr_cc1(rgb_to_ycbcr_sony(y_tgt), st_raw8)

    c6_day = fit_devlmx_16x6(
        x_cam,
        pre_cc1_tgt,
        y129,
        lam_smooth=2e-3,
        coeff_limit=2048,
        sony_hue=True,
        base_lmx=st_lmx_day,
    )
    c6_rel = np.round(relative_devlmx_16x6(c6_day, st_lmx_day)).astype(np.int16)
    lmx3 = compose_devlmx_3illum(c6_rel, DEVLMX_ST_STILL_3X16X6)
    lmx3[1] = c6_day
    x_after_lmx = apply_devlmx(x_cam, c6_day, sony_hue=True)

    rgb_pre_cc1 = apply_devgma(x_after_lmx, y129)
    devlut, _ = fit_devlut_3x405(rgb_pre_cc1, y_tgt, lam_smooth=0.02, cc1_raw8=st_raw8)

    flags = FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM | FLAG_ENABLE_DEVLUT
    if is_mono:
        flags |= FLAG_MONOCHROME

    recipe = ClkRecipe(
        name=name[:24],
        flags=flags,
        devgma_y129=y129,
        devlmx_3x16x6=lmx3,
        devlut_3x405=devlut,
    )

    ev_u = build_training_grid(21, extra_gray=0)
    ev_lin = np.power(ev_u, 2.2) * 1.2
    ev_tgt = eval_flog2_from_linear_srgb(lut, ev_lin)
    ev_pred = simulate_clk_on_linear_srgb(ev_lin, recipe, illum=1)
    if is_mono:
        luma = 0.2126 * ev_pred[:, 0] + 0.7152 * ev_pred[:, 1] + 0.0722 * ev_pred[:, 2]
        ev_pred = np.stack([luma, luma, luma], axis=-1)
    de = delta_e_2000(ev_pred, ev_tgt)
    rgb_err = np.sqrt(np.mean((ev_pred - ev_tgt) ** 2)) * 255.0
    metrics = {
        "de2000_mean": round(float(np.mean(de)), 4),
        "de2000_median": round(float(np.median(de)), 4),
        "de2000_p95": round(float(np.percentile(de, 95)), 4),
        "de2000_p99": round(float(np.percentile(de, 99)), 4),
        "de2000_max": round(float(np.max(de)), 4),
        "rgb8_rmse": round(float(rgb_err), 3),
    }
    return recipe, metrics


def export_slog3_cube(lut: CubeLut3D, out_path: Path, size: int, title: str, src_name: str) -> None:
    ax = np.linspace(0.0, 1.0, size, dtype=np.float64)
    b, g, r = np.meshgrid(ax, ax, ax, indexing="ij")
    slog3_pts = np.stack([r, g, b], axis=-1).reshape(-1, 3)
    lin_2020 = slog3_to_linear(slog3_pts) @ M_SG3C_TO_BT2020.T
    flog2_pts = np.clip(linear_to_flog2(lin_2020), 0.0, 1.0)
    out = lut.evaluate(flog2_pts)
    head = [
        f"# Converted from Fujifilm {src_name} (F-Log2 / F-Gamut)",
        "# Input: Sony S-Log3 / S-Gamut3.Cine -> Output: ITU-R BT.709",
        f'TITLE "{title}"',
        f"LUT_3D_SIZE {size}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
        "",
    ]
    body = [f"{rv:.6f} {gv:.6f} {bv:.6f}" for rv, gv, bv in out]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(head + body) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input", type=Path, help="Path to F-Log2.zip, a folder of .cube files, or a single .cube file")
    ap.add_argument("--out-dir", type=Path, default=Path("flog2_converted"), help="Output directory")
    args = ap.parse_args()

    items: list[tuple[str, CubeLut3D]] = []
    if args.input.suffix.lower() == ".zip":
        with zipfile.ZipFile(args.input) as z:
            for n in sorted(z.namelist()):
                if n.lower().endswith(".cube"):
                    fname = Path(n).name
                    items.append((fname, parse_cube_text(z.read(n).decode("utf-8", "replace"), Path(fname).stem)))
    elif args.input.is_dir():
        for p in sorted(args.input.glob("*.cube")):
            items.append((p.name, load_cube_3d(p)))
    else:
        items.append((args.input.name, load_cube_3d(args.input)))

    for fname, lut in items:
        look = re.sub(r"^FLog2_to_", "", Path(fname).stem)
        look = re.sub(r"_65grid_V\.\d+\.\d+$", "", look)
        clk_name = f"Fuji {look}"[:24]

        recipe, metrics = fit_flog2_to_clk(lut, clk_name)
        clk_out = args.out_dir / "PRIVATE" / "SONY" / "PRO" / "CLK" / f"Fuji_{look}.clk"
        clk_out.parent.mkdir(parents=True, exist_ok=True)
        recipe.save(clk_out)

        export_slog3_cube(
            lut,
            args.out_dir / "PRIVATE" / "SONY" / "PRO" / "LUT" / f"SLog3_SG3C_to_{look}_17.cube",
            17,
            f"SLog3_SG3C_to_{look}_17",
            fname,
        )
        export_slog3_cube(
            lut,
            args.out_dir / "DaVinci_Post_33grid" / f"SLog3_SG3C_to_{look}_33.cube",
            33,
            f"SLog3_SG3C_to_{look}_33",
            fname,
        )
        print(
            f"OK {look:18s} -> .clk (dE00 mean={metrics['de2000_mean']:.2f}, p95={metrics['de2000_p95']:.2f}) "
            f"+ 17^3 & 33^3 S-Log3 .cube"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
