#!/usr/bin/env python3
"""Build the monolithic in-camera AArch64 RAW recorder plugin against official 6.02 libs.

Outputs:
  build/tools/raw_rec/librawrec.so   (monolithic plugin loaded by liba7iv_loader.so)
  build/tools/raw_rec/manifest.json  (schema v2 SHA-256 provenance & strict ELF gate)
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
INC_DIR = HERE / "include"
SRC_DIR = HERE / "src"
OUT_DIR = ROOT / "build/tools/raw_rec"

INPUT_SOURCES = [
    ABI_DIR / "raw_bridge_abi.h",
    LOADER_INC_DIR / "a7iv_plugin_abi.h",
    LOADER_INC_DIR / "a7iv_sony_menu.h",
    INC_DIR / "rawrec_abi.h",
    INC_DIR / "rawrec_store.h",
    SRC_DIR / "rawrec_core.c",
    SRC_DIR / "rawrec_common.c",
    SRC_DIR / "rawrec_meta.c",
    SRC_DIR / "rawrec_gyro.c",
    SRC_DIR / "rawrec_audio.c",
    SRC_DIR / "rawrec_sys.c",
    SRC_DIR / "rawrec_store_ssd.c",
    SRC_DIR / "rawrec_store_internal.c",
    SRC_DIR / "rawrec_exfat.c",
    SRC_DIR / "rawrec_pipeline.c",
    SRC_DIR / "rawrec_capture.c",
    SRC_DIR / "rawrec_cp_ctrl.c",
    SRC_DIR / "rawrec_ui.c",
]


def build_raw_plugin(
    distro: str = DEFAULT_WSL_DISTRO,
    *,
    enable_internal_media: bool = False,
) -> dict[str, object]:
    return build_plugin_so(
        component="raw_rec_plugin",
        version="v3",
        out_dir=OUT_DIR,
        so_name="librawrec.so",
        sources=[SRC_DIR / "rawrec_core.c"],
        input_files=INPUT_SOURCES,
        include_dirs=[ABI_DIR, LOADER_INC_DIR, INC_DIR, SRC_DIR],
        allowed_exports={"a7iv_plugin_init"},
        extra_cflags=[
            "-DRAWREC_CORE_BUILD",
            f"-DRAWREC_ENABLE_INTERNAL_MEDIA={1 if enable_internal_media else 0}",
        ],
        libs=["libdl.so.2", "libpthread.so.0", "libc.so.6"],
        options={
            "storage_backend": "internal" if enable_internal_media else "ssd",
            "page_align": 4096,
        },
        distro=distro,
        build_script=Path(__file__),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wsl-distro", default=DEFAULT_WSL_DISTRO)
    parser.add_argument("--with-internal-media", action="store_true",
                        help="Opt-in: compile legacy internal SD/CFA Fsys backend instead of default USB SSD backend")
    args = parser.parse_args()
    manifest = build_raw_plugin(
        args.wsl_distro,
        enable_internal_media=args.with_internal_media,
    )
    print(json.dumps(manifest["outputs"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
