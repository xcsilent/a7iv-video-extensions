#!/usr/bin/env python3
"""Deploy and inspect the monolithic in-process USB SSD / SD RAW recorder plugin.

Single-SSH-session workflows:
  --deploy-plugin   Upload /log/liba7iv_loader.so + /log/librawrec.so (SHA-256 verified, cleans legacy files)
  --ping / --status Check plugin alive inside appFw.so, SSD/card speed, active slot, and live P1 metadata
  --bench MB        Measure sustained in-camera storage speed
  --set-mode {0,1}  Switch RAW mode (0=Off, 1=RAW6)
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools.common.plugin_deploy import (
    PLUGIN_ARTIFACTS,
    atomic_upload_so,
    cleanup_legacy_log_plugins,
)
sys.path.insert(0, str(ROOT / "tools/memdbg"))
import memdbg_host as host

LOADER_LOCAL, LOADER_REMOTE = PLUGIN_ARTIFACTS["loader"]
PLUGIN_LOCAL, PLUGIN_REMOTE = PLUGIN_ARTIFACTS["rawrec"]
CMD_PATH = "/tmp_wbshd/raw_rec_cmd"
STATUS_PATH = "/tmp_wbshd/raw_rec_status"


def parse_kv_status(text: str) -> dict[str, str]:
    kv: dict[str, str] = {}
    for tok in text.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            kv[k] = v
    return kv


def ssh_exec_text(ssh, cmd: str, timeout: float = 20.0) -> tuple[int, str, str]:
    _, stdout, stderr = ssh.exec_command(cmd, timeout=timeout)
    out = stdout.read(65536).decode("utf-8", errors="replace")
    err = stderr.read(65536).decode("utf-8", errors="replace")
    rc = stdout.channel.recv_exit_status()
    return rc, out, err


def deploy_plugin_sftp(ssh, sftp) -> dict:
    if not LOADER_LOCAL.is_file():
        raise FileNotFoundError(
            f"Missing {LOADER_LOCAL} (run tools/firmware/plugin_loader/build_loader.py first)"
        )
    loader_info = atomic_upload_so(ssh, sftp, LOADER_LOCAL, LOADER_REMOTE)
    plugin_info = atomic_upload_so(ssh, sftp, PLUGIN_LOCAL, PLUGIN_REMOTE)
    result = dict(plugin_info)
    result["loader"] = loader_info
    moved = cleanup_legacy_log_plugins(ssh)
    if moved:
        result["legacy_cleaned"] = moved
    return result


def send_plugin_cmd(sftp, line: str) -> None:
    try:
        sftp.remove(STATUS_PATH)
    except OSError:
        pass
    tmp_cmd = CMD_PATH + ".tmp"
    with sftp.open(tmp_cmd, "wb") as f:
        f.write((line.strip() + "\n").encode("ascii"))
    try:
        sftp.remove(CMD_PATH)
    except OSError:
        pass
    sftp.rename(tmp_cmd, CMD_PATH)


def read_plugin_status(sftp) -> tuple[str, dict[str, str]]:
    try:
        with sftp.open(STATUS_PATH, "rb") as f:
            text = f.read(65536).decode("utf-8", errors="replace").strip()
    except OSError:
        text = ""
    return text, parse_kv_status(text)


def wait_for_states(sftp, terminal_states: set[str], max_wait_s: float, verbose: bool = True) -> tuple[str, dict[str, str]]:
    deadline = time.monotonic() + max_wait_s
    last_text = ""
    while time.monotonic() < deadline:
        text, kv = read_plugin_status(sftp)
        if text and text != last_text:
            last_text = text
            if verbose:
                print(f"  [camera] {text}", flush=True)
        if kv.get("state") in terminal_states:
            return text, kv
        time.sleep(0.5)
    return last_text, parse_kv_status(last_text)


def run_selftest() -> int:
    for attr in ("open_camera_ssh", "bounded_sftp_read", "remote_sha256", "CAPTURES_ROOT"):
        assert hasattr(host, attr), f"memdbg_host missing {attr}"
    kv = parse_kv_status(
        "state=DONE op=rec sraw_v=2 file=G:/M4ROOT/CLIP/C0379.SRAW gyro_ok=1 gyro_samples=22040 ring_drops=0\n"
    )
    assert kv["state"] == "DONE" and kv["sraw_v"] == "2" and kv["gyro_ok"] == "1" and kv["ring_drops"] == "0", kv
    p = build_parser()
    a = p.parse_args(["--status", "--set-mode", "1", "--dry-run"])
    assert a.ping and a.set_mode == 1 and a.dry_run
    print("SELFTEST OK")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", help="Current camera IP")
    p.add_argument("--user", default="service")
    p.add_argument("--port", type=int, default=22)
    p.add_argument("--deploy-plugin", action="store_true",
                   help="Upload /log/liba7iv_loader.so + monolithic /log/librawrec.so (takes effect on next boot)")
    p.add_argument("--ping", "--status", dest="ping", action="store_true",
                   help="Verify plugin loaded & dump live status / card speed / P1 metadata")
    p.add_argument("--bench", type=int, default=0, help="Run storage benchmark of N MiB (SSD: non-destructive O_DIRECT read; internal: card write)")
    p.add_argument("--ssd-host", choices=("on", "off", "status"), default=None,
                   help="Control USB SSD external recording mode on camera (on/off/status)")
    p.add_argument("--set-mode", type=int, choices=(0, 1), default=None,
                   help="Switch RAW mode remotely (0=Off, 1=RAW6)")
    p.add_argument("--drive", default="auto", help="Drive letter for --bench (auto, A, B, G, ...)")
    p.add_argument("--note", default="")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--selftest", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.selftest:
        return run_selftest()

    if args.dry_run:
        print(json.dumps({
            "dry_run": True,
            "host": args.host or "<CAMERA_IP>",
            "loader_local": str(LOADER_LOCAL),
            "loader_exists": LOADER_LOCAL.is_file(),
            "plugin_local": str(PLUGIN_LOCAL),
            "plugin_exists": PLUGIN_LOCAL.is_file(),
            "deploy_plugin": args.deploy_plugin,
            "ping": args.ping,
            "bench_mb": args.bench,
            "set_mode": args.set_mode,
            "drive": args.drive,
        }, indent=2))
        return 0

    if not args.host:
        raise SystemExit("--host is required (or use --dry-run / --selftest)")
    if not (args.deploy_plugin or args.ping or args.bench > 0 or args.set_mode is not None or args.ssd_host is not None):
        raise SystemExit("Specify at least one action: --deploy-plugin, --ping/--status, --ssd-host {on,off,status}, --bench MB, --set-mode {0,1}")

    out_dir = host.CAPTURES_ROOT / (
        datetime.now().strftime("%Y%m%d_%H%M%S") + "_raw_sd_" + uuid.uuid4().hex[:6]
    )
    out_dir.mkdir(parents=True, exist_ok=False)
    report: dict = {"status": "STARTED", "host": args.host, "note": args.note}

    try:
        with host.open_camera_ssh(args.host, args.port, args.user) as ssh:
            with ssh.open_sftp() as sftp:
                sftp.get_channel().settimeout(60)
                boot0 = host.bounded_sftp_read(sftp, "/proc/sys/kernel/random/boot_id", 128).decode().strip()
                report["boot_id"] = boot0

                if args.deploy_plugin:
                    report["deploy_plugin"] = deploy_plugin_sftp(ssh, sftp)
                    print(f"[deploy] Installed {PLUGIN_REMOTE} ({report['deploy_plugin']['bytes']} B, sha256={report['deploy_plugin']['sha256'][:16]}...)")
                    if "loader" in report["deploy_plugin"]:
                        li = report["deploy_plugin"]["loader"]
                        print(f"[deploy] Installed {LOADER_REMOTE} ({li['bytes']} B, sha256={li['sha256'][:16]}...)")
                    if report["deploy_plugin"].get("legacy_cleaned"):
                        print(f"[cleanup] Moved legacy files: {report['deploy_plugin']['legacy_cleaned']}")

                if args.ping or args.bench > 0 or args.set_mode is not None or args.ssd_host is not None:
                    pre_text, _ = read_plugin_status(sftp)
                    if pre_text:
                        report["pre_status"] = pre_text
                        print(f"  [camera pre] {pre_text}", flush=True)
                    send_plugin_cmd(sftp, "ping")
                    text, kv = wait_for_states(sftp, {"READY", "ERROR"}, max_wait_s=5.0, verbose=True)
                    report["ping"] = kv
                    if kv.get("state") != "READY":
                        _, diag_out, _ = ssh_exec_text(
                            ssh,
                            "ls -la /log/liba7iv_loader.so /log/librawrec.so /tmp_wbshd/raw_rec* 2>&1 || true; "
                            "grep -l librawrec /proc/[0-9]*/maps 2>/dev/null || true",
                            timeout=10.0,
                        )
                        report["diag"] = diag_out.strip()
                        raise RuntimeError(
                            "Plugin /log/librawrec.so is not active in appFw.so yet "
                            f"(diag={diag_out.strip()!r})"
                        )

                if args.ssd_host is not None:
                    send_plugin_cmd(sftp, f"ssd_host {args.ssd_host}")
                    text, kv = wait_for_states(sftp, {"OK", "ERROR"}, max_wait_s=12.0, verbose=True)
                    report["ssd_host"] = kv

                if args.set_mode is not None:
                    send_plugin_cmd(sftp, f"set_mode {args.set_mode}")
                    text, kv = wait_for_states(sftp, {"OK", "ERROR"}, max_wait_s=5.0, verbose=True)
                    report["set_mode"] = kv
                    if kv.get("state") != "OK":
                        raise RuntimeError(f"set_mode {args.set_mode} failed: {text}")

                if args.bench > 0:
                    send_plugin_cmd(sftp, f"bench {args.drive} {args.bench}")
                    text, kv = wait_for_states(sftp, {"DONE", "ERROR"}, max_wait_s=max(45.0, args.bench * 3.0), verbose=True)
                    report["bench"] = kv
                    if kv.get("state") != "DONE":
                        raise RuntimeError(f"Card bench failed: {text}")

                boot1 = host.bounded_sftp_read(sftp, "/proc/sys/kernel/random/boot_id", 128).decode().strip()
                report["boot_id_stable"] = (boot0 == boot1)
                report["status"] = "OK" if report["boot_id_stable"] else "BOOT_CHANGED"
    except Exception as exc:
        report["status"] = "FAILED"
        report["error"] = str(exc)
    except KeyboardInterrupt:
        report["status"] = "INTERRUPTED"

    (out_dir / "session.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"evidence_dir={out_dir}")
    return 0 if report["status"] == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
