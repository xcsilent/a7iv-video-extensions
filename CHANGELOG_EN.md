# Release Notes

[简体中文](CHANGELOG.md) | English

> **Distribution Policy**: This repository **does NOT distribute prebuilt `BODYDATA.DAT` firmware packages**. Only classified JSON patch manifests ([patch/](patch/)), open `main`-branch source code ([src/](src/README_EN.md)), and technical documentation ([docs/technical/en/](docs/technical/en/README.md)) are published. Use an AI agent following [AGENTS_EN.md](AGENTS_EN.md) to rebuild the three components offline from your own official Sony Ver. 6.02 download and package a full SD update locally.

---

## 6.04 Reseal: Silent E-Shutter 1/12800 & 1/25600, NTSC 47.952p, UASP 32-Stream & SRAW v3.1 STLV (2027-01-02)

Synced the latest hardware-verified `main`-branch features, zero-unclassified JSON patch manifests, 4 monolithic open-source plugins, and 2 GPLv2 UASP kernel modules under unified release **`6.04`**:

### What's New & Fixed

1. **Silent Electronic Shutter High-Speed Unlock (`1/12800` 14-bit & `1/25600` 12-bit)**:
   - CP (single BL hook @ `0x2CC412`, [src/cp/eshutter/cp_eshutter_hooks.S](src/cp/eshutter/cp_eshutter_hooks.S)): strictly gated to Silent Mode (pure electronic shutter) stills, dynamically splitting **`1/12800` s (14-bit 1/3 EV; `1/12000` s 1/2 EV)** vs. **`1/25600` s (12-bit 1/3 EV; `1/16000` s 1/2 EV)** with fail-safe fallback to 14-bit; zero NVRAM / `SHR_min` modifications, keeping Mechanical / EFCS / Movie / Flash X-Sync locked at stock `≤ 1/8000` s;
   - AP ([src/ap/build_ap.py](src/ap/build_ap.py)): data-only 7-byte `ShutterSpeed_opt` col19 enablement (`1/10000`..`1/25600`, keeping `1/32000` disabled), dynamically gated by stock `ap_ShutterSpeed_IsValueInRange`.
2. **Full NTSC `47.952p` (`48000/1001`, exact 2× 23.976p slow-motion) Pipeline**:
   - Added NTSC `47.952p` support to **`XAVC HS 5.8K>4K 1.2x`** (`0xAD`), **`XAVC S 5.8K>HD 1.2x`** (`0xAE`), and **`XAVC HS 4K 3:2 1.39x`** (renamed from `S35 4K 3:2`, plus unified `3.2K 1.1x` label);
   - End-to-end CP `SYS_V mode 2` (`47.952 Hz`) + zero-error `SGC1` divisors + `AV-CAM.BIN` audio/video `StartTbl`/VFC overrides + `libmpr.so` isolated flag / NRT XML / RTMD / 2000 Hz gyro, 4 native `48p` OSD/Main1 icons, and hardening for `reader_entry` window, UI 1327/1335 notifications, EC fps whitelist, and `ENC_OPEN` reset.
3. **External USB-C SSD UASP 32-Stream Kernel Modules (`/usr/kmod/`) & High-Throughput `librawrec.so`**:
   - Added GPLv2 open-source kernel modules [patch/plugins/uas.ko](patch/plugins/uas.ko) and [patch/plugins/usb-storage.ko](patch/plugins/usb-storage.ko) built from Sony's 4.9.337-scel kernel source (with the RTL9210 blacklist entry removed; reproducible builder in [src/raw_rec/build_uasp_kmod.py](src/raw_rec/build_uasp_kmod.py)) for automatic zero-race 32-stream UASP handoff (`qd=30`);
   - Upgraded `librawrec.so` with UASP `QD=2` dual-slot writes (measured 943.6 MB/s), 4-stripe × 6-slot large-frame DMM pipeline within the 20 MiB pool, accurate CP Port-7 SplitEE RDC buffer strides, sustained-slow auto-stop protection, REC timer drop-second fix, and `0.98` speed gate margin.
4. **SRAW v3.1 Poison-Safe `STLV` Header, Real UTC `CLKA` Anchor & Consumer Fixes (`SRAW Studio` / `decode_sraw.py`)**:
   - Preserves 100% backward compatibility with `version = 3`, `0..415` base header, and `64 B FRM3`, adding sector-aligned `STLV` (`TCMX` / `GEOM` gravity vector / real UTC `CLKA` / `HLTH`) and monotonic `seq_mode=1` drop-frame skipping;
   - Updated [tools/sraw_studio/](tools/sraw_studio/README_EN.md) (`sraw.rs`, `dng.rs`, `gyro.rs`, `trim.rs`, `srawfs.rs`, `audio.rs`, `app.rs`), [src/common/sraw_v3.py](src/common/sraw_v3.py), and [src/raw_rec/host/decode_sraw.py](src/raw_rec/host/decode_sraw.py) with `mode_crop_origin`, `ActiveArea`/`DefaultCrop`, decoupled `BaselineExposure`, SMPTE DF / ST 12-3 timecode, BWF `bext` `clip_uid` guard, and gravity-gated EXIF `274` orientation.
5. **Custom AF Split-Brain Fix & Loader Test Hardening**:
   - Hardened [src/af_plugin/src/af_core.c](src/af_plugin/src/af_core.c) to wait for S1/AF-ON release and eliminate split-brain during async subject switching (Creative Look+ `clk_profile_import.py` color hardening was published in prior commit `9afeaf8`).

### Core Components, Native Plugins & UASP Modules Checksums (`6.04`, 100% Classified, 0 Unclassified, Verified via `patch/apply.py`)

| Diff Manifest | Output Component | Output SHA-256 | Diff Runs |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `f618942d5e9325d633325e76c296d70b566fcc4cba34c1c96f17278248df2e9e` | `1827` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `1adbd2bb1e6b3c35b638a8242ba5b41550b7c03cbbaf35a9f838314621c225e7` | `1527` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `7cf403a60b0c4f0695343b5de89df594230aeb25b17c6c7c04a24ec75a5ab2e7` | `347` |

| Bundled Open-Source Plugins / Kernel Modules (`.so` in `dev/nflasha15/lib/`, `.ko` in `dev/nflasha15/kmod/`) | Version | Size | SHA-256 |
| --- | --- | ---: | --- |
| [patch/plugins/liba7iv_loader.so](patch/plugins/liba7iv_loader.so) | `v1` | `7,416` B | `27032e1ce9ac9bcfffb77590cb7920daeb56c9580bc9bc0ffd9c4290f286916d` |
| [patch/plugins/librawrec.so](patch/plugins/librawrec.so) | `v1` | `161,296` B | `d759fb209788dd783b5e46597f86358a8ba165b1d250822be005a9e32b8eaf45` |
| [patch/plugins/libclk.so](patch/plugins/libclk.so) | `v1` | `82,368` B | `8697e8ea6fa044fc3812ae498f057d4a5acfb521456fc6b3acd243a150929c48` |
| [patch/plugins/libaf.so](patch/plugins/libaf.so) | `v1` | `80,264` B | `8e17c7185a7b0ce9f475f0b390d70a1d10f25e2f8a572be48e45ffccc9134176` |
| [patch/plugins/uas.ko](patch/plugins/uas.ko) | `4.9.337-scel` | `31,432` B | `516b8432b749d2278f3401e248fea81fa0fbca995dcf9289953d4e9cc1a4d6bf` |
| [patch/plugins/usb-storage.ko](patch/plugins/usb-storage.ko) | `4.9.337-scel` | `53,280` B | `ab7bcb600405d8b4690d9dd17b1eb4d1c5f8588887ca650b7c586c8d5e3c58bf` |

---

## 6.04 Full Feature Source, Zero-Unclassified Diffs & Unified Plugin Loader (4 Monolithic Plugins) Sync (2026-12-30)

Synced all newly developed `main`-branch feature source code, fully classified JSON patch manifests (`0` unclassified), and all 4 100%-original open-source monolithic `.so` plugins:

### Major Updates

1. **7th Extended Format `3.2K 100p` (`0x5220`, token `0xAC`) & Full 100p Gyro/RTMD Chain**:
   - Uncropped full-frame `3200×1800` PAL 100p 10-bit 4:2:2 HEVC recording (`8.96 ms` readout, native `280M / 200M` Record Setting bitrate & remaining-time alignment), paired with CP `k58_lmb_100p_bridge`, `libmpr.so` `libmpr_gyro_100p` 100p gyro/RTMD muxing, and automatic per-mode readout-time lookup in `SRAW Studio` (`src/gyro.rs` / `src/bin/srawfs.rs`).
   - Added 28 native menu/HUD/Main1 icons for all 7 extended formats plus Fn SubBelt / Screen 212 cancel-revert hardening.
2. **Dual Base ISO `800 / 3200` Cine EI / Cine EI Quick & Third-Party Battery Unlock**:
   - Implemented Dual Base ISO Cine EI / Cine EI Quick in `appFw.so` (`AP_LUT_EI_SLOT` / `AP_LUT_EI2_SLOT`, HAITA, Fn/HUD/Main1/custom-key unlocks) and `CPAPP-B.BIN` hardware `VFX MLUT EIGAIN` monitoring gain (zero change to recorded MP4 physical gain or dynamic range).
   - Added 4-instruction third-party NP-FZ100 battery certification bypass (`battery-bypass`, removes nag popup and shows remaining percentage normally).
3. **Unified AArch64 Plugin Loader & 4 Monolithic Open-Source Plugins (All `v1`, Bundled in `/usr/lib/`)**:
   - Published [src/plugin_loader/](src/plugin_loader/), monolithic `src/raw_rec/` (replacing legacy dual-file `librawrec_core.so`), [src/clk/](src/clk/) (Creative Look+ `.clk` plugin & conversion/fitting suite), [src/af_plugin/](src/af_plugin/) (Custom AF Model `.afm` plugin & `pack_afm.py`), and [src/sa07_af/](src/sa07_af/README.md) (CXD90057 SA07 offline PyTorch trainer & exporter including `Car 2026` and `Airplane 2026`).
   - Replaced legacy `patch/raw-rec/` with [patch/plugins/](patch/plugins/manifest.json); `python patch/apply.py` rebuilds all 3 firmware components and verifies/copies all 4 original open-source plugins in one step.

### Core Components & Bundled Plugins Checksums (100% Classified, 0 Unclassified, Verified via `patch/apply.py`)

| Diff Manifest | Output Component | Output SHA-256 | Diff Runs |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `0d7ef7d9c2e6805dbabef91ba4e843b43fe2fbd62d197d6025ef2aa8bfe39537` | `1753` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `216ddefe0269c8ff525517602f2a878b05adb98a00e2d29851e0eb913ac2e91e` | `1411` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `2e2532d5051336a993a6ab66f3ce7224fef78cace5a603b0fd8be138071d31f4` | `278` |

| Bundled Original Open-Source Plugins (Place in `dev/nflasha15/lib/` i.e. `/usr/lib/`) | Version | Size | SHA-256 |
| --- | --- | ---: | --- |
| [patch/plugins/liba7iv_loader.so](patch/plugins/liba7iv_loader.so) | `v1` | `7,416` B | `27032e1ce9ac9bcfffb77590cb7920daeb56c9580bc9bc0ffd9c4290f286916d` |
| [patch/plugins/librawrec.so](patch/plugins/librawrec.so) | `v1` | `143,736` B | `517d9e60a6cc13e8289dbc8cb890f5b848223b2b2b9d67471c96ee037d15ba85` |
| [patch/plugins/libclk.so](patch/plugins/libclk.so) | `v1` | `82,368` B | `8697e8ea6fa044fc3812ae498f057d4a5acfb521456fc6b3acd243a150929c48` |
| [patch/plugins/libaf.so](patch/plugins/libaf.so) | `v1` | `79,840` B | `232a938c0752561e3d761e38d0f964204bd66078fb2c2126255f15624ba734c4` |

---

## Launch A7 IV Color & AF Lab (GitHub Pages) & Documentation Refresh (2026-12-30)

Published the pure-static **[A7 IV Color & AF Lab](https://xcsilent.github.io/a7iv-video-extensions/)** web app to GitHub Pages and refreshed the bilingual repository documentation:

1. **A7 IV Color & AF Lab Online Look & AF Model Library ([site/](site/README.md))**:
   - Curates **208 Creative Look+ (`.clk`) looks** (10 author-converted official Fujifilm F-Log2 film simulations + 166 Hearts-Ace `#m4` + 32 Erlla) with **1:1 paired 17³ `S-Log3 → Rec.709` `.cube` video LUTs**, plus a 100% client-side Pyodide WebAssembly bidirectional converter (`.clk ⇄ .xmp / .dcp / .xml / .cube / .json / .bin`) and live photo comparison slider.
   - Publishes two custom AF subject models—**`Car 2026 · AED2 v1`** (`car_aed2_2026.afm`, `1,029,916 B`, SHA-256 `5555e8b3042ab354d1416555f139c291794d42da36579a753866ccdd459b6dd1`) and **`Airplane 2026 · AED2 v1`** (`airplane_aed2_2026.afm`, `1,029,928 B`, SHA-256 `81e492cf49b5fa42d87fb94cfbd99c242ee4af03dc5e72234037ff4143f51dc6`)—in the `AFM1 v1` container with interactive viewfinder HUD / Fn merged-menu previews and offline training metrics panels.
   - Adds `.github/workflows/deploy-pages.yml` to automatically deploy `site/` to GitHub Pages on pushes to `main`.
2. **Bilingual README Refresh ([README.md](README.md) / [README_EN.md](README_EN.md))**:
   - Consolidates feature tables for 3.2K 100p, Dual Base ISO Cine EI, Creative Look+ (`.clk` v1), Custom AF Models (`.afm`), and third-party battery bypass, adds the SD / CFA card import path reference, and links directly to the live GitHub Pages site.

---

## SRAW Studio v0.11 & Android USB Toolbox v0.21 (2026-12-27)

Synced the latest source updates, safety hardening, and version bumps for **SRAW Studio `v0.11`** and **Android USB-C OTG Toolbox `v0.21`**:

1. **SRAW Studio `v0.11` (`0.11.0`)**:
   - **S-Gamut3 Grading Pipeline, Local Tone Mapping (LTM) & Highlight Recovery**: Upgraded GPU shader color math with smooth sensor-domain clipped highlight reconstruction, Local Tone strength and Highlight Recovery controls persisted to `.sraw.json` sidecars, and clean preprocessing bypass for Adobe `.dcp`/`.xmp` profiles.
   - **Native Windows System Tray Background Mount (`src/tray.rs`)**: Minimize to or close-to system tray while keeping `srawfs` CinemaDNG virtual mounts active in the background, with tray context menu actions (show, unmount, exit) and Win32 tray handle/polling hardening.
2. **Android USB-C OTG Toolbox `v0.21` (`versionCode = 3`)**:
   - Consolidates `cnflasha*` key partition backup & descriptions, `/setting` mount verification, and Worker / SquashFS / FAT / ELF / USB / UI safety hardening; bumps app version metadata, UI title, and release build output to `A7IV-USB-Tool-v0.21-release.apk`.

---

## Playback Embedded LUT Alignment, `0x0822` 5.0K (1.395×) Upgrade & `0x0823` 3.5K S35 Toggle (2026-12-22)

Synced two core firmware upgrades and SRAW Studio color fixes from `main`:

### Updates & Fixes

1. **Playback Embedded LUT Aligned with Stock A7C II Display LUT Switch (`50a898a`)**:
   - Aligned embedded-LUT playback behavior in `appFw.so` (`AP_PB_LUT_SLOT` `0x315A9A4` + `0x321C5A0 / 0x35BF0D4 / 0x35BF0E4 / 0x35BF0F4`) and `CPAPP-B.BIN` VFX MLUT driver so playback embedded LUTs follow the stock Display LUT switch identically to A7C II.
2. **Upgraded S35 4K 3:2 (`0x0822`) to `5024×3350` (1.395×) & Added `0x0823` 3.5K OG APS-C Toggle (`60ec571`)**:
   - Upgraded `XAVC HS 4K 3:2 S35` (`0x0822`, PAL 50p, token `0xAB`) active readout from `4672×3114` to **`5024×3350`** (`1.395×` crop, ~`16.57 ms` theoretical readout, `Z=69 / E=14`) for wider FOV and sharper oversampling.
   - Added `0x0823` (`4672×3114` exact `1.50×` S35 3:2 → `3456×2304` PAL 50p / NTSC 60p, token `0xA5`) wired to the **APS-C S35 Shooting** menu and custom-key toggle (`0x1BA2D98`) under `XAVC HS 3.5K OG`, persisted in `/log/ext_fmt.bin` with distinct `3.5K OG` / `3.5K S35` HUD labels.
3. **SRAW Studio Color Pipeline Fixes (`f82194d`)**:
   - Fixed viewport double-gamma, S-Log3 gamut/luma mapping, export VUI tags, and Adobe DCP Bradford chromatic adaptation.

### Core Component Checksums (Fully Classified, 0 Unclassified, Verified via `patch/apply.py`)

| Diff Manifest | Output Component | Output SHA-256 | Diff Runs |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `9a1a0e03906a6a3fe473959603146118177f0b9d0d18ee11c04a80ce959645db` | `1244` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `0de401914d89f772c695b72c7d43a0d93c819050fbd19dfaa067018e4f8034b3` | `963` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `27de47c38d7c8b89cbf54168c25a568b3985d2542c01d9ac424b0e770dc7abe7` | `179` |

---

## S35 4K 3:2 (`0x0822`), USB-C SSD Video sRAW Plugin & SRAW Studio v0.1 (2026-12-21)

Synced the latest `main` firmware diffs, refactored source layout (`src/abi/`, `src/ap/`, `src/cp/`, `src/raw_rec/`), and the cross-platform **SRAW Studio `v0.1`** desktop workstation:

### Major Updates

1. **6th Extended Format — S35 4K 3:2 (`XAVC HS 4K 3:2 S35`, `0x0822`, token `0xAB`) & EVF 3:2 Fix**:
   - Expanded the private CP catalog to 32 entries (Row 31 = `0x0822`, cloned from stock S35 `0x0821` keeping `H=356 / 4.945 µs`), reading `4672×3114` (~`15.40 ms` theoretical readout) through `4336×2890` SplitEE to encode **`3840×2560` 3:2 PAL 50p HEVC**, complete with ZafSgcTable, 31-row S35 ZPD AF grid, and 4-side DDX (tables `29/30`) with zero new ROM hooks.
   - Fixed **EVF 3:2 Focus Map and EVF Tracking Frame layout** (`cp_VdfRecalcLcdLayout(dev=2)` + `0x129930`) for both `3.5K OG` and `S35 4K 3:2`; AP & `libmpr.so` support `3840×2560` in-camera 3:2 playback (`mpr_og_flag=2`), 3:2 proxies, and APS-C S35 indicator reporting.
2. **External USB-C SSD Video sRAW (`RAW6` / SRAW v3) Plugin Bridge & Decoupled USB Menu**:
   - Enabled `RawPluginBridge` (`0x8F60F00`) by default in `appFw.so` with `/log/librawrec.so` → `/usr/lib/librawrec.so` fallback, plus the decoupled Setup > USB 4-row menu and `RAW Rec` interlocks.
   - Published full [src/raw_rec/](src/raw_rec/build_raw_rec.py) plugin and host tool sources for direct USB-C exFAT SSD streaming (`/A7IV_RAW/*.SRAW`, 12-bit `RDC6`) with frame-aligned BWF `.WAV`, per-frame gyro, and per-frame EXIF.
3. **Open-Source Desktop Workstation — [SRAW Studio `v0.1`](tools/sraw_studio/README_EN.md)**:
   - Added full Rust + `wgpu`/`egui` sources and custom dark aperture icon under [tools/sraw_studio/](tools/sraw_studio/README_EN.md), delivering zero-copy GPU playback, CinemaDNG 1.4 + Gyroflow `.gcsv` virtual mount (`srawfs`), hybrid temporal + AI denoising, 3-way exclusive color pipeline (incl. Adobe `.xmp`/`.dcp`), lossless trimming, one-click Live Photo export, and `ffmpeg/` directory priority lookup.

### Core Component Checksums (Fully Classified, 0 Unclassified, Verified via `patch/apply.py`)

| Diff Manifest | Output Component | Output SHA-256 | Diff Runs |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `3958cdc8df854e7c8a8843b82df7db08f789894f9f55b7c9de07809b1c5c983f` | `1251` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `73cec00238853a0b0b59e98f2cd4d56888720fa3631f37b498a498b629dde4ce` | `923` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `27de47c38d7c8b89cbf54168c25a568b3985d2542c01d9ac424b0e770dc7abe7` | `179` |

---

## Third-Party Lens Filter Bypass, Mandatory Full-Feature Build Refactor & Android Toolbox v0.2 (2026-12-17)

Synced the latest `main` branch updates into the public repository:

### Updates & Upgrades

1. **4-Byte Third-Party Lens AF & Capability Filter Bypass (`lens-af`, Enabled by Default)**:
   - Applies a 4-byte Thumb-2 patch at `cp_Mount_IsModelIdFiltered` in `CPAPP-B.BIN` (VA `0x997618`, file offset `0x88F618`: `43f27470 → 00207047`, i.e., `MOVS r0, #0; BX lr`), disabling all 12 `model_id >= 0xC000` reply-rewriting (`0x07`/`0x08`/`0x3D`/`0x09`) and command-bitmap filter gates from cold boot. Published offline Unicorn regression test [src/cp/tests/test_cp_lens_unfiltered.py](src/cp/tests/test_cp_lens_unfiltered.py).
2. **Mandatory Full-Feature Build Refactor (Zero Byte Overhead)**:
   - Consolidated 4K60 FULL, 3.5K Open Gate / HD, 5.8K 1.2x frontend & 6-row menu, Custom LUT, and the third-party lens filter bypass into the mandatory default build; removed obsolete experimental flags and stale tests (`test_hs4k_35k_cp.py`, `test_hs4k_canvas_cp.py`) while preserving byte-for-byte identical CP/AP outputs.
3. **Android USB-C OTG Toolbox Upgraded to `v0.2`**:
   - Upgraded the camera-side AArch64 worker, bootstrap, tiny LZSS helper, and Android `WorkerClient` to support **SD card hotplug A→B→C rollover mount detection and detailed diagnostics**, updated QEMU worker tests, and bumped the app version to **`v0.2`** (`versionCode = 2`).

### Core Component Checksums (Fully Classified, 0 Unclassified, Verified via `patch/apply.py`)

| Diff Manifest | Output Component | Output SHA-256 | Diff Runs |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `c4619153de992083f45e0a14c1633aada3dac2acf2e4a365d2eabb0323225468` | `1256` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `09a408a997a4efec9bc4c86010a5e3bed580f217de4cad785d43d19852333342` | `870` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` | `161` |

---

## Native Android USB-C OTG Toolbox & `v0.1-release` Pre-Release (2026-12-15)

Published the native Android USB-C OTG toolbox source code ([tools/a7iv_android_tool/](tools/a7iv_android_tool/README_EN.md)) alongside the signed R8-shrunk pre-release APK `A7IV-USB-Tool-v0.1-release.apk` under GitHub Release [`v0.1-release`](https://github.com/xcsilent/a7iv-video-extensions/releases/tag/v0.1-release):

- **Core Features**: No Android root and no camera Fastboot required—supports high-speed SD / USB partition backup, atomic `/setting/updater/dat4` report version editing, and `/dev/cnflasha1` updater verifier & custom RSA-2048 signing public key patching/restore with diff-window commits, automatic rollback, and full-partition SHA-256 verification.
- **References & Credits**: USB communication, Senser/Jiritsu handshake, and updater patching logic were built with reference to [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware) and [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test).
- **Pre-Release Artifact**: `A7IV-USB-Tool-v0.1-release.apk` (`1,791,117` bytes, SHA-256: `8c38ba279f708076f62322557993b5cbcef526a67c5c379e93c69f1d941d4b29`).

---

## LUT Custom Key Unlocks + Opt-In SSH & One-Command Signing/Version Maintenance Tool (2026-12-14)

Synced the latest `main` branch updates and added opt-in SSH guidance with the one-command SSH maintenance tool:

### Updates & Fixes

1. **Unlocked LUT Shortcuts in Custom Key/Dial Set (`DisplayLUTSwitch 0x59C` & `SelectLUT 0x1F5`)**:
   - Enabled `col19` flags in `appFw.so` Custom Key/Dial Set table (`dword_3F1DBC8`) for **Display LUT Switch** (`0x3F9E6CA`, Movie + Playback) and **Select LUT** (`0x3F44F9E`, Movie), keeping all Still mode flags strictly `0` with zero extra code-slot footprint. Verified on camera and via Unicorn execution of stock `sub_1C17B78` (`lut_custom_key_col19_verified`).
2. **Added Built-In Opt-In SSH Patch Tooling & One-Command Signing Key / Version Maintenance**:
   - Published self-contained opt-in SSH diffs and injector: [patch/optional-ssh/bootin.elf.json](patch/optional-ssh/bootin.elf.json) (`68a6a1c4...`, 43 runs), [patch/optional-ssh/libnss_ssh.so.2.json](patch/optional-ssh/libnss_ssh.so.2.json) (`0a6c8be0...`, 11 runs), [tools/ssh_boot_hook.S](tools/ssh_boot_hook.S), and zero-dependency [tools/build_optional_ssh.py](tools/build_optional_ssh.py) (interactive password hashing, fresh ECDSA host-key generation, `dev/nflasha15` injection, `e2fsck -fn`, and 5-file SHA-256 readback verification).
   - Published [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) and its offline unit tests [tools/test_ssh_maintain_version_sig.py](tools/test_ssh_maintain_version_sig.py): once SSH is enabled, users can **modify the updater signing public key (`/dev/nflasha1`) and camera report version (`/setting/updater/dat4`) in one command** (`inspect`, `--dry-run`, `set-version`, `set-sig`, `apply`, and `--restore-initrd`, with automatic local backups and full SFTP readback verification).
   - Updated [README_EN.md](README_EN.md) and [AGENTS_EN.md](AGENTS_EN.md) so AI agents proactively ask whether the user wants to opt into SSH access (off by default; spare test cameras only) and strictly use the built-in `tools/build_optional_ssh.py` when enabled.

### Core Component Checksums (Fully Classified, 0 Unclassified, Verified via `patch/apply.py`)

| Diff Manifest | Output Component | Output SHA-256 | Diff Runs |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `48387d8668b4ba840e2190721df3382150f0fb04c8e2c5e2f3fabc70952e29f2` | `1255` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `09a408a997a4efec9bc4c86010a5e3bed580f217de4cad785d43d19852333342` | `870` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` | `161` |

---

## 5.8K Phase-Detect AF Coordinate Fix & LUT `cert-link` Storage Refactor (2026-12-14)

Resolved two core defects on top of the 5.8K/50p baseline and updated the classified JSON diffs, open source code, and mandatory `dev/nflasha15` packaging checks:

### Fixes

1. **Fixed 5.8K (`0x0882`) Phase-Detect AF (PDAF) Off-Center Coordinate Offset (CP `0x4B3236ED`)**:
   - Added CP ROM hook #65 `k58_zpd_scale_bridge` (`0x91238A`) to translate off-center `rc_sensor` coordinates (`left = 448`) into the PDAF `640×428` coordinate space (`rev_640x480 = [319, 239]` at center), verified offline across `0x0882`, EIS crop, and stock `0x0880` negative control.
2. **Fixed Shared UX Layer ID `AAA` Corruption & Adopted `cert-link` LUT Storage**:
   - Identified that stock `appFw.so` `0x4B95C67` (`AAA\0`, tail of `/usr/data/lut/AAA\0`) is shared by `ux::core::ID::genID("AAA")` as the first UX layer ID; earlier path rewrites could corrupt `0x4B95C67` and trigger UX aborts/bootloops.
   - Switched to the hardware-verified **`cert-link`** design: preserves stock `0x4B95C59..0x4B95C78` (`/usr/data/lut/AAA\0` and `/usr/data/lut\0`) byte-for-byte, auto-creates `/cert/lut` and `/cert/lut/AAA` on the camera's existing `/cert` partition at boot (`0x313A8E8`), and persists user LUTs via a `data/lut -> /cert/lut` symlink inside `dev/nflasha15` (ext2).
   - Updated [AGENTS.md](AGENTS.md) and [AGENTS_EN.md](AGENTS_EN.md) with mandatory packaging and pre-flash verification rules: every local `BODYDATA.DAT` build MUST create and verify `data/lut -> /cert/lut` inside `dev/nflasha15` (`e2fsck -fn` + `stat` type/target check) and **NEVER modify or overwrite `dev/nflasha12` (the per-body `/cert` partition)**.

### Core Component Checksums (Fully Classified, 0 Unclassified, Verified via `patch/apply.py`)

| Diff Manifest | Output Component | Output SHA-256 | Diff Runs |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `48387d8668b4ba840e2190721df3382150f0fb04c8e2c5e2f3fabc70952e29f2` | `1255` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `933388ce678633b273a901588a12afa700a5fc3452ca6348716e59fbc2ebfaeb` | `866` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` | `161` |

---

## 5.8K Cache-Key Collision Fix, XAVC S 5.8K>HD & Main1 Menu Integration (2026-12-14)

Merged four key stability fixes and UI upgrades on top of the 5.8K/50p build, with rebuilt and fully regression-verified JSON diffs and source code:

### Fixes & Improvements

1. **Fixed `0x0882` / `0x5002` SplitEE Preview Cache-Key Collision (CP `0x4B3236EC`)**:
   - `k60_preview_cache_key` in `hs4k_pipeline.c` previously returned only the private `family` pointer, risking Receiver / IPL0 / IPL1 / IPL2 SplitEE cache collisions when switching between `0x0882` (5.8K) and `0x5002` (3.5K Full/OG/HD). It now mixes in the mode code (`(u32)f ^ word(r + 0x20)`) with zero extra section footprint and full 4-path offline regression coverage.
2. **Switched `5.8K>HD` (`0xAA`) to Native `XAVC S HD` (`format = 8`)**:
   - Migrated the 5.8K→HD profile from `XAVC S-I HD` (`format = 10`) to stock `XAVC S HD` (`format = 8`) H.264 Long-GOP, reusing the same codec/bitrate backend, native XAVC S HD row icons (`0x4007970`), and non-50p frame-rate restriction hooks as `3.5K>HD` (verified on camera).
3. **Added Main1 Extended Format Tile & Main-Tab Screen 749 Merge**:
   - Renders the active extended format as a 2-line tile on the Main1 shooting overview (`0x18A5AFC`) and automatically merges all 5 extended formats into Screen 749 (menu 34) when opened from the Main tab, while keeping Shooting menu, My Menu, Photo, S&Q, Timelapse, and Direct Rec strictly native.
4. **Unified Concise `>` Menu & Main1 Labels**:
   - Standardized labels to `XAVC HS 3.5K>4K FF`, `XAVC HS 3.5K OG`, `XAVC S 3.5K>HD FF`, `XAVC HS 5.8K>4K 1.2x`, and `XAVC S 5.8K>HD 1.2x` with full CP/AP Unicorn, dual-ASLR QEMU, and `--strict-budget` regression verification.

### Core Component Checksums (Fully Classified, 0 Unclassified, Verified via `patch/apply.py`)

| Diff Manifest | Output Component | Output SHA-256 | Diff Runs |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `2658199212270e04487a9a95d9344281b0743ca5a17525b5d4cb2ab46f6d4fbd` | `1253` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `f6b3db1511b517b62c2842b25094b1fce4a0e814f05ff86768e4c27ad8124ca7` | `869` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` | `161` |

---

## 5.8K Oversampled 4K/HD 50p Completed (2026-12-13)

Targets **Sony α7 IV (ILCE-7M4) official firmware Ver. 6.02**. **Core 5.8K/50p oversampled (`0x0882`, `5760×3240` → 4K/HD) development completed and merged into `main`**, accompanied by open source code, classified JSON diffs, 5.8K feature documentation, and complete removal of prebuilt `BODYDATA.DAT` distribution in favor of the AI-agent-assisted local build workflow.

- Independent row-30 `0x0882` catalog attachment (preserving stock entries 0..29), full-screen phase-detect AF, native 4K Focus Map margins (`0x9452C4`), and `0x0882`-scoped long-recording link exception guard (`0x3459BC`);
- **Zero-New-ROM-Hook `0x0882` 1:1 SplitEE Bad-Pixel Mapping (`0x4B3236EB`)**: Reuses existing `0x7D9EA6` / `0x7DDA94` / `0x7DA8B2` hooks to dynamically crop per-body factory and user tables 1:1 onto the SplitEE left/right windows (private indices `27/28`, `attr=0, rm=1`, zero scratch allocation, ~`6.9 KB` heap). Verified on a 336-frame 10-bit HEVC dark clip: all `1,566` calibrated defects within ROI measured **`<= 1.125 LSB`** 3×3 residual, `0` over-threshold defects in overlap/right-only zones, zero center seam (`0.151`), and zero right-edge color cast.
- **Historical Component SHA-256 (2026-12-13)**:
  - `CPAPP-B.BIN`: `8a62c9c8db22bec2d0bf963f0d5a5b8f17d51c6b0459f524d71985819bca3e8b`
  - `appFw.so`: `400462a62c65bb85d18a02230a801acf4d786748dae6e4e607eeef7a2300b5d8`
  - `libmpr.so`: `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3`

---

## XAVC 6.03-beta2 (2026-12-08)

Merged two stability fix sets on top of the initial release, published bilingual technical manuals, and open-sourced the `main` branch:

1. **Breathing Compensation / Zoom Rect Reconfiguration Fix (CP `SplitEE`)**: Populated SplitEE L2 main descriptors during runtime geometry reconfiguration.
2. **Photo Mode / Direct-Rec Isolation & S-Log3 Tail-Frame Drain Fix (AP + CP)**:
   - Disabled Extended Format and Log Shooting in Photo mode and Direct Rec;
   - Preserved the `0x4000` tag across the Movie-to-Still `pre-0x3003` transition with lazy restore before `0x4063/0x40A2` & `0x40A3`;
   - Held VFX MLUT routing via per-frame `a9` across draining S-Log3 tail frames.

- **Historical Component SHA-256**:
  - `CPAPP-B.BIN`: `a9431ae69b98137afbb41ef093c16783433edaba8b0b884ca3c1a9c74a75c437`
  - `appFw.so`: `e7565081344ea1dfe4928bbda8d13f26114363b99c68e54a54fa3a50ca87dca2`
  - `libmpr.so`: `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3`

---

## XAVC 6.03 (2026-12-05, Initial Public Release)

Targets **Sony α7 IV (ILCE-7M4) official firmware Ver. 6.02**. Included the three extended recording formats (XAVC HS 4K Full / XAVC HS 3.5K OG / XAVC S 3.5K HD), extended-format bad-pixel mapping, and native custom 3D-LUT support.

- **Historical Component SHA-256**:
  - `CPAPP-B.BIN`: `10bdecdd989b7ff0aa0f8f43c538ac2b23d73668f9742257814fe25e94c63476`
  - `appFw.so`: `7c7a85ba94e6a59ffd7f72c09dcab0bff8b1625a525e21040e78cb0dabb5e6cc`
  - `libmpr.so`: `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3`

### Current Verification Status

| Area | Verified (Dev Hardware / Offline) | Ongoing Verification |
| --- | --- | --- |
| **Offline Rebuild & Budget Gates** | Byte-exact `patch/apply.py` rebuild from official 6.02 (`0` unclassified); CP/AP Unicorn, dual-ASLR QEMU, and `--strict-budget` all pass | User self-built full SD installs & `6.01 → official 6.02` return path |
| **XAVC HS 5.8K Oversampled** | Zero-defect 648-frame `5760×3240 → 3840×2160` PAL 50p recording, full-screen phase-detect AF, native 4K Focus Map margins, long-rec link guard, **`0x0882` 1:1 SplitEE bad-pixel mapping (336-frame dark test: all `1,566` calibrated defects `<= 1.125 LSB`, zero seam/color cast)**, and concurrent custom LUTs | Multi-minute thermal endurance & full mode-switch stress checks |
| **XAVC HS 4K Full** | Decodable UHD HEVC clips (incl. 270-frame dark sample); dual-screen live view, half-press AF, Breathing Compensation, S-Log3 dual-gamut, and LUT monitoring | Independent 59.94p/50p exposure cadence, quantified horizontal FOV vs. stock FF 4K30, long-recording stability |
| **XAVC HS 3.5K OG** | `3456×2304` recording, native 3:2 in-camera playback, `<VideoLayout>` XML sync, 65×31 full-height Focus Map, 3:2 EVF framing, and rear LCD touch-tracking frame | Updated proxy aspect ratio check, auto-return to rear LCD after stop, long-recording stability |
| **XAVC S 3.5K HD** | All three recording settings (50M 4:2:2 10-bit / 50M 4:2:0 8-bit / 25M 4:2:0 8-bit) recording & playback | Long-recording stability |
| **Extended Bad-Pixel Mapping** | `0x0882` 5.8K 336-frame dark test: all `1,566` calibrated defects `<= 1.125 LSB` (0 over-threshold in overlap/right-only); `0x5002` 4K Full & 3.5K HD ISO 3200 270 dark frames: 0 over-threshold hot pixels | Dedicated 3.5K OG dark-frame stats; live refresh after in-camera Pixel Mapping |
| **Native Custom 3D-LUT** | `.cube` import, S-Log3 Base ISO 800, recording/monitoring split, MP4 `SONYBCUB` embedding, direct-output user LUT luminance (identity slope `0.996`, ASTIA MAE `0.43%`), S-Log3 tail-frame drain hold, and cold-boot auto-restore | Live color-chart comparison for the PPLUT `S-Gamut3` user slot |

See feature guides for shooting instructions and patch locations: [Extended Format](features/en/extended-format.md) · [5.8K Oversampled](features/en/5k8-oversampled.md) · [4K Full](features/en/4k-full.md) · [Open Gate](features/en/open-gate.md) · [3.5K HD](features/en/3k5-hd.md) · [Bad Pixels](features/en/bad-pixels.md) · [Custom LUT](features/en/custom-lut.md).
