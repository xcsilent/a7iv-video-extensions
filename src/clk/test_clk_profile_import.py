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


def test_audit_regressions() -> None:
    """Regression suite locking all 2026-12-31 color-audit fixes (P0-1..P0-3, P1-2, P2-1..P2-3)."""
    # 1. [P0-1] DNG ProfileToneCurve (Tag 50940) must evaluate & invert strictly in linear ProPhoto [0, 1]
    acr_pts = np.array([[0.0, 0.0], [0.18039, 0.06063], [0.5, 0.35], [1.0, 1.0]], dtype=np.float64)
    p18 = np.array([[0.18039, 0.18039, 0.18039]], dtype=np.float64)
    out18 = apply_dng_tone_curve(p18, acr_pts)
    assert abs(float(out18[0, 0]) - 0.06063) < 1e-4, f"Expected linear 0.06063, got {out18[0, 0]}"
    rt18 = invert_dng_tone_curve(out18, acr_pts)
    assert abs(float(rt18[0, 0]) - 0.18039) < 1e-4, f"ToneCurve linear inverse err: {rt18[0, 0]}"

    # Exported .clk -> .dcp must write linear ProfileToneCurve (check +1 EV gray curve)
    rec_bright, _ = fit_clk_recipe(
        lambda x: linear_to_srgb(np.clip(srgb_to_linear(x) * 2.0, 0.0, 1.0)),
        name="Plus1EV",
        train_grid=11,
        eval_grid=11,
    )
    dcp_bright, _ = clk_to_dcp_profile(rec_bright, eval_grid=11)
    assert dcp_bright.tone_curve is not None
    # Exported DCP composes +1 EV on top of ACR3_DEFAULT_TONE_CURVE (ACR3(0.18)=0.36 -> +1 EV ~0.72)
    y_at_18 = float(np.interp(0.18, dcp_bright.tone_curve[:, 0], dcp_bright.tone_curve[:, 1]))
    assert 0.65 < y_at_18 < 0.78, f"Exported +1EV ACR3-composed ToneCurve at x=0.18 expected ~0.72, got {y_at_18}"
    # And when evaluated on sRGB 0.50 (lin 0.214), +1 EV must map to sRGB ~0.684 (lin 0.428)
    g50 = dcp_bright.eval_srgb(np.array([[0.5, 0.5, 0.5]], dtype=np.float64))[0, 0]
    assert abs(float(g50) - 0.684) < 0.03, f"Exported +1EV eval_srgb(0.5) expected ~0.684, got {g50}"

    # 2. [P0-2] ProfileHueSatMap / ProfileLookTable encoding==1 must scale V in sRGB-encoded domain
    for v_lin, vs, expected in ((0.18, 0.5, 0.04348), (0.50, 0.5, 0.11133), (0.18, 1.5, 0.43673)):
        tbl = np.zeros((2, 2, 2, 3), dtype=np.float64)
        tbl[..., 1] = 1.0
        tbl[..., 2] = vs
        rgb = np.array([[v_lin, v_lin, v_lin]], dtype=np.float64)
        out = apply_dng_hsv_table(rgb, (2, 2, 2), tbl, encoding=1)
        assert abs(float(out[0, 0]) - expected) < 1e-4, f"encoding=1 ({v_lin},{vs}) got {out[0, 0]}, exp {expected}"
        inv = invert_dng_hsv_table(out, (2, 2, 2), tbl, encoding=1, iters=12)
        assert abs(float(inv[0, 0]) - v_lin) < 1e-5, f"encoding=1 roundtrip ({v_lin},{vs}) got {inv[0, 0]}"
        # Also verify v_divs==1 with encoding==1 does not crash
        tbl1 = tbl[:1]
        out1 = apply_dng_hsv_table(rgb, (2, 2, 1), tbl1, encoding=1)
        assert abs(float(out1[0, 0]) - expected) < 1e-4

    # 3. [P0-3] Toned B&W .xmp -> .clk must NOT set FLAG_MONOCHROME (preserve split-toning tint)
    xmp_sepia = """<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"
    crs:ConvertToGrayscale="True"
    crs:SplitToningShadowHue="35"
    crs:SplitToningShadowSaturation="50"
    crs:SplitToningHighlightHue="45"
    crs:SplitToningHighlightSaturation="40">
   <crs:Name><rdf:Alt><rdf:li xml:lang="x-default">SepiaTonedBW</rdf:li></rdf:Alt></crs:Name>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"""
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        p_sep = tdir / "sepia.xmp"
        p_sep.write_text(xmp_sepia, encoding="utf-8")
        prof_sep = load_xmp(p_sep)
        rec_sep, rep_sep = fit_xmp_to_clk(prof_sep, train_grid=11, eval_grid=11)
        assert (rec_sep.flags & FLAG_MONOCHROME) == 0, "Toned B&W XMP must not set FLAG_MONOCHROME"
        dark = np.array([[0.2, 0.2, 0.2]], dtype=np.float64)
        sim_d = simulate_clk_on_st_srgb(dark, rec_sep, illum=1)[0]
        assert (sim_d[0] - sim_d[2]) * 255.0 > 12.0, f"Sepia shadow tint lost: {sim_d}"
        assert rep_sep["metrics"]["de2000_mean"] < 1.5, f"Sepia B&W dE too high: {rep_sep['metrics']}"

        # 4. [P1-2] Unsupported point-wise XMP tags emit warnings; neutral LR defaults do not false-alarm
        xmp_unsup = """<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"
    crs:Vibrance="+20"
    crs:GrayMixerRed="-15"
    crs:ParametricShadows="+10"
    crs:ParametricShadowSplit="25"
    crs:ParametricMidtoneSplit="50"
    crs:ParametricHighlightSplit="75"
    crs:ColorGradeBlending="50"
    crs:RedHue="+5">
   <crs:Name><rdf:Alt><rdf:li xml:lang="x-default">UnsupTest</rdf:li></rdf:Alt></crs:Name>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"""
        p_un = tdir / "unsup.xmp"
        p_un.write_text(xmp_unsup, encoding="utf-8")
        prof_un = load_xmp(p_un)
        joined = " ".join(prof_un.warnings)
        for expected_tag in ("crs:Vibrance", "crs:GrayMixerRed", "crs:ParametricShadows", "crs:RedHue"):
            assert expected_tag in joined, f"Missing warning for {expected_tag}: {prof_un.warnings}"
        for neutral_tag in ("ParametricShadowSplit", "ParametricMidtoneSplit", "ParametricHighlightSplit", "ColorGradeBlending"):
            assert neutral_tag not in joined, f"False alarm for neutral default {neutral_tag}: {prof_un.warnings}"

        # 5. [P2-1] Pure-matrix DCP without HueSatMap & without base_dcp emits --base-dcp note
        mat_only = DcpProfile(
            profile_name="MatrixOnly",
            color_matrix1=np.eye(3, dtype=np.float64),
        )
        _, rep_mat = fit_dcp_to_clk(mat_only, train_grid=9, eval_grid=9)
        assert any("--base-dcp" in n for n in rep_mat["notes"]), f"Missing --base-dcp note: {rep_mat['notes']}"

        # 6. [P2-2] fit_xmp_to_clk report metrics must match daylight illum=1 evaluation
        from tools.clk.clk_profile_import import _detailed_metrics
        recheck_m1 = _detailed_metrics(prof_sep.evaluate_srgb, rec_sep, illum=1, eval_grid=11)
        assert rep_sep["metrics"]["de2000_mean"] == recheck_m1["de2000_mean"]

        # 7. [P2-3] export_clk_to_xmp writes crs:RGBTableAmount="1.0" (not crs:LookTableAmount)
        p_xmp_out = tdir / "out.xmp"
        export_clk_to_xmp(rec_sep, p_xmp_out, divisions=9, eval_grid=9)
        xmp_txt = p_xmp_out.read_text(encoding="utf-8")
        assert 'crs:RGBTableAmount="1.0"' in xmp_txt
        assert "LookTableAmount" not in xmp_txt

        # 8. [R2 P2-1] Explicit SplitToning*=0 must NOT fall back to ColorGrade*; SplitToningBalance warns
        xmp_zero_split = """<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"
    crs:SplitToningShadowHue="0"
    crs:SplitToningShadowSaturation="0"
    crs:ColorGradeShadowHue="210"
    crs:ColorGradeShadowSat="80"
    crs:SplitToningBalance="+50">
   <crs:Name><rdf:Alt><rdf:li xml:lang="x-default">ZeroSplit</rdf:li></rdf:Alt></crs:Name>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"""
        p_zs = tdir / "zero_split.xmp"
        p_zs.write_text(xmp_zero_split, encoding="utf-8")
        prof_zs = load_xmp(p_zs)
        assert prof_zs.split_shadow_hue == 0.0 and prof_zs.split_shadow_sat == 0.0, prof_zs
        assert any("crs:SplitToningBalance" in w for w in prof_zs.warnings), prof_zs.warnings

        # 9. [R2 P2-1] Truncated Table_* payload raises clear ValueError; gamut_clip!=0 warns
        trunc_raw = struct.pack("<4I", 1, 1, 3, 5) + b"\x00" * 10
        trunc_b85 = _encode_adobe_base85_zlib(trunc_raw)
        tid_bad = "ABCDEF0123456789ABCDEF0123456789"
        p_trunc = tdir / "trunc.xmp"
        p_trunc.write_text(
            f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            f'<rdf:Description rdf:about="" xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" '
            f'crs:RGBTable="{tid_bad}" crs:Table_{tid_bad}="{trunc_b85}"/></rdf:RDF></x:xmpmeta>',
            encoding="utf-8",
        )
        try:
            load_xmp(p_trunc)
            raise AssertionError("Expected ValueError for truncated dng_rgb_table")
        except ValueError as exc:
            assert "Truncated dng_rgb_table" in str(exc), str(exc)

        gc_raw = struct.pack("<4I", 1, 1, 3, 2) + (b"\x00" * (8 * 3 * 2)) + struct.pack("<3I2d", 0, 1, 1, 0.0, 2.0)
        gc_b85 = _encode_adobe_base85_zlib(gc_raw)
        p_gc = tdir / "gc.xmp"
        p_gc.write_text(
            f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            f'<rdf:Description rdf:about="" xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" '
            f'crs:RGBTable="{tid_bad}" crs:Table_{tid_bad}="{gc_b85}"/></rdf:RDF></x:xmpmeta>',
            encoding="utf-8",
        )
        prof_gc = load_xmp(p_gc)
        assert any("gamut_clip=1" in w for w in prof_gc.warnings), prof_gc.warnings

        # 10. [R2 P2-1] load_dcp rejects zero-denominator SRATIONAL & out-of-bounds offset, supports BYTE int
        # Zero-denominator SRATIONAL (ColorMatrix1 0xC621)
        hdr = b"II" + struct.pack("<HI", 0x4352, 8)
        ifd_zero = struct.pack("<H", 1) + struct.pack("<HHII", 0xC621, 10, 9, 8 + 2 + 12 + 4) + struct.pack("<I", 0)
        bad_srat = struct.pack("<18i", *([1, 0] + [1, 1] * 8))
        p_zden = tdir / "zero_den.dcp"
        p_zden.write_bytes(hdr + ifd_zero + bad_srat)
        try:
            load_dcp(p_zden)
            raise AssertionError("Expected ValueError for zero SRATIONAL denominator")
        except ValueError as exc:
            assert "Zero denominator" in str(exc), str(exc)

        # Out-of-bounds tag payload offset
        ifd_oob = struct.pack("<H", 1) + struct.pack("<HHII", 0xC6F8, 2, 32, 9999) + struct.pack("<I", 0)
        p_oob = tdir / "oob.dcp"
        p_oob.write_bytes(hdr + ifd_oob)
        try:
            load_dcp(p_oob)
            raise AssertionError("Expected ValueError for out-of-bounds DCP offset")
        except ValueError as exc:
            assert "out of bounds" in str(exc), str(exc)

        # BYTE (type 1) integer tag (CalibrationIlluminant1 = 21) & empty count=0 tag rejection
        ifd_byte = struct.pack("<H", 1) + struct.pack("<HHI4s", 0xC65A, 1, 1, bytes([21, 0, 0, 0])) + struct.pack("<I", 0)
        p_byte = tdir / "byte_int.dcp"
        p_byte.write_bytes(hdr + ifd_byte)
        assert load_dcp(p_byte).illuminant1 == 21

        ifd_empty_int = struct.pack("<H", 1) + struct.pack("<HHI4s", 0xC65A, 3, 0, b"\x00\x00\x00\x00") + struct.pack("<I", 0)
        p_empty_int = tdir / "empty_int.dcp"
        p_empty_int.write_bytes(hdr + ifd_empty_int)
        try:
            load_dcp(p_empty_int)
            raise AssertionError("Expected ValueError for empty integer DCP tag")
        except ValueError as exc:
            assert "Empty or truncated integer" in str(exc), str(exc)

        # 11. [R2 P1-2 & P2-3] Fallback (DEVLMX=0, LMX_3ILLUM=0) exports use daylight illum=1 & warn on default matrix
        from tools.clk.rom_tables import CC1_ST_STILL_3X8
        rec_fb = ClkRecipe(
            name="FallbackCC1",
            flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLUT | 0x10,  # CC1=1, DEVLMX=0, LMX_3ILLUM=0
            cc1_3x8=np.asarray(CC1_ST_STILL_3X8, dtype=np.int16),
        )
        _, rep_fb_dcp = export_clk_to_dcp(rec_fb, tdir / "fb.dcp", eval_grid=9)
        assert any("default Sony ILCE-7M4 D65 ColorMatrix" in w for w in rep_fb_dcp["warnings"]), rep_fb_dcp["warnings"]
        _, rep_fb_xmp = export_clk_to_xmp(rec_fb, tdir / "fb.xmp", divisions=9, eval_grid=9)
        assert rep_fb_xmp["illum"] == 1, f"Fallback recipe must export at daylight illum=1, got {rep_fb_xmp['illum']}"
        _, rep_fb_cube = export_clk_to_cube(rec_fb, tdir / "fb.cube", size=9, eval_grid=9)
        assert rep_fb_cube["illum"] == 1, f"Fallback recipe cube must export at daylight illum=1, got {rep_fb_cube['illum']}"
        # [R3 P0-2] Reverse export reports must include both canonical and legacy neutral/skin metric keys
        for rep_chk, mk in ((rep_fb_dcp, "metrics_daylight"), (rep_fb_xmp, "metrics"), (rep_fb_cube, "metrics")):
            for k in ("neutral_gray_de2000_mean", "skin_tone_de2000_mean", "neutral_de2000_mean", "skin_de2000_mean"):
                assert k in rep_chk[mk], f"Missing {k} in {mk}: {rep_chk[mk]}"

        # 12. [R3 P0-1] Inverted/negative .xmp tone curve (0,255 -> 177,0) raises clean ValueError (not IndexError)
        xmp_inv = """<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" crs:ConvertToGrayscale="True">
   <crs:ToneCurvePV2012><rdf:Seq><rdf:li>0, 255</rdf:li><rdf:li>177, 0</rdf:li><rdf:li>255, 0</rdf:li></rdf:Seq></crs:ToneCurvePV2012>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"""
        p_inv = tdir / "makePositive_BW.xmp"
        p_inv.write_text(xmp_inv, encoding="utf-8")
        try:
            fit_xmp_to_clk(load_xmp(p_inv), train_grid=9, eval_grid=9)
            raise AssertionError("Expected ValueError for inverted XMP tone curve")
        except ValueError as exc:
            assert "Inverted" in str(exc) or "non-monotonic" in str(exc), str(exc)

        # 13. [R3 P1-2] Reversed-illuminant DCP (illuminant1=21 D65, illuminant2=17 StdA) maps higher-K to daylight
        orig_dcp = _make_sample_dcp()
        rev_dcp = DcpProfile(
            profile_name="ReversedIllumDCP",
            camera_model=orig_dcp.camera_model,
            illuminant1=orig_dcp.illuminant2,  # 23 (5003K) first
            illuminant2=orig_dcp.illuminant1,  # 17 (2856K) second
            forward_matrix1=orig_dcp.forward_matrix2.copy(),
            forward_matrix2=orig_dcp.forward_matrix1.copy(),
            hue_sat_dims=orig_dcp.hue_sat_dims,
            hue_sat_data1=orig_dcp.hue_sat_data2.copy(),
            hue_sat_data2=orig_dcp.hue_sat_data1.copy(),
            hue_sat_encoding=orig_dcp.hue_sat_encoding,
            look_table_dims=orig_dcp.look_table_dims,
            look_table_data=orig_dcp.look_table_data.copy(),
            look_table_encoding=orig_dcp.look_table_encoding,
            tone_curve=orig_dcp.tone_curve.copy(),
            baseline_exposure_offset=orig_dcp.baseline_exposure_offset,
        )
        assert rev_dcp.illuminant_indices() == (2, 1)
        rec_orig, _ = fit_dcp_to_clk(orig_dcp, name="OrderCheck", train_grid=11, eval_grid=11)
        rec_rev, rep_rev = fit_dcp_to_clk(rev_dcp, name="OrderCheck", train_grid=11, eval_grid=11)
        assert rec_orig.to_bytes() == rec_rev.to_bytes(), "Reversed-illuminant DCP must produce bit-exact .clk"
        assert any("reversed" in n.lower() for n in rep_rev["notes"]), rep_rev["notes"]
        # Cross-order base_dcp differential (rev_dcp vs orig_dcp) must reduce to identity
        probe_c = np.array([[0.7, 0.3, 0.2], [0.2, 0.65, 0.35], [0.3, 0.4, 0.8]], dtype=np.float64)
        out_cross = rev_dcp.eval_srgb(probe_c, illum_idx=1, base_dcp=orig_dcp)
        assert float(np.max(delta_e_2000(out_cross, probe_c))) < 0.35

        # 14. [R3 P2-1 & P2-2] Vectorized eval_pchip_curve duplicate-x stability + HDR v>1.0 extrapolation
        from tools.clk.clk_profile_import import eval_pchip_curve
        kx_dup = np.array([0.0, 0.5, 0.5, 1.0], dtype=np.float64)
        ky_dup = np.array([0.0, 0.4, 0.6, 1.0], dtype=np.float64)
        y_dup = eval_pchip_curve(np.array([0.0, 0.25, 0.5, 0.75, 1.0]), kx_dup, ky_dup)
        assert np.all(np.isfinite(y_dup)) and np.all(np.diff(y_dup) >= -1e-9), y_dup
        # HDR v > 1.0 must preserve highlight separation (not clamp to flat 1.0) & roundtrip cleanly
        tc_hdr = np.array([[0.0, 0.0], [0.18, 0.14], [0.5, 0.55], [1.0, 1.0]], dtype=np.float64)
        hdr_in = np.array([[1.2, 0.9, 0.6], [1.6, 1.1, 0.7]], dtype=np.float64)
        hdr_out = apply_dng_tone_curve(hdr_in, tc_hdr)
        assert float(hdr_out[1, 0]) > float(hdr_out[0, 0]) > 1.0, f"HDR highlight flattened: {hdr_out}"
        hdr_rt = invert_dng_tone_curve(hdr_out, tc_hdr)
        assert float(np.max(np.abs(hdr_rt - hdr_in))) < 1e-3, f"HDR tone curve roundtrip err: {hdr_rt - hdr_in}"

        # 15. [R4] ACR3 default tone-curve differential for RAW DCPs & Linear-Base XMPs (no double S-curve)
        from tools.clk.clk_profile_import import ACR3_DEFAULT_TONE_CURVE
        dcp_raw_std = DcpProfile(profile_name="RawStd", tone_curve=ACR3_DEFAULT_TONE_CURVE.copy())
        dcp_adobe_base = DcpProfile(profile_name="AdobeStd", tone_curve=None)
        gray_probe = np.array([[0.18, 0.18, 0.18], [0.50, 0.50, 0.50], [0.85, 0.85, 0.85]], dtype=np.float64)
        out_no_base = dcp_raw_std.eval_srgb(gray_probe, illum_idx=2, base_dcp=None)
        out_with_base = dcp_raw_std.eval_srgb(gray_probe, illum_idx=2, base_dcp=dcp_adobe_base)
        assert float(np.max(np.abs(out_no_base - gray_probe))) < 1e-3, f"RAW DCP double-curve drift: {out_no_base}"
        assert float(np.max(np.abs(out_with_base - gray_probe))) < 1e-3, f"Adobe base_dcp drift: {out_with_base}"
        # Linear-Base XMP whose RGBTable encodes ACR3_DEFAULT_TONE_CURVE must reduce to identity on ST
        n_div = 17
        lin_grid = np.linspace(0.0, 1.0, n_div, dtype=np.float64)
        rr, gg, bb = np.meshgrid(lin_grid, lin_grid, lin_grid, indexing="ij")
        pts_enc = np.stack([rr, gg, bb], axis=-1)
        pts_lin_in = np.power(pts_enc, 1.8)
        pts_lin_out = apply_dng_tone_curve(pts_lin_in, ACR3_DEFAULT_TONE_CURVE)
        tbl_acr3 = np.power(np.clip(pts_lin_out, 0.0, 1.0), 1.0 / 1.8)
        from tools.clk.clk_profile_import import XmpProfile, XmpRgbTable
        xmp_lin_base = XmpProfile(
            name="LinearBaseStd",
            camera_profile="SonyA7R6 Linear Base",
            rgb_table=XmpRgbTable(divisions=n_div, table=tbl_acr3, primaries=2, gamma=2, gamut_clip=0, min_amount=0.0, max_amount=2.0),
        )
        assert xmp_lin_base.is_linear_base()
        out_xmp_lin = xmp_lin_base.evaluate_srgb(gray_probe)
        assert float(np.max(np.abs(out_xmp_lin - gray_probe))) < 0.015, f"Linear-Base XMP double-curve drift: {out_xmp_lin}"

        # 16. [R4 Audit Fixes] Exact ACR3 kTable, ProPhoto-space XMP inversion, sepia wide-gamut chroma,
        #     nested rdf:Description, Non-Linear regex guard, curve_mode override & explicit linear DCP warning.
        # 16a. Exact Adobe DNG SDK dng_tone_curve_acr3_default kTable knots
        assert np.isclose(ACR3_DEFAULT_TONE_CURVE[1, 1], 0.02104, atol=1e-5)
        assert np.isclose(ACR3_DEFAULT_TONE_CURVE[4, 1], 0.38809, atol=1e-5)
        assert np.isclose(ACR3_DEFAULT_TONE_CURVE[7, 1], 0.80486, atol=1e-5)
        # 16b. ProPhoto-space ACR3 inversion on saturated Red/Orange/Cyan avoids sRGB-space 32.8 dE bug
        sat_probe = np.array([[1.0, 0.1, 0.1], [1.0, 0.5, 0.0], [0.0, 0.9, 0.9], [0.1, 0.1, 1.0]], dtype=np.float64)
        out_xmp_sat = xmp_lin_base.evaluate_srgb(sat_probe)
        assert float(np.max(delta_e_2000(out_xmp_sat, sat_probe))) < 1.2, (
            f"ProPhoto-space Linear-Base XMP saturated error too high: {delta_e_2000(out_xmp_sat, sat_probe)}"
        )
        # 16c. Hardened is_linear_base() regex & curve_mode='display' override
        for neg_cp in ("Camera Non-Linear", "Bilinear Film", "Collinear Base", "Adobe Standard"):
            assert not XmpProfile(name="Neg", camera_profile=neg_cp, rgb_table=xmp_lin_base.rgb_table).is_linear_base(), neg_cp
        for pos_cp in ("SonyA7R6 Linear Base", "A7M4 线性基准", "Sony リニアベース", "Camera Linear"):
            assert XmpProfile(name="Pos", camera_profile=pos_cp, rgb_table=xmp_lin_base.rgb_table).is_linear_base(), pos_cp
        out_disp_override = xmp_lin_base.evaluate_srgb(gray_probe, curve_mode="display")
        assert float(out_disp_override[1, 0]) > float(out_xmp_lin[1, 0]) + 0.12, "curve_mode='display' must bypass ACR3 inversion"
        # 16d. Nested <crs:Look><rdf:Description> parsing in load_xmp()
        nested_xmp_path = Path(td) / "nested_desc.xmp"
        nested_xmp_path.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
            ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
            '  <rdf:Description rdf:about="" xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/">\n'
            '   <crs:Look><rdf:Description crs:CameraProfile="SonyA7R6 Linear Base" crs:Exposure2012="+0.25"/></crs:Look>\n'
            '  </rdf:Description>\n'
            ' </rdf:RDF>\n'
            '</x:xmpmeta>\n',
            encoding="utf-8",
        )
        nested_prof = load_xmp(nested_xmp_path)
        assert nested_prof.camera_profile == "SonyA7R6 Linear Base" and abs(nested_prof.exposure - 0.25) < 1e-6
        # 16e. Explicit linear identity ProfileToneCurve DCP warning + non-ProPhoto XMP warning
        dcp_id_tc = DcpProfile(
            profile_name="LinearIdentity",
            tone_curve=np.array([[0.0, 0.0], [1.0, 1.0]], dtype=np.float64),
            baseline_exposure_offset=0.25,
        )
        assert dcp_id_tc.has_identity_tone_curve()
        _, rep_id_tc = fit_dcp_to_clk(dcp_id_tc, name="LinId", train_grid=9, eval_grid=9)
        assert any("explicit linear identity" in n.lower() for n in rep_id_tc["notes"]), rep_id_tc["notes"]
        assert any("baselineexposureoffset" in n.lower() for n in rep_id_tc["notes"]), rep_id_tc["notes"]
        xmp_srgb_lin = XmpProfile(
            name="SrgbLinearWarn",
            camera_profile="Custom Linear",
            rgb_table=XmpRgbTable(divisions=n_div, table=tbl_acr3, primaries=0, gamma=1, gamut_clip=0, min_amount=0.0, max_amount=2.0),
        )
        _, rep_srgb_lin = fit_xmp_to_clk(xmp_srgb_lin, name="SrgbLin", train_grid=9, eval_grid=9)
        assert any("non-prophoto" in n.lower() for n in rep_srgb_lin["notes"]), rep_srgb_lin["notes"]
        # 16f. Wide-gamut ProPhoto monochrome & sepia-toned B&W zero chroma leakage in clk_to_dcp_profile
        from tools.clk.clk_profile_import import rgb_to_hsv_dng
        sepia_fn = lambda rgb: np.clip(
            np.stack([
                (0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]) * 1.08,
                (0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]) * 0.96,
                (0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]) * 0.80,
            ], axis=-1),
            0.0,
            1.0,
        )
        sepia_rec, _ = fit_clk_recipe(sepia_fn, name="SepiaBW", train_grid=11, eval_grid=11, st_base=True)
        sepia_rec.flags |= FLAG_MONOCHROME
        sepia_dcp, _ = clk_to_dcp_profile(sepia_rec, look_dims=(18, 8, 12), tone_knots=33, eval_grid=11)
        oog_pro = np.array([[0.05, 0.05, 0.85], [0.05, 0.85, 0.05], [0.05, 0.75, 0.75]], dtype=np.float64)
        sepia_oog_out = sepia_dcp.eval_prophoto_look(oog_pro, illum_idx=2)
        # No out-of-gamut blue/green/cyan chroma may leak: R >= G >= B (warm sepia) or near-neutral, never B > R!
        assert np.all(sepia_oog_out[:, 0] >= sepia_oog_out[:, 2] - 0.02), f"Sepia wide-gamut blue/cyan chroma leaked: {sepia_oog_out}"
        _, oog_sat, _ = rgb_to_hsv_dng(np.clip(sepia_oog_out, 0.0, 1.0))
        assert float(np.max(oog_sat)) < 0.35, f"Sepia wide-gamut saturation leaked: {oog_sat}"


def main() -> int:
    test_dcp_binary_and_xml_roundtrip()
    print("PASS test_dcp_binary_and_xml_roundtrip")
    test_base_dcp_self_identity_inversion()
    print("PASS test_base_dcp_self_identity_inversion")
    test_xmp_enhanced_rgb_table_and_preset()
    print("PASS test_xmp_enhanced_rgb_table_and_preset")
    test_clk_reverse_export_calibration()
    print("PASS test_clk_reverse_export_calibration")
    test_audit_regressions()
    print("PASS test_audit_regressions")
    print("ALL_CLK_PROFILE_IMPORT_TESTS_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
