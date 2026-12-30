#!/usr/bin/env python3
"""Offline unit & accuracy tests for tools/clk/clk_profile_import.py (.dcp / .xml / .xmp -> .clk)."""
from __future__ import annotations

from pathlib import Path
import struct
import sys
import tempfile
import zlib

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.clk.camdev_sim import (  # noqa: E402
    delta_e_2000,
    linear_to_srgb,
    simulate_clk_on_st_srgb,
    srgb_to_linear,
)
from tools.clk.clk_fit import fit_clk_recipe  # noqa: E402
from tools.clk.clk_format import (  # noqa: E402
    CLK_SIZE,
    FLAG_ENABLE_DEVGMA,
    FLAG_ENABLE_DEVLMX,
    FLAG_ENABLE_DEVLUT,
    FLAG_LMX_3ILLUM,
    FLAG_MONOCHROME,
    ClkRecipe,
)
from tools.clk.clk_profile_import import (  # noqa: E402
    _ADOBE_B85_ALPHA,
    DcpProfile,
    apply_dng_hsv_table,
    apply_dng_tone_curve,
    clk_to_dcp_profile,
    decode_adobe_base85_zlib,
    encode_adobe_base85_zlib,
    export_clk_to_cube,
    export_clk_to_dcp,
    export_clk_to_xml,
    export_clk_to_xmp,
    export_dcptool_xml,
    fit_dcp_to_clk,
    fit_xmp_to_clk,
    invert_dng_hsv_table,
    invert_dng_tone_curve,
    load_and_fit_profile,
    load_dcp,
    load_dcptool_xml,
    load_xmp,
    main as profile_cli_main,
    save_dcp,
)
from tools.clk.rom_tables import (  # noqa: E402
    DEVGMA_FL_STILL_Y129,
    DEVGMA_ST_STILL_COL6_Y129,
    DEVLMX_ST_STILL_3X16X6,
)


def _encode_adobe_base85_zlib(raw: bytes) -> str:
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


def _write_synthetic_dcp(path: Path, prof: DcpProfile, big_endian: bool = False) -> Path:
    end = ">" if big_endian else "<"
    entries: list[tuple[int, int, int, bytes]] = []

    def add_str(tag: int, s: str) -> None:
        b = s.encode("utf-8") + b"\x00"
        entries.append((tag, 2, len(b), b))

    def add_u16(tag: int, vals: list[int]) -> None:
        entries.append((tag, 3, len(vals), struct.pack(end + f"{len(vals)}H", *vals)))

    def add_u32(tag: int, vals: list[int]) -> None:
        entries.append((tag, 4, len(vals), struct.pack(end + f"{len(vals)}I", *vals)))

    def add_srat(tag: int, vals: list[float]) -> None:
        pairs: list[int] = []
        for v in vals:
            pairs.extend([int(round(v * 10000)), 10000])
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
    add_u16(0xC65A, [prof.illuminant1])
    add_u16(0xC65B, [prof.illuminant2])
    add_str(0xC6F8, prof.profile_name)
    if prof.hue_sat_dims is not None:
        add_u32(0xC6F9, list(prof.hue_sat_dims))
    if prof.hue_sat_data1 is not None:
        add_f32(0xC6FA, prof.hue_sat_data1)
    if prof.hue_sat_data2 is not None:
        add_f32(0xC6FB, prof.hue_sat_data2)
    if prof.tone_curve is not None:
        add_f32(0xC6FC, prof.tone_curve)
    if prof.forward_matrix1 is not None:
        add_srat(0xC714, prof.forward_matrix1.ravel().tolist())
    if prof.forward_matrix2 is not None:
        add_srat(0xC715, prof.forward_matrix2.ravel().tolist())
    if prof.look_table_dims is not None:
        add_u32(0xC725, list(prof.look_table_dims))
    if prof.look_table_data is not None:
        add_f32(0xC726, prof.look_table_data)
    if prof.hue_sat_encoding:
        add_u32(0xC7A3, [prof.hue_sat_encoding])
    if prof.look_table_encoding:
        add_u32(0xC7A4, [prof.look_table_encoding])
    if abs(prof.baseline_exposure_offset) > 1e-9:
        add_srat(0xC7A5, [prof.baseline_exposure_offset])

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
            ifd.extend(struct.pack(end + "HHII", tag, typ, cnt, data_off + len(extra)))
            extra.extend(raw)
            if len(extra) & 1:
                extra.append(0)
    ifd.extend(struct.pack(end + "I", 0))
    path.write_bytes(header + bytes(ifd) + bytes(extra))
    return path


def _make_sample_dcp() -> DcpProfile:
    hd, sd, vd = 12, 4, 2
    hs1 = np.zeros((vd, hd, sd, 3), dtype=np.float64)
    hs1[..., 1] = 1.0
    hs1[..., 2] = 1.0
    hs2 = hs1.copy()
    for h in range(hd):
        ang = h * 360.0 / hd
        for s in range(sd):
            sf = s / (sd - 1)
            hs1[:, h, s, 0] = -4.0 * sf * np.sin(np.radians(ang))
            hs1[:, h, s, 1] = 1.0 + 0.08 * sf
            hs2[:, h, s, 0] = +3.5 * sf * np.cos(np.radians(ang))
            hs2[:, h, s, 1] = 1.0 - 0.05 * sf
    lk = np.zeros((2, 12, 4, 3), dtype=np.float64)
    lk[..., 1] = 1.0
    lk[..., 2] = 1.0
    lk[1, 3:6, 1:, 0] = 5.0
    lk[:, :, 1:, 1] = 1.06

    return DcpProfile(
        profile_name="SyntheticDualDCP",
        camera_model="SONY ILCE-7M4",
        illuminant1=17,
        illuminant2=23,
        forward_matrix1=np.array([
            [0.5635, 0.1733, 0.2275],
            [0.2445, 0.6820, 0.0734],
            [0.0001, 0.1210, 0.7040],
        ], dtype=np.float64),
        forward_matrix2=np.array([
            [0.6726, 0.1222, 0.1695],
            [0.3067, 0.6433, 0.0500],
            [0.0001, 0.0019, 0.8231],
        ], dtype=np.float64),
        hue_sat_dims=(hd, sd, vd),
        hue_sat_data1=hs1.reshape(-1),
        hue_sat_data2=hs2.reshape(-1),
        hue_sat_encoding=1,
        look_table_dims=(12, 4, 2),
        look_table_data=lk.reshape(-1),
        look_table_encoding=1,
        tone_curve=np.array([[0.0, 0.0], [0.25, 0.22], [0.5, 0.52], [0.75, 0.79], [1.0, 1.0]]),
        baseline_exposure_offset=0.1,
    )


def test_dcp_binary_and_xml_roundtrip() -> None:
    prof = _make_sample_dcp()
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        for be in (False, True):
            dcp_p = _write_synthetic_dcp(tdir / f"test_{'be' if be else 'le'}.dcp", prof, big_endian=be)
            loaded = load_dcp(dcp_p)
            assert loaded.profile_name == prof.profile_name
            assert loaded.camera_model == prof.camera_model
            assert loaded.illuminant1 == 17 and loaded.illuminant2 == 23
            assert loaded.hue_sat_dims == prof.hue_sat_dims
            assert loaded.look_table_dims == prof.look_table_dims
            assert loaded.hue_sat_encoding == 1 and loaded.look_table_encoding == 1
            assert np.allclose(loaded.forward_matrix1, prof.forward_matrix1, atol=1e-4)
            assert np.allclose(loaded.forward_matrix2, prof.forward_matrix2, atol=1e-4)
            assert np.allclose(loaded.hue_sat_data1, prof.hue_sat_data1, atol=1e-5)
            assert np.allclose(loaded.hue_sat_data2, prof.hue_sat_data2, atol=1e-5)
            assert np.allclose(loaded.look_table_data, prof.look_table_data, atol=1e-5)
            assert np.allclose(loaded.tone_curve, prof.tone_curve, atol=1e-5)
            assert abs(loaded.baseline_exposure_offset - 0.1) < 1e-4

        xml_p = export_dcptool_xml(prof, tdir / "test.xml")
        loaded_xml = load_dcptool_xml(xml_p)
        r_dcp, _ = fit_dcp_to_clk(load_dcp(tdir / "test_le.dcp"), name="Parity", train_grid=11, eval_grid=11)
        r_xml, _ = fit_dcp_to_clk(loaded_xml, name="Parity", train_grid=11, eval_grid=11)
        assert r_dcp.to_bytes() == r_xml.to_bytes(), ".dcp and dcpTool .xml must produce bit-exact .clk"


def test_base_dcp_self_identity_inversion() -> None:
    prof = _make_sample_dcp()
    rng = np.random.default_rng(42)
    pts = rng.uniform(0.05, 0.92, size=(500, 3))

    # Standalone inverse checks for ToneCurve and HSV table
    tc_fwd = apply_dng_tone_curve(pts, prof.tone_curve)
    tc_inv = invert_dng_tone_curve(tc_fwd, prof.tone_curve)
    assert np.max(np.abs(tc_inv - pts)) < 1e-3, f"ToneCurve inv err={np.max(np.abs(tc_inv - pts))}"

    hs_fwd = apply_dng_hsv_table(pts, prof.hue_sat_dims, prof.hue_sat_data2, encoding=1)
    hs_inv = invert_dng_hsv_table(hs_fwd, prof.hue_sat_dims, prof.hue_sat_data2, encoding=1)
    assert np.max(np.abs(hs_inv - pts)) < 2e-3, f"HSV table inv err={np.max(np.abs(hs_inv - pts))}"

    # Full DCP self-vs-self differential must be identity
    out = prof.eval_srgb(pts, illum_idx=2, base_dcp=prof)
    de = delta_e_2000(out, pts)
    assert float(np.mean(de)) < 0.05, f"Self-vs-self base_dcp mean dE={np.mean(de)}"
    assert float(np.max(de)) < 0.35, f"Self-vs-self base_dcp max dE={np.max(de)}"


def test_xmp_enhanced_rgb_table_and_preset() -> None:
    # Build synthetic 9^3 Rec.2020 dng_rgb_table with warm golden shift
    n = 9
    grid = np.round(np.linspace(0, 65535, n)).astype(np.int32)
    r, g, b = np.meshgrid(grid, grid, grid, indexing="ij")
    ident = np.stack([r, g, b], axis=-1)
    tgt_f = ident / 65535.0
    # Smooth warm film look: boost R slightly, lower B slightly, mild S-curve
    out_f = np.empty_like(tgt_f)
    out_f[..., 0] = np.clip(tgt_f[..., 0] ** 0.95, 0.0, 1.0)
    out_f[..., 1] = np.clip(tgt_f[..., 1] ** 1.00, 0.0, 1.0)
    out_f[..., 2] = np.clip(tgt_f[..., 2] ** 1.08, 0.0, 1.0)
    out_u16 = np.round(out_f * 65535.0).astype(np.int32)
    deltas = ((out_u16 - ident) & 0xFFFF).astype("<u2")

    raw_tbl = (
        struct.pack("<4I", 1, 1, 3, n)
        + deltas.tobytes()
        + struct.pack("<3I2d", 4, 4, 0, 0.2, 1.5)
    )
    b85 = _encode_adobe_base85_zlib(raw_tbl)
    assert decode_adobe_base85_zlib(b85) == raw_tbl

    tid = "0123456789ABCDEF0123456789ABCDEF"
    xmp_enhanced = f"""<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"
    crs:CameraProfile="Adobe Standard"
    crs:RGBTable="{tid}"
    crs:Table_{tid}="{b85}">
   <crs:Name><rdf:Alt><rdf:li xml:lang="x-default">SynthRec2020</rdf:li></rdf:Alt></crs:Name>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"""

    xmp_bw_preset = """<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"
    crs:ConvertToGrayscale="True"
    crs:Contrast2012="+15"
    crs:Dehaze="+10">
   <crs:Name><rdf:Alt><rdf:li xml:lang="x-default">MonoPreset</rdf:li></rdf:Alt></crs:Name>
   <crs:ToneCurvePV2012>
    <rdf:Seq><rdf:li>0, 5</rdf:li><rdf:li>128, 134</rdf:li><rdf:li>255, 250</rdf:li></rdf:Seq>
   </crs:ToneCurvePV2012>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"""

    with tempfile.TemporaryDirectory() as td:
        p1 = Path(td) / "enh.xmp"
        p1.write_text(xmp_enhanced, encoding="utf-8")
        prof1 = load_xmp(p1)
        assert prof1.rgb_table is not None
        assert prof1.rgb_table.primaries == 4 and prof1.rgb_table.gamma == 4
        rec1, rep1 = fit_xmp_to_clk(prof1, train_grid=13, eval_grid=15)
        raw1 = rec1.to_bytes()
        assert len(raw1) == CLK_SIZE
        assert ClkRecipe.from_bytes(raw1).name == "SynthRec2020"
        assert rep1["metrics"]["de2000_mean"] < 0.8, f"Enhanced XMP dE={rep1['metrics']}"
        assert len(rep1["notes"]) >= 1

        p2 = Path(td) / "mono.xmp"
        p2.write_text(xmp_bw_preset, encoding="utf-8")
        rec2, rep2 = load_and_fit_profile(p2, train_grid=13, eval_grid=15)
        assert rec2.flags & FLAG_MONOCHROME
        assert len(rep2["warnings"]) == 1 and "Dehaze" in rep2["warnings"][0]
        assert rep2["metrics"]["neutral_gray_de2000_mean"] < 0.05, f"Mono gray dE={rep2['metrics']}"
        assert rep2["metrics"]["skin_tone_de2000_mean"] < 1.0, f"Mono skin dE={rep2['metrics']}"
        # Verify neutral monochrome output
        test_rgb = np.array([[0.8, 0.2, 0.2], [0.2, 0.7, 0.3], [0.1, 0.3, 0.9]])
        sim = simulate_clk_on_st_srgb(test_rgb, rec2)
        assert np.max(np.abs(sim - sim.mean(axis=-1, keepdims=True))) < 0.04


def test_clk_reverse_export_calibration() -> None:
    """Comprehensive color calibration benchmark for .clk -> .xmp / .dcp / .xml / .cube & roundtrip."""
    from tools.clk.test_clk import look_classic_negative, look_portra_400, look_teal_orange

    # 1. Exact Sony ST identity .clk
    st_id = ClkRecipe(
        name="SonyST_Identity",
        flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_ENABLE_DEVLUT | FLAG_LMX_3ILLUM,
        devgma_y129=np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.uint32),
        devlmx_3x16x6=np.asarray(DEVLMX_ST_STILL_3X16X6, dtype=np.int16),
        devlut_3x405=np.zeros((3, 405), dtype=np.int8),
    )

    # 2. Pure film looks fitted into .clk
    rec_portra, _ = fit_clk_recipe(look_portra_400, name="Portra400", train_grid=15, eval_grid=15)
    rec_classic, _ = fit_clk_recipe(look_classic_negative, name="ClassicNeg", train_grid=15, eval_grid=15)
    rec_to, _ = fit_clk_recipe(look_teal_orange, name="TealOrange", train_grid=15, eval_grid=15)

    # 3. Dual-illuminant .clk (distinct warm vs daylight DevLmx + FL gamma)
    base_dcp = _make_sample_dcp()
    rec_dual, _ = fit_dcp_to_clk(base_dcp, name="DualIllumFilm", train_grid=13, eval_grid=15)
    assert rec_dual.flags & FLAG_LMX_3ILLUM

    # 4. Pure linear-light monochrome .clk (matches Sony A7M4 DevLmx + Adobe ConvertToGrayscale)
    def _mono_curve(x: np.ndarray) -> np.ndarray:
        lin = srgb_to_linear(x)
        y_lin = 0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2]
        y = np.clip(0.02 + 0.96 * np.power(linear_to_srgb(y_lin), 1.15), 0.0, 1.0)
        return np.repeat(y[..., None], 3, axis=-1)

    rec_mono, _ = fit_clk_recipe(_mono_curve, name="AcrosBW", train_grid=15, eval_grid=15, use_devlut=False)
    rec_mono.flags |= FLAG_MONOCHROME

    cases = [
        ("SonyST_Identity", st_id, None),
        ("Portra400", rec_portra, None),
        ("ClassicNeg", rec_classic, None),
        ("TealOrange", rec_to, None),
        ("DualIllumFilm", rec_dual, None),
        ("DualIllum+Base", rec_dual, base_dcp),
        ("AcrosBW", rec_mono, None),
    ]

    print("\n=== .clk Reverse-Export Color Calibration Matrix (21^3 = 9,261 colors + Neutral + Skin) ===")
    print(f"{'Look':16s} | {'Format':8s} | {'Mean dE':7s} | {'P95 dE':7s} | {'Max dE':7s} | {'Neu dE':7s} | {'Skin dE':7s} | {'RMSE8':6s}")
    print("-" * 88)

    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        for label, rec, bdcp in cases:
            p_xmp = tdir / f"{label}.xmp"
            p_dcp = tdir / f"{label}.dcp"
            p_xml = tdir / f"{label}.xml"
            p_cube = tdir / f"{label}.cube"

            _, rep_xmp = export_clk_to_xmp(rec, p_xmp, divisions=33, eval_grid=21)
            _, rep_dcp = export_clk_to_dcp(rec, p_dcp, base_dcp=bdcp, eval_grid=21)
            _, rep_xml = export_clk_to_xml(rec, p_xml, base_dcp=bdcp, eval_grid=21)
            _, rep_cube = export_clk_to_cube(rec, p_cube, size=33, eval_grid=21)

            mx = rep_xmp["metrics"]
            md = rep_dcp["metrics_daylight"]
            ml = rep_xml["metrics_daylight"]
            mc = rep_cube["metrics"]

            for tag, m in (("XMP 33^3", mx), ("CUBE 33", mc), ("DCP Day", md), ("XML Day", ml)):
                print(
                    f"{label:16s} | {tag:8s} | {m['de2000_mean']:7.4f} | {m['de2000_p95']:7.4f} | "
                    f"{m['de2000_max']:7.4f} | {m['neutral_de2000_mean']:7.4f} | "
                    f"{m['skin_de2000_mean']:7.4f} | {m['rgb8_rmse']:6.3f}"
                )
            if rep_dcp["dual_illuminant"]:
                mw = rep_dcp["metrics_warm"]
                print(
                    f"{label:16s} | {'DCP Warm':8s} | {mw['de2000_mean']:7.4f} | {mw['de2000_p95']:7.4f} | "
                    f"{mw['de2000_max']:7.4f} | {mw['neutral_de2000_mean']:7.4f} | "
                    f"{mw['skin_de2000_mean']:7.4f} | {mw['rgb8_rmse']:6.3f}"
                )
            print("-" * 88)

            # Strict quantitative calibration gates (all well below 1.0 JND)
            assert mx["de2000_mean"] < 0.15, f"{label} XMP mean dE too high: {mx}"
            assert mx["neutral_de2000_mean"] < 0.30, f"{label} XMP neutral dE too high: {mx}"
            assert mx["skin_de2000_mean"] < 0.15, f"{label} XMP skin dE too high: {mx}"
            assert mc["de2000_mean"] < 0.15, f"{label} CUBE mean dE too high: {mc}"

            # Binary .dcp <-> dcpTool .xml parity (must match within float32/6-decimal formatting)
            assert abs(md["de2000_mean"] - ml["de2000_mean"]) < 0.01, (md, ml)

            if label == "SonyST_Identity":
                assert rep_dcp["dual_illuminant"] is False
                assert mx["de2000_mean"] < 0.01
                assert md["de2000_mean"] < 0.05
                assert md["neutral_de2000_mean"] < 0.02
                assert md["skin_de2000_mean"] < 0.01
            elif label == "AcrosBW":
                assert md["de2000_mean"] < 0.90, f"AcrosBW DCP dE: {md}"
                assert md["neutral_de2000_mean"] < 0.05
                assert md["skin_de2000_mean"] < 0.25
            elif label in ("DualIllumFilm", "DualIllum+Base"):
                assert rep_dcp["dual_illuminant"] is True
                assert md["de2000_mean"] < 0.60, f"{label} DCP daylight dE too high: {md}"
                assert md["skin_de2000_mean"] < 0.25, f"{label} DCP daylight skin dE too high: {md}"
                assert rep_dcp["metrics_warm"]["de2000_mean"] < 0.90, (
                    f"{label} DCP warm dE too high: {rep_dcp['metrics_warm']}"
                )
            elif label == "Portra400":
                assert rep_dcp["dual_illuminant"] is False
                assert md["de2000_mean"] < 0.60, f"Portra400 DCP dE: {md}"
                assert md["skin_de2000_mean"] < 0.20, f"Portra400 DCP skin dE: {md}"
            else:
                # ClassicNeg / TealOrange tint neutral gray (DNG 1.4 multiplicative HSV limitation):
                # verify warning is emitted while chromatic & skin mapping stay well-calibrated.
                assert rep_dcp["dual_illuminant"] is False
                assert any("neutral gray" in w for w in rep_dcp["warnings"]), rep_dcp["warnings"]
                assert md["de2000_mean"] < 0.80, f"{label} DCP dE: {md}"
                assert md["skin_de2000_mean"] < 0.25, f"{label} DCP skin dE: {md}"

        # Closed-loop bidirectional roundtrip: .clk -> .xmp -> .clk' (Portra400) & .clk -> .dcp -> .clk' (DualIllum)
        rec_portra_rt, rep_portra_rt = load_and_fit_profile(tdir / "Portra400.xmp", train_grid=15, eval_grid=17)
        grid17 = np.stack(np.meshgrid(*([np.linspace(0.0, 1.0, 17)] * 3), indexing="ij"), axis=-1).reshape(-1, 3)
        de_xmp_rt = float(np.mean(delta_e_2000(
            simulate_clk_on_st_srgb(grid17, rec_portra, illum=0),
            simulate_clk_on_st_srgb(grid17, rec_portra_rt, illum=0),
        )))
        print(f"Closed-loop roundtrip Portra400 (.clk -> .xmp -> .clk): mean dE00 = {de_xmp_rt:.4f}")
        assert de_xmp_rt < 0.35, f"XMP roundtrip dE too high: {de_xmp_rt}"

        rec_dual_rt, _ = load_and_fit_profile(tdir / "DualIllumFilm.dcp", train_grid=13, eval_grid=15)
        de_dcp_day_rt = float(np.mean(delta_e_2000(
            simulate_clk_on_st_srgb(grid17, rec_dual, illum=1),
            simulate_clk_on_st_srgb(grid17, rec_dual_rt, illum=1),
        )))
        de_dcp_warm_rt = float(np.mean(delta_e_2000(
            simulate_clk_on_st_srgb(grid17, rec_dual, illum=0),
            simulate_clk_on_st_srgb(grid17, rec_dual_rt, illum=0),
        )))
        print(
            f"Closed-loop roundtrip DualIllum (.clk -> .dcp -> .clk): "
            f"daylight dE00 = {de_dcp_day_rt:.4f}, warm dE00 = {de_dcp_warm_rt:.4f}"
        )
        assert de_dcp_day_rt < 0.80 and de_dcp_warm_rt < 1.20

        # CLI `export` smoke test (3,872 B icon-bearing .clk -> .xmp / .dcp / .xml / .cube)
        clk_in = tdir / "cli_in.clk"
        rec_portra.with_default_icon("P4").save(clk_in)
        assert clk_in.stat().st_size == 3872
        for ext in ("xmp", "dcp", "xml", "cube"):
            out_f = tdir / f"cli_out.{ext}"
            assert profile_cli_main(["export", str(clk_in), "-o", str(out_f)]) == 0
            assert out_f.is_file() and out_f.stat().st_size > 100


def main() -> int:
    test_dcp_binary_and_xml_roundtrip()
    print("PASS test_dcp_binary_and_xml_roundtrip")
    test_base_dcp_self_identity_inversion()
    print("PASS test_base_dcp_self_identity_inversion")
    test_xmp_enhanced_rgb_table_and_preset()
    print("PASS test_xmp_enhanced_rgb_table_and_preset")
    test_clk_reverse_export_calibration()
    print("PASS test_clk_reverse_export_calibration")
    print("ALL_CLK_PROFILE_IMPORT_TESTS_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
