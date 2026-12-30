#!/usr/bin/env python3
"""Build the monolithic in-camera AArch64 Custom Creative Look plugin against official 6.02 libs.

Outputs:
  build/tools/clk/libclk.so     (monolithic plugin loaded by liba7iv_loader.so)
  build/tools/clk/manifest.json (schema v2 SHA-256 provenance & strict ELF gate)
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.common.paths import DEFAULT_WSL_DISTRO
from tools.common.plugin_build import ABI_DIR, LOADER_INC_DIR, build_plugin_so

HERE = Path(__file__).resolve().parent
PLUGIN_DIR = HERE / "plugin"
INC_DIR = PLUGIN_DIR / "include"
SRC_DIR = PLUGIN_DIR / "src"
OUT_DIR = ROOT / "build/tools/clk"

INPUT_SOURCES = [
    ABI_DIR / "clk_abi.h",
    ABI_DIR / "raw_bridge_abi.h",
    ABI_DIR / "lut_uipc_abi.h",
    LOADER_INC_DIR / "a7iv_plugin_abi.h",
    LOADER_INC_DIR / "a7iv_sony_menu.h",
    INC_DIR / "clk_plugin_abi.h",
    SRC_DIR / "clk_core.c",
]


def build_clk_plugin(distro: str = DEFAULT_WSL_DISTRO) -> dict[str, object]:
    return build_plugin_so(
        component="custom_creative_look_plugin",
        version="v1",
        out_dir=OUT_DIR,
        so_name="libclk.so",
        sources=[SRC_DIR / "clk_core.c"],
        input_files=INPUT_SOURCES,
        include_dirs=[ABI_DIR, LOADER_INC_DIR, INC_DIR, SRC_DIR],
        allowed_exports={"a7iv_plugin_init"},
        libs=["libdl.so.2", "libpthread.so.0", "libc.so.6"],
        options={"page_align": 4096},
        distro=distro,
        build_script=Path(__file__),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--distro", default=DEFAULT_WSL_DISTRO, help="WSL distro containing aarch64-linux-gnu-gcc")
    args = parser.parse_args()
    mf = build_clk_plugin(distro=args.distro)
    print(json.dumps(mf["outputs"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
