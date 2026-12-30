"""Canonical repository paths and Windows/WSL conversion helpers."""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HOST_DEPS_DIR = REPO_ROOT / "build/host-deps"
OFFICIAL_FIRMWARE_DIR = REPO_ROOT / "firmware/official"
OFFICIAL_EXTRACTED_DIR = REPO_ROOT / "build/official/extracted"
PUBLIC_REPO_DIR = REPO_ROOT / "a7iv-video-extensions"
STATE_SSH_DIR = REPO_ROOT / "state/ssh"
DEFAULT_WSL_DISTRO = os.environ.get("A7M4_WSL_DISTRO", "Ubuntu-26.04")


def repo_relative(path: Path) -> str:
    resolved = Path(path).resolve()
    if resolved.is_relative_to(REPO_ROOT):
        return resolved.relative_to(REPO_ROOT).as_posix()
    return str(resolved)


def to_wsl_path(path: Path | str) -> str:
    """Convert a local Windows drive path into its /mnt/<drive>/... WSL mount path."""
    resolved = Path(path).resolve()
    drive = resolved.drive.rstrip(":").lower()
    if len(drive) != 1 or not drive.isalpha():
        raise ValueError(f"expected local Windows drive path, got: {resolved}")
    posix = resolved.as_posix()
    if len(posix) < 2 or posix[1] != ":":
        raise ValueError(f"cannot map path to WSL mount: {resolved}")
    return f"/mnt/{drive}{posix[2:]}"


def wsl_argv(*cmd: str, distro: str | None = None) -> list[str]:
    """Build a consistent WSL invocation argv pinning the configured distro."""
    target_distro = distro or os.environ.get("A7M4_WSL_DISTRO", DEFAULT_WSL_DISTRO)
    return ["wsl.exe", "-d", target_distro, "--", *cmd]
