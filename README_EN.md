# A7 IV Video Extensions

[简体中文](README.md) | English

[Online Look & Model Lab](#online-look--model-library-a7-iv-color--af-lab) · [Features & Mode Picker](#unlocked-features--mode-selection) · [Quick Start](#quick-start-four-step-workflow) · [Android USB Toolbox](#flashing--maintenance-android-usb-c-otg-toolbox) · [SRAW Studio](#companion-post-production-workstation-sraw-studio) · [Offline Rebuild & Dev Reference](#offline-rebuild-optional-ssh--developer-reference) · [FAQ](#frequently-asked-questions-faq) · [Safety Notice](#safety-notice--disclaimer)

> [!WARNING]
> **Spare test camera only—never install on a production body.** Flashing experimental firmware carries risks of boot loops, permanent bricking, recording interruptions, or footage loss. Read the [Safety Notice & Disclaimer](#safety-notice--disclaimer) before proceeding.
> **Recovery Boundary**: Without a Multi flashing cable + RP2040-Zero boot bridge, software-only partition backups do **not** provide hardware-level unbrick capability.
> **Transparency & Compliance**: This repository **does not distribute** any prebuilt `BODYDATA.DAT` containing Sony proprietary binaries. It publishes only classified JSON patch diffs, open-source code, companion tools, and documentation—extract your own official Ver. 6.02 firmware to rebuild locally offline.

**A7 IV Video Extensions** is an open-source video extension, custom subject-recognition AF, camera maintenance, and color/RAW post-production suite for the **Sony α7 IV (ILCE-7M4, based on official firmware Ver. 6.02)**: combining **7 extended video formats (including 3.2K 100p), USB-C SSD sRAW, Dual Base ISO Cine EI, Creative Look+ (`.clk`), and Custom AF Subject Models (`.afm`) firmware patches**, the cross-platform native desktop workstation **[SRAW Studio](tools/sraw_studio/README_EN.md)** (Rust + `wgpu`/`egui`), the rootless, Fastboot-free **[Android USB-C OTG Toolbox](tools/a7iv_android_tool/README_EN.md)**, and the online look & model library **[A7 IV Color & AF Lab](https://xcsilent.github.io/a7iv-video-extensions/)** ([site docs](site/README.md)).

> [!TIP]
> **🎨 Online Look & AF Model Library: [A7 IV Color & AF Lab ↗](https://xcsilent.github.io/a7iv-video-extensions/)** · [Site Docs](site/README.md) · [Full Details](#online-look--model-library-a7-iv-color--af-lab)
>
> - **208 In-Camera Looks + Paired Video LUTs**: Includes 10 official Fujifilm F-Log2, 166 Hearts-Ace, and 32 Erlla `.clk` looks with 1:1 paired 17³ S-Log3 `.cube` LUTs, plus an in-browser local bidirectional converter and live photo preview.
> - **Custom AF Models (`.afm` / `AFM1 v1`)**: Ships **Car** and **Airplane** `AED2 v1` dual-dictionary models with `AED2` / `BED` dual-host coexistence and 16 persistent slots merged directly into Sony's native Subject Detection list.
>
> | Resource Type | SD Card Directory | CFA Card (CFexpress Type A) Directory |
> | :--- | :--- | :--- |
> | Creative Look+ (`.clk`) | `/PRIVATE/SONY/PRO/CLK/` | `/SONY/PRO/CLK/` |
> | Video 3D-LUT (`.cube`) | `/PRIVATE/SONY/PRO/LUT/` | `/SONY/PRO/LUT/` |
> | Custom AF Models (`.afm`) | `/PRIVATE/SONY/PRO/AF/` | `/SONY/PRO/AF/` |

---

## Unlocked Features & Mode Selection

Below is a quick picker of unlocked recording modes by **TV standard requirement, crop factor, and theoretical rolling shutter (readout time)**, together with stock and community open-source references:

| Recording Mode | Standard & Frame Rate | Crop & Output Spec | Theoretical Readout | Best For & Guide |
| --- | --- | --- | ---: | --- |
| **5.8K Oversampled 4K / HD** | PAL 50p / **NTSC 47.952p** | `1.22×` (`5760×3240` → 4K HEVC / 1080p H.264) | **18.90 ms** | Maximum sharpness with far less crop than stock S35 1.5×; exact 2× slow-motion for NTSC 23.976p · [Guide](features/en/5k8-oversampled.md) |
| **Uncropped Full-Frame 4K** | PAL 50p / NTSC 59.94p | `1.00×` FF (`3504×2336` → `3840×2160` 16:9) | **11.55 ms** | Wide-angle 4K60 with low rolling shutter for fast action · [Guide](features/en/4k-full.md) |
| **3.5K Open Gate (3:2)** | PAL 50p / NTSC 59.94p | `1.00×` 3:2 (`3456×2304`, toggleable to `1.50×` S35 3:2 `0x0823`) | **11.55 / 15.40 ms** | Multi-aspect reframing & anamorphic, with in-camera 3:2 playback · [Guide](features/en/open-gate.md) |
| **4K 3:2 1.39x** | PAL 50p / **NTSC 47.952p** | `1.395×` 3:2 (`5024×3350` → `3840×2560` HEVC) | **16.57 ms** | True 4K horizontal resolution in S35 3:2 with EVF 3:2 support · [Guide](features/en/s35-4k-32.md) |
| **3.2K 1.1x (100p)** | **PAL 100p Only** | `1.095×` 16:9 (`6400×3584` 2×2 → `3200×1792`) | **8.96 ms** | Near-full-frame 100p high frame rate with ultra-low rolling shutter & 100p gyro · [Guide](features/en/3k2-100p.md) |
| **Full-Frame 3.5K Oversampled HD** | PAL 50p / NTSC 59.94p | `1.00×` FF (`3504×2336` → `1920×1080` H.264) | **11.55 ms** | Full-frame FOV with lightweight high-frame-rate delivery · [Guide](features/en/3k5-hd.md) |
| **USB-C SSD Video sRAW** | 50p / 59.94p (see guide) | 12-bit compressed Bayer `RDC6` (`.SRAW`) + `.WAV` + per-frame gyro | Follows sensor mode | Maximum grading latitude paired with SRAW Studio · [sRAW Guide](features/en/sraw-video.md) |
| *Baseline: Stock FF 4K 30p* | 29.97p | `1.00×` 16:9 (`7008×3942` → 4K, `0x0880`) | 26.73 ms | Stock 4K30 baseline (noticeable rolling shutter) |
| *Baseline: Stock S35 4K 60p* | 59.94p | `1.50×` 16:9 (`4672×2628` → 4K, `0x0821`) | 12.99 ms | Stock high-frame-rate 4K baseline |
| *Reference: Open-Source 4K/5.7K OG* | 23.98p / 25p | `1.00×` 3:2 (`7008×4672`, [ArcaneLantern](https://github.com/ArcaneLantern/a7iv-open-gate-test/tree/2f2a02190808797a01b31a27d5eb17cfea3d4820)) | 31.76 / 31.67 ms | Low-frame-rate full-sensor Open Gate reference |

<details>
<summary><b>Expand: Full 9-Column Theoretical Sensor Readout Table (Mode ID, Line Period & Border Rows)</b></summary>

| Recording Mode | Theoretical Readout (ms) | Frame Rate (p) | Output Size | Active Sensor Geometry | Mode ID | Line Period (µs) | With Border Rows (ms) | Frame Period (ms) |
| --- | ---: | ---: | --- | --- | --- | ---: | ---: | ---: |
| Stock FF 4K | **26.73 ms** | 29.97 | 3840×2160 | 7008×3942 | `0x0880` | 6.782 µs | 27.26 ms | 33.37 ms |
| Stock S35 4K | **12.99 ms** | 59.94 | 3840×2160 | 4672×2628 | `0x0821` | 4.945 µs | 13.38 ms | 16.68 ms |
| Stock FF 1080 | **8.91 ms** | 59.94 | 1920×1080 | 2334×1314 | `0x0B20` | 6.782 µs | 9.24 ms | 16.68 ms |
| Stock 1080 HFR | **6.52 ms** | 119.88 | 1920×1080 | 2334×1314 | `0x0AE0` | 4.965 µs | 6.76 ms | 8.34 ms |
| **Extended 5.8K>4K 1.2x** | **18.90 ms** | 50.00 / 47.952 | 3840×2160 | 5760×3240 | `0x0882` | 5.833 µs | 19.36 ms | 20.00 / 20.85 ms |
| **Extended 5.8K>HD 1.2x** | **18.90 ms** | 50.00 / 47.952 | 1920×1080 | 5760×3240 | `0x0882` | 5.833 µs | 19.36 ms | 20.00 / 20.85 ms |
| **Extended 4K 3:2 1.39x** | **16.57 ms** | 50.00 / 47.952 | 3840×2560 | 5024×3350 | `0x0822` | 4.945 µs | — | 20.00 / 20.85 ms |
| **Extended 3.5K S35 3:2** | **15.40 ms** | 50.00 / 59.94 | 3456×2304 | 4672×3114 | `0x0823` | 4.945 µs | — | 20.00 / 16.68 ms |
| **Extended 4K Full** | **11.55 ms** | 59.94 | 3840×2160 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |
| **Extended 3.5K OG** | **11.55 ms** | 59.94 | 3456×2304 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |
| **Extended 3.5K HD** | **11.55 ms** | 59.94 | 1920×1080 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |
| **Extended 3.2K 100p** | **8.96 ms** | 100.00 | 3200×1792 | 6400×3584 (2×2) | `0x5220` | — | — | 10.00 ms |
| Ref: ArcaneLantern 4K/5.7K OG | **31.76 ms** | 23.976 | 3840×2560 / 5760×3840 | 7008×4672 | `0x08C0` | 6.797 µs | 32.37 ms | 41.71 ms |
| Ref: ArcaneLantern 4K/5.7K OG | **31.67 ms** | 25.00 | 3840×2560 / 5760×3840 | 7008×4672 | `0x0880` | 6.780 µs | 32.28 ms | 40.00 ms |

> Values above are modeled from firmware SGC timing tables with no independent physical calibration; `—` indicates entries without separate line-period or border-row tallies.

</details>

**Additional Unlocked Camera Features:**

| Feature | Capabilities & Specs | Reference |
| --- | --- | --- |
| **Cine EI / Cine EI Quick** | Unlocks the full `Log Shooting` menu (`Off / Flexible ISO / Cine EI Quick / Cine EI`) with Dual Base ISO `800 / 3200` and real-time monitoring gain compensation without altering recorded MP4 physical base-ISO noise or dynamic range | [Guide](features/en/cine-ei.md) · [Technical](docs/technical/en/cine-ei-dual-base-iso.md) |
| **Creative Look+ (`.clk` v1)** | Still + movie custom `.clk` looks integrated into quick-access, Main1, and Fn menus (icon `U+E662`); supports SD `/PRIVATE/SONY/PRO/CLK/` and CFA `/SONY/PRO/CLK/` | [Guide](features/en/custom-creative-look.md) · [Pipeline](docs/technical/en/custom-creative-look-pipeline.md) · [Online Look Lab ↗](https://xcsilent.github.io/a7iv-video-extensions/) |
| **Custom AF Models (`.afm`)** | On-chip SA07 neural AF plugin supporting `AED2` (4-file dual-dictionary) & `BED` (2-file lightweight) dual hosts, up to 16 persistent slots merged directly into Sony's native Subject Detection list (SD `/PRIVATE/SONY/PRO/AF/` · CFA `/SONY/PRO/AF/`) | [Guide](features/en/custom-af-model.md) · [Training KB](docs/technical/en/sa07-af-training-guide.md) · [Online Model Lab ↗](https://xcsilent.github.io/a7iv-video-extensions/) |
| **Native Custom 3D-LUTs** | Imports `.cube` (`User1–User16`) alongside built-in `s709 / 709(800%)`, supporting Log monitoring, MP4 embedded LUTs, baked PPLUT output, custom-key toggling, and Base ISO 800 alignment | [LUT Guide](features/en/custom-lut.md) |
| **Third-Party Lens AF Bypass** | Removes CP protocol reply rewriting and command bitmap filtering for third-party E-mount lenses (`model_id >= 0xC000`) | [Offline Test](src/cp/tests/test_cp_lens_unfiltered.py) |
| **Third-Party Battery Bypass** | Removes soft-certification warnings and battery-percentage hiding for single-body and vertical-grip dual-battery slots while keeping all kernel `upm.ko` hardware safety protections intact | [Guide](features/en/battery-bypass.md) · [Boundary](docs/technical/en/cine-ei-dual-base-iso.md#4-third-party-battery-soft-certification-bypass-battery-bypass) |
| **Silent E-Shutter High-Speed Unlock** | Dynamically unlocks Silent Mode (pure electronic shutter) stills up to **`1/12800` s (14-bit, 1/3 EV; `1/12000` s 1/2 EV)** and **`1/25600` s (12-bit, 1/3 EV; `1/16000` s 1/2 EV)** while keeping Mechanical / EFCS / Movie / Flash X-Sync locked at stock `≤ 1/8000` s | [CP Hook Source](src/cp/eshutter/cp_eshutter_hooks.S) |

---

## Quick Start (Four-Step Workflow)

Deployment splits cleanly into **on-camera preparation (recommended via Android USB Toolbox)** and **offline PC packaging (recommended with an AI Agent following [AGENTS_EN.md](AGENTS_EN.md))**:

1. **Step 1 | Back Up Your Camera First**
   - **No-Hardware Path (Recommended)**: Use the **[Android USB-C OTG Toolbox](#flashing--maintenance-android-usb-c-otg-toolbox)** to dump `cnflasha1`, `nflasha2`, and other critical partitions to the camera's SD card and keep an offline copy (remember: without Multi hardware, software backups cannot replace hardware-level unbricking).
   - **Hardware-Level Recovery Backup (Strongly Recommended if Available)**: If you have a Multi flashing cable + RP2040-Zero boot bridge, follow the [pinned Erlla commit](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) to back up full eMMC, `boot0`/`boot1`, and physical CP NOR with dual-copy SHA-256 verification.
2. **Step 2 | Offline Rebuild & Package `BODYDATA.DAT` on PC**
   - Download official Sony Ver. 6.02, rebuild `appFw.so`, `libmpr.so`, and `CPAPP-B.BIN` using zero-dependency `python patch/apply.py`, and verify all SHA-256 hashes (developers can also cross-compile from `src/`).
   - Package a full Ver. 6.02 base image with an AI Agent following [AGENTS_EN.md](AGENTS_EN.md) and Erlla's docs: pick a package header version (standard **`6.04`**, or **`6.01`** for easy stock rollback), enforce and verify the **`data/lut -> /cert/lut`** symlink inside `dev/nflasha15` (**never modify the camera calibration/certificate partition `dev/nflasha12`**), optionally add SSH, and sign locally with a **private (recommended) or public RSA-2048 certificate**.
3. **Step 3 | Flash Verifier Public Key / Adjust Report Version**
   - Connect your Android phone via USB-C and use the **Android USB Toolbox** to flash the matching RSA-2048 `.pem` public key from Step 2; if needed, lower the camera's report version (e.g., `6.01`) and reboot. (This can also be done on PC via Erlla's docs.)
4. **Step 4 | One-Step SD Card Update & Cold-Boot Verification**
   - Copy the verified `BODYDATA.DAT` to the root of a spare SD card in Slot 1 and run `Setup → Setup Option → Version → Software Update`.
   - After updating, **power off normally → unplug all USB/external power → remove and reinsert the battery for a full cold boot** (completely resetting AP/CP standby power and shared runtime state), then test extended recording, Cine EI, Creative Look+, and custom 3D-LUTs on a spare card.

### One-Click AI Agent Prompt (Click Copy in Top-Right)

Open this repository in **Codex, WorkBuddy, or Antigravity** and paste the prompt below; the agent will follow [AGENTS_EN.md](AGENTS_EN.md) step by step and **list the exact scope for your confirmation before any write**:

```text
Please read README_EN.md, AGENTS_EN.md, CHANGELOG_EN.md (plus tools/a7iv_android_tool/README_EN.md and the pinned Erlla docs) in full, and guide me step by step through building and deploying this firmware. Always list the exact scope of any write or critical change and wait for my confirmation first:

1. Risk & Path Confirmation: Explain the risks and confirm this is a spare test body. Ask whether I am using the Android USB-C OTG Toolbox (recommended), Multi hardware recovery backup, or PC-only Erlla flow (if no Multi hardware is available, clearly explain that software backup does not equal hardware unbricking and obtain my confirmation).
2. Backup & Stock Verification: Once my critical partition backups and hashes are verified, guide me to extract official Ver. 6.02 components, run python patch/apply.py to rebuild the core binaries, and verify every SHA-256 hash.
3. Options & Local Packaging: Let me choose the package header version (standard 6.04 or stock-rollback 6.01), private (recommended) vs. public RSA-2048 signing certificate, and whether to add optional SSH via tools/build_optional_ssh.py (default clean build). Place all 4 open-source plugins in dev/nflasha15/lib/ and both UASP kernel modules in dev/nflasha15/kmod/, enforce and verify the data/lut -> /cert/lut symlink inside dev/nflasha15, never touch the calibration/certificate partition dev/nflasha12, output an offline unpack/signature/hash audit report, and hand me the matching .pem public key path.
4. On-Camera Prep & Cold-Boot Verification: Guide me through flashing the verifier public key and adjusting the report version, running the SD card BODYDATA.DAT update, and performing a battery-pull cold reboot and full feature check.
```

---

## Flashing & Maintenance: Android USB-C OTG Toolbox

The built-in native Android app **[A7IV USB Toolbox (`v0.21`)](tools/a7iv_android_tool/README_EN.md)** requires no phone root and no camera Fastboot—just one reliable USB-C to USB-C cable:

- **Download & Source**: Install the prebuilt APK from **[GitHub Releases](https://github.com/xcsilent/a7iv-video-extensions/releases)**, or build from source in **[tools/a7iv_android_tool/](tools/a7iv_android_tool/README_EN.md)** (`v0.21` adds `cnflasha*` partition descriptions, `/setting` mount pre-checks, and end-to-end hardening).
- **Three Core Capabilities**: (1) **High-speed partition backup** (on-camera worker dumps directly to SD card `A7IV_BACKUP/` with `.sha256`); (2) **Updater verifier flash & one-tap restore** (diff-window chunked writes, read-back verification, and automatic reverse rollback on error); (3) **Atomic report version editor** (`/setting/updater/dat4`, preserving `dat4.orig` on first write for easy upgrades or stock 6.02 rollback).
- **Anti-Brick Connection Checklist**: Camera battery **≥ 50%**, USB Connection Mode set to **Mass Storage**, direct cable without unpowered hubs. Tapping **Connect Camera** switches MSC to service mode and triggers a **second Android USB permission prompt**—approve it and tap **Connect Camera** again. Always back up `cnflasha1` and `nflasha2` first.
- **Signing Security Boundary**: **Importing your own private RSA-2048 `.pem` public key is strongly recommended** (preserves full cryptographic origin and integrity checks). The optional "no-signature + cross-version 4-point bypass" disables signature verification and accepts any crafted or corrupted package—**use only for offline debugging**.

> **Device Node Note**: `/dev/cnflasha1` in the Android Toolbox and `/dev/nflasha1` in the camera's Linux/SSH environment refer to the **same physical updater partition (p1)** under different device-node views.

---

## Companion Post-Production Workstation: SRAW Studio

<img src="assets/sraw-studio-icon.png" alt="SRAW Studio Icon" width="64" align="right" />

Paired with on-camera **USB-C SSD Video sRAW (SRAW v3)** recording, **[SRAW Studio (`v0.11`, Rust + `wgpu` + `egui`)](tools/sraw_studio/README_EN.md)** connects direct camera capture straight to DaVinci Resolve, Premiere Pro, Lightroom, and Gyroflow without transcoding:

![SRAW Studio v0.11 live interface: 3504×2336 50p RDC6 playback, DirectML GPU AI denoise A/B split compare, per-frame EXIF HUD, WinFsp CinemaDNG mount, and GPU waveform scope](assets/sraw-studio-ui-demo.jpg)

> **External SSD Hardware Requirement**: Recording `.SRAW` requires an **exFAT high-speed external SSD** and a certified **USB 3.2 Gen 2 (10 Gbps) short cable** (never charging cables or unpowered hubs). Sustained write bandwidth ranges from **~490 to 933 MB/s** depending on mode; see the [Video sRAW Guide](features/en/sraw-video.md) for per-mode rates and USB menu prerequisites.

- **Zero-Copy GPU Playback & `v0.11` Wide-Gamut Grading**: Natively decodes 12-bit `RDC6` / `RAW16` with GPU scopes, S-Gamut3 wide-gamut pipeline, Local Tone mapping, RAW-domain Highlight Recovery, and a mutually exclusive `Built-in 709 / .cube / Adobe .xmp·.dcp` color pipeline.
- **Transcode-Free Virtual Mount (`srawfs`) & System Tray**: Mounts `.SRAW` folders via WinFsp / FUSE-T · macFUSE / libfuse2 as **CinemaDNG 1.4 sequences + `.WAV` + Gyroflow `.gcsv`**; `v0.11` adds native Windows system-tray background mounting.
- **Denoising, Lossless Trimming & Live Photos**: GPU temporal + local ONNX SCUNet AI denoising, zero-reencode head/tail trimming, and one-click Apple Live Photo / Android Motion Photo export.
- **Docs & Open Spec**: **[Full Walkthrough & Build Guide](tools/sraw_studio/README_EN.md)** · **[SRAW v3 Binary Spec](tools/sraw_studio/docs/SRAW_V3_SPEC.md)** · **[Architecture](tools/sraw_studio/docs/ARCHITECTURE.md)**

---

## Online Look & Model Library: A7 IV Color & AF Lab

Paired with on-camera **Creative Look+ (`.clk`)**, **Custom 3D-LUTs (`.cube`)**, and **Custom AF Subject Models (`.afm`)**, this project provides the live **[A7 IV Color & AF Lab (https://xcsilent.github.io/a7iv-video-extensions/)](https://xcsilent.github.io/a7iv-video-extensions/)** web app (pure static site with 100% client-side local conversion; see [site/README.md](site/README.md)):

- **Curated Creative Look+ (`.clk`) Gallery**: Includes **10 author-converted official Fujifilm F-Log2 film simulations**, **166 looks by Hearts-Ace (`#m4`)**, and **32 looks by Erlla (M4 Color Lab)**. Copy downloaded `.clk` files to **SD `/PRIVATE/SONY/PRO/CLK/`** or **CFexpress Type A (CFA) `/SONY/PRO/CLK/`** for still and movie use.
- **1:1 Paired Video `.cube` LUTs**: Ships matching 17³ `S-Log3 / S-Gamut3.Cine → Rec.709` video LUTs (**SD `/PRIVATE/SONY/PRO/LUT/`** or **CFA `/SONY/PRO/LUT/`**) so your S-Log3 monitoring and baked video output stay color-matched with your still `.clk` looks.
- **In-Browser Local Converter (Pyodide WebAssembly)**: Runs 100% client-side with zero uploads—bidirectional **`.clk ⇄ .xmp / .dcp / .xml / .cube / .json / .bin`** conversion plus live before/after slider preview on your own local photos.
- **Custom AF Subject Model Library (`.afm` / `AFM1 v1`)**: Showcases `AED2` / `BED` dual-host models with an interactive Fn merged-menu & viewfinder HUD preview across cars/trains, airplanes, insects, and custom targets; copy `*.afm` files to **SD `/PRIVATE/SONY/PRO/AF/`** or **CFA `/SONY/PRO/AF/`** to import into the camera's persistent library.

| File Type | SD Card Path | CFexpress Type A (CFA) Path | Notes |
| --- | --- | --- | --- |
| **Creative Look+ (`.clk`)** | `/PRIVATE/SONY/PRO/CLK/` | `/SONY/PRO/CLK/` | ASCII filenames recommended; plugin scans both paths on both slots |
| **Custom 3D-LUT (`.cube`)** | `/PRIVATE/SONY/PRO/LUT/` | `/SONY/PRO/LUT/` | Standard Sony card path convention; persists in camera after import |
| **Custom AF Models (`.afm`)** | `/PRIVATE/SONY/PRO/AF/` | `/SONY/PRO/AF/` | Up to 1.5 MiB per file, 16 persistent slots in camera; both slots scan automatically |

> **Creative Look+ (`.clk`) Compatibility & Thanks**: This project's `.clk` plugin and converter use a different architecture and implementation; for community interoperability, the converter supports importing the public color recipe formats (`.json` / `.bin`) shared in the Hearts-Ace and Erlla repositories. Thanks to **Hearts-Ace** and **Erlla** for openly sharing their color-format work and community looks.

---

## Offline Rebuild, Optional SSH & Developer Reference

> **Developer Quick Links**: **[Core Technical Architecture & Pipeline Guides (docs/technical/, 18 guides incl. SA07 Training KB)](docs/technical/en/README.md)** · **[Main-Branch AP/CP Source & Emulation Tests (src/)](src/README_EN.md)** · **[AI Build Protocol (AGENTS_EN.md)](AGENTS_EN.md)** · **[Version History & Hashes (CHANGELOG_EN.md)](CHANGELOG_EN.md)**

Anyone can independently rebuild the core binaries offline using only Python 3 (zero third-party dependencies) and official **Ver. 6.02**:

1. Download ILCE-7M4 **Ver. 6.02** `BODYDATA.DAT` (`757,480,856` bytes) from [Sony Official Support](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505).
2. Follow [Erlla's 6.02 extraction instructions](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/methods/03-fl2-fl3/README.md) to extract `appFw.so` and `CPAPP-B.BIN`, and read-only extract `lib/libmpr.so` from `0700_part_image/dev/nflasha15`.
3. Place all three files in `official-6.02/` and run from the repository root (auto-verifies all input and output SHA-256 hashes):

```sh
python patch/apply.py --base "official-6.02" --out "xavc-patched-components"
```

<details>
<summary><b>Expand: Official 6.02 Input & Target Output SHA-256 Trust Anchors</b></summary>

**Official Ver. 6.02 Stock Inputs**

| Official 6.02 Path | Input SHA-256 |
| --- | --- |
| `nflasha15/lib/appFw.so` | `1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2` |
| `nflasha15/lib/libmpr.so` | `1a7a8007828810f948eb4fb95b9a269176355553a69977f6d8f2ae59516f5532` |
| `nflasha8/CPAPP-B.BIN` | `7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b` |

**Target Patched Outputs (`6.04` Full Feature Build: 7 Extended Formats incl. NTSC 47.952p + Silent E-Shutter 1/12800 & 1/25600 + UASP 32-stream / SRAW v3.1 STLV + Dual Base ISO Cine EI + Creative Look+ + Custom AF + Third-Party Battery/Lens Unlock)**

| Diff Manifest | Output Binary | Output SHA-256 | Diff Entries |
| --- | --- | --- | ---: |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `1adbd2bb1e6b3c35b638a8242ba5b41550b7c03cbbaf35a9f838314621c225e7` | `1527` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `7cf403a60b0c4f0695343b5de89df594230aeb25b17c6c7c04a24ec75a5ab2e7` | `347` |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `f618942d5e9325d633325e76c296d70b566fcc4cba34c1c96f17278248df2e9e` | `1827` |

**Bundled On-Camera Native Plugins & UASP Kernel Modules (100% Original/GPLv2 Open-Source, Auto-Verified & Copied by `patch/apply.py`; Place `.so` in `dev/nflasha15/lib/` i.e. `/usr/lib/`, and `.ko` in `dev/nflasha15/kmod/` i.e. `/usr/kmod/`)**

| Component (Also Buildable from `src/` Build Scripts) | Version | Target Path | Size | SHA-256 |
| --- | --- | --- | ---: | --- |
| [patch/plugins/liba7iv_loader.so](patch/plugins/liba7iv_loader.so) (unified plugin loader) | `v1` | `nflasha15/lib/` | `7,416` B | `27032e1ce9ac9bcfffb77590cb7920daeb56c9580bc9bc0ffd9c4290f286916d` |
| [patch/plugins/librawrec.so](patch/plugins/librawrec.so) (monolithic USB-C SSD `RAW6` / SRAW v3.1 plugin) | `v1` | `nflasha15/lib/` | `161,296` B | `d759fb209788dd783b5e46597f86358a8ba165b1d250822be005a9e32b8eaf45` |
| [patch/plugins/libclk.so](patch/plugins/libclk.so) (monolithic Creative Look+ `.clk` plugin) | `v1` | `nflasha15/lib/` | `82,368` B | `8697e8ea6fa044fc3812ae498f057d4a5acfb521456fc6b3acd243a150929c48` |
| [patch/plugins/libaf.so](patch/plugins/libaf.so) (monolithic Custom AF Model `.afm` plugin) | `v1` | `nflasha15/lib/` | `80,264` B | `8e17c7185a7b0ce9f475f0b390d70a1d10f25e2f8a572be48e45ffccc9134176` |
| [patch/plugins/uas.ko](patch/plugins/uas.ko) (Linux 4.9.337 UASP 32-stream module, RTL9210 enabled) | `4.9.337-scel` | `nflasha15/kmod/` | `31,432` B | `516b8432b749d2278f3401e248fea81fa0fbca995dcf9289953d4e9cc1a4d6bf` |
| [patch/plugins/usb-storage.ko](patch/plugins/usb-storage.ko) (`usb-storage` module with `CONFIG_USB_UAS=m` handoff) | `4.9.337-scel` | `nflasha15/kmod/` | `53,280` B | `ab7bcb600405d8b4690d9dd17b1eb4d1c5f8588887ca650b7c586c8d5e3c58bf` |

</details>

<details>
<summary><b>Expand: Auditing JSON Patch Categories (100% Classified, 0 Unclassified Entries)</b></summary>

Each entry in the three JSON manifests records a contiguous byte patch (`offset` from file start, `hex` replacement bytes, `feature` category). Feature docs list **VA** addresses (`CPAPP-B.BIN`: `file_offset = VA - 0x108000`; `appFw.so` / `libmpr.so`: mapped via ELF `PT_LOAD`).

- `hs58k`: 5.8K oversampled (`0x0882`, `5760×3240` → 4K/HD 50p) catalog mount, full-frame phase AF & off-center coordinate mapping (`0x91238A`), Focus Map padding, and long-record guards.
- `recording-profiles`: 7-profile Extended Format menu & native icons (including S35 4K 3:2 `0x0822`, 3.5K S35 `0x0823`, 3.2K 100p `0x5220`, and full 100p gyro/RTMD chain), bitrate/FPS profiles, Still/Direct-Movie isolation, and CP pipeline selection.
- `raw-recorder`: Unified plugin bridge (`RawPluginBridge` @ `0x8F60F00`) and `liba7iv_loader.so` boot loader, Setup > USB 4-row menu, and `RAW Rec` interlocks.
- `open-gate`: 3.5K OG 3:2 geometry, MP4/XML muxing, in-camera playback, full-height Focus Map, EVF aspect, and touch tracking frame.
- `bad-pixels`: Static defect mapping and calibration cache invalidation for `0x5002` / `0x5220` (2×2 phase-preserving), `0x0882` 5.8K (1:1 crop), and S35 3:2 modes.
- `lut`: Native custom 3D-LUT & Dual Base ISO `800 / 3200` Cine EI / Cine EI Quick menus, HAITA, Fn/HUD/custom-key unlocks, `/usr/data/lut -> /cert/lut` persistence, CP hardware driver, `VFX MLUT EIGAIN` monitoring gain, and tail-frame drain guard.
- `custom-creative-look`: Creative Look+ (`.clk`) AP menu hooks and CP hardware color matrix / 3D-LUT / hue / contrast pipeline hooks (paired with `libclk.so`).
- `custom-af-model`: Custom AF Subject Model (`.afm`) AP menu merge, viewfinder icon/event hooks, and `AED2`/`BED` dual-host hot-reload bridge (paired with `libaf.so`).
- `battery-bypass`: 4-instruction bypass of third-party NP-FZ100 battery certification nag and restrictions (displays remaining percentage normally).
- `eshutter`: Dynamic Silent Mode pure electronic shutter speed unlock (CP `0x2CC412` splitting 14-bit `1/12800` vs. 12-bit `1/25600` across 1/3 & 1/2 EV steps; AP 7-byte `ShutterSpeed_opt` visibility toggle).
- `lens-af`: 4-byte bypass of third-party E-mount lens filtering (`cp_Mount_IsModelIdFiltered` @ `0x997618`).
- `shared-runtime`: Extended code/data sections, CP boot relocation, and shared runtime framework.

</details>

<details>
<summary><b>Expand: Optional Open-SSH Patch & Maintenance Script (Spare Camera on Trusted LAN Only)</b></summary>

The default build is **clean with no SSH**. Spare test bodies can optionally reuse stock Ver. 6.02 `/usr/sbin/sshd` via [patch/optional-ssh/](patch/optional-ssh/) and [tools/ssh_boot_hook.S](tools/ssh_boot_hook.S) (zero hardcoded passwords or keys):

> **Network Security Warning**: Enabling SSH exposes `sshd` on the connected network (the `service` account has privileged maintenance access). **Connect only to an isolated/trusted private LAN, never join public Wi-Fi, use a strong password**, and flash back to a clean non-SSH build after debugging.

| Optional SSH Diff Manifest | Stock 6.02 Input Path | Target Output SHA-256 | Diff Entries |
| --- | --- | --- | ---: |
| [patch/optional-ssh/bootin.elf.json](patch/optional-ssh/bootin.elf.json) | `nflasha15/bin/bootin.elf` | `68a6a1c4555a50b3878ca5be85c7ddc02569fa3556ae271d15771ad177ddba0e` | `43` |
| [patch/optional-ssh/libnss_ssh.so.2.json](patch/optional-ssh/libnss_ssh.so.2.json) | `nflasha15/lib/libnss_ssh.so.2` | `0a6c8be0e1e01298a2ce174e828e70022a5d437b2c0276ed15301c3ce64d68c2` | `11` |

```sh
# 1. Generate patched binaries, salted password SHA-256 hash, and unique ECDSA host key locally (interactive prompt, no plaintext on disk)
python tools/build_optional_ssh.py prepare --base "official-6.02" --out "xavc-optional-ssh"

# 2. Inject into local dev/nflasha15 image with e2fsck -fn and 5-file SHA-256 read-back verification
python tools/build_optional_ssh.py inject --nflasha15 "<path/to/nflasha15>" --ssh-dir "xavc-optional-ssh"
```

Once connected, [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) updates the verifier public key (`/dev/nflasha1`, same physical partition as `/dev/cnflasha1` in the Android Toolbox) and report version (`/setting/updater/dat4`); see [AGENTS_EN.md Section 5](AGENTS_EN.md#5-one-command-firmware-signature--version-maintenance-after-enabling-optional-ssh):

```sh
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service inspect
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service apply --version 6.01 --public-key <YOUR_PUBLIC_PEM> --dry-run
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service apply --version 6.01 --public-key <YOUR_PUBLIC_PEM>
```

</details>

<details>
<summary><b>Expand: Repository Structure</b></summary>

```text
a7iv-video-extensions/
├── README.md / README_EN.md       # Project overview, mode picker & quick start
├── AGENTS.md / AGENTS_EN.md       # AI Agent build & safe deployment protocol
├── CHANGELOG.md / CHANGELOG_EN.md # Release history, hashes & verification status
├── assets/                        # Real-camera comparison images & static assets
├── features/                      # Feature guides for extended formats, sRAW, LUT & bad pixels (with en/)
├── docs/technical/                # Developer architecture & pipeline guides (with en/)
├── site/                          # A7 IV Color & AF Lab static GitHub Pages look/AF model library & .clk converter
├── src/                           # Main-branch source (AP/CP, unified loader, 4 plugins, SA07 trainer & tests)
├── tools/                         # SRAW Studio (sraw_studio/), Android Toolbox (a7iv_android_tool/), SSH & maintenance scripts
└── patch/                         # Zero-dependency apply.py, classified JSON diffs, plugins/ (4 open-source .so) & optional-ssh/
```

</details>

---

## Frequently Asked Questions (FAQ)

- **What do the Android Toolbox and PC each handle? Can I use this without an Android phone?**
  Your **PC** rebuilds the patched binaries from official Ver. 6.02 and packages `BODYDATA.DAT`; the **Android Toolbox** handles on-camera partition backup, verifier public-key flashing, and report version changes. Without an Android phone, you can complete all on-camera steps on PC using Erlla's documentation.
- **Where is the Extended Format menu, and why don't I see `3.2K 100p` in NTSC?**
  Turn the mode dial to **Movie**; **Extended Format** appears alongside `Image Quality → File Format`, as well as via the Main1 File Format tile, Fn menu, or custom key (Screen 212). **`5.8K>4K 1.2x`, `5.8K>HD 1.2x`, and `4K 3:2 1.39x` now support both PAL 50p and NTSC 47.952p** (exact 2× slow-motion for 23.976p); only **`3.2K 1.1x (100p)`** currently requires PAL. Selecting any stock File Format exits extended mode; Still, Direct Movie, and S&Q modes isolate automatically.
- **Where do `.cube` LUTs, `.clk` looks, and `.afm` AF models go on SD vs. CFA cards, and do they persist?**
  Place `.cube` files in **SD `/PRIVATE/SONY/PRO/LUT/`** or **CFexpress Type A (CFA) `/SONY/PRO/LUT/`** and import into `User1–User16` (persists across card swaps and battery pulls when `/usr/data/lut -> /cert/lut` is created per [AGENTS_EN.md](AGENTS_EN.md)). Place `.clk` looks in **SD `/PRIVATE/SONY/PRO/CLK/`** or **CFA `/SONY/PRO/CLK/`** (ASCII filenames recommended; both slots scan automatically). Place `.afm` AF models in **SD `/PRIVATE/SONY/PRO/AF/`** or **CFA `/SONY/PRO/AF/`**—once imported into the camera's persistent library (up to 16 slots), they survive card removal and cold reboots. Browse or convert resources in **[A7 IV Color & AF Lab](https://xcsilent.github.io/a7iv-video-extensions/)**.
- **Do custom `.afm` AF models affect stock Human / Animal / Bird subject detection?**
  No. Imported `.afm` models merge alongside Sony's native Human, Animal, and Bird options in the Subject Detection list, Fn menu, and custom keys. Both `AED2` (4-file dual-dictionary) and `BED` (2-file lightweight) hosts coexist with tear-free hot reload, and selecting any stock option immediately restores the factory dictionary.
- **Does changing the Exposure Index (EI) in Cine EI affect recorded MP4 noise or dynamic range?**
  No. Cine EI / Cine EI Quick locks physical recording to the `800 / 3200` Dual Base ISO pair; EI adjustments apply `< 1 ms` hardware `VFX MLUT EIGAIN` compensation to live monitoring only, leaving recorded MP4 physical gain and latitude unchanged and restoring neutral `1.0×` gain on exit or playback.
- **How do I upgrade later or return to stock Sony Ver. 6.02?**
  Use the **Android Toolbox** to set the report version to `6.01` (and one-tap restore the original `cnflasha1` verifier if returning to stock), reboot, and install the new package or stock Ver. 6.02 via SD card. If you flashed a clean build with header version `6.01` and stock verifier intact, you can install official Ver. 6.02 directly from the menu.
- **How does S35 4K 3:2 differ from 3.5K Open Gate, and do NLEs open them natively?**
  Both record standard 10-bit HEVC MP4 with stock `M01.XML` (`<VideoLayout>` synced to 3:2), recognized natively by DaVinci Resolve, Premiere Pro, and Final Cut Pro. `3.5K Open Gate` reads full-frame 3:2 (`11.55 ms`, toggleable to `1.50×` `0x0823` at `15.40 ms` via APS-C S35 Shooting); `S35 4K 3:2` (`0x0822`) oversamples `1.395×` into true 4K horizontal `3840×2560` PAL 50p (`16.57 ms`).
- **Do I need to transcode `.SRAW` clips to edit them in DaVinci Resolve or Premiere?**
  No. Mount your `.SRAW` folder with **[SRAW Studio](tools/sraw_studio/README_EN.md)** (`srawfs`) and drag standard **CinemaDNG 1.4 sequences + `.WAV` + Gyroflow `.gcsv`** straight into your NLE or Lightroom with zero duplicate storage.

---

## Safety Notice & Disclaimer

1. **No Production Cameras**: This is a non-profit independent research project provided "as is." Flashing third-party firmware can cause boot loops, permanent bricking, calibration data loss, recording interruptions, or corrupted footage; even with backups, recovery is never guaranteed. To the maximum extent permitted by applicable law, you assume all risks of hardware damage, repair costs, data loss, and downtime.
2. **Verify Recovery Capability First**: Operate only on your own spare hardware or with explicit owner consent. Calibration data is body-specific—never mix backups across cameras. Full-package updates touch multiple partitions plus CP NOR / eMMC sync; **always use a fully charged genuine battery**. If an update stalls, record the screen state/logs and do not repeatedly force-flash or pull power impulsively. [Sony Official Ver. 6.02 Update Notes](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505)
3. **Third-Party & Anti-Impersonation Notice**: A7 IV Video Extensions is an independent community research project; Sony, α, and XAVC are trademarks of their respective owners used solely to describe compatibility. This project **does not authorize or guarantee any paid flashing service, remote recovery, or third-party warranty**—verify anyone's identity before paying or handing over hardware.

---

## Acknowledgments

Thanks to the authors and contributors of the following upstream projects (the Android Toolbox's USB OTG transport, Senser/Jiritsu handshake, and verifier patch logic also draw on Erlla and ArcaneLantern):

| Project | Reference Scope |
| --- | --- |
| [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) | Firmware unpacking, FAT handling, update packaging, verifier patch, Ver. 6.02 checksums, USB OTG/handshake & on-camera USB menu reference; thanks for sharing M4 Color Lab color formats and 32 community looks (this project's `.clk` uses a different architecture, supporting format conversion). [Upstream License](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/LICENSE) |
| [Hearts-Ace/sony-a7r5-custom-firmware](https://github.com/Hearts-Ace/sony-a7r5-custom-firmware) | Thanks for sharing color-format documentation and 166 `#m4` community looks (this project's `.clk` uses a different architecture, supporting format conversion). |
| [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test/tree/2f2a02190808797a01b31a27d5eb17cfea3d4820) | α7 IV 23.98p / 25p Open Gate research, non-standard frame muxing, readout reference data, and verifier logic. [Upstream License](https://github.com/ArcaneLantern/a7iv-open-gate-test/blob/2f2a02190808797a01b31a27d5eb17cfea3d4820/LICENSE) |
| [YuuLuo/a7c2-camera-tools](https://github.com/YuuLuo/a7c2-camera-tools) | Fastboot-free installation research and design ideas. |
| [DavidBuchanan314/ILCE-7M4-RE](https://github.com/DavidBuchanan314/ILCE-7M4-RE) | Serial boot, RP2040 bridge, Fastboot payload, and eMMC access. |
| [DavidBuchanan314/fwtool.py](https://github.com/DavidBuchanan314/fwtool.py) & [ma1co/fwtool.py](https://github.com/ma1co/fwtool.py) | Firmware container format and unpacking methods. |
| [ma1co/Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE) | Sony camera protocol and firmware research. |
| [q19032/Sony-firmware-unpacker](https://github.com/q19032/Sony-firmware-unpacker) | Firmware decryption and key derivation research. |
| [DavidBuchanan314/Sony-ILCE-7M4-Linux](https://github.com/DavidBuchanan314/Sony-ILCE-7M4-Linux) | Platform Linux reference source. |
| [Sony ILCE-7M4 OSS & Linux Kernel Contributors](https://oss.sony.net/Products/Linux/DI/ILCE-7M4_Ver600.html) | Official ILCE-7M4 Ver. 6.00 kernel source (IPC, DMA, and memory-map reference). |

---

## License

Source code, rebuild scripts, JSON patch manifests, and documentation in this repository are released under the **[Apache License 2.0](LICENSE)**. This license does not grant commercial endorsement rights and does not cover Sony proprietary firmware binaries (copyright remains with their respective owners). Third-party dependency licenses for companion tools are listed in their respective subdirectories.

---

## Sponsor Development / Buy Me a Coffee

All reverse-engineering work, patch manifests, source code, SRAW Studio, the Android Toolbox, A7 IV Color & AF Lab, and build documentation are **completely free and open-source**. If **A7 IV Video Extensions**—whether 5.8K oversampling, uncropped 4K60, 3.5K Open Gate, S35 4K 3:2, 3.2K 100p, Dual Base ISO Cine EI, Creative Look+, Custom AF Models (`.afm`) & Color/AF Lab, external SSD video sRAW & SRAW Studio, native custom 3D-LUTs, third-party lens unlock, or the Android USB Toolbox—has helped your shooting or tinkering, feel free to buy the author a coffee to support ongoing hardware testing and maintenance.

> Sponsorship is completely voluntary, does not gate any open-source feature, and does not constitute paid support, flashing services, or commercial warranty. Thank you for your support!

<table>
  <tr>
    <td align="center">
      <img src="assets/sponsor-wechat.jpg" alt="WeChat Pay QR Code" width="220" /><br />
      <b>WeChat Pay</b>
    </td>
    <td align="center">
      <img src="assets/sponsor-alipay.jpg" alt="Alipay QR Code" width="220" /><br />
      <b>Alipay</b>
    </td>
  </tr>
</table>
