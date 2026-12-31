#!/usr/bin/env python3
"""Offline unit tests and CIEDE2000 fitting accuracy benchmarks for tools/clk/."""
from __future__ import annotations

from pathlib import Path
import struct
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.clk.camdev_sim import (  # noqa: E402
    apply_devgma,
    apply_devlmx,
    apply_devlut,
    compose_devlmx_3illum,
    conv_sd_devlut,
    delta_e_2000,
    devlut_compand_chroma,
    devlut_expand_chroma,
    linear_to_srgb,
    rgb_to_ycbcr_bt601,
    simulate_clk,
    simulate_clk_on_st_srgb,
    srgb_to_linear,
    st_col6_to_linear,
    ycbcr_to_rgb_bt601,
)
from tools.clk.clk_format import (  # noqa: E402
    CLK_SIZE,
    CLK_SIZE_WITH_ICON,
    ClkRecipe,
    FLAG_DEVLUT_CONV_SD,
    FLAG_ENABLE_CC1,
    FLAG_ENABLE_DEVGMA,
    FLAG_ENABLE_DEVLMX,
    FLAG_ENABLE_DEVLUT,
    FLAG_HAS_SLIDERS,
    FLAG_LMX_3ILLUM,
    FLAG_MONOCHROME,
    HW_PROFILE_A7M4,
    pack_devlut_8bank_sram,
)
from tools.clk.clk_icon import (  # noqa: E402
    CLK_ICON_CHUNK_SIZE,
    CLK_ICON_H,
    CLK_ICON_PIXEL_BYTES,
    CLK_ICON_W,
    ClkIcon,
    SONY_BOX_PAL_NORM,
    SONY_BOX_PAL_SEL,
    derive_badge_label,
    icon_from_png,
    pack_idx4,
    render_sony_box_icon,
    unpack_idx4,
)
from tools.clk.clk_convert import (  # noqa: E402
    R5CUST4_MAGIC,
    convert_erlla_json,
    convert_r5cust4_bin,
)
from tools.clk.clk_fit import (  # noqa: E402
    fit_clk_recipe,
    load_cube_3d,
    load_hald_as_cube,
    save_hald_image,
)
from tools.clk.rom_tables import (  # noqa: E402
    DEVGMA_FL_STILL_Y129,
    DEVGMA_ST_STILL_COL6_Y129,
    DEVLMX_ST_STILL_3X16X6,
    DEVLUT_8BANK_PERM_405,
    verify_against_official_cp,
)


# ---------------------------------------------------------------------------
# Challenging photo / film look target functions (sRGB [0,1] -> sRGB [0,1])
# ---------------------------------------------------------------------------

def _s_curve(x: np.ndarray, contrast: float, toe: float = 0.0, shoulder: float = 1.0) -> np.ndarray:
    """Smooth photographic S-curve with lifted blacks (toe) and compressed highlights (shoulder)."""
    # Logistic-like power curve centered at 0.5
    y = np.where(
        x < 0.5,
        0.5 * np.power(np.clip(2.0 * x, 0.0, 1.0), contrast),
        1.0 - 0.5 * np.power(np.clip(2.0 * (1.0 - x), 0.0, 1.0), contrast),
    )
    return np.clip(toe + (shoulder - toe) * y, 0.0, 1.0)


def look_classic_negative(rgb_srgb: np.ndarray) -> np.ndarray:
    """Simulated Fuji Classic Negative: hard S-curve, lifted blacks, cyan blues,
    earthy muted greens, warm skin reds, cool cyan shadows + warm cream highlights.
    """
    x = np.clip(rgb_srgb, 0.0, 1.0)
    # 1. Tone curve (punchy contrast, matte black lift 0.03, soft highlight roll 0.97)
    y = _s_curve(x, contrast=1.35, toe=0.03, shoulder=0.97)
    # 2. Hue-selective shifts in YCbCr / RGB
    R, G, B = y[..., 0], y[..., 1], y[..., 2]
    luma = 0.299 * R + 0.587 * G + 0.114 * B
    # Cool shadows (add cyan/green), warm highlights (add cream yellow/red)
    sh_w = np.clip(1.0 - luma / 0.45, 0.0, 1.0) ** 1.5
    hi_w = np.clip((luma - 0.55) / 0.45, 0.0, 1.0) ** 1.5
    R = R - 0.045 * sh_w + 0.035 * hi_w
    G = G + 0.015 * sh_w + 0.020 * hi_w
    B = B + 0.030 * sh_w - 0.030 * hi_w
    # Shift blues toward cyan/teal, mute greens toward olive-brown, deepen reds
    blue_dom = np.clip(B - np.maximum(R, G), 0.0, 1.0)
    green_dom = np.clip(G - np.maximum(R, B), 0.0, 1.0)
    red_dom = np.clip(R - np.maximum(G, B), 0.0, 1.0)
    G = G + 0.22 * blue_dom - 0.10 * green_dom - 0.06 * red_dom
    B = B - 0.14 * blue_dom + 0.04 * green_dom
    R = R - 0.06 * blue_dom + 0.09 * green_dom + 0.06 * red_dom
    # Overall mild film desaturation
    out = np.stack([R, G, B], axis=-1)
    luma2 = (0.299 * out[..., 0] + 0.587 * out[..., 1] + 0.114 * out[..., 2])[..., None]
    out = luma2 + 0.88 * (out - luma2)
    return np.clip(out, 0.0, 1.0)


def look_portra_400(rgb_srgb: np.ndarray) -> np.ndarray:
    """Simulated Kodak Portra 400: airy shadows, silky warm skin, pastel greens/blues."""
    x = np.clip(rgb_srgb, 0.0, 1.0)
    y = _s_curve(x, contrast=1.08, toe=0.02, shoulder=0.985)
    # Gentle warm matrix + pastel saturation
    m = np.array([
        [1.04, 0.02, -0.04],
        [-0.01, 1.01, 0.01],
        [-0.02, 0.04, 0.96],
    ], dtype=np.float64)
    out = y @ m.T
    luma = (0.299 * out[..., 0] + 0.587 * out[..., 1] + 0.114 * out[..., 2])[..., None]
    # Lift shadow warmth gently
    warm = np.clip(1.0 - luma, 0.0, 1.0) * 0.018
    out = out + np.concatenate([warm, 0.4 * warm, -0.6 * warm], axis=-1)
    out = luma + 0.92 * (out - luma)
    return np.clip(out, 0.0, 1.0)


def look_teal_orange(rgb_srgb: np.ndarray) -> np.ndarray:
    """Aggressive cinematic Teal & Orange split-tone + complementary hue pull."""
    x = np.clip(rgb_srgb, 0.0, 1.0)
    y = _s_curve(x, contrast=1.28, toe=0.025, shoulder=0.98)
    R, G, B = y[..., 0], y[..., 1], y[..., 2]
    luma = 0.299 * R + 0.587 * G + 0.114 * B
    sh = np.clip(1.0 - 2.0 * luma, 0.0, 1.0)
    hi = np.clip(2.0 * luma - 1.0, 0.0, 1.0)
    R = R - 0.09 * sh + 0.07 * hi
    G = G + 0.03 * sh + 0.02 * hi
    B = B + 0.09 * sh - 0.08 * hi
    # Pull greens toward teal and yellows toward orange
    green_dom = np.clip(G - np.maximum(R, B), 0.0, 1.0)
    R = R - 0.12 * green_dom
    B = B + 0.18 * green_dom
    return np.clip(np.stack([R, G, B], axis=-1), 0.0, 1.0)


def look_warm_sepia(rgb_srgb: np.ndarray) -> np.ndarray:
    """Rich monochrome warm sepia / silver-gelatin print."""
    x = np.clip(rgb_srgb, 0.0, 1.0)
    luma = 0.299 * x[..., 0] + 0.587 * x[..., 1] + 0.114 * x[..., 2]
    y = _s_curve(luma, contrast=1.22, toe=0.02, shoulder=0.97)
    # Warm sepia tint peaking in midtones
    mid = 4.0 * y * (1.0 - y)
    R = np.clip(y + 0.08 * mid, 0.0, 1.0)
    G = np.clip(y + 0.02 * mid, 0.0, 1.0)
    B = np.clip(y - 0.10 * mid, 0.0, 1.0)
    return np.stack([R, G, B], axis=-1)


def test_rom_and_format() -> None:
    cp_path = ROOT / "build/official/extracted/nflasha8/CPAPP-B.BIN"
    if cp_path.is_file():
        assert verify_against_official_cp(cp_path)

    # 1. ClkRecipe pack/unpack + CRC check (2,560 B with CC1, 3-illum DevLmx, sliders)
    rng = np.random.default_rng(42)
    cc1 = rng.integers(-256, 256, size=(3, 8), dtype=np.int16)
    lmx3 = rng.integers(-300, 300, size=(3, 16, 6), dtype=np.int16)
    rec = ClkRecipe(
        name="FL2_TestLook",
        flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_ENABLE_DEVLUT | FLAG_ENABLE_CC1 | FLAG_LMX_3ILLUM | FLAG_HAS_SLIDERS | FLAG_MONOCHROME,
        hw_profile=HW_PROFILE_A7M4,
        base_look_id=8,
        default_strength=85,
        slider_mask=0xA9,
        sliders=(2, -1, 1, 3, -2, 0, 1, -3),
        cc1_3x8=cc1,
        devlmx_3x16x6=lmx3,
        devgma_y129=np.asarray(DEVGMA_FL_STILL_Y129, dtype=np.uint32),
        devlut_3x405=rng.integers(-64, 64, size=(3, 405), dtype=np.int8),
    )
    raw = rec.to_bytes()
    assert len(raw) == CLK_SIZE == 2560
    rec2 = ClkRecipe.from_bytes(raw)
    assert rec2.name == "FL2_TestLook"
    assert rec2.hw_profile == HW_PROFILE_A7M4
    assert rec2.base_look_id == 8 and rec2.default_strength == 85
    assert rec2.slider_mask == 0xA9 and rec2.sliders == (2, -1, 1, 3, -2, 0, 1, -3)
    assert np.array_equal(rec2.cc1_3x8, rec.cc1_3x8)
    assert np.array_equal(rec2.devlmx_3x16x6, rec.devlmx_3x16x6)
    assert np.array_equal(rec2.devlmx_16x6, rec.devlmx_3x16x6[0])
    assert np.array_equal(rec2.devgma_y129, rec.devgma_y129)
    assert np.array_equal(rec2.devlut_3x405, rec.devlut_3x405)

    # Single-illuminant shorthand devlmx_16x6 broadcasts cleanly across all 3 illuminants
    c6_single = rng.integers(-200, 200, size=(16, 6), dtype=np.int16)
    rec_s = ClkRecipe(name="SingleIllum", devlmx_16x6=c6_single)
    assert rec_s.devlmx_3x16x6.shape == (3, 16, 6)
    assert np.array_equal(rec_s.devlmx_3x16x6[0], c6_single)
    assert np.array_equal(rec_s.devlmx_3x16x6[2], c6_single)

    # Corrupt 1 byte -> must raise CRC error
    bad = bytearray(raw)
    bad[900] ^= 0x01
    try:
        ClkRecipe.from_bytes(bytes(bad))
        raise AssertionError("Expected CRC failure")
    except ValueError as exc:
        assert "CRC-32" in str(exc)

    # 1b. Ecosystem converters: Erlla camera-look v2 JSON & Hearts-Ace R5CUST4 v4 .bin
    import base64, zlib
    erlla_doc = {
        "format": "camera-look",
        "version": 2,
        "name": "ErllaDemo",
        "defaults": {"contrast": 2, "fade": 4, "clarity": -2},
        "parameters": {
            "photo": {
                "base_coefficients": {"base64": base64.b64encode(cc1.astype("<i2").tobytes()).decode()},
                "color_matrices": {"base64": base64.b64encode(lmx3.astype("<i2").tobytes()).decode()},
                "gamma_curves": {"base64": base64.b64encode(raw[0x2B0:0x4EC]).decode()},
            },
            "grid": {"base64": base64.b64encode(rec.devlut_3x405.astype(np.int8).tobytes()).decode()},
        },
    }
    from_erlla = convert_erlla_json(erlla_doc)
    assert from_erlla.name == "ErllaDemo"
    assert (from_erlla.flags & (FLAG_ENABLE_CC1 | FLAG_LMX_3ILLUM | FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLUT | FLAG_HAS_SLIDERS)) == (
        FLAG_ENABLE_CC1 | FLAG_LMX_3ILLUM | FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLUT | FLAG_HAS_SLIDERS
    )
    assert from_erlla.sliders == (2, 0, 0, 4, 0, 0, 0, -2)
    assert np.array_equal(from_erlla.cc1_3x8, cc1)
    assert np.array_equal(from_erlla.devlmx_3x16x6, lmx3)
    assert np.array_equal(from_erlla.devlut_3x405, rec.devlut_3x405)
    assert len(from_erlla.to_bytes()) == 2560

    # Real camera-look v2 schema keys: coefficients / matrices / gamma / grid.mode=custom|disabled
    gamma_rec572 = list(raw[0x2B0:0x4EC])
    erlla_v2_native = {
        "format": "camera-look",
        "version": 2,
        "name": "ErllaNativeV2",
        "defaults": {
            "contrast": 0, "highlights": 0, "shadows": 0, "fade": 0,
            "saturation": 0, "sharpness": 4, "sharpness_range": 3, "clarity": 1,
        },
        "parameters": {
            "photo": {
                "coefficients": {"encoding": "a7m4-b-delta-int16-v1", "values": cc1.tolist()},
                "matrices": {"encoding": "a7m4-3x16x6-int16-v1", "values": lmx3.tolist()},
                "gamma": {"encoding": "a7m4-native-record-572-v1", "records": [gamma_rec572] * 7},
            },
            "grid": {
                "mode": "custom",
                "encoding": "a7m4-grid405-native-s7-v1",
                "photo": rec.devlut_3x405.reshape(3, 5, 9, 9).tolist(),
                "live": rec.devlut_3x405.reshape(3, 5, 9, 9).tolist(),
            },
        },
    }
    from_v2 = convert_erlla_json(erlla_v2_native)
    assert from_v2.name == "ErllaNativeV2"
    assert (from_v2.flags & (FLAG_ENABLE_CC1 | FLAG_LMX_3ILLUM | FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLUT | FLAG_HAS_SLIDERS)) == (
        FLAG_ENABLE_CC1 | FLAG_LMX_3ILLUM | FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLUT | FLAG_HAS_SLIDERS
    )
    assert np.array_equal(from_v2.cc1_3x8, cc1)
    assert np.array_equal(from_v2.devlmx_3x16x6, lmx3)
    assert np.array_equal(from_v2.devgma_y129, rec.devgma_y129)
    assert np.array_equal(from_v2.devlut_3x405, rec.devlut_3x405)

    erlla_v2_nogrid = dict(erlla_v2_native)
    erlla_v2_nogrid["parameters"] = {
        "photo": erlla_v2_native["parameters"]["photo"],
        "grid": {"mode": "disabled"},
    }
    from_v2_nogrid = convert_erlla_json(erlla_v2_nogrid)
    assert (from_v2_nogrid.flags & FLAG_ENABLE_DEVLUT) == 0
    assert np.all(from_v2_nogrid.devlut_3x405 == 0)

    r5_rec = bytearray(2452)
    struct.pack_into("<I", r5_rec, 0, 1)
    r5_rec[4:12] = b"R5Demo\x00\x00"
    r5_rec[92:140] = cc1.astype("<i2").tobytes()
    r5_rec[140:716] = lmx3.astype("<i2").tobytes()
    r5_rec[716:1232] = np.asarray(DEVGMA_FL_STILL_Y129, dtype="<u4").tobytes()
    r5_rec[1232:2447] = rec.devlut_3x405.astype(np.int8).tobytes()
    r5_hdr = bytearray(128)
    r5_hdr[0:8] = R5CUST4_MAGIC
    struct.pack_into("<5I", r5_hdr, 8, 4, 128, 128 + 2452, 1, 1)
    r5_blob = bytearray(r5_hdr + r5_rec)
    struct.pack_into("<I", r5_blob, 112, zlib.crc32(r5_blob) & 0xFFFFFFFF)
    from_r5 = convert_r5cust4_bin(bytes(r5_blob))
    assert len(from_r5) == 1 and from_r5[0].name == "R5Demo"
    assert np.array_equal(from_r5[0].cc1_3x8, cc1)
    assert np.array_equal(from_r5[0].devlmx_3x16x6, lmx3)
    assert np.array_equal(from_r5[0].devlut_3x405, rec.devlut_3x405)
    assert len(from_r5[0].to_bytes()) == 2560

    # 2. 8-bank SRAM packing bit-exactness check
    sram = pack_devlut_8bank_sram(rec.devlut_3x405)
    assert len(sram) == 1620
    words = struct.unpack("<405I", sram)
    for flat_idx in (0, 1, 9, 81, 202, 404):
        dy = int(rec.devlut_3x405[0, flat_idx]) & 0x7F
        dcb = int(rec.devlut_3x405[1, flat_idx]) & 0x7F
        dcr = int(rec.devlut_3x405[2, flat_idx]) & 0x7F
        expected = (dy << 22) | (dcb << 12) | (dcr << 2)
        assert words[DEVLUT_8BANK_PERM_405[flat_idx]] == expected


def test_simulator_invariants() -> None:
    rng = np.random.default_rng(7)
    # 1. Neutral gray invariance of DevLmx
    c6 = rng.integers(-400, 400, size=(16, 6), dtype=np.int16)
    grays = np.repeat(np.linspace(0.0, 1.5, 50)[:, None], 3, axis=1)
    out = apply_devlmx(grays, c6)
    assert np.max(np.abs(out - grays)) < 1e-12

    # 2. BT.601 RGB <-> YCbCr round-trip
    rgb = rng.uniform(0.0, 1.0, size=(500, 3))
    ycc = rgb_to_ycbcr_bt601(rgb)
    rgb2 = ycbcr_to_rgb_bt601(ycc)
    assert np.max(np.abs(rgb2 - rgb)) < 1e-12

    # 3. Nonlinear chroma compand <-> expand round-trip
    c_grid = np.arange(-128, 129, dtype=np.float64)
    c_lin = devlut_expand_chroma(c_grid)
    c_rt = devlut_compand_chroma(c_lin)
    assert np.max(np.abs(c_rt - c_grid)) <= 1.0

    # 4. Zero DevLut is identity up to compand/expand quantization (<= 1.5 / 1024)
    zero_lut = np.zeros((3, 405), dtype=np.int8)
    ycc_out = apply_devlut(ycc, zero_lut)
    rgb_out = ycbcr_to_rgb_bt601(ycc_out)
    assert np.max(delta_e_2000(rgb, rgb_out)) < 0.35

    # 4a. ConvSD preserves neutral gray axis (cb=0, cr=0) and differs on saturated chroma;
    #     CC1 non-zero recipe emits UserWarning in offline preview.
    import warnings
    sd_zero = conv_sd_devlut(zero_lut).reshape(3, 5, 9, 9)
    assert np.all(sd_zero[:, :, 4, 4] == 0), "ConvSD must preserve neutral gray axis"
    assert np.any(sd_zero != 0), "ConvSD on saturated BT.709->BT.601 chroma must produce non-zero shifts"
    assert np.all((sd_zero >= -64) & (sd_zero <= 63))
    rec_sd = ClkRecipe(name="ConvSDTest", flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLUT | FLAG_DEVLUT_CONV_SD)
    rec_direct = ClkRecipe(name="DirectTest", flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLUT)
    sat_rgb = np.array([[0.8, 0.1, 0.1], [0.1, 0.8, 0.1], [0.5, 0.5, 0.5]])
    out_sd = simulate_clk(sat_rgb, rec_sd)
    out_dir = simulate_clk(sat_rgb, rec_direct)
    assert np.max(np.abs(out_sd[:2] - out_dir[:2])) > 1e-3, "ConvSD must affect saturated colors in simulate_clk"
    assert np.max(np.abs(out_sd[2] - out_dir[2])) < 1e-6, "ConvSD must keep neutral gray invariant"

    # 4b. Hardware CC1 (DevYc) modeling: ST CC1+DevLmx+DevGma identity & zero-gain monochrome CC1
    from tools.clk.camdev_sim import (
        cc1_3x8_to_raw8,
        invert_rgb_to_ycbcr_cc1,
        rgb_to_ycbcr_cc1,
        rgb_to_ycbcr_sony,
        simulate_clk_on_linear_srgb,
    )
    from tools.clk.rom_tables import CC1_ST_STILL_3X8

    st_raw8 = cc1_3x8_to_raw8(CC1_ST_STILL_3X8, (0, 1024, 0, 0))
    mid_rgb = rng.uniform(0.15, 0.85, size=(300, 3))
    # Pre-CC1 camera RGB derived from valid in-gamut sRGB must round-trip CC1 to machine precision
    pre_cc1 = invert_rgb_to_ycbcr_cc1(rgb_to_ycbcr_sony(mid_rgb), st_raw8)
    cc1_rt = invert_rgb_to_ycbcr_cc1(rgb_to_ycbcr_cc1(pre_cc1, st_raw8), st_raw8)
    assert np.max(np.abs(cc1_rt - pre_cc1)) < 1e-9, f"CC1 round-trip error: {np.max(np.abs(cc1_rt - pre_cc1))}"

    st_native = ClkRecipe(
        name="STNative",
        flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM | FLAG_ENABLE_CC1,
        cc1_3x8=np.asarray(CC1_ST_STILL_3X8, dtype=np.int16),
        devgma_y129=np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.uint32),
        devlmx_3x16x6=np.asarray(DEVLMX_ST_STILL_3X16X6, dtype=np.int16),
    )
    st_id_out = simulate_clk_on_st_srgb(mid_rgb, st_native, illum=1)
    st_id_de = delta_e_2000(mid_rgb, st_id_out)
    assert float(np.mean(st_id_de)) < 0.02 and float(np.percentile(st_id_de, 95)) < 0.05, (
        f"Native ST CC1 identity dE too high: mean={np.mean(st_id_de):.4f}, p95={np.percentile(st_id_de, 95):.4f}"
    )

    mono_cc1 = ClkRecipe(
        name="CC1Mono",
        flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM | FLAG_ENABLE_CC1,
        cc1_3x8=np.array([[-500, -500, -500, -500, 0, 0, 0, 0], [0]*8, [0]*8], dtype=np.int16),
        devgma_y129=np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.uint32),
        devlmx_3x16x6=np.asarray(DEVLMX_ST_STILL_3X16X6, dtype=np.int16),
    )
    mono_out = simulate_clk_on_st_srgb(sat_rgb, mono_cc1, illum=1)
    assert np.max(np.abs(mono_out - mono_out[:, :1])) < 1e-6, f"Zero-gain CC1 must produce neutral monochrome: {mono_out}"
    lin_mono_out = simulate_clk_on_linear_srgb(sat_rgb, mono_cc1, illum=1)
    assert np.max(np.abs(lin_mono_out - lin_mono_out[:, :1])) < 1e-6, f"Zero-gain CC1 linear sim must produce monochrome: {lin_mono_out}"

    # 4b. Identity .cube / sRGB transform must reproduce Sony ST col=6 + 3-illum ST DevLmx + zero DevLut
    rec_id, rep_id = fit_clk_recipe(lambda x: x, name="IdentityST")
    assert np.array_equal(rec_id.devgma_y129, np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.uint32)), (
        "Identity fit must match ST Still col=6 DevGma bit-for-bit (0.0 EV offset)"
    )
    assert (rec_id.flags & FLAG_LMX_3ILLUM) != 0
    assert np.array_equal(rec_id.devlmx_3x16x6, np.asarray(DEVLMX_ST_STILL_3X16X6, dtype=np.int16)), (
        "Identity fit must reproduce 3-illuminant ST DevLmx bit-for-bit"
    )
    assert np.all(rec_id.devlut_3x405 == 0), f"Identity fit must have zero DevLut residual, got max={np.abs(rec_id.devlut_3x405).max()}"
    assert rep_id["metrics"]["de2000_mean"] < 0.05, f"Identity fit dE too high: {rep_id['metrics']}"

    # 5. HALD CLUT save -> load + .cube write -> load round-trip
    with tempfile.TemporaryDirectory() as td:
        hald_p = Path(td) / "hald4.png"
        save_hald_image(hald_p, level=4)
        cube_h = load_hald_as_cube(hald_p)
        assert cube_h.size == 16
        probe = rng.uniform(0.0, 1.0, size=(100, 3))
        assert np.max(np.abs(cube_h.evaluate(probe) - probe)) < 1.0 / 255.0 + 1e-6

        # Write a synthetic 9^3 .cube and verify parse + eval
        cube_p = Path(td) / "test.cube"
        vals = np.linspace(0.0, 1.0, 9)
        lines = ['TITLE "UnitTest"', "LUT_3D_SIZE 9"]
        for b in vals:
            for g in vals:
                for r in vals:
                    out_c = look_portra_400(np.array([r, g, b]))
                    lines.append(f"{out_c[0]:.6f} {out_c[1]:.6f} {out_c[2]:.6f}")
        cube_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        parsed = load_cube_3d(cube_p)
        assert parsed.size == 9 and parsed.title == "UnitTest"
        # Exact match on grid vertices
        grid_pt = np.array([[0.25, 0.5, 0.75]])
        assert np.max(np.abs(parsed.evaluate(grid_pt) - look_portra_400(grid_pt))) < 1e-5


def run_benchmarks() -> None:
    print("=== ILCE-7M4 CamDev Creative Look (.clk) CIEDE2000 Fit Benchmark (21^3 = 9,261 hold-out colors) ===")
    print(f"{'Look':20s} | {'Mode':18s} | {'Mean dE':>7s} | {'Med dE':>6s} | {'P95 dE':>6s} | {'Max dE':>6s} | {'RGB8 RMSE':>9s} | {'LUT clip':>8s}")
    print("-" * 102)

    looks = [
        ("ClassicNeg", look_classic_negative),
        ("Portra400", look_portra_400),
        ("TealOrange", look_teal_orange),
        ("WarmSepia", look_warm_sepia),
    ]

    # Verify hardware DevLmx 16-sector hue angle atan2(R-G, B-G) (verified on real A7M4 DSC05227..5233)
    from tools.clk.camdev_sim import devlmx_hue_sector_pos

    expected_sectors = [
        ([0.0, 0.0, 1.0], 0.0),   # Blue
        ([1.0, 0.0, 1.0], 2.0),   # Magenta
        ([1.0, 0.0, 0.0], 4.0),   # Red
        ([1.0, 0.5, 0.0], 6.0),   # Orange / Skin
        ([1.0, 1.0, 0.0], 8.0),   # Yellow
        ([0.0, 1.0, 0.0], 10.0),  # Green
        ([0.0, 1.0, 1.0], 12.0),  # Cyan
        ([0.0, 0.5, 1.0], 14.0),  # SkyBlue
    ]
    for rgb_v, exp_s in expected_sectors:
        got_s = float(devlmx_hue_sector_pos(np.asarray(rgb_v, dtype=np.float64)))
        assert abs(got_s - exp_s) < 1e-9, f"DevLmx sector mismatch for {rgb_v}: got {got_s}, expected {exp_s}"

    # Also test exact hardware-realizable Sony FL-like look recovery (A1 daylight FL vs A1 daylight ST)!
    fl_cap = ROOT / "analysis/captures/device/memdbg/20261216_085911_creative_look_fl_0a3f83/devlmx_bank.bin"
    if fl_cap.is_file():
        bank = fl_cap.read_bytes()
        fl_c6 = np.frombuffer(bank[0xE0 + 768 * 8 + 192 * 1 : 0xE0 + 768 * 8 + 192 * 2], dtype="<i2").reshape(16, 6).copy()
        native_fl = ClkRecipe(
            name="SonyFL_Ref",
            devgma_y129=np.asarray(DEVGMA_FL_STILL_Y129, dtype=np.uint32),
            devlmx_16x6=fl_c6,
            devlut_3x405=np.zeros((3, 405), dtype=np.int8),
        )
        looks.append(("SonyFL_NativeRef", lambda srgb: simulate_clk_on_st_srgb(srgb, native_fl, illum=1)))

    for name, fn in looks:
        for mode_label, use_lmx, use_lut in (
            ("DevGma only", False, False),
            ("DevGma+DevLmx", True, False),
            ("Full .clk (3-mod)", True, True),
        ):
            rec, rep = fit_clk_recipe(fn, name=name, use_devlmx=use_lmx, use_devlut=use_lut)
            m = rep["metrics"]
            clip_tot = sum(rep["devlut_clipped_vertices"].values())
            print(
                f"{name:20s} | {mode_label:18s} | {m['de2000_mean']:7.3f} | {m['de2000_median']:6.3f} | "
                f"{m['de2000_p95']:6.3f} | {m['de2000_max']:6.3f} | {m['rgb8_rmse']:9.3f} | {clip_tot:8d}"
            )
            if mode_label == "Full .clk (3-mod)":
                # Quality assertions: full 3-module .clk must achieve sub-1.5 mean dE2000 on all looks
                assert m["de2000_mean"] < 1.5, f"{name} mean dE too high: {m['de2000_mean']}"
                if name == "SonyFL_NativeRef":
                    assert m["de2000_mean"] < 0.25, f"Native Sony FL recovery mean dE too high: {m['de2000_mean']}"
        print("-" * 102)


def test_custom_icons() -> None:
    from PIL import Image

    # 1. Badge label derivation
    assert derive_badge_label("FL2") == "FL2"
    assert derive_badge_label("nc") == "NC"
    assert derive_badge_label("C1") == "C1"
    assert derive_badge_label("ClassicNeg") == "CN"
    assert derive_badge_label("Portra400") == "P4"
    assert derive_badge_label("TealOrange") == "TO"
    assert derive_badge_label("FujiPro400H") == "FP4"
    assert derive_badge_label("Kodak Gold 200") == "KG2"
    assert derive_badge_label("Velvia") == "VE"
    assert derive_badge_label("胶片模拟") == "CL"
    assert derive_badge_label("") == "CL"

    # 2. High-nibble=even x, low-nibble=odd x bit-order roundtrip
    grid = np.zeros((CLK_ICON_H, CLK_ICON_W), dtype=np.uint8)
    grid[0, 0] = 0xA
    grid[0, 1] = 0x5
    grid[34, 68] = 0xF
    grid[34, 69] = 0x3
    packed = pack_idx4(grid)
    assert len(packed) == CLK_ICON_PIXEL_BYTES == 1225
    assert packed[0] == 0xA5
    assert packed[-1] == 0xF3
    assert np.array_equal(unpack_idx4(packed), grid)

    # 3. Sony stock box icon rendering & palette verification
    icon = render_sony_box_icon("CN")
    chunk = icon.to_bytes()
    assert len(chunk) == CLK_ICON_CHUNK_SIZE == 1312
    assert chunk[:4] == b"CLKI"
    icon2 = ClkIcon.from_bytes(chunk)
    assert icon2.pal_norm == SONY_BOX_PAL_NORM
    assert icon2.pal_sel == SONY_BOX_PAL_SEL
    assert icon2.pixels_idx4 == icon.pixels_idx4

    idx = unpack_idx4(icon.pixels_idx4)
    # Corner (0,0) transparent; foreground contains peak white 0xDDDF / Sony orange 0xD63F
    assert idx[0, 0] == 0 and icon.pal_norm[0] == 0x0000 and icon.pal_sel[0] == 0x0000
    assert int(np.sum(idx == 15)) > 80
    assert icon.pal_norm[15] == 0xDDDF and icon.pal_sel[15] == 0xD63F
    assert int(np.sum(idx == 4)) > 40 and icon.pal_norm[4] == 0x000F

    im_norm, im_sel = icon.to_rgba_images()
    assert im_norm.size == (70, 35) and im_sel.size == (70, 35)

    # Corrupt magic / dimensions / CRC -> must reject
    for off, xor_val, err_sub in (
        (0, 0x01, "magic"),
        (6, 0x01, "dimensions"),
        (100, 0x01, "CRC-32"),
    ):
        bad = bytearray(chunk)
        bad[off] ^= xor_val
        try:
            ClkIcon.from_bytes(bytes(bad))
            raise AssertionError(f"Expected ClkIcon error for {err_sub}")
        except ValueError as exc:
            assert err_sub in str(exc), str(exc)

    # 3b. Chinese CJK Sony box icon rendering + ASCII camera-safe filename constraint
    from tools.clk.clk_icon import derive_smart_badge_label
    from tools.clk.clk_convert import _safe_stem

    assert derive_smart_badge_label("佳能清透") == "清透"
    assert derive_smart_badge_label("理光负片") == "负片"
    assert derive_smart_badge_label("Portra400") == "P4"
    cjk_icon = render_sony_box_icon("负片", fallback_ascii="NC")
    assert len(cjk_icon.to_bytes()) == CLK_ICON_CHUNK_SIZE == 1312
    cjk_idx = unpack_idx4(cjk_icon.pixels_idx4)
    assert cjk_idx[0, 0] == 0 and int(np.sum(cjk_idx == 15)) > 80 and int(np.sum(cjk_idx == 4)) > 40
    assert _safe_stem("富士数码-gfx100s2_nc") == "gfx100s2_nc"
    assert _safe_stem("理光负片").isascii() and _safe_stem("理光负片") == "look"

    # 4. Custom PNG import (proportional scaling + transparent index 0 + auto Sony orange + dual PNG)
    src_norm = Image.new("RGBA", (140, 70), (0, 0, 0, 0))
    for y in range(14, 56):
        for x in range(30, 110):
            src_norm.putpixel((x, y), (221, 221, 221, 255) if x < 70 else (40, 180, 220, 255))
    src_sel = Image.new("RGBA", (140, 70), (0, 0, 0, 0))
    for y in range(14, 56):
        for x in range(30, 110):
            src_sel.putpixel((x, y), (221, 102, 51, 255))

    png_auto = icon_from_png(src_norm)
    assert png_auto.pal_norm[0] == 0x0000 and png_auto.pal_sel[0] == 0x0000
    assert 0xDDDF in png_auto.pal_norm and 0xD63F in png_auto.pal_sel
    png_dual = icon_from_png(src_norm, src_sel)
    assert 0xD63F in png_dual.pal_sel

    # 5. ClkRecipe v1 base (2,560 B) vs v1+CLKI icon (3,872 B): first 2,560 B & recipe CRC-32 are byte-identical!
    base_rec = ClkRecipe(name="ClassicNeg")
    raw_v1 = base_rec.to_bytes()
    assert len(raw_v1) == CLK_SIZE == 2560

    rec_v2 = ClkRecipe(name="ClassicNeg").with_default_icon()
    raw_v2 = rec_v2.to_bytes()
    assert len(raw_v2) == CLK_SIZE_WITH_ICON == 3872
    assert raw_v2[:CLK_SIZE] == raw_v1, "Icon chunk MUST NOT alter first 2,560 B or recipe CRC-32"

    parsed_v2 = ClkRecipe.from_bytes(raw_v2)
    assert parsed_v2.icon is not None
    assert parsed_v2.icon.to_bytes() == rec_v2.icon.to_bytes()
    assert parsed_v2.to_bytes() == raw_v2

    # Invalid length rejected
    try:
        ClkRecipe.from_bytes(raw_v1 + b"\x00" * 16)
        raise AssertionError("Expected invalid .clk size error")
    except ValueError as exc:
        assert "Invalid .clk size" in str(exc)

    # 6. Batch patch CLI (upgrade legacy 2,560 B -> 3,872 B in-place & strip back without changing recipe bytes)
    from tools.clk.clk_icon import main as clk_icon_main

    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        p_a = tdir / "classic.clk"
        p_b = tdir / "portra.clk"
        raw_a = ClkRecipe(name="ClassicNeg").to_bytes()
        raw_b = ClkRecipe(name="Portra400").to_bytes()
        p_a.write_bytes(raw_a)
        p_b.write_bytes(raw_b)

        assert clk_icon_main([str(tdir), "--preview-dir", str(tdir / "prev")]) == 0
        up_a, up_b = p_a.read_bytes(), p_b.read_bytes()
        assert len(up_a) == CLK_SIZE_WITH_ICON and up_a[:CLK_SIZE] == raw_a
        assert len(up_b) == CLK_SIZE_WITH_ICON and up_b[:CLK_SIZE] == raw_b
        assert (tdir / "prev" / "classic_norm.png").is_file()
        assert (tdir / "prev" / "portra_sel.png").is_file()

        # Re-run without --force skips existing; --strip returns exact original 2,560 B bytes
        assert clk_icon_main([str(tdir)]) == 0
        assert p_a.read_bytes() == up_a
        assert clk_icon_main([str(p_a), "--strip"]) == 0
        assert p_a.read_bytes() == raw_a

    print("CUSTOM_ICON_TESTS_OK")


def test_audit_fit_and_sim_regressions() -> None:
    """Regression checks for P2-5 (pure B&W .cube auto-monochrome) and P2-6 (TITLE #, invert_devlmx, simulate_clk)."""
    from tools.clk.camdev_sim import invert_devlmx, linear_to_srgb, srgb_to_lab
    from tools.clk.clk_fit import load_cube_3d
    from tools.clk.clk_format import FLAG_MONOCHROME

    # 1. [P2-5] Pure monochrome target automatically enables FLAG_MONOCHROME with zero chroma residual
    def _bw_luma(rgb: np.ndarray) -> np.ndarray:
        y = 0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]
        return np.stack([y, y, y], axis=-1)

    rec_bw, _ = fit_clk_recipe(_bw_luma, name="PureBWCube", train_grid=11, eval_grid=11)
    assert (rec_bw.flags & FLAG_MONOCHROME) != 0, "Pure B&W target must set FLAG_MONOCHROME"
    ax = np.linspace(0.0, 1.0, 9)
    bb, gg, rr = np.meshgrid(ax, ax, ax, indexing="ij")
    grid9 = np.stack([rr, gg, bb], axis=-1).reshape(-1, 3)
    out_bw = simulate_clk_on_st_srgb(grid9, rec_bw, illum=1)
    lab_bw = srgb_to_lab(out_bw)
    assert float(np.max(np.hypot(lab_bw[..., 1], lab_bw[..., 2]))) < 1e-4

    # 2. [P2-6] load_cube_3d keeps '#' inside quoted TITLE
    with tempfile.TemporaryDirectory() as td:
        cube_p = Path(td) / "hash_title.cube"
        lines = ['TITLE "Kodak #1 Gold" # trailing comment', "LUT_3D_SIZE 2"]
        for b in (0.0, 1.0):
            for g in (0.0, 1.0):
                for r in (0.0, 1.0):
                    lines.append(f"{r:.1f} {g:.1f} {b:.1f}")
        cube_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        lut = load_cube_3d(cube_p)
        assert lut.title == "Kodak #1 Gold", f"TITLE truncated: {lut.title!r}"

    # 3. [P2-6] simulate_clk non-CC1 branch zeroes chroma under FLAG_MONOCHROME
    rec_mono_nocc1 = ClkRecipe(name="MonoNoCC1", flags=FLAG_ENABLE_DEVGMA | FLAG_MONOCHROME)
    sat = np.array([[0.8, 0.1, 0.1], [0.1, 0.8, 0.2]])
    out_m = simulate_clk(sat, rec_mono_nocc1)
    assert float(np.max(np.abs(out_m - out_m[:, :1]))) < 1e-9

    # 4. [P2-6] invert_devlmx default n_iter=12 tight max dE on 17^3 grid
    st_lmx = np.asarray(DEVLMX_ST_STILL_3X16X6[1], dtype=np.float64)
    ax17 = np.linspace(0.0, 1.0, 17)
    b17, g17, r17 = np.meshgrid(ax17, ax17, ax17, indexing="ij")
    pts17 = np.stack([r17, g17, b17], axis=-1).reshape(-1, 3)
    y_fwd = apply_devlmx(pts17, st_lmx, sony_hue=True)
    x_inv = invert_devlmx(y_fwd, st_lmx, sony_hue=True)
    y_chk = apply_devlmx(x_inv, st_lmx, sony_hue=True)
    max_de = float(np.max(delta_e_2000(linear_to_srgb(np.clip(y_fwd, 0, 1)), linear_to_srgb(np.clip(y_chk, 0, 1)))))
    assert max_de < 0.5, f"invert_devlmx default max dE too high: {max_de}"

    # 5. [R3 P1-1] Firmware cp_clk.c:408 alignment: default_daylight_illum always returns 1 (scene daylight),
    #    while (DEVLMX=1, LMX_3ILLUM=0) folds ONLY devlmx bank lookup to bank 0 while keeping daylight CC1/ST.
    from tools.clk.camdev_sim import default_daylight_illum, simulate_clk_from_camera_linear, st_srgb_to_camera_linear
    from tools.clk.rom_tables import CC1_ST_STILL_3X8
    assert default_daylight_illum(0) == 1
    assert default_daylight_illum(FLAG_LMX_3ILLUM) == 1
    assert default_daylight_illum(FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM) == 1
    assert default_daylight_illum(FLAG_ENABLE_DEVLMX) == 1

    # Distinct bank 0 (custom ST day) vs bank 1 (wildly shifted) + custom CC1 with distinct warm/day weights
    lmx_single = np.asarray(DEVLMX_ST_STILL_3X16X6, dtype=np.int16).copy()
    lmx_single[0] = DEVLMX_ST_STILL_3X16X6[1]
    lmx_single[1] = np.full((16, 6), 500, dtype=np.int16)  # must NOT be read when LMX_3ILLUM=0
    cc1_diff = np.asarray(CC1_ST_STILL_3X8, dtype=np.int16).copy()
    cc1_diff[0] = np.array([-400, -400, -400, -400, 0, 0, 0, 0], dtype=np.int16)  # strong warm shift
    rec_10 = ClkRecipe(
        name="SingleBankLMX",
        flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_ENABLE_CC1,  # DEVLMX=1, LMX_3ILLUM=0
        cc1_3x8=cc1_diff,
        devgma_y129=np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.uint32),
        devlmx_3x16x6=lmx_single,
    )
    # Reference recipe with LMX_3ILLUM=1 where bank 1 equals lmx_single[0]
    lmx_ref3 = lmx_single.copy()
    lmx_ref3[1] = lmx_single[0]
    rec_11_ref = ClkRecipe(
        name="Ref3BankLMX",
        flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM | FLAG_ENABLE_CC1,
        cc1_3x8=cc1_diff,
        devgma_y129=np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.uint32),
        devlmx_3x16x6=lmx_ref3,
    )
    probe_cc = np.array([[0.75, 0.25, 0.20], [0.20, 0.70, 0.30], [0.20, 0.35, 0.80]], dtype=np.float64)
    out_10 = simulate_clk_on_st_srgb(probe_cc, rec_10, illum=1)
    out_11_ref = simulate_clk_on_st_srgb(probe_cc, rec_11_ref, illum=1)
    out_10_warm = simulate_clk_on_st_srgb(probe_cc, rec_10, illum=0)
    assert float(np.max(np.abs(out_10 - out_11_ref))) < 1e-12, "Single-bank (1,0) must read bank 0 with daylight CC1/ST"
    assert float(np.max(np.abs(out_10 - out_10_warm))) > 0.05, "Daylight (illum=1) must differ from warm CC1 (illum=0)"

    # 6. [R3 P0-1] Inverted/negative tone curve raises clean ValueError (never IndexError)
    from tools.clk.clk_fit import _invert_devgma_monotone
    try:
        fit_clk_recipe(lambda x: 1.0 - x, name="InvertedCube", train_grid=9, eval_grid=9)
        raise AssertionError("Expected ValueError for inverted tone curve")
    except ValueError as exc:
        assert "Inverted" in str(exc) or "non-monotonic" in str(exc), str(exc)
    # Direct flat y129 call into _invert_devgma_monotone must also not raise IndexError
    flat_y = np.full(129, 131072, dtype=np.uint32)
    x_inv_flat, dydx_flat = _invert_devgma_monotone(np.array([[0.5, 0.5, 0.5]]), flat_y)
    assert x_inv_flat.shape == (1, 3) and dydx_flat.shape == (1, 3)

    # 7. [R3 P0-2] evaluate_fit / fit_clk_recipe report includes neutral_gray and skin_tone metrics
    _, rep_m = fit_clk_recipe(look_portra_400, name="MetricKeys", train_grid=11, eval_grid=11)
    for k in ("neutral_gray_de2000_mean", "neutral_gray_de2000_max", "skin_tone_de2000_mean", "skin_tone_de2000_max"):
        assert k in rep_m["metrics"] and np.isfinite(rep_m["metrics"][k]), f"Missing metric key {k}: {rep_m['metrics']}"

    # 8. [R3 P2-3] load_cube_3d parses LUT_3D_INPUT_RANGE instead of silently swallowing it
    with tempfile.TemporaryDirectory() as td:
        p_rng = Path(td) / "input_range.cube"
        lines = ["LUT_3D_SIZE 2", "LUT_3D_INPUT_RANGE -0.2 1.5"]
        for b in (0.0, 1.0):
            for g in (0.0, 1.0):
                for r in (0.0, 1.0):
                    lines.append(f"{r:.1f} {g:.1f} {b:.1f}")
        p_rng.write_text("\n".join(lines) + "\n", encoding="utf-8")
        lut_r = load_cube_3d(p_rng)
        assert np.allclose(lut_r.domain_min, [-0.2, -0.2, -0.2])
        assert np.allclose(lut_r.domain_max, [1.5, 1.5, 1.5])


def main() -> int:
    test_rom_and_format()
    test_custom_icons()
    test_simulator_invariants()
    test_audit_fit_and_sim_regressions()
    run_benchmarks()
    print("ALL_CLK_TESTS_AND_BENCHMARKS_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
