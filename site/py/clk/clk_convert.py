"""Convert community Sony custom-look formats into 2,560-byte .clk v1 files.

Supported input formats:
  1. Erlla camera-look v2 JSON (`format == "camera-look"`, `version == 2`)
  2. Hearts-Ace R5CUST4 v4 binary (`R5NATIVE.BIN` single-slot or multi-slot bundle)

CLI examples:
  python -B -m tools.clk.clk_convert look.json -o look.clk
  python -B -m tools.clk.clk_convert R5NATIVE.BIN -o out_dir/
"""
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import re
import struct
from typing import Any
import zlib

import numpy as np

from .clk_format import (
    ClkRecipe,
    FLAG_ENABLE_CC1,
    FLAG_ENABLE_DEVGMA,
    FLAG_ENABLE_DEVLMX,
    FLAG_ENABLE_DEVLUT,
    FLAG_HAS_SLIDERS,
    FLAG_LMX_3ILLUM,
    SLIDER_NAMES,
    unpack_devgma_572,
)
from .rom_tables import DEVGMA_DEFAULT_TAIL_44B, DEVGMA_SHIFT_STILL

R5CUST4_MAGIC = b"R5CUST4\x00"
R5CUST4_HEADER_SIZE = 128
R5CUST4_RECORD_SIZE = 2452


def _decode_typed_array(obj: Any, dtype: str, expected_len: int) -> np.ndarray:
    """Decode an Erlla camera-look v2 parameter field from base64, hex, or numeric list."""
    if isinstance(obj, dict):
        if "base64" in obj:
            raw = base64.b64decode(obj["base64"])
            arr = np.frombuffer(raw, dtype=dtype).copy()
        elif "data_b64" in obj:
            raw = base64.b64decode(obj["data_b64"])
            arr = np.frombuffer(raw, dtype=dtype).copy()
        elif "hex" in obj:
            raw = bytes.fromhex(obj["hex"])
            arr = np.frombuffer(raw, dtype=dtype).copy()
        elif "values" in obj:
            arr = np.asarray(obj["values"], dtype=dtype)
        elif "data" in obj:
            return _decode_typed_array(obj["data"], dtype, expected_len)
        else:
            raise ValueError(f"Unsupported encoded array dict keys: {sorted(obj.keys())}")
    elif isinstance(obj, str):
        raw = base64.b64decode(obj)
        arr = np.frombuffer(raw, dtype=dtype).copy()
    elif isinstance(obj, (bytes, bytearray)):
        arr = np.frombuffer(obj, dtype=dtype).copy()
    elif isinstance(obj, list):
        arr = np.asarray(obj, dtype=dtype)
    else:
        raise ValueError(f"Unsupported array container type: {type(obj).__name__}")

    flat = arr.reshape(-1)
    if flat.size != expected_len:
        raise ValueError(f"Expected {expected_len} elements ({dtype}), got {flat.size}")
    return flat


def _extract_erlla_gamma_572(gamma_obj: Any) -> bytes:
    """Extract a canonical 572-byte Gamma record (preferring ctx6 / last context if 7x572 B)."""
    if isinstance(gamma_obj, dict):
        if "records" in gamma_obj and isinstance(gamma_obj["records"], list) and gamma_obj["records"]:
            rec_item = gamma_obj["records"][-1]
            raw = _decode_typed_array(rec_item, "<u1", 572).tobytes()
            return raw
        if "contexts" in gamma_obj and isinstance(gamma_obj["contexts"], list) and gamma_obj["contexts"]:
            rec_item = gamma_obj["contexts"][-1]
            raw = _decode_typed_array(rec_item, "<u1", 572).tobytes()
            return raw
    # Flat byte blob: either 1*572 B or 7*572 B (take ctx6 = index 6)
    for count in (7, 1):
        try:
            raw = _decode_typed_array(gamma_obj, "<u1", count * 572).tobytes()
            return raw[(count - 1) * 572 : count * 572]
        except ValueError:
            pass
    raise ValueError("Unable to extract 572-byte Gamma record from camera-look v2 JSON")


def convert_erlla_json(source: Path | str | dict[str, Any], *, name: str | None = None) -> ClkRecipe:
    """Convert an Erlla `camera-look` v2 JSON file or dict into a 2,560-byte ClkRecipe."""
    if isinstance(source, (str, Path)):
        doc = json.loads(Path(source).read_text(encoding="utf-8"))
    else:
        doc = source

    if doc.get("format") != "camera-look" or int(doc.get("version", 0)) != 2:
        raise ValueError(
            f"Expected camera-look v2 JSON, got format={doc.get('format')!r} version={doc.get('version')!r}"
        )

    look_name = str(name if name is not None else (doc.get("name") or "CustomLook"))
    params = doc.get("parameters") or {}
    branch = params.get("photo") or params.get("live") or {}
    if not isinstance(branch, dict):
        raise ValueError("Missing parameters.photo / parameters.live section")

    flags = 0
    cc1 = np.zeros((3, 8), dtype=np.int16)
    devlmx = np.zeros((3, 16, 6), dtype=np.int16)
    devgma_y129 = None
    devgma_shift12 = DEVGMA_SHIFT_STILL
    devgma_tail44 = DEVGMA_DEFAULT_TAIL_44B
    devlut = np.zeros((3, 405), dtype=np.int8)

    coeff_obj = branch.get("coefficients")
    if coeff_obj is None:
        coeff_obj = branch.get("base_coefficients")
    if coeff_obj is not None:
        cc1 = _decode_typed_array(coeff_obj, "<i2", 24).reshape(3, 8)
        flags |= FLAG_ENABLE_CC1

    mat_obj = branch.get("matrices")
    if mat_obj is None:
        mat_obj = branch.get("color_matrices")
    if mat_obj is not None:
        devlmx = _decode_typed_array(mat_obj, "<i2", 288).reshape(3, 16, 6)
        flags |= FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM

    gamma_obj = branch.get("gamma")
    if gamma_obj is None:
        gamma_obj = branch.get("gamma_curves")
    if gamma_obj is not None:
        g572 = _extract_erlla_gamma_572(gamma_obj)
        devgma_y129, devgma_shift12, devgma_tail44 = unpack_devgma_572(g572)
        flags |= FLAG_ENABLE_DEVGMA

    grid_obj = params.get("grid")
    if isinstance(grid_obj, dict):
        if grid_obj.get("mode") == "disabled":
            grid_obj = None
        elif "photo" in grid_obj or "live" in grid_obj:
            grid_obj = grid_obj.get("photo") if grid_obj.get("photo") is not None else grid_obj.get("live")
    if grid_obj is not None:
        devlut = _decode_typed_array(grid_obj, "i1", 1215).reshape(3, 405)
        flags |= FLAG_ENABLE_DEVLUT

    defaults = doc.get("defaults") or {}
    sliders = [0] * 8
    slider_mask = 0
    if isinstance(defaults, dict):
        for idx, key in enumerate(SLIDER_NAMES):
            if key in defaults and defaults[key] is not None:
                sliders[idx] = max(-128, min(127, int(defaults[key])))
                slider_mask |= 1 << idx
    if slider_mask != 0:
        flags |= FLAG_HAS_SLIDERS

    kwargs: dict[str, Any] = {
        "name": look_name,
        "flags": flags,
        "slider_mask": slider_mask,
        "sliders": tuple(sliders),
        "cc1_3x8": cc1,
        "devlmx_3x16x6": devlmx,
        "devlut_3x405": devlut,
    }
    if devgma_y129 is not None:
        kwargs["devgma_y129"] = devgma_y129
        kwargs["devgma_shift12"] = devgma_shift12
        kwargs["devgma_tail44"] = devgma_tail44
    return ClkRecipe(**kwargs)


def convert_r5cust4_bin(source: Path | str | bytes) -> list[ClkRecipe]:
    """Convert a Hearts-Ace `R5CUST4` v4 `.bin` (1..30 slots) into a list of ClkRecipe."""
    data = Path(source).read_bytes() if isinstance(source, (str, Path)) else bytes(source)
    if len(data) < R5CUST4_HEADER_SIZE:
        raise ValueError(f"R5CUST4 binary too short: {len(data)} B")
    magic = data[0:8]
    if magic != R5CUST4_MAGIC:
        raise ValueError(f"Invalid R5CUST4 magic: {magic!r}")
    version, header_size, total_bytes, count, _slot_mask = struct.unpack_from("<5I", data, 8)
    if version != 4 or header_size != R5CUST4_HEADER_SIZE:
        raise ValueError(f"Unsupported R5CUST4 header: version={version}, header_size={header_size}")
    expected_bytes = R5CUST4_HEADER_SIZE + count * R5CUST4_RECORD_SIZE
    if total_bytes != expected_bytes or len(data) != expected_bytes:
        raise ValueError(f"R5CUST4 size mismatch: total={total_bytes}, len={len(data)}, expected={expected_bytes}")

    stored_crc = struct.unpack_from("<I", data, 112)[0]
    crc_buf = bytearray(data)
    crc_buf[112:116] = b"\x00\x00\x00\x00"
    calc_crc = zlib.crc32(crc_buf) & 0xFFFFFFFF
    if stored_crc != calc_crc:
        raise ValueError(f"R5CUST4 CRC-32 mismatch: stored=0x{stored_crc:08x}, calc=0x{calc_crc:08x}")

    recipes: list[ClkRecipe] = []
    for i in range(count):
        base = R5CUST4_HEADER_SIZE + i * R5CUST4_RECORD_SIZE
        rec = data[base : base + R5CUST4_RECORD_SIZE]
        short_name = rec[4:28].split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
        full_name = rec[28:92].split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
        name = short_name or full_name or f"R5Look{i + 1:02d}"

        cc1 = np.frombuffer(rec[92:140], dtype="<i2").reshape(3, 8).copy()
        block13 = np.frombuffer(rec[140:716], dtype="<i2").reshape(3, 16, 6).copy()
        gamma129 = np.frombuffer(rec[716:1232], dtype="<u4").copy()
        grid = np.frombuffer(rec[1232:2447], dtype=np.int8).reshape(3, 405).copy()

        flags = FLAG_ENABLE_DEVGMA | FLAG_ENABLE_DEVLMX | FLAG_LMX_3ILLUM | FLAG_ENABLE_CC1
        if np.any(grid != 0):
            flags |= FLAG_ENABLE_DEVLUT

        recipes.append(
            ClkRecipe(
                name=name,
                flags=flags,
                cc1_3x8=cc1,
                devlmx_3x16x6=block13,
                devgma_y129=gamma129,
                devlut_3x405=grid,
            )
        )
    return recipes


def _safe_stem(name: str, fallback: str = "look") -> str:
    """Return a pure ASCII camera-safe filename stem ([0-9A-Za-z_-], no non-ASCII/CJK)."""
    cleaned = re.sub(r"[^0-9A-Za-z_\-]+", "_", (name or "")).strip("_-")
    return cleaned or fallback


def _apply_cli_icon(rec: ClkRecipe, args: argparse.Namespace) -> None:
    if args.no_icon:
        rec.icon = None
    elif args.icon is not None:
        rec.with_png_icon(args.icon, sel_png=args.icon_sel)
    else:
        rec.with_default_icon(label=args.icon_label)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Convert Erlla camera-look v2 JSON or Hearts-Ace R5CUST4 .bin to .clk")
    ap.add_argument("input", type=Path, help="Input .json or .bin file")
    ap.add_argument("-o", "--output", type=Path, required=True, help="Output .clk file or directory (for bundles)")
    ap.add_argument("--icon", type=Path, default=None, help="Custom normal-state PNG icon (scaled to 70x35)")
    ap.add_argument("--icon-sel", type=Path, default=None, help="Optional selected-state PNG icon")
    ap.add_argument("--icon-label", default=None, help="Override 1-3 char Sony box badge label")
    ap.add_argument("--no-icon", action="store_true", help="Omit CLKI icon chunk and emit legacy 2,560 B .clk")
    args = ap.parse_args(argv)

    suffix = args.input.suffix.lower()
    if suffix == ".json":
        rec = convert_erlla_json(args.input)
        _apply_cli_icon(rec, args)
        out_path = args.output / f"{_safe_stem(rec.name)}.clk" if args.output.is_dir() else args.output
        rec.save(out_path)
        print(f"Converted JSON -> {out_path} ({rec.name}, flags=0x{rec.flags:04X}, icon={'yes' if rec.icon else 'no'})")
        return 0

    recipes = convert_r5cust4_bin(args.input)
    if len(recipes) == 1 and args.output.suffix.lower() == ".clk":
        _apply_cli_icon(recipes[0], args)
        recipes[0].save(args.output)
        print(f"Converted R5CUST4 -> {args.output} ({recipes[0].name}, flags=0x{recipes[0].flags:04X})")
        return 0

    args.output.mkdir(parents=True, exist_ok=True)
    for idx, rec in enumerate(recipes, start=1):
        _apply_cli_icon(rec, args)
        out_path = args.output / f"{idx:02d}_{_safe_stem(rec.name)}.clk"
        rec.save(out_path)
        print(f"[{idx:02d}/{len(recipes):02d}] {out_path} ({rec.name}, flags=0x{rec.flags:04X})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
