"""Rebuild the three camera firmware components from the official 6.02 files
and verify/copy the companion original open-source RAW6 SSD plugins."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory


PACKAGE = Path(__file__).resolve().parent
COMPONENTS = (
    Path("nflasha15/lib/appFw.so"),
    Path("nflasha15/lib/libmpr.so"),
    Path("nflasha8/CPAPP-B.BIN"),
)


def rebuild(source, destination):
    plan = json.loads((PACKAGE / (source.name + ".json")).read_text(encoding="utf-8"))
    if plan["schema"] != 1 or plan["file"] != source.name:
        raise ValueError(f"{source.name}: incompatible patch")
    image = bytearray(source.read_bytes())
    if len(image) != plan["size"] or hashlib.sha256(image).hexdigest() != plan["source_sha256"]:
        raise ValueError(f"{source}: expected official 6.02 SHA-256 {plan['source_sha256']}")
    previous_end = 0
    for patch in plan["patches"]:
        offset = int(patch["offset"], 16)
        replacement = bytes.fromhex(patch["hex"])
        end = offset + len(replacement)
        if not replacement or offset < previous_end or end > len(image):
            raise ValueError(f"{source.name}: invalid patch at {offset:#x}")
        image[offset:end] = replacement
        previous_end = end
    digest = hashlib.sha256(image).hexdigest()
    if digest != plan["target_sha256"]:
        raise ValueError(f"{source.name}: output SHA-256 mismatch")
    destination.write_bytes(image)
    return digest


def copy_raw_plugins(staged_dir):
    manifest_path = PACKAGE / "raw-rec" / "manifest.json"
    if not manifest_path.is_file():
        return {}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != 1:
        raise ValueError("raw-rec/manifest.json: incompatible schema")
    hashes = {}
    for entry in manifest["files"]:
        name = entry["name"]
        src = PACKAGE / "raw-rec" / name
        data = src.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if len(data) != entry["size"] or digest != entry["sha256"]:
            raise ValueError(f"raw-rec/{name}: SHA-256 or size mismatch")
        (staged_dir / name).write_bytes(data)
        hashes[name] = digest
    return hashes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True,
                        help="6.02 extraction root or folder containing the three original files")
    parser.add_argument("--out", type=Path, required=True, help="new output folder")
    args = parser.parse_args()
    output = args.out.resolve()
    try:
        if output.exists():
            raise ValueError(f"{output}: choose a new output folder")
        output.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=output.parent) as temp:
            staged = Path(temp) / "components"
            staged.mkdir()
            hashes = {}
            for relative in COMPONENTS:
                source = args.base / relative
                if not source.is_file():
                    source = args.base / relative.name
                hashes[relative.name] = rebuild(source, staged / relative.name)
            hashes.update(copy_raw_plugins(staged))
            staged.rename(output)
        for name, digest in hashes.items():
            print(f"{digest}  {name}")
    except (KeyError, OSError, ValueError, TypeError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
