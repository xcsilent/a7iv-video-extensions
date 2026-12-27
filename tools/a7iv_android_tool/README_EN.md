# A7IV USB Toolbox (Native Android)

[简体中文](README.md) | English | [Back to Home](../../README_EN.md)

A native Android USB-C OTG toolbox for **Sony ILCE-7M4 (official Ver. 6.02 baseline)** built with Kotlin, Jetpack Compose, Android NDK (`squashfs-tools-ng`), and a freestanding AArch64 camera-side worker. Requires no Android root and no camera Fastboot mode—communicates over Sony USB Mass Storage → Service/Senser/Jiritsu channels.

> **References & Credits**: The USB OTG transport, Senser/Jiritsu handshake, and updater verifier/signing patch workflow were built with reference to [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware) and [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test).

## Core Features

1. **Partition Backup**
   - **High-Speed Camera SD Backup (recommended)**: Sends a single RPC command so the camera-side worker copies `/dev/cnflasha1`, `nflasha2`, `nflasha15`, etc. directly to `A7IV_BACKUP/<partition>.bin` on the camera SD card with streaming `<partition>.bin.sha256` generation; `v0.2` added SD hotplug A→B→C rollover mount detection and diagnostics, and `v0.21` adds `cnflasha*` key partition backup & descriptions, `/setting` mount verification, and safety hardening.
   - **USB Streaming Backup to Phone**: Streams any partition over USB via Android SAF with SHA-256 verification.
2. **Firmware Report Version Editor (`/setting/updater/dat4`)**
   - Reads the 2-byte BCD version (`6.02` → `02 06`), auto-saves an immutable `dat4.orig` backup on the phone, and writes presets (`6.01` / `6.02` / `0.00`) or custom `X.YY` atomically (`temp → fsync → rename → readback verify`) on the mounted VFAT filesystem.
3. **Updater Verifier & Signing Public Key Patcher (`/dev/cnflasha1`)**
   - Reads the full `25,100,288`-byte `/dev/cnflasha1` (FAT12 volume `19,377,152` B) and saves an immutable `p1_orig_*.bin` backup first.
   - Supports custom RSA-2048 `.pem` public keys via system file picker, on-device NDK `liba7iv_sqfs.so` (`squashfs-tools-ng 1.3.2` + `zlib`) `initrd.img` verification & rebuild, in-place FAT12 cluster-chain replacement of `boot/initrd.img` and `p1chksum`, optional 4-point signature/version bypass, and one-click restore from `p1.bin` or `initrd.img` backups.
   - Uses diff-window chunked commits (pre-write SHA-256 check → write → readback SHA-256 check) with automatic reverse rollback on error and final full-partition SHA-256 verification.

## Build & Test (WSL Ubuntu)

```bash
# 1. Install JDK 21 / Android SDK 35 / NDK r27c / Gradle 8.11.1 / squashfs-tools-ng 1.3.2
bash tools/a7iv_android_tool/scripts/setup_wsl_env.sh

# 2. Build Debug APK (AArch64 worker + QEMU tests + dual-ABI NDK + JVM unit tests)
bash tools/a7iv_android_tool/scripts/build_apk_wsl.sh

# 3. Build signed R8-shrunk Release APK (v0.21)
bash tools/a7iv_android_tool/scripts/build_apk_wsl.sh --release
```

## Safety Notes

- Keep camera battery ≥ 50%, set USB Connection Mode to **Mass Storage**, and connect directly via a reliable USB-C cable (no unpowered hub).
- Back up `cnflasha1` and `nflasha2` to the SD card before modifying the report version or updater verifier.
- Operate only on a spare test camera.
