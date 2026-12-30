#!/usr/bin/env python3
"""Color accuracy verification tool for A7 IV .clk & 17^3 S-Log3 .cube conversions.

Compares an official reference 3D-LUT (65^3 F-Log2 or sRGB .cube) against:
  1. Converted Sony ILCE-7M4 in-camera .clk recipe (via hardware-accurate CamDev sim)
  2. Converted 17^3 Sony S-Log3 / S-Gamut3.Cine -> Rec.709 .cube LUT
  3. Optional real-camera JPEG shot (--cam-jpg)

Outputs:
  - Console summary + report.json (21^3 full gamut, 18% gray anchor, 6 photography zones, 24-patch ColorChecker)
  - Visual comparison sheet PNG with side-by-side renders, ΔE00 heatmaps (0..5 scale), and 24-patch split bar

Usage examples:
  # Verify an F-Log2 conversion (reading ref LUT directly from tmp/F-Log2.zip)
  python -B tools/clk/verify_color_accuracy.py ^
    --ref-lut "tmp/F-Log2.zip:F-Log2/FLog2_to_CLASSIC-Neg._65grid_V.1.00.cube" ^
    --clk a7iv-video-extensions/site/downloads/clk/author/fuji/fuji_classic-neg.clk ^
    --cube17 a7iv-video-extensions/site/downloads/cube/author/fuji/slog3_sg3c_to_classic-neg_17.cube ^
    --photo a7iv-video-extensions/site/assets/reference_st.jpg

  # Verify a standard sRGB .cube -> .clk conversion
  python -B tools/clk/verify_color_accuracy.py --ref-lut my_look.cube --ref-space srgb --clk my_look.clk
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import warnings
import zipfile

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.clk.camdev_sim import (  # noqa: E402
    delta_e_2000,
    simulate_clk_on_linear_srgb,
    srgb_to_lab,
    srgb_to_linear,
    st_col6_to_linear,
)
from tools.clk.clk_fit import CubeLut3D, build_training_grid, load_cube_3d  # noqa: E402
from tools.clk.clk_format import ClkRecipe, FLAG_MONOCHROME  # noqa: E402
from tools.clk.convert_flog2_cube import (  # noqa: E402
    M_SG3C_TO_XYZ,
    M_SRGB_TO_XYZ,
    eval_flog2_from_linear_srgb,
    parse_cube_text,
)
from tools.clk.rom_tables import DEVLMX_ST_STILL_3X16X6  # noqa: E402

M_SRGB_TO_SG3C = np.linalg.inv(M_SG3C_TO_XYZ) @ M_SRGB_TO_XYZ

COLORCHECKER_24_NAMES = [
    "Dark Skin", "Light Skin", "Blue Sky", "Foliage", "Blue Flower", "Bluish Green",
    "Orange", "Purplish Blue", "Moderate Red", "Purple", "Yellow Green", "Orange Yellow",
    "Blue", "Green", "Red", "Yellow", "Magenta", "Cyan",
    "White", "Neutral 8", "Neutral 6.5", "Neutral 5", "Neutral 3.5", "Black",
]

COLORCHECKER_24_SRGB = np.array([
    [115, 82, 68],   [194, 150, 130], [98, 122, 157],  [87, 108, 67],
    [133, 128, 177], [103, 189, 170], [214, 126, 44],  [80, 91, 166],
    [193, 90, 99],   [94, 60, 108],   [157, 188, 64],  [224, 163, 46],
    [56, 61, 150],   [70, 148, 73],   [175, 54, 60],   [231, 199, 31],
    [187, 86, 149],  [8, 133, 161],   [243, 243, 242], [200, 200, 200],
    [160, 160, 160], [122, 122, 121], [85, 85, 85],    [52, 52, 52],
], dtype=np.float64) / 255.0


def linear_to_slog3(x: np.ndarray) -> np.ndarray:
    """Sony official S-Log3 OETF (Scene Linear Reflection -> 0..1 normalized code)."""
    x = np.asarray(x, dtype=np.float64)
    code_hi = 420.0 + np.log10(np.maximum((x + 0.01) / (0.18 + 0.01), 1e-12)) * 261.5
    code_lo = (x * (171.2102946929 - 95.0) / 0.01125000) + 95.0
    code = np.where(x >= 0.01125000, code_hi, code_lo)
    return np.clip(code / 1023.0, 0.0, 1.0)


def eval_slog3_cube_from_linear_srgb(lut17: CubeLut3D, rgb_lin_srgb: np.ndarray) -> np.ndarray:
    """Evaluate a Sony S-Log3 / S-Gamut3.Cine .cube LUT from scene-linear sRGB."""
    lin_sg3c = np.asarray(rgb_lin_srgb, dtype=np.float64) @ M_SRGB_TO_SG3C.T
    slog3 = linear_to_slog3(lin_sg3c)
    return lut17.evaluate(slog3)


def load_ref_lut(spec: str) -> tuple[CubeLut3D, str, str]:
    """Load a .cube LUT from a file path or 'path/to/archive.zip:internal/file.cube'."""
    if ".zip:" in spec.lower():
        idx = spec.lower().index(".zip:") + 4
        zip_path = Path(spec[:idx])
        member = spec[idx + 1 :]
        with zipfile.ZipFile(zip_path) as zf:
            raw_text = zf.read(member).decode("utf-8", "replace")
        return parse_cube_text(raw_text, Path(member).stem), Path(member).name, raw_text[:1024]
    p = Path(spec)
    raw_text = p.read_text(encoding="utf-8", errors="replace")
    return load_cube_3d(p), p.name, raw_text[:1024]


def detect_ref_space(requested: str, name: str, header: str) -> str:
    if requested in ("flog2", "srgb"):
        return requested
    probe = f"{name}\n{header}".lower()
    if "f-log2" in probe or "flog2" in probe or "f-gamut" in probe:
        return "flog2"
    return "srgb"


def sim_clk_linear(rgb_lin_srgb: np.ndarray, recipe: ClkRecipe) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        out = np.clip(simulate_clk_on_linear_srgb(rgb_lin_srgb, recipe, illum=1), 0.0, 1.0)
    if recipe.flags & FLAG_MONOCHROME:
        luma = 0.2126 * out[..., 0] + 0.7152 * out[..., 1] + 0.0722 * out[..., 2]
        out = np.stack([luma, luma, luma], axis=-1)
    return out


def summarize_de(de: np.ndarray) -> dict[str, float]:
    d = np.asarray(de, dtype=np.float64).ravel()
    if d.size == 0:
        return {"mean": 0.0, "median": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0}
    return {
        "mean": round(float(np.mean(d)), 3),
        "median": round(float(np.median(d)), 3),
        "p95": round(float(np.percentile(d, 95)), 3),
        "p99": round(float(np.percentile(d, 99)), 3),
        "max": round(float(np.max(d)), 3),
    }


def zone_breakdown(ref_rgb: np.ndarray, test_rgb: np.ndarray) -> dict[str, dict[str, float]]:
    """Compute ΔE00 stats across 6 practical photography zones based on reference Lab."""
    de = delta_e_2000(test_rgb, ref_rgb).ravel()
    lab = srgb_to_lab(ref_rgb).reshape(-1, 3)
    L, a, b = lab[:, 0], lab[:, 1], lab[:, 2]
    C = np.sqrt(a * a + b * b)
    hue = np.degrees(np.arctan2(b, a)) % 360.0

    zones = {
        "shadows (L*<25)": L < 25.0,
        "midtones (25<=L*<=75)": (L >= 25.0) & (L <= 75.0),
        "highlights (L*>75)": L > 75.0,
        "near_neutral (C*<12)": C < 12.0,
        "skin_tones (hue 15-55)": (L >= 30.0) & (L <= 82.0) & (C >= 10.0) & (C <= 42.0) & (hue >= 15.0) & (hue <= 55.0),
        "high_chroma (C*>=45)": C >= 45.0,
    }
    out: dict[str, dict[str, float]] = {}
    for label, mask in zones.items():
        if np.any(mask):
            stats = summarize_de(de[mask])
            stats["count"] = int(np.sum(mask))
            out[label] = stats
    return out


def de_to_heatmap_rgb(de_map: np.ndarray, vmax: float = 5.0) -> np.ndarray:
    """Map ΔE00 array [H, W] to an intuitive perceptual heatmap (0=dark blue, 1=teal, 2=green, 3=yellow, 5+=red)."""
    t = np.clip(de_map / max(vmax, 1e-6), 0.0, 1.0)
    stops = np.array([0.0, 0.2, 0.4, 0.65, 1.0], dtype=np.float64)
    colors = np.array([
        [16, 28, 56],     # 0.0: deep navy (exact)
        [24, 148, 168],   # 1.0: teal (imperceptible)
        [72, 198, 108],   # 2.0: green (slight)
        [245, 200, 48],   # 3.25: yellow (noticeable)
        [232, 48, 48],    # 5.0+: red (mismatch)
    ], dtype=np.float64)
    out = np.empty(t.shape + (3,), dtype=np.float64)
    for ch in range(3):
        out[..., ch] = np.interp(t, stops, colors[:, ch])
    return np.clip(np.round(out), 0, 255).astype(np.uint8)


def _label_tile(im: Image.Image, text: str) -> Image.Image:
    out = im.copy()
    draw = ImageDraw.Draw(out, "RGBA")
    font = ImageFont.load_default()
    pad = 6
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.rectangle([8, 8, 8 + tw + pad * 2, 8 + th + pad * 2], fill=(0, 0, 0, 190))
    draw.text((8 + pad, 8 + pad), text, fill=(245, 245, 247, 255), font=font)
    return out


def build_contact_sheet(
    st_rgb: np.ndarray,
    ref_img: np.ndarray,
    clk_img: np.ndarray,
    clk_de: np.ndarray,
    cube_img: np.ndarray | None,
    cube_de: np.ndarray | None,
    cc_ref: np.ndarray,
    cc_clk: np.ndarray,
    title: str,
    out_path: Path,
) -> None:
    def to_pil(arr: np.ndarray) -> Image.Image:
        return Image.fromarray(np.clip(np.round(arr * 255.0), 0, 255).astype(np.uint8), mode="RGB")

    h, w, _ = ref_img.shape
    gap = 10
    header_h = 34
    swatch_h = 68
    rows = 2 if cube_img is not None else 1
    canvas_w = w * 3 + gap * 4
    canvas_h = header_h + rows * (h + gap) + swatch_h + gap * 2
    canvas = Image.new("RGB", (canvas_w, canvas_h), (12, 12, 16))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()
    draw.text((gap, 10), title, fill=(240, 240, 244), font=font)

    r1 = [
        _label_tile(to_pil(ref_img), "1. Official Reference LUT"),
        _label_tile(to_pil(clk_img), f"2. Converted .clk (mean dE00={np.mean(clk_de):.2f}, P95={np.percentile(clk_de, 95):.2f})"),
        _label_tile(Image.fromarray(de_to_heatmap_rgb(clk_de, 5.0), mode="RGB"), "3. .clk dE00 Heatmap (0=blue .. 5+=red)"),
    ]
    for col, tile in enumerate(r1):
        canvas.paste(tile, (gap + col * (w + gap), header_h))

    if cube_img is not None and cube_de is not None:
        r2 = [
            _label_tile(to_pil(st_rgb), "4. Input Photo (Sony ST)"),
            _label_tile(to_pil(cube_img), f"5. Converted 17^3 S-Log3 .cube (mean dE00={np.mean(cube_de):.2f})"),
            _label_tile(Image.fromarray(de_to_heatmap_rgb(cube_de, 5.0), mode="RGB"), "6. 17^3 .cube dE00 Heatmap (0=blue .. 5+=red)"),
        ]
        y2 = header_h + h + gap
        for col, tile in enumerate(r2):
            canvas.paste(tile, (gap + col * (w + gap), y2))

    # Bottom 24-patch ColorChecker split strip (top = Ref, bottom = .clk)
    sy = header_h + rows * (h + gap) + 4
    draw.text((gap, sy), "24-Patch ColorChecker (Top: Official Ref | Bottom: Converted .clk)", fill=(190, 190, 200), font=font)
    bar_y = sy + 18
    bar_h = 40
    strip_w = canvas_w - gap * 2
    cell_w = strip_w / 24.0
    for i in range(24):
        x0 = int(round(gap + i * cell_w))
        x1 = int(round(gap + (i + 1) * cell_w)) - 2
        c_ref = tuple(int(np.clip(round(v * 255), 0, 255)) for v in cc_ref[i])
        c_clk = tuple(int(np.clip(round(v * 255), 0, 255)) for v in cc_clk[i])
        draw.rectangle([x0, bar_y, x1, bar_y + bar_h // 2], fill=c_ref)
        draw.rectangle([x0, bar_y + bar_h // 2, x1, bar_y + bar_h], fill=c_clk)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify color accuracy of converted .clk and 17^3 S-Log3 .cube LUTs")
    ap.add_argument("--ref-lut", required=True, help="Official reference .cube path, or 'archive.zip:member.cube'")
    ap.add_argument("--ref-space", choices=["auto", "flog2", "srgb"], default="auto", help="Input color space of ref LUT")
    ap.add_argument("--clk", type=Path, required=True, help="Converted .clk file path")
    ap.add_argument("--cube17", type=Path, default=None, help="Optional converted 17^3 S-Log3 .cube file path")
    ap.add_argument(
        "--photo",
        type=Path,
        default=ROOT / "a7iv-video-extensions" / "site" / "assets" / "reference_st.jpg",
        help="Sony ST reference photo for visual comparison & heatmap",
    )
    ap.add_argument("--max-width", type=int, default=720, help="Max tile width (px) in visual report")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "tmp" / "color_verify", help="Output directory")
    args = ap.parse_args()

    ref_lut, ref_name, ref_header = load_ref_lut(args.ref_lut)
    ref_space = detect_ref_space(args.ref_space, ref_name, ref_header)
    recipe = ClkRecipe.load(args.clk)
    lut17 = load_cube_3d(args.cube17) if args.cube17 else None

    def eval_ref_linear(rgb_lin: np.ndarray) -> np.ndarray:
        if ref_space == "flog2":
            return eval_flog2_from_linear_srgb(ref_lut, rgb_lin)
        # sRGB LUT evaluated on Sony ST display RGB
        from tools.clk.camdev_sim import apply_devgma
        from tools.clk.rom_tables import DEVGMA_ST_STILL_COL6_Y129
        st_disp = apply_devgma(rgb_lin, np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.float64))
        return ref_lut.evaluate(st_disp)

    # 1. Full 21^3 Gamut Grid (9,261 colors)
    ev_u = build_training_grid(21, extra_gray=0)
    ev_lin = np.power(ev_u, 2.2) * (1.2 if ref_space == "flog2" else 1.0)
    ref_grid = eval_ref_linear(ev_lin)
    clk_grid = sim_clk_linear(ev_lin, recipe)
    clk_grid_de = delta_e_2000(clk_grid, ref_grid)

    # 2. 18% Middle Gray Anchor
    gray18_lin = np.array([[0.18, 0.18, 0.18]], dtype=np.float64)
    g18_ref = eval_ref_linear(gray18_lin)
    g18_clk = sim_clk_linear(gray18_lin, recipe)
    g18_clk_de = float(delta_e_2000(g18_clk, g18_ref)[0])

    # 3. 24-Patch ColorChecker
    cc_lin = srgb_to_linear(COLORCHECKER_24_SRGB)
    cc_ref = eval_ref_linear(cc_lin)
    cc_clk = sim_clk_linear(cc_lin, recipe)
    cc_clk_de = delta_e_2000(cc_clk, cc_ref)
    worst_idx = np.argsort(cc_clk_de)[::-1][:3]

    report: dict[str, object] = {
        "ref_lut": ref_name,
        "ref_space": ref_space,
        "clk_file": str(args.clk),
        "clk_name": recipe.name,
        "clk_grid_21x21x21": summarize_de(clk_grid_de),
        "clk_gray18_de00": round(g18_clk_de, 3),
        "clk_gray18_rgb": {"ref": [round(float(v), 4) for v in g18_ref[0]], "clk": [round(float(v), 4) for v in g18_clk[0]]},
        "clk_colorchecker24": summarize_de(cc_clk_de),
        "clk_colorchecker_worst3": [
            {"patch": COLORCHECKER_24_NAMES[i], "de00": round(float(cc_clk_de[i]), 3)} for i in worst_idx
        ],
        "clk_zones": zone_breakdown(ref_grid, clk_grid),
    }

    if lut17 is not None:
        cube_grid = eval_slog3_cube_from_linear_srgb(lut17, ev_lin)
        cube_grid_de = delta_e_2000(cube_grid, ref_grid)
        g18_cube = eval_slog3_cube_from_linear_srgb(lut17, gray18_lin)
        cc_cube = eval_slog3_cube_from_linear_srgb(lut17, cc_lin)
        report["cube17_file"] = str(args.cube17)
        report["cube17_grid_21x21x21"] = summarize_de(cube_grid_de)
        report["cube17_gray18_de00"] = round(float(delta_e_2000(g18_cube, g18_ref)[0]), 3)
        report["cube17_colorchecker24"] = summarize_de(delta_e_2000(cc_cube, cc_ref))
        report["cube17_zones"] = zone_breakdown(ref_grid, cube_grid)

    # 4. Photo visual comparison & heatmap
    img_out: Path | None = None
    if args.photo and args.photo.exists():
        im = ImageOps.exif_transpose(Image.open(args.photo)).convert("RGB")
        im.thumbnail((args.max_width, args.max_width), Image.Resampling.LANCZOS)
        st_rgb = np.asarray(im, dtype=np.float64) / 255.0
        photo_lin = st_col6_to_linear(st_rgb)

        ref_photo = eval_ref_linear(photo_lin)
        clk_photo = sim_clk_linear(photo_lin, recipe)
        clk_photo_de = delta_e_2000(clk_photo, ref_photo)
        report["photo_clk_de00"] = summarize_de(clk_photo_de)

        cube_photo = None
        cube_photo_de = None
        if lut17 is not None:
            cube_photo = eval_slog3_cube_from_linear_srgb(lut17, photo_lin)
            cube_photo_de = delta_e_2000(cube_photo, ref_photo)
            report["photo_cube17_de00"] = summarize_de(cube_photo_de)

        stem = args.clk.stem
        img_out = args.out_dir / f"verify_{stem}.png"
        build_contact_sheet(
            st_rgb,
            ref_photo,
            clk_photo,
            clk_photo_de,
            cube_photo,
            cube_photo_de,
            cc_ref,
            cc_clk,
            f"Color Accuracy Report: {recipe.name} vs {ref_name} ({ref_space.upper()})",
            img_out,
        )

    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_out = args.out_dir / f"verify_{args.clk.stem}.json"
    json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # Concise console summary
    c21 = report["clk_grid_21x21x21"]
    print(f"=== Color Accuracy Verification: {recipe.name} ({ref_space.upper()}) ===")
    print(f"  [.clk vs Ref]   21^3 Grid: mean={c21['mean']:.2f}, median={c21['median']:.2f}, P95={c21['p95']:.2f}, max={c21['max']:.2f}")
    print(f"  [.clk vs Ref]   18% Gray : dE00={report['clk_gray18_de00']:.2f} | 24-Patch: mean={report['clk_colorchecker24']['mean']:.2f}, P95={report['clk_colorchecker24']['p95']:.2f}")
    print("  [.clk Zones]    " + " | ".join(f"{k.split()[0]}={v['mean']:.2f}" for k, v in report["clk_zones"].items()))
    if lut17 is not None:
        q21 = report["cube17_grid_21x21x21"]
        print(f"  [17^3 vs Ref]   21^3 Grid: mean={q21['mean']:.2f}, median={q21['median']:.2f}, P95={q21['p95']:.2f}, max={q21['max']:.2f}")
        print(f"  [17^3 vs Ref]   18% Gray : dE00={report['cube17_gray18_de00']:.2f} | 24-Patch: mean={report['cube17_colorchecker24']['mean']:.2f}")
    if img_out:
        print(f"  [Photo Report]  .clk mean={report['photo_clk_de00']['mean']:.2f} (P95={report['photo_clk_de00']['p95']:.2f})"
              + (f" | 17^3 mean={report['photo_cube17_de00']['mean']:.2f}" if lut17 else ""))
        print(f"  Saved PNG  -> {img_out}")
    print(f"  Saved JSON -> {json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
