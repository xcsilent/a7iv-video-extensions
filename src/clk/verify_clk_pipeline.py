#!/usr/bin/env python3
"""No-chart verification toolkit for ILCE-7M4 Custom Creative Look (.clk v1).

Subcommands:
  1. probe      Read-only CP RAM / SHM / Live CamDev capture via SSH (memdbg) +
                automatic byte-exact comparison against a local .clk file.
  2. make-diag  Generate diagnostic .clk recipes (IdentityST, BlueShiftLUT,
                RedShiftLUT, and optional NativeFL cloned from a live capture).
  3. compare    Quantitative A/B image comparison (CIEDE2000, RGB8 RMSE,
                tone-band & neutral-gray breakdown) without needing a color chart.

Examples:
  python -B tools/clk/verify_clk_pipeline.py make-diag --out build/tools/clk/diag
  python -B tools/clk/verify_clk_pipeline.py probe --host 192.168.1.50 --clk build/tools/clk/converted/erlla/provia.clk
  python -B tools/clk/verify_clk_pipeline.py compare stock_st.jpg diag_identity_st.jpg
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
import shlex
import struct
import sys
import uuid

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools/memdbg"))

from tools.clk.camdev_sim import c6_to_mat3x3, delta_e_2000, mat3x3_to_c6  # noqa: E402
from tools.clk.clk_format import (  # noqa: E402
    CLK_SIZE,
    ClkRecipe,
    FLAG_ENABLE_CC1,
    FLAG_ENABLE_DEVGMA,
    FLAG_ENABLE_DEVLMX,
    FLAG_ENABLE_DEVLUT,
    FLAG_LMX_3ILLUM,
    pack_devlut_8bank_sram,
)
from tools.clk.rom_tables import (  # noqa: E402
    DEVGMA_FL_STILL_COL6_Y129,
    DEVGMA_ST_STILL_COL6_Y129,
    DEVLMX_SRGB_TO_ADOBERGB_Q16,
    DEVLMX_ST_STILL_3X16X6,
)
import memdbg_host as host  # noqa: E402
import probe_creative_look as pcl  # noqa: E402

# Additional read-only CC1 regions (4-byte aligned)
CC1_EXTRA_REGIONS: list[tuple[str, int, int]] = [
    ("cc1_sensor_base", 0x0148511C, 0x0010),  # payload at +2 = 0x0148511E (4B gain + 4b phase)
    ("cc1_table_bank",  0x0122B618, 0x0A50),  # +0x00: idx_map[52]; +0x50: 40 x 64 B CC1 entries
]

# CP diag flags from clk_abi.h
DIAG_FLAG_NAMES = {
    1 << 0: "SLOT3_GATED",
    1 << 1: "GMA_SHIFT_MISMATCH",
    1 << 2: "GMA_COL05_RESAMPLED",
    1 << 3: "SEQ_TORN",
}


def _decode_cc1_bank(sensor_blob: bytes, bank_blob: bytes) -> dict[str, object]:
    g4 = list(struct.unpack_from("<4B", sensor_blob, 2))
    p4 = list(struct.unpack_from("<4b", sensor_blob, 6))
    sensor_base = p4 + g4  # [phase0..3, gain0..3] matching 0x6A4F54
    idx_map = list(bank_blob[:52])

    def read_entry(a4: int) -> dict[str, object]:
        slot = idx_map[a4] if a4 < len(idx_map) else 0
        if slot > 39:
            slot = 0
        off = 0x50 + slot * 64
        vals = struct.unpack_from("<24h", bank_blob, off)
        return {
            "a4": a4,
            "slot": slot,
            "cc1_3x8": [list(vals[0:8]), list(vals[8:16]), list(vals[16:24])],
        }

    return {
        "sensor_base_0x148511e": sensor_base,
        "looks": {
            "ST": read_entry(0),
            "PT": read_entry(1),
            "NT": read_entry(2),
            "VV": read_entry(6),
            "FL": read_entry(41),
            "VV2": read_entry(42),
            "IN": read_entry(43),
            "SH": read_entry(44),
        },
    }


def _decode_cc1_live_signed(offsets_8: list[int]) -> dict[str, list[int]]:
    # 0x6AFC5A: first 4 are 11-bit signed (phase), last 4 are 10-bit unsigned (gain)
    phases = [v - 2048 if (v & 0x400) else v for v in offsets_8[:4]]
    gains = list(offsets_8[4:8])
    return {"phase_s11": phases, "gain_u10": gains}


def _verify_against_local_clk(
    blobs: dict[str, bytes],
    decoded: dict[str, object],
    local_clk: Path,
    hits_before: dict[str, int] | None = None,
) -> list[dict[str, object]]:
    """Run automated byte-level & structural checks comparing camera RAM vs local .clk."""
    local_raw = local_clk.read_bytes()
    local_rec = ClkRecipe.from_bytes(local_raw)
    local_crc = struct.unpack_from("<I", local_raw, 0x3C)[0]
    checks: list[dict[str, object]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "pass": bool(ok), "detail": detail})

    ct = decoded.get("clk_tail")
    cs = decoded.get("clk_shm")
    if not isinstance(ct, dict) or not isinstance(cs, dict):
        add("clk_shm_present", False, "CLK SHM header not readable (custom .clk never committed since boot)")
        return checks

    add("clk_shm_magic", bool(cs.get("magic_ok")), f"magic={cs.get('magic')} version={cs.get('version')}")
    add(
        "clk_active_flag",
        cs.get("active") == 1 and ct.get("active") == 1,
        f"shm.active={cs.get('active')} tail.active={ct.get('active')} seq={cs.get('seq')} applied={cs.get('cp_applied_seq')}",
    )
    add(
        "clk_crc32_match",
        cs.get("active_crc32") == f"0x{local_crc:08X}",
        f"camera={cs.get('active_crc32')} local=0x{local_crc:08X} ({local_rec.name})",
    )

    diag_bits = int(str(cs.get("cp_diag_flags", "0x0")), 16)
    bad_bits = diag_bits & ~((1 << 2))  # GMA_COL05_RESAMPLED is informational, not an error
    bit_names = [nm for mask, nm in DIAG_FLAG_NAMES.items() if diag_bits & mask]
    add("cp_diag_flags_clean", bad_bits == 0, f"flags=0x{diag_bits:X} ({', '.join(bit_names) or 'CLEAN'})")

    cam_rec_raw = blobs.get("clk_active_recipe")
    if cam_rec_raw is not None:
        exact = cam_rec_raw == local_raw
        diff_cnt = sum(1 for a, b in zip(cam_rec_raw, local_raw) if a != b)
        add(
            "shm_bank_2560B_exact",
            exact,
            "2560/2560 bytes identical" if exact else f"{diff_cnt} byte(s) differ from {local_clk.name}",
        )
    else:
        add("shm_bank_2560B_exact", False, "clk_active_recipe.bin missing")

    if local_rec.flags & FLAG_ENABLE_DEVLUT:
        slot3_en = decoded.get("iq_meta", {}).get("lut_3d_slot3_enable_0x122a57a", 0)
        add("devlut_slot3_gate", slot3_en != 0, f"0x0122A57A={slot3_en}")
        slot3_cam = blobs["devlut_slots"][2 + 3 * 0x500 : 2 + 3 * 0x500 + 1215]
        slot3_exp = np.clip(local_rec.devlut_3x405, -64, 63).astype(np.int8).tobytes()
        exact_s3 = slot3_cam == slot3_exp
        diff_s3 = sum(1 for a, b in zip(slot3_cam, slot3_exp) if a != b)
        add(
            "devlut_slot3_1215B_exact",
            exact_s3,
            "1215/1215 bytes identical at 0x014B59D2" if exact_s3 else f"{diff_s3} byte(s) differ in Slot 3",
        )
        ld = decoded.get("live_devlut")
        if isinstance(ld, dict):
            add(
                "live_devlut_enabled",
                ld.get("enable_0") == 1,
                f"enable_0={ld.get('enable_0')} gainY={ld.get('gain_y_12')} gainC={ld.get('gain_c_13')} trig={ld.get('write_trigger_24')}",
            )
        if "live_devlut_sram" in blobs:
            exp_sram = pack_devlut_8bank_sram(local_rec.devlut_3x405)
            add(
                "live_devlut_sram_1620B",
                blobs["live_devlut_sram"] == exp_sram,
                "1620/1620 bytes bit-exact 8-bank SRAM" if blobs["live_devlut_sram"] == exp_sram else "SRAM mismatch",
            )

    if local_rec.flags & FLAG_ENABLE_DEVLMX and "live_devlmx" in blobs:
        live_c6 = np.frombuffer(blobs["live_devlmx"], dtype="<i2")[:96].reshape(16, 6).astype(np.int32)
        m_adobe = np.asarray(DEVLMX_SRGB_TO_ADOBERGB_Q16, dtype=np.float64) / 65536.0
        best_space, best_max, best_mean = "sRGB", 999999, 999999.0
        for space_name, apply_adobe in (("sRGB", False), ("AdobeRGB", True)):
            # Check each illuminant endpoint and 2-point convex combinations
            cand_c6s = []
            for ill in range(3):
                m = c6_to_mat3x3(local_rec.devlmx_3x16x6[ill])
                if apply_adobe:
                    m = np.einsum("ij,sjk->sik", m_adobe, m)
                cand_c6s.append(mat3x3_to_c6(m))
            # Project live_c6 onto affine span of illuminants [0,1] and [1,2]
            c0, c1, c2 = cand_c6s
            for ca, cb in ((c0, c1), (c1, c2), (c0, c2)):
                d = cb - ca
                denom = float(np.sum(d * d))
                t = 0.0 if denom < 1e-6 else float(np.clip(np.sum((live_c6 - ca) * d) / denom, 0.0, 1.0))
                pred = np.round(ca + t * d).astype(np.int32)
                err = np.abs(live_c6 - pred)
                mx, mn = int(err.max()), float(err.mean())
                if mx < best_max or (mx == best_max and mn < best_mean):
                    best_space, best_max, best_mean = space_name, mx, mn
        add(
            "live_devlmx_16x6_match",
            best_max <= 3,
            f"space={best_space} max_err={best_max} LSB mean_err={best_mean:.3f} LSB (96 coeffs)",
        )

    if local_rec.flags & FLAG_ENABLE_CC1 and "live_devyc" in decoded:
        offs = decoded["live_devyc"]["offsets_0_15"]
        live_cc1 = _decode_cc1_live_signed(offs)
        live_vec = live_cc1["phase_s11"] + live_cc1["gain_u10"]
        b_raw = [int(v) for v in local_rec.cc1_3x8[0]]
        exact_b = live_vec == b_raw
        detail = f"live={live_vec} | recipe_B={b_raw}" + (" (EXACT 0 LSB!)" if exact_b else "")
        add("live_cc1_observed", any(v != 0 for v in offs), detail)

    if hits_before is not None:
        dg = (ct["gma_hits"] - hits_before["gma_hits"]) & 0xFF
        dl = (ct["lmx_hits"] - hits_before["lmx_hits"]) & 0xFF
        du = (ct["lut_hits"] - hits_before["lut_hits"]) & 0xFF
        add(
            "live_hook_hits_ticking",
            (dl > 0 or du > 0 or dg > 0),
            f"delta over 0.4s: gma=+{dg}, lmx=+{dl}, lut=+{du} (cur: gma={ct['gma_hits']}, lmx={ct['lmx_hits']}, lut={ct['lut_hits']})",
        )

    return checks


def cmd_probe(args: argparse.Namespace) -> int:
    all_static = pcl.STATIC_REGIONS + CC1_EXTRA_REGIONS
    if args.dry_run:
        for name, va, length in all_static:
            host.validate_cp_range(va, length)
        print(json.dumps({
            "dry_run": True,
            "read_only": True,
            "static_regions": [{"name": n, "va": hex(va), "bytes": length} for n, va, length in all_static],
            "total_static_bytes": sum(length for _, _, length in all_static),
            "verify_clk": str(args.clk) if args.clk else None,
        }, ensure_ascii=False, indent=2))
        return 0

    if not args.host:
        raise ValueError("Live probe requires --host <current camera IP>")

    tag = f"_{args.label}" if args.label else (f"_{args.clk.stem}" if args.clk else "_verify")
    out_dir = host.CAPTURES_ROOT / (
        datetime.now().strftime("%Y%m%d_%H%M%S") + f"_clk_verify{tag}_" + uuid.uuid4().hex[:6]
    )
    out_dir.mkdir(parents=True, exist_ok=False)

    report: dict[str, object] = {
        "status": "STARTED",
        "read_only": True,
        "host": args.host,
        "label": args.label,
        "local_clk": str(args.clk) if args.clk else None,
    }
    blobs: dict[str, bytes] = {}
    remote_files: list[str] = []

    try:
        report["stage"] = "ssh_connect"
        with host.open_camera_ssh(args.host, args.port, args.user) as ssh, ssh.open_sftp() as sftp, ExitStack() as cleanup:
            sftp.get_channel().settimeout(25)
            report["stage"] = "read_boot_id"
            boot_id = host.bounded_sftp_read(sftp, "/proc/sys/kernel/random/boot_id", 128).decode().strip()
            report["boot_id"] = boot_id
            report["stage"] = "stage_probe"
            probe = host.stage_stall_probe(sftp, cleanup, boot_id, "cp")
            report["probe_sha256"] = probe["sha256"]
            rdir = probe["remote_dir"]
            rbin = shlex.quote(probe["name"])

            def rm_remote_bins() -> None:
                for fn in remote_files:
                    try:
                        sftp.remove(f"{rdir}/{fn}")
                    except OSError:
                        pass

            cleanup.callback(rm_remote_bins)

            def batch_cp_read(regions: list[tuple[str, int, int]], prefix: str = "") -> None:
                cmds = [f"cd {shlex.quote(rdir)}"]
                for name, va, length in regions:
                    host.validate_cp_range(va, length)
                    fname = f"{prefix}{name}.bin"
                    remote_files.append(fname)
                    cmds.append(f"./{rbin} --cp-read 0x{va:08x} {length} --out {shlex.quote(fname)}")
                _, stdout_ch, stderr_ch = ssh.exec_command(" && ".join(cmds), timeout=30)
                stdout = stdout_ch.read(65537)
                stderr = stderr_ch.read(65537)
                rc = stdout_ch.channel.recv_exit_status()
                if rc != 0:
                    raise RuntimeError(
                        f"batch cp-read failed rc={rc}: "
                        f"stdout={stdout.decode(errors='replace')} stderr={stderr.decode(errors='replace')}"
                    )
                for name, _va, length in regions:
                    data = host.bounded_sftp_read(sftp, f"{rdir}/{prefix}{name}.bin", length + 1)
                    if len(data) != length:
                        raise RuntimeError(f"short read for {name}: expected {length}, got {len(data)}")
                    key = f"{prefix}{name}"
                    blobs[key] = data
                    (out_dir / f"{key}.bin").write_bytes(data)

            # Pass 1: all static regions (IQ tables + CC1 + clk_tail)
            report["stage"] = "pass1_static"
            batch_cp_read(all_static)
            hits_before = pcl.decode_clk_tail(blobs["clk_tail"])

            # Pass 2: dynamic live CamDev pointers + CLK SHM header
            report["stage"] = "pass2_live_ptrs"
            live_ptrs = struct.unpack_from("<12I", blobs["camdev_live_ptrs"], 0)
            dyn_regions: list[tuple[str, int, int]] = []
            if pcl._valid_cp_ptr(live_ptrs[5], 564):
                dyn_regions.append(("live_devlmx", live_ptrs[5], 564))
            if pcl._valid_cp_ptr(live_ptrs[6], 104):
                dyn_regions.append(("live_devyc", live_ptrs[6], 104))
            if pcl._valid_cp_ptr(live_ptrs[8], 28):
                dyn_regions.append(("live_devlut", live_ptrs[8], 28))
            clk_shm_ptr = struct.unpack_from("<I", blobs["clk_tail"], 4)[0]
            if pcl._valid_cp_ptr(clk_shm_ptr, 0x20):
                dyn_regions.append(("clk_shm_hdr", clk_shm_ptr, 0x20))
            if dyn_regions:
                batch_cp_read(dyn_regions)

            # Pass 3: live SRAM (if valid) + active CLK 2,560 B bank + 2nd clk_tail read for live tick delta
            report["stage"] = "pass3_sram_and_bank"
            pass3_regions: list[tuple[str, int, int]] = []
            if "live_devlut" in blobs:
                sram_ptr = struct.unpack_from("<I", blobs["live_devlut"], 20)[0]
                if pcl._valid_cp_ptr(sram_ptr, 1620):
                    pass3_regions.append(("live_devlut_sram", sram_ptr, 1620))
            if "clk_shm_hdr" in blobs:
                shm_magic, _ver, _act, active_bank = struct.unpack_from("<4I", blobs["clk_shm_hdr"], 0)
                if shm_magic == 0x434C4B42:
                    bank_va = clk_shm_ptr + 0x20 + (active_bank % 3) * 2560
                    if pcl._valid_cp_ptr(bank_va, 2560):
                        pass3_regions.append(("clk_active_recipe", bank_va, 2560))
            pass3_regions.append(("clk_tail", 0x01567FC0, 0x0010))
            batch_cp_read(pass3_regions)
            report["stage"] = "done"

            decoded = pcl.decode_capture(blobs)
            decoded["cc1_ram"] = _decode_cc1_bank(blobs["cc1_sensor_base"], blobs["cc1_table_bank"])
            if "live_devyc" in decoded:
                decoded["live_cc1_decoded"] = _decode_cc1_live_signed(decoded["live_devyc"]["offsets_0_15"])
            report.update(status="OK", decoded=decoded)

            print(
                f"color_mode={decoded['color_mode_0x10fefdc']} ({decoded['color_mode_name']})  "
                f"active_mode={decoded['active_mode']}"
            )
            if "clk_shm" in decoded:
                cs = decoded["clk_shm"]
                ar = cs.get("active_recipe") or {}
                print(
                    f"CLK SHM: active={cs['active']} bank={cs['active_bank']} seq={cs['seq']} "
                    f"applied={cs['cp_applied_seq']} diag={cs['cp_diag_flags']} "
                    f"name={ar.get('name')!r} flags={ar.get('flags')} crc={cs['active_crc32']}"
                )
            if "live_cc1_decoded" in decoded:
                lc = decoded["live_cc1_decoded"]
                print(f"Live CC1: phase_s11={lc['phase_s11']} gain_u10={lc['gain_u10']}")

            if args.clk:
                checks = _verify_against_local_clk(blobs, decoded, args.clk, hits_before=hits_before)
                report["verification"] = checks
                print("\n=== Automated Verification vs Local .clk ===")
                all_pass = True
                for item in checks:
                    tag_str = "PASS" if item["pass"] else "FAIL"
                    if not item["pass"]:
                        all_pass = False
                    print(f"  [{tag_str}] {item['check']:26s} {item['detail']}")
                report["verification_all_pass"] = all_pass
                print(f"OVERALL: {'ALL_PASS' if all_pass else 'FAILED'}")
    except Exception as exc:
        report.update(status="ERROR", error=str(exc))
    finally:
        (out_dir / "session.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print("evidence_dir=" + str(out_dir))

    if report["status"] != "OK":
        print(f"STOP ({report.get('stage', 'unknown')}): {report['error']}", file=sys.stderr)
        return 1
    if args.clk and not report.get("verification_all_pass", False):
        return 2
    return 0


def cmd_make_diag(args: argparse.Namespace) -> int:
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    generated: list[tuple[str, Path, ClkRecipe]] = []

    # 1. Diag_IdentityST.clk: exact native ST Still col=6 DevGma + 3-illum ST DevLmx + zero DevLut (+ ST CC1 if capture given)
    st_flags = FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM | FLAG_ENABLE_DEVLUT
    st_cc1 = np.zeros((3, 8), dtype=np.int16)
    if args.capture and (args.capture / "cc1_table_bank.bin").is_file():
        cc1_bank = (args.capture / "cc1_table_bank.bin").read_bytes()
        st_slot = cc1_bank[0]  # ST a4 = 0
        st_cc1 = np.frombuffer(cc1_bank[0x50 + st_slot * 64 : 0x50 + st_slot * 64 + 48], dtype="<i2").reshape(3, 8).copy()
        st_flags |= FLAG_ENABLE_CC1
    rec_id = ClkRecipe(
        name="Diag_IdentityST",
        flags=st_flags,
        cc1_3x8=st_cc1,
        devgma_y129=np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.uint32),
        devlmx_3x16x6=np.asarray(DEVLMX_ST_STILL_3X16X6, dtype=np.int16),
        devlut_3x405=np.zeros((3, 405), dtype=np.int8),
    )
    st_desc = "Full 4-stage zero-diff clone vs stock ST (CC1+DevLmx+DevGma+zero DevLut)" if (st_flags & FLAG_ENABLE_CC1) else "Zero-diff baseline vs stock ST (DevGma+DevLmx+zero DevLut)"
    generated.append((st_desc, out_dir / "Diag_IdentityST.clk", rec_id))

    # 2. Diag_BlueShiftLUT.clk: ST baseline + DevLut dCb = +32 everywhere (validates Cb plane & sign)
    lut_blue = np.zeros((3, 405), dtype=np.int8)
    lut_blue[1, :] = 32
    rec_blue = ClkRecipe(
        name="Diag_BlueShiftLUT",
        flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM | FLAG_ENABLE_DEVLUT,
        devgma_y129=np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.uint32),
        devlmx_3x16x6=np.asarray(DEVLMX_ST_STILL_3X16X6, dtype=np.int16),
        devlut_3x405=lut_blue,
    )
    generated.append(("DevLut plane check: whole image must shift cleanly BLUE (dCb=+32)", out_dir / "Diag_BlueShiftLUT.clk", rec_blue))

    # 3. Diag_RedShiftLUT.clk: ST baseline + DevLut dCr = +32 everywhere (validates Cr plane & sign)
    lut_red = np.zeros((3, 405), dtype=np.int8)
    lut_red[2, :] = 32
    rec_red = ClkRecipe(
        name="Diag_RedShiftLUT",
        flags=FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM | FLAG_ENABLE_DEVLUT,
        devgma_y129=np.asarray(DEVGMA_ST_STILL_COL6_Y129, dtype=np.uint32),
        devlmx_3x16x6=np.asarray(DEVLMX_ST_STILL_3X16X6, dtype=np.int16),
        devlut_3x405=lut_red,
    )
    generated.append(("DevLut plane check: whole image must shift cleanly RED/MAGENTA (dCr=+32)", out_dir / "Diag_RedShiftLUT.clk", rec_red))

    # 4. Optional Diag_NativeFL_Full.clk cloned from a real camera capture (CC1 + DevLmx + DevGma!)
    if args.capture:
        cap_dir: Path = args.capture
        bank = (cap_dir / "devlmx_bank.bin").read_bytes()
        idx_map = bank[0x96 : 0x96 + 52]
        v5_fl = idx_map[41]  # FL a4 = 41
        fl_lmx = np.frombuffer(bank[0xE0 + 768 * v5_fl : 0xE0 + 768 * v5_fl + 576], dtype="<i2").reshape(3, 16, 6).copy()
        fl_flags = FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM | FLAG_ENABLE_DEVLUT
        fl_cc1 = np.zeros((3, 8), dtype=np.int16)
        cc1_path = cap_dir / "cc1_table_bank.bin"
        if cc1_path.is_file():
            cc1_bank = cc1_path.read_bytes()
            cc1_slot = cc1_bank[41]  # FL a4 = 41
            fl_cc1 = np.frombuffer(cc1_bank[0x50 + cc1_slot * 64 : 0x50 + cc1_slot * 64 + 48], dtype="<i2").reshape(3, 8).copy()
            fl_flags |= FLAG_ENABLE_CC1
        rec_fl = ClkRecipe(
            name="Diag_NativeFL",
            flags=fl_flags,
            cc1_3x8=fl_cc1,
            devlmx_3x16x6=fl_lmx,
            devgma_y129=np.asarray(DEVGMA_FL_STILL_COL6_Y129, dtype=np.uint32),
            devlut_3x405=np.zeros((3, 405), dtype=np.int8),
        )
        desc = "Full 4-stage zero-diff clone vs stock FL (CC1+DevLmx+DevGma+zero DevLut)" if (fl_flags & FLAG_ENABLE_CC1) else "3-stage clone vs stock FL (no cc1_table_bank.bin in capture)"
        generated.append((desc, out_dir / "Diag_NativeFL.clk", rec_fl))

    for desc, path, rec in generated:
        rec.save(path)
        raw = path.read_bytes()
        assert len(raw) == CLK_SIZE
        crc = struct.unpack_from("<I", raw, 0x3C)[0]
        print(f"  OK {path.name:22s} flags=0x{rec.flags:04X} crc=0x{crc:08X}  ({desc})")
    print(f"\nSaved {len(generated)} diagnostic .clk file(s) to: {out_dir}")
    return 0


def _load_rgb_f64(path: Path, max_dim: int, crop_frac: float) -> np.ndarray:
    with Image.open(path) as raw_im:
        im = raw_im.convert("RGB")
        w, h = im.size
        if 0.0 < crop_frac < 1.0:
            cw, ch = int(w * crop_frac), int(h * crop_frac)
            x0, y0 = (w - cw) // 2, (h - ch) // 2
            im = im.crop((x0, y0, x0 + cw, y0 + ch))
            w, h = im.size
        if max_dim > 0 and max(w, h) > max_dim:
            scale = max_dim / float(max(w, h))
            im = im.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), Image.Resampling.BOX)
        return np.asarray(im, dtype=np.float64) / 255.0


def cmd_compare(args: argparse.Namespace) -> int:
    a = _load_rgb_f64(args.img_a, args.max_dim, args.crop)
    b = _load_rgb_f64(args.img_b, args.max_dim, args.crop)
    if a.shape != b.shape:
        raise ValueError(f"Image shapes differ after preprocessing: {a.shape} vs {b.shape}")

    de = delta_e_2000(a, b)
    diff_rgb = (b - a) * 255.0
    rmse_all = float(np.sqrt(np.mean(diff_rgb ** 2)))
    mean_shift = [round(float(np.mean(diff_rgb[..., c])), 3) for c in range(3)]

    luma_a = 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]
    chroma_a = np.max(a, axis=-1) - np.min(a, axis=-1)

    def band_stats(mask: np.ndarray) -> dict[str, object]:
        cnt = int(np.sum(mask))
        if cnt == 0:
            return {"pixels": 0}
        sub = de[mask]
        return {
            "pixels": cnt,
            "de2000_mean": round(float(np.mean(sub)), 4),
            "de2000_p95": round(float(np.percentile(sub, 95)), 4),
        }

    report = {
        "img_a": str(args.img_a),
        "img_b": str(args.img_b),
        "eval_shape": list(a.shape),
        "overall": {
            "de2000_mean": round(float(np.mean(de)), 4),
            "de2000_median": round(float(np.median(de)), 4),
            "de2000_p95": round(float(np.percentile(de, 95)), 4),
            "de2000_p99": round(float(np.percentile(de, 99)), 4),
            "de2000_max": round(float(np.max(de)), 4),
            "rgb8_rmse": round(rmse_all, 3),
            "rgb8_mean_shift_b_minus_a": {"R": mean_shift[0], "G": mean_shift[1], "B": mean_shift[2]},
        },
        "tone_bands": {
            "shadows_luma_lt_025": band_stats(luma_a < 0.25),
            "midtones_025_to_075": band_stats((luma_a >= 0.25) & (luma_a <= 0.75)),
            "highlights_gt_075": band_stats(luma_a > 0.75),
            "near_neutral_chroma_lt_008": band_stats(chroma_a < 0.08),
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_probe = sub.add_parser("probe", help="Read-only camera RAM/SHM capture + automatic .clk byte verification")
    p_probe.add_argument("--host", default="", help="Current camera IP")
    p_probe.add_argument("--port", type=int, default=22)
    p_probe.add_argument("--user", default="service")
    p_probe.add_argument("--clk", type=Path, default=None, help="Local .clk file currently active on camera")
    p_probe.add_argument("--label", default="", help="Optional capture label")
    p_probe.add_argument("--dry-run", action="store_true", help="Validate CP read ranges without connecting")
    p_probe.set_defaults(func=cmd_probe)

    p_diag = sub.add_parser("make-diag", help="Generate diagnostic .clk recipes for no-chart verification")
    p_diag.add_argument("--out", type=Path, default=ROOT / "build/tools/clk/diag", help="Output directory")
    p_diag.add_argument("--capture", type=Path, default=None, help="Optional probe evidence dir to also clone NativeFL")
    p_diag.set_defaults(func=cmd_make_diag)

    p_cmp = sub.add_parser("compare", help="Compute CIEDE2000 & RGB RMSE between two A/B photos")
    p_cmp.add_argument("img_a", type=Path, help="Reference image (e.g. Stock_ST.JPG or LR_XMP.JPG)")
    p_cmp.add_argument("img_b", type=Path, help="Test image (e.g. Diag_IdentityST.JPG or InCamera_CLK.JPG)")
    p_cmp.add_argument("--max-dim", type=int, default=1200, help="Downscale max edge for fast evaluation (0=full)")
    p_cmp.add_argument("--crop", type=float, default=0.8, help="Center crop fraction to exclude vignette/edge drift (1.0=full)")
    p_cmp.set_defaults(func=cmd_compare)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
