#!/usr/bin/env python3
"""Build the minimal AArch64 generic plugin loader (liba7iv_loader.so) against official 6.02 libs.

Outputs:
  build/tools/plugin_loader/liba7iv_loader.so
  build/tools/plugin_loader/manifest.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.common.paths import DEFAULT_WSL_DISTRO
from tools.common.plugin_build import ABI_DIR, build_plugin_so

HERE = Path(__file__).resolve().parent
INC_DIR = HERE / "include"
SRC_DIR = HERE / "src"
OUT_DIR = REPO_ROOT / "build/tools/plugin_loader"

INPUT_FILES = [
    ABI_DIR / "raw_bridge_abi.h",
    INC_DIR / "a7iv_plugin_abi.h",
    INC_DIR / "a7iv_sony_menu.h",
    INC_DIR / "a7iv_dev_hotreload.h",
    SRC_DIR / "a7iv_loader.c",
]


def build_loader(distro: str = DEFAULT_WSL_DISTRO) -> dict[str, object]:
    return build_plugin_so(
        component="a7iv_plugin_loader",
        version="v3",
        out_dir=OUT_DIR,
        so_name="liba7iv_loader.so",
        sources=[SRC_DIR / "a7iv_loader.c"],
        input_files=INPUT_FILES,
        include_dirs=[ABI_DIR, INC_DIR],
        allowed_exports={"a7iv_loader_init"},
        libs=["libdl.so.2", "libc.so.6"],
        options={"page_align": 4096},
        distro=distro,
        build_script=Path(__file__),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--distro", default=DEFAULT_WSL_DISTRO, help="WSL distro containing aarch64-linux-gnu-gcc")
    args = parser.parse_args()
    mf = build_loader(distro=args.distro)
    print(json.dumps(mf["outputs"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
