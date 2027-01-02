#!/usr/bin/env python3
"""Build and verify out-of-tree UASP kernel modules (uas.ko + usb-storage.ko) for ILCE-7M4 4.9.337-scel.

Outputs:
  build/kmod/uas/uas.ko          (stripped, 0x0bda:0x9210 US_FL_IGNORE_UAS removed)
  build/kmod/uas/usb-storage.ko  (stripped, built with CONFIG_USB_UAS=m handoff)
  build/kmod/uas/manifest.json   (schema v2 provenance & ABI gate for build_release.py)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.common.paths import DEFAULT_WSL_DISTRO

OUT_DIR = ROOT / "build/kmod/uas"
KSRC = ROOT / "third_party/linux-kernel"
STOCK_US_KO = ROOT / "build/official/extracted/nflasha15/kmod/usb-storage.ko"
STOCK_SCSI_KO = ROOT / "build/official/extracted/nflasha15/kmod/scsi_mod.ko"
EXPECTED_VERMAGIC = "4.9.337-scel SMP preempt mod_unload aarch64"
FORBIDDEN_UNDEF_PREFIXES = ("__stack_chk_", "__aarch64_")

INPUT_FILES = [
    KSRC / "arch/arm64/configs/cxd90057_fpu_set_defconfig",
    KSRC / "drivers/usb/storage/uas.c",
    KSRC / "drivers/usb/storage/uas-detect.h",
    KSRC / "drivers/usb/storage/unusual_uas.h",
    KSRC / "drivers/usb/storage/usb.c",
    KSRC / "drivers/usb/storage/scsiglue.c",
]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parse_ko_elf(path: Path) -> dict[str, object]:
    data = path.read_bytes()
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise RuntimeError(f"not an ELF64 LE kernel module: {path}")
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    secs = [
        struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + i * e_shentsize)
        for i in range(e_shnum)
    ]
    shstr_off = secs[e_shstrndx][4]

    def _cstr(tbl: int, idx: int) -> str:
        end = data.index(b"\x00", tbl + idx)
        return data[tbl + idx : end].decode("utf-8", "replace")

    sec_map = {_cstr(shstr_off, s[0]): s for s in secs}
    modinfo: dict[str, list[str]] = {}
    if ".modinfo" in sec_map:
        s = sec_map[".modinfo"]
        for item in data[s[4] : s[4] + s[5]].split(b"\x00"):
            if b"=" in item:
                k, v = item.decode("utf-8", "replace").split("=", 1)
                modinfo.setdefault(k, []).append(v)

    undef: set[str] = set()
    if ".symtab" in sec_map and ".strtab" in sec_map:
        st = sec_map[".symtab"]
        str_off = sec_map[".strtab"][4]
        for i in range(st[5] // st[9]):
            st_name, _info, _other, st_shndx, _val, _sz = struct.unpack_from(
                "<IBBHQQ", data, st[4] + i * st[9]
            )
            if st_shndx == 0 and st_name != 0:
                undef.add(_cstr(str_off, st_name))

    exports: set[str] = set()
    if "__ksymtab_strings" in sec_map:
        s = sec_map["__ksymtab_strings"]
        exports = {
            x.decode("utf-8", "replace")
            for x in data[s[4] : s[4] + s[5]].split(b"\x00")
            if x
        }

    return {
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "vermagic": (modinfo.get("vermagic") or [""])[0],
        "aliases": modinfo.get("alias", []),
        "has_debug_info": ".debug_info" in sec_map,
        "undef": sorted(undef),
        "exports": sorted(exports),
    }


def _verify_modules(out_dir: Path) -> dict[str, object]:
    uas_path = out_dir / "uas.ko"
    us_path = out_dir / "usb-storage.ko"
    for p in (uas_path, us_path):
        if not p.is_file():
            raise RuntimeError(f"missing built kernel module: {p}")

    uas_meta = _parse_ko_elf(uas_path)
    us_meta = _parse_ko_elf(us_path)

    for label, meta in (("uas.ko", uas_meta), ("usb-storage.ko", us_meta)):
        if meta["vermagic"] != EXPECTED_VERMAGIC:
            raise RuntimeError(
                f"{label} vermagic mismatch: got {meta['vermagic']!r}, expected {EXPECTED_VERMAGIC!r}"
            )
        if meta["has_debug_info"]:
            raise RuntimeError(f"{label} still contains .debug_info (run strip --strip-debug)")
        bad = [
            s for s in meta["undef"]
            if any(s.startswith(pfx) for pfx in FORBIDDEN_UNDEF_PREFIXES)
        ]
        if bad:
            raise RuntimeError(f"{label} has forbidden undefined symbols: {bad}")

    if any("v0BDAp9210" in a for a in uas_meta["aliases"]):
        raise RuntimeError("uas.ko still contains blacklisted alias 0bda:9210")

    if not STOCK_US_KO.is_file():
        raise RuntimeError(f"missing official stock usb-storage.ko for ABI gate: {STOCK_US_KO}")
    if not STOCK_SCSI_KO.is_file():
        raise RuntimeError(f"missing official stock scsi_mod.ko for ABI gate: {STOCK_SCSI_KO}")

    stock_us = _parse_ko_elf(STOCK_US_KO)
    stock_scsi = _parse_ko_elf(STOCK_SCSI_KO)
    if set(us_meta["exports"]) != set(stock_us["exports"]):
        raise RuntimeError(
            f"usb-storage.ko exports drift vs stock: "
            f"+{sorted(set(us_meta['exports']) - set(stock_us['exports']))} "
            f"-{sorted(set(stock_us['exports']) - set(us_meta['exports']))}"
        )
    if set(us_meta["undef"]) != set(stock_us["undef"]):
        raise RuntimeError(
            f"usb-storage.ko undef symbols drift vs stock: "
            f"+{sorted(set(us_meta['undef']) - set(stock_us['undef']))} "
            f"-{sorted(set(stock_us['undef']) - set(us_meta['undef']))}"
        )
    # Verify uas.ko resolves its usb-storage / scsi_mod dependencies against stock exports
    known_mod_exports = set(us_meta["exports"]) | set(stock_scsi["exports"])
    uas_mod_deps = {s for s in uas_meta["undef"] if s.startswith(("usb_stor_", "scsi_", "scmd_"))}
    missing_mod_deps = sorted(uas_mod_deps - known_mod_exports)
    if missing_mod_deps:
        raise RuntimeError(f"uas.ko has unresolved usb-storage/scsi_mod symbols: {missing_mod_deps}")

    return {
        "uas": {
            "path": uas_path.relative_to(ROOT).as_posix(),
            "bytes": uas_meta["bytes"],
            "sha256": uas_meta["sha256"],
            "vermagic": uas_meta["vermagic"],
        },
        "usb_storage": {
            "path": us_path.relative_to(ROOT).as_posix(),
            "bytes": us_meta["bytes"],
            "sha256": us_meta["sha256"],
            "vermagic": us_meta["vermagic"],
        },
    }


def _to_wsl(p: Path) -> str:
    s = str(p.resolve())
    return f"/mnt/{s[0].lower()}/{s[3:].replace(chr(92), '/')}"


def _build_in_wsl(distro: str, out_dir: Path, cross_prefix: str, compat_lib: str) -> None:
    ksrc_wsl = _to_wsl(KSRC)
    out_wsl = _to_wsl(out_dir)
    script = f"""set -euo pipefail
export ARCH=arm64
export LD_LIBRARY_PATH="{compat_lib}${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"
export CROSS_COMPILE="{cross_prefix}"
KSRC="{ksrc_wsl}"
KOUT="/tmp/a7iv-kbuild-uas"
MODTREE="/tmp/a7iv-uas-tree"
MODSRC="$MODTREE/usb/storage"
OUT_WIN="{out_wsl}"

test ! -f "$KSRC/.target_name" || {{ echo "ERROR: .target_name must not exist"; exit 1; }}
test ! -f "$KSRC/.config.kbuild_bak" || {{ echo "ERROR: stale $KSRC/.config.kbuild_bak exists; restore it first"; exit 1; }}
rm -rf "$KOUT"
mkdir -p "$KOUT" "$OUT_WIN"

restore_ksrc() {{
  if [ -f "$KSRC/.config.kbuild_bak" ] && [ ! -f "$KSRC/.config" ]; then
    mv "$KSRC/.config.kbuild_bak" "$KSRC/.config"
  fi
}}
trap restore_ksrc EXIT

if [ -f "$KSRC/.config" ]; then
  mv "$KSRC/.config" "$KSRC/.config.kbuild_bak"
fi

make -C "$KSRC" O="$KOUT" HOSTCFLAGS="-fcommon -std=gnu11" cxd90057_fpu_set_defconfig
cp "$KOUT/.config" "$KOUT/.config.stock"
"$KSRC/scripts/config" --file "$KOUT/.config" --module CONFIG_USB_UAS
make -C "$KSRC" O="$KOUT" HOSTCFLAGS="-fcommon -std=gnu11" olddefconfig

# Gate 1: strictly CONFIG_USB_UAS=m only
DIFF_LINES=$(diff -u "$KOUT/.config.stock" "$KOUT/.config" | grep -E '^[+-][^+-]' || true)
EXP_DIFF=$'-# CONFIG_USB_UAS is not set\\n+CONFIG_USB_UAS=m'
if [ "$DIFF_LINES" != "$EXP_DIFF" ]; then
  echo "Gate 1 FAILED: unexpected .config diff:"
  echo "$DIFF_LINES"
  exit 1
fi

make -C "$KSRC" O="$KOUT" HOSTCFLAGS="-fcommon -std=gnu11" -j"$(nproc)" modules_prepare

rm -rf "$MODTREE"
mkdir -p "$MODTREE/usb"
ln -s "$KSRC/drivers/scsi" "$MODTREE/scsi"
cp -a "$KSRC/drivers/usb/storage" "$MODSRC"

python3 - "$MODSRC/unusual_uas.h" <<'PY'
import sys, re
p = sys.argv[1]
txt = open(p, 'r', encoding='utf-8').read()
pat = re.compile(
    r'/\\* Reported-by: Hongling Zeng <zenghongling@kylinos\\.cn> \\*/\\n'
    r'UNUSUAL_DEV\\(0x0bda,\\s*0x9210,.*?US_FL_IGNORE_UAS\\),\\n\\n?',
    re.S,
)
new_txt, n = pat.subn('', txt)
assert n == 1, f"Expected 1 RTL9210 entry, got {{n}}"
open(p, 'w', encoding='utf-8').write(new_txt)
PY

make -C "$KSRC" O="$KOUT" HOSTCFLAGS="-fcommon -std=gnu11" -j"$(nproc)" M="$MODSRC" modules
"${{CROSS_COMPILE}}strip" --strip-debug -o "$OUT_WIN/uas.ko" "$MODSRC/uas.ko"
"${{CROSS_COMPILE}}strip" --strip-debug -o "$OUT_WIN/usb-storage.ko" "$MODSRC/usb-storage.ko"
"""
    cmd = ["wsl", "-d", distro, "--", "bash", "-lc", script]
    res = subprocess.run(cmd, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"WSL UASP kmod build failed with exit code {res.returncode}")


def build_uasp_kmods(
    distro: str = DEFAULT_WSL_DISTRO,
    *,
    out_dir: Path = OUT_DIR,
    verify_existing: bool = False,
    cross_prefix: str = "$HOME/toolchains/gcc-6.4.0-nolibc/aarch64-linux/bin/aarch64-linux-",
    compat_lib: str = "$HOME/toolchains/compat_lib",
) -> dict[str, object]:
    if not verify_existing:
        _build_in_wsl(distro, out_dir, cross_prefix, compat_lib)

    outputs = _verify_modules(out_dir)
    inputs: dict[str, str] = {}
    self_rel = Path(__file__).resolve().relative_to(ROOT).as_posix()
    inputs[self_rel] = _sha256(Path(__file__).resolve())
    for p in INPUT_FILES:
        if p.is_file():
            inputs[p.relative_to(ROOT).as_posix()] = _sha256(p)

    manifest = {
        "schema": 2,
        "component": "uasp_kmod",
        "version": "4.9.337-scel",
        "options": {
            "vermagic": EXPECTED_VERMAGIC,
            "rtl9210_blacklist_removed": True,
            "target_dir": "/usr/kmod",
        },
        "inputs": inputs,
        "outputs": outputs,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--wsl-distro", default=DEFAULT_WSL_DISTRO)
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--verify-existing", action="store_true",
                    help="Skip WSL rebuild; verify existing build/kmod/uas/*.ko and regenerate manifest.json")
    args = ap.parse_args()
    mf = build_uasp_kmods(args.wsl_distro, out_dir=args.out_dir, verify_existing=args.verify_existing)
    print(json.dumps(mf["outputs"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
