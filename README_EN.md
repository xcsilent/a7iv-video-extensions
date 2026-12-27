# A7 IV Video Extensions

[简体中文](README.md) | English

[Core Features](#what-it-unlocks-for-your-α7-iv) · [Companion Workstation: SRAW Studio](#companion-post-production-workstation-sraw-studio) · [Recommended Flashing Tool: Android USB Toolbox](#recommended-flashing-tool-android-usb-c-otg-toolbox) · [Quick Start](#quick-start-workflow) · [Offline Rebuild & Developer Reference](#offline-rebuild-optional-ssh--developer-reference) · [FAQ](#frequently-asked-questions-faq) · [Safety Notice](#safety-notice--disclaimer)

> [!WARNING]
> **Spare test camera only—never install on a production body.** Do not use on any camera needed for paid shoots, client deliveries, live broadcasts, or mission-critical work. Flashing experimental firmware carries risks of boot loops, permanent bricking, recording interruptions, or footage loss. Read the [Safety Notice & Disclaimer](#safety-notice--disclaimer) before proceeding.

**A7 IV Video Extensions** is an open-source video extension, camera maintenance, and RAW post-production suite for the **Sony α7 IV (ILCE-7M4, based on official firmware Ver. 6.02)**, consisting of three parts:

1. **Firmware Video & RAW Extensions**: Unlocks **5.8K oversampled 4K/HD 50p (~1.22× crop)**, **uncropped full-frame 4K 50p/60p**, **3.5K 3:2 Open Gate**, **S35 4K 3:2 (50p)**, **external USB-C SSD video sRAW (SRAW v3)**, **bad-pixel mapping across all extended formats**, **native custom 3D-LUTs**, and **third-party E-mount lens protocol filter bypass**.
2. **Cross-Platform Native Desktop Workstation — [SRAW Studio](tools/sraw_studio/README_EN.md)** (Windows / macOS / Linux, Rust + `wgpu`/`egui`): Zero-copy GPU `.SRAW` (SRAW v3) playback, CinemaDNG 1.4 + Gyroflow `.gcsv` virtual mounting (`srawfs`), hybrid temporal/AI denoising, Adobe `.xmp`/`.dcp` color pipeline, lossless trimming, and one-click Live Photo export.
3. **Native Android USB-C OTG Toolbox (`v0.21`, Recommended On-Camera Tool)**: No PC USB driver setup, no phone root, and no camera Fastboot required. Connect an Android phone directly to the camera with a USB-C cable to handle **high-speed partition backups, updater verifier & signing public-key flashing/restoration, and report version editing** in one app.

> **Transparency & Compliance**: This repository **does not distribute** any prebuilt `BODYDATA.DAT` containing Sony proprietary binaries. It publishes only classified JSON patch diffs, full AP/CP main-branch source code, SRAW Studio desktop source code, Android toolbox source/prebuilt APKs, and technical documentation. Users extract their own official Ver. 6.02 firmware and rebuild/package locally offline.

---

## What It Unlocks for Your α7 IV

| Feature | Practical Shooting Upgrade | Guide / Verification |
| --- | --- | --- |
| **5.8K Oversampled 50p** | Records **4K 50p HEVC** (`5.8K>4K 1.2x`) and **1080p 50p H.264** (`5.8K>HD 1.2x`) in PAL mode from a `5760×3240` (**~`1.22×` crop**) readout—significantly sharper than 3.5K with a much wider FOV than stock S35 1.5× | [5.8K Oversampled Guide (with Live Comparison)](features/en/5k8-oversampled.md) |
| **Uncropped Full-Frame 4K 50p/60p** | Eliminates stock 4K 50p/60p's 1.5× APS-C crop to record full-frame **3840×2160 16:9 HEVC** (PAL 50p / NTSC 59.94p) | [Full-Frame 4K Guide](features/en/4k-full.md) |
| **3.5K Open Gate (3:2)** | Captures full-frame 3:2 **3456×2304 HEVC** (50p / 59.94p) with native in-camera 3:2 playback and an **APS-C S35 Shooting** menu/custom-key toggle (`0x0823`, exact `1.50×` `4672×3114` S35 3:2, HUD `3.5K S35`) | [Open Gate Shooting & Playback](features/en/open-gate.md) |
| **S35 4K 3:2 (50p)** | Records **3840×2560 3:2 HEVC 50p** oversampled from a `5024×3350` (**~`1.395×` crop**) readout (~`16.57 ms` theoretical readout) in PAL mode, with native 3:2 playback, 3:2 proxies, and EVF 3:2 Focus Map / tracking frame | [S35 4K 3:2 Guide](features/en/s35-4k-32.md) |
| **External USB-C SSD Video sRAW** | Streams 12-bit compressed Bayer (`RDC6`) directly over USB-C to an exFAT SSD in the open **SRAW v3 (`.SRAW`)** container with frame-aligned `.WAV`, per-frame gyro, and per-frame EXIF, paired with **SRAW Studio** | [Video sRAW Guide](features/en/sraw-video.md) · [SRAW Studio](tools/sraw_studio/README_EN.md) |
| **Full-Frame 3.5K Oversampled HD** | Full-frame 3.5K oversampled **1920×1080 H.264** (50p / 59.94p) combining full-frame FOV with lightweight high-frame-rate delivery | [HD Output Guide](features/en/3k5-hd.md) |
| **Bad-Pixel Mapping Across All Extended Formats** | Covers all 5 extended formats (including 5.8K `0x0882` 1:1 crop and `0x5002` 2×2 phase-preserving projection), automatically mapping per-body factory & user defect tables to eliminate fixed dark-frame hot pixels | [Dark-Frame Tests & Mapping](features/en/bad-pixels.md) |
| **Native Custom 3D-LUTs** | Imports `.cube` files (`User1–User16`) alongside built-in `s709 / 709(800%)`, supporting Log monitoring split, MP4 embedded LUTs, playback embedded LUT aligned with stock Display LUT switch, PPLUT baked output, custom-key toggles, and Base ISO 800 alignment | [Custom LUT Guide](features/en/custom-lut.md) |
| **Third-Party E-Mount Lens Protocol Bypass** | Removes CP protocol reply rewriting and command bitmap filtering for third-party E-mount lenses (`model_id >= 0xC000`) by default | [Offline Regression Test](src/cp/tests/test_cp_lens_unfiltered.py) |

> **For Developers**: For AP/CP cross-core protocols, Zero-UXC menu injection, 5.8K / S35 3:2 / `0x5002` SplitEE pipelines, the 6-stage 3:2 Open Gate chain, SRAW v3 binary format & USB-C SSD capture architecture, hardware 17³ VFX MLUTs, and Unicorn/QEMU offline emulation tests, see the **[Core Technical Architecture & Pipeline Guides (docs/technical/)](docs/technical/en/README.md)** (12 guides with Mermaid diagrams) or browse the **[Main-Branch Source Code (src/)](src/README_EN.md)**.

### Theoretical Sensor Readout Times

The table below compares theoretical sensor readout times derived from full active frontend row counts and line periods (`ms` = milliseconds, `µs` = microseconds; not independently calibrated on hardware). At high frame rates, stock S35 4K is ~**12.99 ms**, this project's FF 4K / 3.5K OG / 3.5K HD are ~**11.55 ms**, and **5.8K oversampled 50p (1.22×)** is ~**18.90 ms**:

| Recording Mode | Theoretical Readout (ms) | Frame Rate (p) | Output Size | Active Sensor Geometry | Mode ID | Line Period (µs) | With Border Rows (ms) | Frame Period (ms) |
| --- | ---: | ---: | --- | --- | --- | ---: | ---: | ---: |
| Stock FF 4K | **26.73 ms** | 29.97 | 3840×2160 | 7008×3942 | `0x0880` | 6.782 µs | 27.26 ms | 33.37 ms |
| Stock S35 4K | **12.99 ms** | 59.94 | 3840×2160 | 4672×2628 | `0x0821` | 4.945 µs | 13.38 ms | 16.68 ms |
| Stock FF 1080 | **8.91 ms** | 59.94 | 1920×1080 | 2334×1314 | `0x0B20` | 6.782 µs | 9.24 ms | 16.68 ms |
| Stock 1080 HFR | **6.52 ms** | 119.88 | 1920×1080 | 2334×1314 | `0x0AE0` | 4.965 µs | 6.76 ms | 8.34 ms |
| **Extended 5.8K>4K 1.2x** | **18.90 ms** | 50.00 | 3840×2160 | 5760×3240 | `0x0882` | 5.833 µs | 19.36 ms | 20.00 ms |
| **Extended 5.8K>HD 1.2x** | **18.90 ms** | 50.00 | 1920×1080 | 5760×3240 | `0x0882` | 5.833 µs | 19.36 ms | 20.00 ms |
| **Extended S35 4K 3:2** | **16.57 ms** | 50.00 | 3840×2560 | 5024×3350 | `0x0822` | 4.945 µs | — | 20.00 ms |
| **Extended 3.5K S35 3:2** | **15.40 ms** | 59.94 | 3456×2304 | 4672×3114 | `0x0823` | 4.945 µs | — | 16.68 ms |
| **Extended 4K Full** | **11.55 ms** | 59.94 | 3840×2160 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |
| **Extended 3.5K OG** | **11.55 ms** | 59.94 | 3456×2304 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |
| **Extended 3.5K HD** | **11.55 ms** | 59.94 | 1920×1080 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |

**Reference: Open-Source Open Gate ([ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test/tree/2f2a02190808797a01b31a27d5eb17cfea3d4820))**

| Recording Mode | Theoretical Readout (ms) | Frame Rate (p) | Output Size | Active Sensor Geometry | Mode ID | Line Period (µs) | With Border Rows (ms) | Frame Period (ms) |
| --- | ---: | ---: | --- | --- | --- | ---: | ---: | ---: |
| 4K / 5.7K OG | **31.76 ms** | 23.976 | 3840×2560 / 5760×3840 | 7008×4672 | `0x08C0` | 6.797 µs | 32.37 ms | 41.71 ms |
| 4K / 5.7K OG | **31.67 ms** | 25.00 | 3840×2560 / 5760×3840 | 7008×4672 | `0x0880` | 6.780 µs | 32.28 ms | 40.00 ms |

> All values above are modeled from firmware SGC timing tables assuming the corresponding standard's SGC table is active at runtime; no independent physical calibration has been performed.

---

## Companion Post-Production Workstation: SRAW Studio

<img src="assets/sraw-studio-icon.png" alt="SRAW Studio Icon" width="72" align="right" />

Paired with on-camera **USB-C SSD Video sRAW (SRAW v3)** recording, this repository includes the cross-platform native desktop workstation **[SRAW Studio (`v0.11`, `tools/sraw_studio/`, Rust + `wgpu` + `egui`)](tools/sraw_studio/README_EN.md)**, completing the workflow from direct camera capture to NLE editing, gyro stabilization, and Live Photo sharing ([see full UI walkthrough & guide](tools/sraw_studio/README_EN.md#ui-walkthrough)):

![SRAW Studio v0.1 live interface: 3504×2336 50p RDC6 playback, DirectML GPU AI denoise A/B split compare, per-frame EXIF HUD, WinFsp CinemaDNG mount, and GPU waveform scope](assets/sraw-studio-ui-demo.jpg)

```mermaid
flowchart LR
    CAM["α7 IV Direct to USB-C SSD<br/>/A7IV_RAW/*.SRAW + .WAV"] --> STUDIO["SRAW Studio<br/>Zero-Copy GPU Playback / Grading / Denoise"]
    STUDIO --> VFS["srawfs Virtual Mount<br/>CinemaDNG 1.4 + WAV + Gyroflow .gcsv"]
    STUDIO --> TRIM["Lossless Trim & One-Click Live Photo<br/>Apple Live Photo / Android Motion Photo"]
    VFS --> NLE["DaVinci Resolve / Premiere / Lightroom / Gyroflow"]
```

- **Six Core Capabilities**:
  1. **Zero-Copy GPU Playback & Scopes**: Natively decodes `RDC6` (128-byte block-compressed 12-bit Bayer) and `RAW16` with real-time GPU scopes (Waveform / RGB Parade / Vectorscope / Histogram), focus peaking, false color, zebras, zero-lag `B` split-screen A/B compare, and `H` per-frame EXIF HUD.
  2. **CinemaDNG + Gyroflow Virtual Mount (`srawfs`)**: Auto-detects WinFsp (Windows), FUSE-T / macFUSE (macOS), or libfuse2 (Linux) to mount `.SRAW` folders directly as standard **CinemaDNG 1.4 sequences + `.WAV` + Gyroflow `.gcsv`**—zero transcoding needed for DaVinci Resolve, Premiere Pro, Lightroom, and Gyroflow.
  3. **Mutually Exclusive 3-Way Color Pipeline**: Cleanly separates `Built-in 709` | `External .cube 3D LUT` | `Pure-Rust Adobe .xmp/.dcp`, baking to a `33³ RGBA16F` GPU 3D LUT in milliseconds without double-applied curves.
  4. **Hybrid Temporal + AI Denoising**: Real-time GPU 3/5-frame motion-adaptive temporal denoising (lazy VRAM allocation, freed immediately when off) plus optional local ONNX SCUNet AI denoising (DirectML / CoreML / CPU fallback) for stills, async batch export, and Live Photos.
  5. **iOS-Style Lossless Head/Tail Trimming**: Zero-reencode `.SRAW` trimming with synchronized `.WAV` / BWF timecode, gyro counters, and `.sraw.json` sidecar (tail-only trims truncate in place with zero extra disk space).
  6. **One-Click Live Photo Export**: Exports **Apple Live Photo** (`.JPG` + `.MOV`) and **Android Motion Photo** (`GCamera:MotionPhoto`) with a sliding cover-frame window and optional cover-only or all-frame AI denoising.
- **Source Code & Open Format Standard**:
  - Full desktop source & build guide: **[tools/sraw_studio/README_EN.md](tools/sraw_studio/README_EN.md)** (`cargo build --release` builds both `sraw_studio` and `srawfs`)
  - Open container specification: **[SRAW v3 Binary Format Spec](tools/sraw_studio/docs/SRAW_V3_SPEC.md)** · **[Architecture Doc](tools/sraw_studio/docs/ARCHITECTURE.md)**

---

## Recommended Flashing Tool: Android USB-C OTG Toolbox

Instead of configuring PC USB drivers or repeatedly entering Fastboot, this repository's native Android app **[A7IV USB Toolbox (`v0.21`)](tools/a7iv_android_tool/README_EN.md)** is the **recommended on-camera flashing and maintenance tool**—no phone root and no camera Fastboot required. A single reliable USB-C to USB-C cable handles all on-camera preparation:

- **How to Get It**:
  - **Direct Install (Recommended)**: Download the prebuilt test APK from **[GitHub Releases](https://github.com/xcsilent/a7iv-video-extensions/releases)**.
  - **Build from Source (Developers)**: Full source code (Kotlin + Jetpack Compose + NDK `squashfs-tools-ng` + zero-dependency AArch64 camera worker) and one-command WSL build script are in **[tools/a7iv_android_tool/](tools/a7iv_android_tool/README_EN.md)**.
- **Three Core Capabilities**:
  1. **High-Speed Partition Backup (Direct-to-SD Recommended)**: The on-camera worker dumps `/dev/cnflasha1`, `nflasha2`, `nflasha15`, etc. directly to the camera's SD card under `A7IV_BACKUP/` with `.sha256` verification files (`v0.2` adds rolling A→B→C hot-plug SD mount detection and diagnostics); USB streaming to phone storage is also supported.
  2. **Updater Verifier & Signing Public-Key Flash / Restore (`/dev/cnflasha1`)**: Automatically preserves an immutable original backup `p1_orig_*.bin`, imports custom **RSA-2048 `.pem` public keys** (rebuilding `boot/initrd.img` natively via NDK on the phone) or enables **no-signature + cross-version 4-point bypass**, and supports one-tap restore. Writes use diff-window chunked commits with read-back verification and automatic reverse rollback on failure.
  3. **Atomic Firmware Version Editor (`/setting/updater/dat4`)**: Quickly switches report version to `6.01`, `6.02`, `0.00`, or custom `X.YY` while preserving `dat4.orig` on first write (takes effect after reboot), making custom upgrades or returning to official Ver. 6.02 effortless.
- **Connection & Usage Tips**:
  1. Ensure camera battery is **≥ 50%**, set camera USB Connection Mode to **Mass Storage**, and connect directly to the phone with a reliable USB-C cable (no unpowered hubs).
  2. When tapping **Connect Camera**, the app first switches the camera from MSC to service mode, triggering a **second USB permission prompt** on Android—approve it and tap **Connect Camera** once more to finish the handshake.
  3. Before modifying the verifier or report version, **always back up `cnflasha1` and `nflasha2` on the Partition Backup tab** and keep an offline copy.

> **References & Credits**: The USB OTG transport, Senser/Jiritsu handshake, and updater verifier/signing patch logic were built with reference to [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware) and [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test).

---

## Quick Start Workflow

Deployment splits cleanly into **on-camera preparation (recommended via Android USB Toolbox)** and **offline PC packaging (recommended with an AI Agent following [AGENTS_EN.md](AGENTS_EN.md))** across four steps:

1. **Step 1 | Back Up Your Camera First**
   - **Recommended (No Disassembly / No Special Hardware)**: Use the **Android USB-C OTG Toolbox** to dump `cnflasha1`, `nflasha2`, and other critical partitions to the camera's SD card and keep an offline copy (if you do not own Multi recovery hardware, make sure you understand and accept the recovery boundaries first).
   - **Full Hardware-Level Recovery Backup (Strongly Recommended if Available)**: If you have a Multi flashing cable + RP2040-Zero boot bridge, follow the [pinned Erlla commit](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) to back up full eMMC, `boot0`/`boot1`, and physical CP NOR with dual-copy SHA-256 verification.
2. **Step 2 | Offline Component Rebuild & Full `BODYDATA.DAT` Packaging on PC**
   - Download official Sony Ver. 6.02, run the zero-dependency `python patch/apply.py` on your PC to rebuild `appFw.so`, `libmpr.so`, and `CPAPP-B.BIN`, and verify every SHA-256 (developers can also cross-compile from `src/`).
   - Use an AI Agent following [AGENTS_EN.md](AGENTS_EN.md) and the pinned Erlla docs to package a full stock-6.02-based update: choose the header version (standard **`6.03`** or official-return **`6.01`**), create and verify the mandatory **`data/lut -> /cert/lut`** symlink inside `dev/nflasha15` (never touch `dev/nflasha12`), decide whether to opt into optional SSH, and sign locally with your chosen **private (recommended) or public RSA-2048 certificate**.
3. **Step 3 | Flash Verifier Public Key / Adjust Version via Android USB Toolbox**
   - Connect your phone to the camera via USB-C and use the **Android USB-C OTG Toolbox** to flash the paired RSA-2048 `.pem` public key from Step 2 (or enable bypass as needed) and set the camera report version below your package version (e.g., `6.01`), then reboot the camera. (Alternatively, complete this on PC via the pinned Erlla docs.)
4. **Step 4 | One-Step SD Update & Cold-Boot Acceptance**
   - Copy the verified `BODYDATA.DAT` to the root of a spare SD card in Slot 1 and run `Setup → Setup Option → Version → Software Update`.
   - Once finished, **power off normally → disconnect all external power & USB → remove and reinsert the battery for a cold boot**, then test 5.8K/4K/Open Gate recording, in-camera playback, and custom 3D-LUTs on a spare card.

### One-Click Prompt for AI Agents (Recommended for PC Build & Verification)

Open this repository in **Codex, WorkBuddy, or Antigravity** and send the prompt below. The agent will follow [AGENTS_EN.md](AGENTS_EN.md) step by step and **always list the exact scope for your approval before any write**:

> Please read `README_EN.md`, `AGENTS_EN.md`, `CHANGELOG_EN.md` (along with `tools/a7iv_android_tool/README_EN.md` and the pinned Erlla docs) in full, and guide me step by step in the following order. **Always list the exact scope and wait for my confirmation before any write**:
>
> 1. **Risk & Path Confirmation**: Disclose the risks and confirm this is a spare test camera. Ask whether I will handle on-camera preparation via the **Android USB-C OTG Toolbox (recommended)**, **Multi recovery hardware**, or the **PC-only Erlla workflow** (if I lack Multi hardware, explain the recovery risks and get my explicit consent first).
> 2. **Backup & Input Verification**: Once I confirm my on-camera partition backup and hash checks are complete, help me extract official Ver. 6.02 inputs, run `python patch/apply.py` to rebuild the three core components, and verify every SHA-256.
> 3. **Options & Local Full Packaging**: Let me choose the header version (**standard `6.03`** or **official-return `6.01`**) and **private (recommended) vs. public RSA-2048 signing certificate**, and proactively ask whether to include **optional SSH** via `tools/build_optional_ssh.py` (off by default). When packaging the full `BODYDATA.DAT`, create and verify the mandatory `data/lut -> /cert/lut` symlink in `dev/nflasha15` (never modify `dev/nflasha12`), output the offline decode, signature, and hash report, and hand me the paired `.pem` public-key file path (ready to import into the Android toolbox).
> 4. **On-Camera Prep & Cold-Boot Acceptance**: Guide me through flashing the verifier public key and adjusting the report version on camera, installing `BODYDATA.DAT` in one step via SD card, and performing a full battery-pull cold boot and acceptance test.

---

## Offline Rebuild, Optional SSH & Developer Reference

### Standalone Offline Component Rebuild on PC (No Camera Needed)

Anyone can reproduce all three core components using only Python 3 (zero third-party dependencies) and official **Ver. 6.02** binaries:

1. Download ILCE-7M4 **Ver. 6.02** `BODYDATA.DAT` (`757,480,856` bytes) from the [Sony Official Support Page](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505).
2. Follow the [pinned Erlla 6.02 extraction guide](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/methods/03-fl2-fl3/README.md) to extract `appFw.so` and `CPAPP-B.BIN`, and extract `lib/libmpr.so` read-only from `0700_part_image/dev/nflasha15` (using 7-Zip, Linux `debugfs`, or Python `dissect.extfs`).
3. Place all three files in `official-6.02/` and run from the repository root (`--out` must be a new directory):

```sh
python patch/apply.py --base "official-6.02" --out "xavc-patched-components"
```

The script verifies all input and output SHA-256 digests automatically (developers can also cross-compile from source following [src/README_EN.md](src/README_EN.md)).

<details>
<summary><b>Expand: Official 6.02 Input & Target Output SHA-256 Checksums</b></summary>

**Official Ver. 6.02 Inputs**

| Official 6.02 Path | Input SHA-256 |
| --- | --- |
| `nflasha15/lib/appFw.so` | `1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2` |
| `nflasha15/lib/libmpr.so` | `1a7a8007828810f948eb4fb95b9a269176355553a69977f6d8f2ae59516f5532` |
| `nflasha8/CPAPP-B.BIN` | `7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b` |

**Target Rebuilt Outputs (Current Mainline 6-Profile + RAW6 Bridge Full Build)**

| Patch Manifest | Output Component | Output SHA-256 | Entries |
| --- | --- | --- | ---: |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `0de401914d89f772c695b72c7d43a0d93c819050fbd19dfaa067018e4f8034b3` | `963` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `27de47c38d7c8b89cbf54168c25a568b3985d2542c01d9ac424b0e770dc7abe7` | `179` |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `9a1a0e03906a6a3fe473959603146118177f0b9d0d18ee11c04a80ce959645db` | `1244` |

**Companion On-Camera Video sRAW Plugin (100% Original Open-Source, Built into [patch/raw-rec/](patch/raw-rec/), Auto-Verified & Output by `python patch/apply.py`; Bundle Alongside `appFw.so` in `dev/nflasha15/lib/`)**

| Component (Also Buildable from Source via `src/raw_rec/build_raw_rec.py`) | Size | SHA-256 |
| --- | ---: | --- |
| [patch/raw-rec/librawrec.so](patch/raw-rec/librawrec.so) (Thin Resident Shell) | `71,472` B | `8ca8372b1b018123f9984a3a0d829f5c0f12435e3e42b9a6fc91f0fced49be50` |
| [patch/raw-rec/librawrec_core.so](patch/raw-rec/librawrec_core.so) (`RAW6` + exFAT Core) | `146,664` B | `0bf9aa952f7e0ffc194b30fb7d03739fa1a06d037da52da8ff7d9fc4b732804d` |

</details>

<details>
<summary><b>Expand: Auditing Classified JSON Patch Categories (0 Unclassified Entries)</b></summary>

Each entry in the three JSON manifests records a contiguous byte replacement (`offset` = hex file offset, `hex` = replacement bytes, `feature` = category). Feature guides list virtual addresses (**VA**): convert `CPAPP-B.BIN` via `file_offset = VA - 0x108000`, and `appFw.so` / `libmpr.so` via their respective ELF `PT_LOAD` segments.

- `hs58k`: 5.8K oversampled (`0x0882`, `5760×3240` → 4K/HD 50p) independent catalog attachment, full-screen phase-detect AF & off-center coordinate mapping (`0x91238A`), native 4K Focus Map margins, and long-recording link guard.
- `recording-profiles`: 6 extended format menu entries (including S35 4K 3:2 `0x0822`), frame rate / quality configs, photo / Direct-Rec isolation, AP→CP token signaling, and CP pipeline mode selection.
- `raw-recorder`: External USB-C SSD video sRAW plugin bridge (`RawPluginBridge` @ `0x8F60F00`), boot loader fallback (`/log/librawrec.so` → `/usr/lib/librawrec.so`), Setup > USB 4-row menu, and `RAW Rec` interlocks.
- `open-gate`: 3.5K OG 3:2 geometry, MP4/XML container metadata, in-camera playback, full-height Focus Map, EVF aspect ratio, and touch-tracking bounds.
- `bad-pixels`: SplitEE left/right static bad-pixel mapping and calibration cache invalidation for both `0x5002` (2×2 phase-preserving) and `0x0882` 5.8K (1:1 crop).
- `lut`: Native custom 3D-LUT menus, HAITA, custom-key "Display LUT / Select LUT" unlock, stock `/usr/data/lut` & shared `AAA` layer ID preservation (via `nflasha15` symlink to `/cert/lut`), S-Log3 Base ISO 800 alignment, CP hardware driver, 124 B grid config, and tail-frame drain guard.
- `lens-af`: 4-byte bypass of third-party E-mount lens model filtering (`cp_Mount_IsModelIdFiltered` @ `0x997618`), removing 12 protocol reply rewrites and command bitmap filters.
- `shared-runtime`: Extended code/data sections, CP boot relocation loader, and shared runtime framework.

</details>

<details>
<summary><b>Expand: Optional SSH Patch & One-Command Signing/Version Script (Spare Test Body Only)</b></summary>

Default builds are **SSH-free**. On a spare test body, you can optionally reuse stock Ver. 6.02's built-in `/usr/sbin/sshd` via [patch/optional-ssh/](patch/optional-ssh/) and [tools/ssh_boot_hook.S](tools/ssh_boot_hook.S) (patching `bin/bootin.elf` and `lib/libnss_ssh.so.2` with zero hardcoded credentials):

| Optional SSH Manifest | Official 6.02 Path | Target Output SHA-256 | Entries |
| --- | --- | --- | ---: |
| [patch/optional-ssh/bootin.elf.json](patch/optional-ssh/bootin.elf.json) | `nflasha15/bin/bootin.elf` | `68a6a1c4555a50b3878ca5be85c7ddc02569fa3556ae271d15771ad177ddba0e` | `43` |
| [patch/optional-ssh/libnss_ssh.so.2.json](patch/optional-ssh/libnss_ssh.so.2.json) | `nflasha15/lib/libnss_ssh.so.2` | `0a6c8be0e1e01298a2ce174e828e70022a5d437b2c0276ed15301c3ce64d68c2` | `11` |

```sh
# 1. Generate patched binaries, SHA-256 password hash, and unique ECDSA host keys locally (interactive password, never stored in plaintext)
python tools/build_optional_ssh.py prepare --base "official-6.02" --out "xavc-optional-ssh"

# 2. Inject into local dev/nflasha15 image with automatic e2fsck -fn and 5-file SHA-256 readback check
python tools/build_optional_ssh.py inject --nflasha15 "<path/to/nflasha15>" --ssh-dir "xavc-optional-ssh"
```

With SSH enabled and networked, run [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) to **update the signing public key (`/dev/nflasha1`) and report version (`/setting/updater/dat4`) in one command** (see [AGENTS_EN.md Section 5](AGENTS_EN.md#5-optional-one-command-signing-key--version-maintenance-over-ssh)):

```sh
# Read-only inspection
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service inspect

# Dry-run and apply (auto-backup + SquashFS round-trip + SFTP readback verification)
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service apply --version 6.01 --public-key <YOUR_PUBLIC_PEM> --dry-run
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service apply --version 6.01 --public-key <YOUR_PUBLIC_PEM>
```

</details>

<details>
<summary><b>Expand: Repository Directory Layout</b></summary>

```text
a7iv-video-extensions/
├── README.md / README_EN.md       # Project home, Android flashing tool & quick start
├── AGENTS.md / AGENTS_EN.md       # AI Agent build & safe deployment runbook
├── CHANGELOG.md / CHANGELOG_EN.md # Release history, hashes & validation status
├── assets/                        # Comparison images & static assets
├── features/                      # Feature usage guides & patch details (with en/ translations)
├── docs/technical/                # Developer architecture & pipeline guides (with en/ translations)
├── src/                           # Main-branch source code (AP/CP incl. 5.8K, build scripts, offline tests)
├── tools/                         # SRAW Studio workstation (sraw_studio/), Android USB-C Toolbox (a7iv_android_tool/), optional SSH & maintenance scripts
└── patch/                         # Zero-dependency apply.py, classified mainline JSON diffs & optional-ssh/ patches
```

</details>

---

## Frequently Asked Questions (FAQ)

- **What do the Android USB-C Toolbox and PC each handle? What if I don't have an Android phone?**
  Your **PC** rebuilds the three patched components from official Ver. 6.02 and packages `BODYDATA.DAT`. The **Android USB-C OTG Toolbox** is the recommended on-camera tool for partition backups, verifier/public-key flashing, and report version editing over a USB-C cable (no root or Fastboot). Without an Android phone, you can complete all on-camera steps on PC using the pinned Erlla docs.
- **Why isn't a prebuilt `BODYDATA.DAT` provided for download?**
  For transparency and legal compliance, this repository hosts only classified patch diffs (`patch/*.json`), open-source code (`src/`), and tooling. Use [AGENTS_EN.md](AGENTS_EN.md) with your own official Ver. 6.02 firmware to reproduce everything locally offline.
- **Where is the "Extended Format" menu? How do I enable 5.8K or return to stock modes?**
  Set the mode dial to **Movie**, then look under `Image Quality → Extended Format`, tap the File Format tile on the **Main1** screen, or open File Format via the **Fn menu / Custom Key** (Screen 212). **`5.8K>4K 1.2x` / `5.8K>HD 1.2x`** require switching the camera to **PAL (50p)**. Selecting any stock File Format exits Extended Format; switching to Photo, Direct Rec, or S&Q automatically isolates and disables it, restoring when you return to Movie mode.
- **Where do custom `.cube` files go on the SD card? Do they persist across card swaps and battery pulls?**
  Place standard 17³ or 33³ `.cube` files in `/PRIVATE/SONY/PRO/LUT/` on your SD card and import them via `Manage User LUTs` into `User1–User16` (automatically converted to internal 17³ hardware tables). Imported LUTs persist on `/cert/lut` via the `/usr/data/lut -> /cert/lut` symlink in `dev/nflasha15` (make sure your local package creates and verifies this symlink per [AGENTS_EN.md](AGENTS_EN.md)).
- **How do I install future custom updates or revert to official Sony Ver. 6.02?**
  - **Recommended (Android USB Toolbox)**: Connect via USB-C, change the report version to `6.01` in one tap (and optionally restore the original `cnflasha1` verifier to return to stock), reboot, and install the new package or official 6.02 via SD card.
  - **SSH-Free Clean Build**: Package with header version **`6.01`** and stock verifier, allowing direct installation of unmodified official Ver. 6.02 later via the camera menu.
  - **With Optional SSH Enabled**: Run [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) over the network to update the version and signing public key in one command.
- **Do NLEs open 3.5K Open Gate (`3456×2304`) footage natively?**
  Yes. Clips are standard 10-bit HEVC (H.265) MP4s accompanied by stock `M01.XML` sidecars with `<VideoLayout>` updated to `3456×2304 3:2`, recognized directly by DaVinci Resolve, Premiere Pro, and Final Cut Pro.
- **How does S35 4K 3:2 (`3840×2560`) differ from 3.5K Open Gate?**
  `3.5K Open Gate` uses the full-frame 3:2 sensor area (`3504×2336` → `3456×2304`, ~`11.55 ms` theoretical readout), and now supports toggling **APS-C S35 Shooting** to switch to exact `1.50×` S35 3:2 (`0x0823`, `4672×3114` → `3456×2304`, ~`15.40 ms`). **S35 4K 3:2** (`0x0822`) reads `5024×3350` (`1.395×` crop) to oversample `3840×2560` PAL 50p (~`16.57 ms`)—not full-frame Open Gate—delivering true 4K horizontal resolution with 3:2 framing headroom.
- **How do I edit `.SRAW` clips in DaVinci Resolve or Premiere without transcoding to double storage?**
  Use **[SRAW Studio](tools/sraw_studio/README_EN.md)** (with built-in `srawfs`) to mount your `.SRAW` folder as a virtual drive exposing standard **CinemaDNG 1.4 sequences + `.WAV` audio + Gyroflow `.gcsv`**, ready to drag directly into DaVinci Resolve, Premiere Pro, Lightroom, or Gyroflow—or grade, losslessly trim, AI-denoise, and export directly inside SRAW Studio.

---

## Safety Notice & Disclaimer

1. **No Production Cameras**: This is a non-profit independent research project provided as-is. Flashing third-party firmware can cause boot loops, permanent bricking, calibration loss, recording failures, or corrupted footage; even with backups, recovery is not guaranteed. To the fullest extent permitted by law, you assume all risks of hardware damage, repair costs, data loss, and downtime.
2. **Verify Recovery Capability First**: Operate only on your own spare test camera (or with explicit owner consent). Per-body calibration data is unique—never flash another camera's backup. Full-package updates touch multiple partitions plus CP NOR / eMMC; **always use a fully charged genuine Sony battery**. If progress stalls or errors appear, preserve screen messages and logs rather than repeatedly force-flashing or pulling the battery/card. [Sony Official Ver. 6.02 Update Notes](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505)
3. **No Paid Flashing Authorization**: A7 IV Video Extensions is an independent community research project; Sony, α, and XAVC are used solely to identify compatibility. This project **does not authorize, endorse, or warrant any paid flashing services, remote recovery services, or third-party warranties**—verify identities carefully before paying or handing over hardware.

---

## Acknowledgments

Thanks to the authors and contributors whose public research made this project possible:

| Project | Contribution / Reference |
| --- | --- |
| [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) | Firmware unpacking, FAT handling, full/custom update packaging, verifier patching, official 6.02 checksum references, and on-camera USB menu code reference. [Upstream License](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/LICENSE) |
| [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test/tree/2f2a02190808797a01b31a27d5eb17cfea3d4820) | α7 IV 23.98p / 25p Open Gate research, non-standard aspect buffer/muxing reference, and theoretical readout time reference data. [Upstream License](https://github.com/ArcaneLantern/a7iv-open-gate-test/blob/2f2a02190808797a01b31a27d5eb17cfea3d4820/LICENSE) |
| [YuuLuo/a7c2-camera-tools](https://github.com/YuuLuo/a7c2-camera-tools) | Fastboot-free installation research and design ideas. |
| [DavidBuchanan314/ILCE-7M4-RE](https://github.com/DavidBuchanan314/ILCE-7M4-RE) | Serial boot, RP2040 bridge, Fastboot payload, and eMMC access. |
| [DavidBuchanan314/fwtool.py](https://github.com/DavidBuchanan314/fwtool.py) & [ma1co/fwtool.py](https://github.com/ma1co/fwtool.py) | Firmware container format and unpacking tools. |
| [ma1co/Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE) | Sony camera protocol and firmware research. |
| [q19032/Sony-firmware-unpacker](https://github.com/q19032/Sony-firmware-unpacker) | Firmware decryption and key derivation research. |
| [DavidBuchanan314/Sony-ILCE-7M4-Linux](https://github.com/DavidBuchanan314/Sony-ILCE-7M4-Linux) | Platform Linux reference source. |
| [Sony ILCE-7M4 Open Source & Linux Kernel Contributors](https://oss.sony.net/Products/Linux/DI/ILCE-7M4_Ver600.html) | Sony's published ILCE-7M4 Ver.6.00 kernel source (IPC, DMA, and memory-map reference). |

---

## License

The source code, rebuild script, JSON patch manifests, and documentation in this repository are licensed under the **[Apache License 2.0](LICENSE)**. This license does not grant permission to use project or contributor names for endorsement, and does not cover original Sony firmware binaries (which remain the property of their respective copyright holders).

---

## Support & Sponsor / Buy Me a Coffee

All reverse-engineering notes, JSON patch manifests, source code, Android USB toolbox, and build documentation in this repository are **completely free and open-source**. If **A7 IV Video Extensions** (Full-Frame 4K60, 5.8K oversampling, 3.5K Open Gate, native custom 3D-LUTs, Android USB toolbox, etc.) has been helpful to your workflow or research, feel free to buy the author a coffee to support ongoing firmware analysis, hardware testing, and maintenance.

> Sponsorship is entirely voluntary, does not gate any open-source feature, and does not constitute paid flashing, remote recovery, or commercial warranty services. Thank you for your support!

<table>
  <tr>
    <td align="center">
      <img src="assets/sponsor-wechat.jpg" alt="WeChat Pay QR Code" width="220" /><br />
      <b>WeChat Pay（微信支付）</b>
    </td>
    <td align="center">
      <img src="assets/sponsor-alipay.jpg" alt="Alipay QR Code" width="220" /><br />
      <b>Alipay（支付宝）</b>
    </td>
  </tr>
</table>
