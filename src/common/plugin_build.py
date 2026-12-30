#!/usr/bin/env python3
"""Shared AArch64 plugin build & strict ELF verification toolchain (Official 6.02 baseline).

Used by:
  - tools/firmware/plugin_loader/build_loader.py  -> liba7iv_loader.so
  - tools/raw_rec/build_raw_rec.py                -> librawrec.so
  - tools/clk/build_clk_plugin.py                 -> libclk.so
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Iterable

from elftools.elf.elffile import ELFFile
from elftools.elf.sections import SymbolTableSection

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.common.paths import DEFAULT_WSL_DISTRO, OFFICIAL_EXTRACTED_DIR, to_wsl_path

BASELINE_JSON = REPO_ROOT / "analysis/results/firmware/official_baseline.json"
ABI_DIR = REPO_ROOT / "tools/firmware/abi"
LOADER_INC_DIR = REPO_ROOT / "tools/firmware/plugin_loader/include"

OFFICIAL_LINK_LIBS = {
    "libc.so.6": "nflasha7/lib/libc-2.25.so",
    "libpthread.so.0": "nflasha7/lib/libpthread-2.25.so",
    "ld-linux-aarch64.so.1": "nflasha7/lib/ld-2.25.so",
    "libdl.so.2": "nflasha7/lib/libdl-2.25.so",
}

ALLOWED_DT_NEEDED = frozenset({"libdl.so.2", "libpthread.so.0", "libc.so.6"})
MAX_GLIBC_VERSION = (2, 25)

BASE_SO_CFLAGS = (
    "-O2",
    "-std=gnu11",
    "-U_FORTIFY_SOURCE",
    "-D_FORTIFY_SOURCE=0",
    "-mno-outline-atomics",
    "-fvisibility=hidden",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-fPIC",
    "-shared",
    "-nostdlib",
    "-Wl,--no-undefined",
    "-Wl,--hash-style=sysv",
    "-Wl,-z,now",
    "-Wl,-z,noexecstack",
    "-Wl,-z,max-page-size=4096",
    "-Wl,-z,common-page-size=4096",
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def collect_baseline_hashes(path: Path = BASELINE_JSON) -> set[str]:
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


def run_wsl_tool(name: str, args: Iterable[object], distro: str = DEFAULT_WSL_DISTRO) -> str:
    if os.name == "nt":
        def convert(value: object) -> str:
            return to_wsl_path(value) if isinstance(value, Path) else str(value)

        argv = ["wsl", "-d", distro, "--exec", name, *[convert(a) for a in args]]
    else:
        argv = [name, *map(str, args)]
    result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    raw = result.stdout or b""
    try:
        out = raw.decode("utf-8")
    except UnicodeDecodeError:
        out = raw.decode("gbk", errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"{name} failed ({result.returncode}):\n{out}")
    return out


def prepare_official_link_libs(link_dir: Path) -> dict[str, str]:
    """Verify and stage the 4 official 6.02 GLIBC 2.25 link libraries into link_dir."""
    known_hashes = collect_baseline_hashes(BASELINE_JSON)
    link_dir.mkdir(parents=True, exist_ok=True)
    input_hashes: dict[str, str] = {
        BASELINE_JSON.relative_to(REPO_ROOT).as_posix(): sha256_file(BASELINE_JSON),
    }
    for soname, rel in OFFICIAL_LINK_LIBS.items():
        full = OFFICIAL_EXTRACTED_DIR / rel
        if not full.is_file():
            raise FileNotFoundError(f"Official 6.02 link library missing: {full}")
        digest = sha256_file(full)
        if digest not in known_hashes:
            raise AssertionError(f"Link library not in official baseline: {full}")
        input_hashes[full.relative_to(REPO_ROOT).as_posix()] = digest
        shutil.copyfile(full, link_dir / soname)
    return input_hashes


def write_export_version_script(path: Path, allowed_exports: Iterable[str]) -> Path:
    exports = sorted(set(allowed_exports))
    lines = ["{", "  global:"]
    for sym in exports:
        lines.append(f"    {sym};")
    lines.extend(["  local:", "    *;", "};", ""])
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def inspect_so(
    binary: Path,
    *,
    allowed_exports: set[str],
    required_needed: set[str] | None = None,
    forbid_init_fini: bool = True,
) -> dict[str, object]:
    """Strict whitelist ELF gate for A7 IV official 6.02 plugin binaries."""
    with binary.open("rb") as stream:
        elf = ELFFile(stream)
        if elf["e_machine"] != "EM_AARCH64" or elf["e_type"] != "ET_DYN":
            raise AssertionError(f"Unexpected ELF header in {binary}: {elf['e_machine']} {elf['e_type']}")

        # Segment checks: 4 KB PT_LOAD alignment, zero W+X, non-executable PT_GNU_STACK, page-aligned PT_GNU_RELRO
        load_segs = [seg for seg in elf.iter_segments() if seg["p_type"] == "PT_LOAD"]
        if not load_segs:
            raise AssertionError(f"Missing PT_LOAD segments in {binary}")
        for seg in load_segs:
            align = int(seg["p_align"])
            if align != 0x1000:
                raise AssertionError(f"Unexpected PT_LOAD p_align in {binary}: {align:#x} (expected 0x1000)")
            if (int(seg["p_vaddr"]) - int(seg["p_offset"])) % align != 0:
                raise AssertionError(f"Unaligned PT_LOAD vaddr/offset in {binary}")
            if (int(seg["p_flags"]) & 0x3) == 0x3:
                raise AssertionError(f"Writable+Executable PT_LOAD segment in {binary}")

        relro_segs = [seg for seg in elf.iter_segments() if seg["p_type"] == "PT_GNU_RELRO"]
        if not relro_segs:
            raise AssertionError(f"Missing PT_GNU_RELRO in {binary}")
        for seg in relro_segs:
            relro_end = int(seg["p_vaddr"]) + int(seg["p_memsz"])
            if relro_end % 0x1000 != 0:
                raise AssertionError(f"PT_GNU_RELRO end {relro_end:#x} not 4 KB aligned in {binary}")

        gnu_stacks = [seg for seg in elf.iter_segments() if seg["p_type"] == "PT_GNU_STACK"]
        if not gnu_stacks:
            raise AssertionError(f"Missing PT_GNU_STACK in {binary}")
        for seg in gnu_stacks:
            if seg["p_flags"] & 0x1:
                raise AssertionError(f"Executable PT_GNU_STACK in {binary}: flags={seg['p_flags']:#x}")

        dyn = elf.get_section_by_name(".dynamic")
        if dyn is None:
            raise AssertionError(f"Missing .dynamic section in {binary}")

        needed: list[str] = []
        flags_1 = 0
        flags = 0
        forbidden_dyn_tags = {"DT_RPATH", "DT_RUNPATH", "DT_SONAME", "DT_TEXTREL"}
        if forbid_init_fini:
            forbidden_dyn_tags |= {"DT_INIT", "DT_FINI", "DT_INIT_ARRAY", "DT_FINI_ARRAY"}

        for tag in dyn.iter_tags():
            d_tag = tag.entry.d_tag
            if d_tag == "DT_NEEDED":
                needed.append(tag.needed)
            elif d_tag == "DT_FLAGS_1":
                flags_1 |= int(tag.entry.d_val)
            elif d_tag == "DT_FLAGS":
                flags |= int(tag.entry.d_val)
            elif d_tag in forbidden_dyn_tags:
                raise AssertionError(f"Forbidden dynamic tag {d_tag} in {binary}")

        if flags & 0x4:
            raise AssertionError(f"DF_TEXTREL set in {binary}")

        extra_needed = set(needed) - ALLOWED_DT_NEEDED
        if extra_needed:
            raise AssertionError(f"Non-whitelisted DT_NEEDED in {binary}: {sorted(extra_needed)} (all={needed})")
        if required_needed:
            missing_needed = set(required_needed) - set(needed)
            if missing_needed:
                raise AssertionError(f"Missing required DT_NEEDED in {binary}: {sorted(missing_needed)}")

        # DF_1_NOW (0x1) or DF_BIND_NOW (0x8) must be set; DF_1_NODELETE (0x8) must be clear
        if not ((flags_1 & 0x1) or (flags & 0x8)):
            raise AssertionError(f"BIND_NOW / DF_1_NOW not set in {binary}")
        if flags_1 & 0x8:
            raise AssertionError(f"DF_1_NODELETE set in {binary}")

        if forbid_init_fini:
            for sec_name in (".init_array", ".fini_array", ".ctors", ".dtors"):
                sec = elf.get_section_by_name(sec_name)
                if sec is not None and sec["sh_size"] > 0:
                    raise AssertionError(f"Non-empty {sec_name} ({sec['sh_size']} B) in {binary}")

        # GLIBC version ceiling (reject GLIBC_PRIVATE and any non-GLIBC/new symbol versions)
        verneed = elf.get_section_by_name(".gnu.version_r")
        versions: list[str] = []
        if verneed is not None:
            versions = [v.name for _, it in verneed.iter_versions() for v in it]
        for ver in versions:
            if not ver.startswith("GLIBC_"):
                raise AssertionError(f"Unexpected non-GLIBC symbol version in {binary}: {ver}")
            suffix = ver.split("_", 1)[1]
            if not all(part.isdigit() for part in suffix.split(".")):
                raise AssertionError(f"Forbidden non-numeric GLIBC version in {binary}: {ver}")
            parts = tuple(int(p) for p in suffix.split("."))
            if parts > MAX_GLIBC_VERSION:
                raise AssertionError(f"GLIBC version too new in {binary}: {ver}")

        # Zero STB_GNU_UNIQUE, zero weak undefined runtime symbols, and exact export whitelist
        exports: set[str] = set()
        for sec in elf.iter_sections():
            if not isinstance(sec, SymbolTableSection):
                continue
            is_dynsym = sec.name == ".dynsym"
            for sym in sec.iter_symbols():
                bind = sym["st_info"]["bind"]
                if bind == "STB_GNU_UNIQUE":
                    raise AssertionError(f"Forbidden STB_GNU_UNIQUE symbol {sym.name!r} in {binary}")
                if not is_dynsym or not sym.name:
                    continue
                if sym["st_shndx"] == "SHN_UNDEF":
                    if bind == "STB_WEAK":
                        raise AssertionError(f"Forbidden weak undefined symbol {sym.name!r} in {binary}")
                    continue
                if bind in ("STB_GLOBAL", "STB_WEAK"):
                    exports.add(sym.name)

        if exports != set(allowed_exports):
            raise AssertionError(
                f"Exported symbols mismatch in {binary}: got={sorted(exports)}, expected={sorted(allowed_exports)}"
            )

        return {
            "path": binary.relative_to(REPO_ROOT).as_posix(),
            "bytes": binary.stat().st_size,
            "sha256": sha256_file(binary),
            "needed": needed,
            "glibc_versions": sorted(set(versions)),
            "exports": sorted(exports),
        }


def build_plugin_so(
    *,
    component: str,
    version: str,
    out_dir: Path,
    so_name: str,
    sources: list[Path],
    input_files: list[Path],
    include_dirs: list[Path],
    allowed_exports: set[str],
    extra_cflags: list[str] | None = None,
    libs: list[str] | None = None,
    options: dict[str, object] | None = None,
    distro: str = DEFAULT_WSL_DISTRO,
    build_script: Path | None = None,
) -> dict[str, object]:
    """Compile, strictly verify, and emit schema-v2 manifest.json for a single AArch64 plugin .so."""
    out_dir.mkdir(parents=True, exist_ok=True)
    link_dir = out_dir / "link-libs"
    inputs = prepare_official_link_libs(link_dir)
    inputs[Path(__file__).resolve().relative_to(REPO_ROOT).as_posix()] = sha256_file(Path(__file__).resolve())
    if build_script is not None:
        inputs[build_script.resolve().relative_to(REPO_ROOT).as_posix()] = sha256_file(build_script.resolve())
    for src in input_files:
        inputs[src.resolve().relative_to(REPO_ROOT).as_posix()] = sha256_file(src.resolve())

    gcc_version = run_wsl_tool("aarch64-linux-gnu-gcc", ["--version"], distro).splitlines()[0]
    ver_script = write_export_version_script(link_dir / f"{so_name}.ver", allowed_exports)

    so_path = out_dir / so_name
    link_libs = libs if libs is not None else ["libdl.so.2", "libpthread.so.0", "libc.so.6"]
    argv: list[object] = [*BASE_SO_CFLAGS]
    if extra_cflags:
        argv.extend(extra_cflags)
    for inc in include_dirs:
        argv.extend(["-I", inc])
    link_dir_arg = to_wsl_path(link_dir) if os.name == "nt" else str(link_dir)
    argv.extend([
        "-L", link_dir,
        f"-Wl,-rpath-link={link_dir_arg}",
        f"-Wl,--version-script={to_wsl_path(ver_script) if os.name == 'nt' else str(ver_script)}",
    ])
    argv.extend(["-o", so_path, *sources, "-Wl,--no-as-needed"])
    for lib in link_libs:
        argv.append(f"-l:{lib}")

    run_wsl_tool("aarch64-linux-gnu-gcc", argv, distro)
    info = inspect_so(so_path, allowed_exports=allowed_exports, required_needed=set(link_libs))

    manifest: dict[str, object] = {
        "schema": 2,
        "component": component,
        "version": version,
        "toolchain": gcc_version,
        "options": options or {},
        "inputs": inputs,
        "outputs": {
            "plugin": info,
        },
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest
