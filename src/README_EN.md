# Main-Branch Source Code (`main` · 6.04 Full Features + Unified Plugin Loader + AF Trainer)

[简体中文](README.md) | English | [Back to Home](../README_EN.md) | [Technical Guides](../docs/technical/en/README.md)

This directory publishes the full `main`-branch source code of **A7 IV Video Extensions**—including **shared ABI contracts, AP firmware patches, CP firmware patches, the unified plugin loader (`liba7iv_loader.so`), USB-C SSD RAW video recorder (`librawrec.so`), Creative Look+ (`libclk.so`), Custom AF Subject Model (`libaf.so`), and the SA07 offline AF training toolchain (`sa07_af`)**—together with build scripts and offline regression tests.

> **Scope**: Covers all 7 extended formats (`5.8K>4K 1.2x`, `5.8K>HD 1.2x`, `3.5K>4K FF`, `3.5K OG` / `3.5K S35`, `3.5K>HD FF`, `S35 4K 3:2`, `3.2K 100p` + 100p gyro), Dual Base ISO `800 / 3200` Cine EI / Cine EI Quick, full bad-pixel re-projection, EVF 3:2 Focus Map / tracking frame sync, native 17³ VFX MLUT, third-party battery & lens unlock, and all 4 100%-original open-source AArch64 plugins (`liba7iv_loader.so` / `librawrec.so` / `libclk.so` / `libaf.so`). **Contains zero proprietary Sony binaries.**

---

## Directory Layout & Responsibilities

### 1. Shared ABI Contracts (`src/abi/`) & Common Build Helpers (`src/common/`)

| File / Dir | Description |
| --- | --- |
| [wire_format_abi.h](abi/wire_format_abi.h) / [abi_constants.py](abi/abi_constants.py) | Single source of truth for AP ↔ CP `0x4000` tokens (`0xA5..0xAC`), protocol ABI 138, and `libmpr` constants |
| [lut_uipc_abi.h](abi/lut_uipc_abi.h) | `'LUT1'` 56-byte UIPC frame, Cine EI `EIGAIN`, and DMM `0x62A` contract |
| [raw_bridge_abi.h](abi/raw_bridge_abi.h) | `appFw.so` ↔ `liba7iv_loader.so` ↔ business-plugin bridge ABI (`0x8F60F00`) |
| [clk_abi.h](abi/clk_abi.h) / [af_abi.h](abi/af_abi.h) | Shared AP/CP ABI contracts for Creative Look+ (`.clk`) and Custom AF Models (`.afm` / `AED2` + `BED`) |
| [cp_diag_abi.h](abi/cp_diag_abi.h) | CP 64-byte diagnostic header layout |
| [common/](common/) | SSH-free binary diffing, path/WSL helpers, monolithic plugin build verifier, and SRAW v3 checksum helpers |

### 2. AP Sources (`src/ap/`, Linux / AArch64, `appFw.so` + `libmpr.so`)

| File / Dir | Description |
| --- | --- |
| [ext_menu/ap_ext_menu.c](ap/ext_menu/ap_ext_menu.c) / [ap_ext_icons.h](ap/ext_menu/ap_ext_icons.h) / [icons/](ap/ext_menu/icons/) | Zero-UXC 7-profile Extended Format menu with 28 native menu/HUD/Main1 icons, Screen 749 / 212 / Fn SubBelt merged lists, 3.2K 100p bitrate & remaining-time alignment, Setup > USB & plugin bridge hooks, Still/Direct-Movie isolation, `0x4000` tokens, and idempotent `/dev/mem` `AV-CAM.BIN` hot-patching |
| [lut/ap_lut_uipc.c](ap/lut/ap_lut_uipc.c) | `'LUT1'` UIPC sender, DMM `0x62A` handoff, Dual Base ISO `800 / 3200` Cine EI / Cine EI Quick menu/HUD/Fn/custom-key unlocks, and cold-boot PPLUT replay |
| [open_gate/](ap/open_gate/) | `3.5K OG` / `S35 4K 3:2` patch tables (JSON) and `libmpr_gyro_100p.c` (full 3.2K 100p gyro/RTMD chain) |
| [build_ap.py](ap/build_ap.py) | Cross-compiles and builds `appFw.so` (`--lut-storage cert-link`, unified plugin bridge, and 4-site third-party battery bypass) and `libmpr.so` on stock Ver. 6.02 |
| [tests/](ap/tests/) | AP Unicorn & dual-ASLR QEMU regression suites (`test_ap.py`, `test_ap_ext_menu.py`, `test_ap_hs58k.py`, `test_ap_open_gate_35k.py`, `test_cine_ei_contract.py`) |

### 3. CP Sources (`src/cp/`, RTOS / ARM Thumb-2, `CPAPP-B.BIN`)

| File / Dir | Description |
| --- | --- |
| [boot/cp_boot.S](cp/boot/cp_boot.S) / [boot/cp_mem_utils.h](cp/boot/cp_mem_utils.h) | CP boot relocation loader (`.text` trampolines + `.ext_code` + `.stream` resident payload) and freestanding memory helpers |
| [splitee/](cp/splitee/) | `0x5002` / `0x5220` / `0x0882` / `0x0822` / `0x0823` SplitEE dual-side pipeline, Breathing Compensation L2 fix, 3:2 geometry/EVF auto-layout/ZPD Focus Map/tracking frame, and static bad-pixel re-projection (DDX) |
| [hs58k/](cp/hs58k/) | 32-entry private frontend catalog (Row 30 = `0x0882` 5.8K 1.2x; Row 31 = `0x0822` S35 4K 3:2), `0x5220` 3.2K 100p LMB bridge, ZafSgcTable, PDAF offset correction, and SLVS-EC ESD guard |
| [vfx_mlut/](cp/vfx_mlut/) | Native 17³ VFX MLUT hardware driver, `EIGAIN` monitoring gain, 124-byte grid DMA, VSYNC routing, and S-Log3 tail-frame drain guard |
| [clk/cp_clk.c](cp/clk/cp_clk.c) / [cp_clk_hooks.S](cp/clk/cp_clk_hooks.S) | CP hardware color matrix, 3D-LUT, tone/hue/contrast pipeline driver for Creative Look+ (`.clk`) |
| [profiles/cp_profiles.S](cp/profiles/cp_profiles.S) | `0x4000` cross-core token capture and tear-free mode switch glue |
| [build_cp.py](cp/build_cp.py) | Cross-compiles and builds target `CPAPP-B.BIN` on stock Ver. 6.02 (all 7 extended formats + Cine EI / Custom LUT + Custom Creative Look + 4-byte third-party lens filter bypass enabled by default) |
| [tests/](cp/tests/) | CP ARM Thumb-2 Unicorn offline regression suites (`test_cp.py`, `test_cp_boot_mmu.py`, `test_cp_clk.py`, `test_cp_ddx.py`, `test_cp_hs58k_full.py`, `test_cp_lens_unfiltered.py`, etc.) |

### 4. Unified AArch64 Plugin Loader (`src/plugin_loader/`)

| File / Dir | Description |
| --- | --- |
| [include/](plugin_loader/include/) / [src/a7iv_loader.c](plugin_loader/src/a7iv_loader.c) | Unified loader (`liba7iv_loader.so`, `v1`) that loads `librawrec.so`, `libclk.so`, and `libaf.so` from `/usr/lib/` with shared RELRO menu/event hooking and isolated plugin registration |
| [build_loader.py](plugin_loader/build_loader.py) / [test_loader.py](plugin_loader/test_loader.py) | Build script and 4-plugin multi-gate QEMU/ELF offline regression suite |

### 5. On-Camera Video RAW Recorder Subsystem (`src/raw_rec/`)

| File / Dir | Description |
| --- | --- |
| [build_raw_rec.py](raw_rec/build_raw_rec.py) | Cross-compiles monolithic `librawrec.so` (USB-C SSD exFAT backend + `RAW6` compressed Bayer, loaded by `liba7iv_loader.so`) |
| [include/](raw_rec/include/) / [src/](raw_rec/src/) | `RawPluginBridge` UI/REC hooks, CP DDR → AP DMM zero-copy capture, 4 MiB ring buffer, userspace `O_DIRECT` exFAT engine, synced BWF `.WAV`, and per-frame gyro/EXIF packing |
| [host/decode_sraw.py](raw_rec/host/decode_sraw.py) / [host/raw_rec_ctl.py](raw_rec/host/raw_rec_ctl.py) | CLI SRAW v3 decoder (DNG + GCSV export) and control helper |
| [tests/test_raw_rec_offline.py](raw_rec/tests/test_raw_rec_offline.py) | Offline regression for SRAW v3 P0/P1/P2, power-loss recovery, DNG EXIF, Gyroflow GCSV, exFAT, and USB SSD FSM |

### 6. Creative Look+ Subsystem (`src/clk/`)

| File / Dir | Description |
| --- | --- |
| [plugin/](clk/plugin/) / [build_clk_plugin.py](clk/build_clk_plugin.py) | Monolithic `libclk.so` (`v1`) on-camera plugin source and build script (SD/CFA dual-path `.clk` scanner, native menu integration, and CP color-pipeline bridge) |
| [clk_format.py](clk/clk_format.py) / [clk_convert.py](clk/clk_convert.py) / [clk_fit.py](clk/clk_fit.py) / [clk_profile_import.py](clk/clk_profile_import.py) / [convert_flog2_cube.py](clk/convert_flog2_cube.py) | `.clk` binary codec, bidirectional `.xmp`/`.dcp`/`.xml`/`.cube`/`.json`/`.bin` fitting/conversion, and Fujifilm F-Log2 conversion tools |
| [test_clk.py](clk/test_clk.py) / [test_clk_plugin.py](clk/test_clk_plugin.py) / [test_clk_profile_import.py](clk/test_clk_profile_import.py) | Offline regressions for `.clk` format, color accuracy, and `libclk.so` QEMU execution |

### 7. Custom AF Subject Model Plugin (`src/af_plugin/`) & SA07 Offline Trainer (`src/sa07_af/`)

| File / Dir | Description |
| --- | --- |
| [af_plugin/src/af_core.c](af_plugin/src/af_core.c) / [build_af_plugin.py](af_plugin/build_af_plugin.py) | Monolithic `libaf.so` (`v1`) on-camera plugin source and build script (native Subject Detection menu merge, tear-free `AED2`/`BED` dual-host hot reload, and 16-slot persistent library) |
| [af_plugin/pack_afm.py](af_plugin/pack_afm.py) / [test_afm.py](af_plugin/test_afm.py) / [test_af_plugin.py](af_plugin/test_af_plugin.py) | `AFM1 v1` container packer/verifier and `libaf.so` QEMU offline regressions |
| [sa07_af/](sa07_af/README.md) | Offline PyTorch training, quantized hardware-dictionary export (`sa07/codec.py`), and verification suite for the CXD90057 SA07 accelerator (including `Car 2026` and `Airplane 2026` `AED2` datasets and trainers) |

---

## Build Requirements & Reproduction

- To reproduce `appFw.so`, `libmpr.so`, and `CPAPP-B.BIN` from official Ver. 6.02 and verify/copy all 4 bundled open-source `.so` plugins without a cross-compiler, use the zero-dependency [patch/apply.py](../patch/apply.py).
- To cross-compile everything from `src/`:
  - **Toolchains**: `arm-none-eabi-gcc` (CP Thumb-2), `aarch64-linux-gnu-gcc` (AP & 4 AArch64 plugins), Python 3 (`pyelftools`; offline regressions also use `unicorn` / `qemu-aarch64`).
  - **Official Baseline**: Extract your own Sony Ver. 6.02 binaries (`CPAPP-B.BIN`, `appFw.so`, `libmpr.so`, `AV-CAM.BIN`, plus stock `nflasha7/lib/libc-2.25.so` link libraries).
  - **Architecture Guides**: See [docs/technical/en/README.md](../docs/technical/en/README.md).
