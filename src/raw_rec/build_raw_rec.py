#!/usr/bin/env python3
"""Build the in-camera AArch64 RAW recorder plugin pair against official 6.02 libs.

Outputs:
  build/tools/raw_rec/librawrec.so       (thin resident shell loaded by appFw.so)
  build/tools/raw_rec/librawrec_core.so  (hot-reloadable SRAW v3 + exFAT core)
  build/tools/raw_rec/manifest.json      (SHA-256 provenance and ELF/GLIBC verification)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from elftools.elf.elffile import ELFFile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.common.paths import DEFAULT_WSL_DISTRO, OFFICIAL_EXTRACTED_DIR, REPO_ROOT, to_wsl_path

HERE = Path(__file__).resolve().parent
ABI_DIR = REPO_ROOT / "tools/firmware/abi"
INC_DIR = HERE / "include"
SRC_DIR = HERE / "src"
OUT_DIR = REPO_ROOT / "build/tools/raw_rec"
LINK_DIR = OUT_DIR / "link-libs"
BASELINE_JSON = REPO_ROOT / "analysis/results/firmware/official_baseline.json"

OFFICIAL_LINK_LIBS = {
    "libc.so.6": "nflasha7/lib/libc-2.25.so",
    "libpthread.so.0": "nflasha7/lib/libpthread-2.25.so",
    "ld-linux-aarch64.so.1": "nflasha7/lib/ld-2.25.so",
    "libdl.so.2": "nflasha7/lib/libdl-2.25.so",
}

INPUT_SOURCES = [
    ABI_DIR / "raw_bridge_abi.h",
    INC_DIR / "rawrec_abi.h",
    INC_DIR / "rawrec_store.h",
    SRC_DIR / "rawrec_shell.c",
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


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def collect_baseline_hashes(path: Path) -> set[str]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            val = node.get("sha256")
            if isinstance(val, str):
                found.add(val)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(doc)
    return found


def run_tool(name: str, args: list[object], distro: str) -> str:
    if os.name == "nt":
        def convert(value: object) -> str:
            return to_wsl_path(value) if isinstance(value, Path) else str(value)

        argv = ["wsl", "-d", distro, "--exec", name, *[convert(a) for a in args]]
    else:
        argv = [name, *map(str, args)]
    result = subprocess.run(argv, text=True, encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode != 0:
        raise RuntimeError(f"{name} failed ({result.returncode}):\n{result.stdout}")
    return result.stdout


def inspect_so(binary: Path, forbidden_needed: set[str], required_needed: set[str]) -> dict[str, object]:
    with binary.open("rb") as stream:
        elf = ELFFile(stream)
        if elf["e_machine"] != "EM_AARCH64" or elf["e_type"] != "ET_DYN":
            raise AssertionError(f"Unexpected ELF header in {binary}: {elf['e_machine']} {elf['e_type']}")
        dyn = elf.get_section_by_name(".dynamic")
        needed = [tag.needed for tag in dyn.iter_tags() if tag.entry.d_tag == "DT_NEEDED"]
        verneed = elf.get_section_by_name(".gnu.version_r")
        versions: list[str] = []
        if verneed is not None:
            versions = [v.name for _, it in verneed.iter_versions() for v in it]
        for ver in versions:
            if ver.startswith("GLIBC_"):
                parts = tuple(int(p) for p in ver.split("_", 1)[1].split("."))
                if parts > (2, 25):
                    raise AssertionError(f"GLIBC version too new in {binary}: {ver}")
        for item in forbidden_needed:
            if item in needed:
                raise AssertionError(f"Forbidden DT_NEEDED {item!r} found in {binary}: {needed}")
        for item in required_needed:
            if item not in needed:
                raise AssertionError(f"Missing required DT_NEEDED {item!r} in {binary}: {needed}")
        return {
            "path": binary.relative_to(ROOT).as_posix(),
            "bytes": binary.stat().st_size,
            "sha256": sha256_bytes(binary.read_bytes()),
            "needed": needed,
            "glibc_versions": sorted(set(versions)),
        }


def build_raw_plugin_pair(
    distro: str = "Ubuntu-26.04",
    *,
    enable_internal_media: bool = False,
    enable_raw16: bool = False,
) -> dict[str, object]:
    known_hashes = collect_baseline_hashes(BASELINE_JSON)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    LINK_DIR.mkdir(parents=True, exist_ok=True)

    inputs: dict[str, str] = {
        Path(__file__).resolve().relative_to(ROOT).as_posix(): sha256_bytes(Path(__file__).resolve().read_bytes()),
        BASELINE_JSON.relative_to(ROOT).as_posix(): sha256_bytes(BASELINE_JSON.read_bytes()),
    }
    for src in INPUT_SOURCES:
        inputs[src.relative_to(ROOT).as_posix()] = sha256_bytes(src.read_bytes())

    for soname, rel in OFFICIAL_LINK_LIBS.items():
        full = OFFICIAL_EXTRACTED_DIR / rel
        digest = sha256_bytes(full.read_bytes())
        if digest not in known_hashes:
            raise AssertionError(f"Link library not in official baseline: {full}")
        inputs[full.relative_to(ROOT).as_posix()] = digest
        shutil.copyfile(full, LINK_DIR / soname)

    gcc_version = run_tool("aarch64-linux-gnu-gcc", ["--version"], distro).splitlines()[0]

    base_so_flags = [
        "-O2", "-std=gnu11", "-U_FORTIFY_SOURCE", "-D_FORTIFY_SOURCE=0",
        "-mno-outline-atomics",
        "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared",
        "-nostdlib", "-Wl,--no-undefined", "-Wl,--hash-style=sysv",
        "-Wl,-z,now", "-Wl,-z,noexecstack",
        "-I", ABI_DIR, "-I", INC_DIR, "-I", SRC_DIR,
        "-L", LINK_DIR,
    ]
    raw16_def = f"-DRAWREC_ENABLE_RAW16={1 if enable_raw16 else 0}"

    raw_plugin_so = OUT_DIR / "librawrec.so"
    run_tool("aarch64-linux-gnu-gcc", [
        *base_so_flags, raw16_def, "-o", raw_plugin_so,
        SRC_DIR / "rawrec_shell.c",
        "-Wl,--no-as-needed",
        "-l:libdl.so.2", "-l:libpthread.so.0", "-l:libc.so.6",
    ], distro)
    shell_info = inspect_so(
        raw_plugin_so,
        forbidden_needed={"libosal_uipc.so", "libsencore.so", "libInfraFsys.so"},
        required_needed={"libdl.so.2", "libpthread.so.0", "libc.so.6"},
    )

    raw_core_so = OUT_DIR / "librawrec_core.so"
    core_defs = [
        "-DRAWREC_CORE_BUILD",
        f"-DRAWREC_ENABLE_INTERNAL_MEDIA={1 if enable_internal_media else 0}",
        raw16_def,
    ]
    run_tool("aarch64-linux-gnu-gcc", [
        *base_so_flags, *core_defs, "-fvisibility=hidden", "-o", raw_core_so,
        SRC_DIR / "rawrec_core.c",
        "-Wl,--no-as-needed",
        "-l:libdl.so.2", "-l:libpthread.so.0", "-l:libc.so.6",
    ], distro)
    core_info = inspect_so(
        raw_core_so,
        forbidden_needed={"libosal_uipc.so", "libsencore.so", "libInfraFsys.so"},
        required_needed={"libdl.so.2", "libpthread.so.0", "libc.so.6"},
    )

    manifest = {
        "schema": 1,
        "toolchain": gcc_version,
        "storage_backend": "internal" if enable_internal_media else "ssd",
        "raw16_enabled": bool(enable_raw16),
        "binaries": {
            "shell": shell_info,
            "core": core_info,
        },
        "inputs": inputs,
    }
    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wsl-distro", default=DEFAULT_WSL_DISTRO)
    parser.add_argument("--with-internal-media", action="store_true",
                        help="Opt-in: compile legacy internal SD/CFA Fsys backend instead of default USB SSD backend")
    parser.add_argument("--with-raw16", action="store_true",
                        help="Opt-in: enable uncompressed RAW16 menu option and CP fmt16 switching (disabled by default)")
    args = parser.parse_args()
    manifest = build_raw_plugin_pair(
        args.wsl_distro,
        enable_internal_media=args.with_internal_media,
        enable_raw16=args.with_raw16,
    )
    print(json.dumps({
        "storage_backend": manifest["storage_backend"],
        "raw16_enabled": manifest["raw16_enabled"],
        "shell_sha256": manifest["binaries"]["shell"]["sha256"],
        "shell_bytes": manifest["binaries"]["shell"]["bytes"],
        "core_sha256": manifest["binaries"]["core"]["sha256"],
        "core_bytes": manifest["binaries"]["core"]["bytes"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
