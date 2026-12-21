# Main-Branch Source Code (`main` · 6 Extended Formats + Video sRAW + Custom LUT)

[简体中文](README.md) | English | [Back to Home](../README_EN.md) | [Technical Guides](../docs/technical/en/README.md)

This directory publishes the full `main`-branch source code of **A7 IV Video Extensions**—including **shared ABI contracts, AP firmware patches, CP firmware patches, and the on-camera USB-C SSD RAW video recorder plugin (`raw_rec`)**—together with build scripts and offline regression tests.

> **Scope**: Covers all 6 extended formats (`5.8K>4K 1.2x`, `5.8K>HD 1.2x`, `3.5K>4K FF`, `3.5K OG`, `3.5K>HD FF`, `S35 4K 3:2`), full bad-pixel re-projection, EVF 3:2 Focus Map / tracking frame sync, native 17³ VFX MLUT, 4-byte third-party lens filter bypass, and the external USB-C SSD `RAW6` (SRAW v3) recorder plugin. **Contains zero proprietary Sony binaries.**

---

## Directory Layout & Responsibilities

### 1. Shared ABI Contracts (`src/abi/`)

| File | Description |
| --- | --- |
| [wire_format_abi.h](abi/wire_format_abi.h) / [abi_constants.py](abi/abi_constants.py) | Single source of truth for AP ↔ CP `0x4000` tokens (`0xA6..0xAB`), protocol ABI 138, and `libmpr` constants |
| [lut_uipc_abi.h](abi/lut_uipc_abi.h) | `'LUT1'` 56-byte UIPC frame and DMM `0x62A` contract |
| [raw_bridge_abi.h](abi/raw_bridge_abi.h) | `appFw.so` ↔ `librawrec.so` cross-module bridge ABI (`0x8F60F00`) |
| [cp_diag_abi.h](abi/cp_diag_abi.h) | CP 64-byte diagnostic header layout |

### 2. AP Sources (`src/ap/`, Linux / AArch64, `appFw.so` + `libmpr.so`)

| File / Dir | Description |
| --- | --- |
| [ext_menu/ap_ext_menu.c](ap/ext_menu/ap_ext_menu.c) | Zero-UXC 6-profile Extended Format menu (`menu 1567`), Main1 tile, Screen 749 / Screen 212 merged lists, Setup > USB 4-row menu & `RAW Rec` interlock, Photo/Direct-Rec isolation, `0x4000` tokens (`0xA6..0xAB`), and idempotent `/dev/mem` `AV-CAM.BIN` hot-patching |
| [lut/ap_lut_uipc.c](ap/lut/ap_lut_uipc.c) | `'LUT1'` 56-byte UIPC sender, DMM `0x62A` handoff, S-Log3 Base ISO 800 (`0x4029`), and cold-boot PPLUT replay |
| [open_gate/](ap/open_gate/) | `libmpr.so` and `AV-CAM.BIN` patch offset tables (JSON) for `3.5K OG` and `S35 4K 3:2` |
| [build_ap.py](ap/build_ap.py) | Cross-compiles and builds `appFw.so` (with `--raw-plugin` enabled by default; public diffs use `--lut-storage cert-link`) and `libmpr.so` on stock Ver. 6.02 |
| [tests/](ap/tests/) | AP Unicorn & dual-ASLR QEMU regression suites (`test_ap.py`, `test_ap_ext_menu.py`, `test_ap_hs58k.py`, `test_ap_open_gate_35k.py`) |

### 3. CP Sources (`src/cp/`, RTOS / ARM Thumb-2, `CPAPP-B.BIN`)

| File / Dir | Description |
| --- | --- |
| [boot/cp_boot.S](cp/boot/cp_boot.S) / [boot/cp_mem_utils.h](cp/boot/cp_mem_utils.h) | CP boot relocation loader (`.text` trampolines + `.stream` resident payload) and freestanding memory helpers |
| [splitee/cp_splitee.c](cp/splitee/cp_splitee.c) / [cp_pipeline.c](cp/splitee/cp_pipeline.c) / [cp_ddx.c](cp/splitee/cp_ddx.c) / [cp_hooks.S](cp/splitee/cp_hooks.S) | `0x5002` / `0x0882` / `0x0822` SplitEE dual-side pipeline, Breathing Compensation L2 fix, 3.5K OG & S35 4K 3:2 geometry/EVF 3:2 auto-layout/ZPD Focus Map/tracking frame, and static bad-pixel re-projection (DDX) |
| [hs58k/cp_hs58k_catalog.c](cp/hs58k/cp_hs58k_catalog.c) / [cp_hs58k_hooks.S](cp/hs58k/cp_hs58k_hooks.S) | 32-entry private frontend catalog (Row 30 = `0x0882` 5.8K 1.2x; Row 31 = `0x0822` S35 4K 3:2), ZafSgcTable, PDAF offset correction, and SLVS-EC ESD guard |
| [vfx_mlut/cp_vfx_mlut.c](cp/vfx_mlut/cp_vfx_mlut.c) / [cp_vfx_mlut_hooks.S](cp/vfx_mlut/cp_vfx_mlut_hooks.S) | Native 17³ VFX MLUT hardware driver, 124-byte grid DMA, VSYNC routing, and S-Log3 tail-frame drain guard |
| [profiles/cp_profiles.S](cp/profiles/cp_profiles.S) | `0x4000` cross-core token capture and tear-free mode switch glue |
| [build_cp.py](cp/build_cp.py) | Cross-compiles and builds target `CPAPP-B.BIN` on stock Ver. 6.02 (all 6 extended formats + Custom LUT + 4-byte third-party lens filter bypass enabled by default) |
| [tests/](cp/tests/) | CP ARM Thumb-2 Unicorn offline regression suites (`test_cp.py`, `test_cp_ddx.py`, `test_cp_hs58k_full.py`, `test_cp_lens_unfiltered.py`, etc.) |

### 4. On-Camera Video RAW Recorder Subsystem (`src/raw_rec/`, AArch64 Plugin + Host Tools)

| File / Dir | Description |
| --- | --- |
| [build_raw_rec.py](raw_rec/build_raw_rec.py) | Cross-compiles `librawrec.so` (thin resident shell) and `librawrec_core.so` (hot-reloadable core, default USB-C SSD exFAT backend + `RAW6`) |
| [include/](raw_rec/include/) / [src/](raw_rec/src/) | `RawPluginBridge` UI/REC hooks, CP DDR → AP DMM zero-copy capture, 4 MiB ring buffer, userspace `O_DIRECT` exFAT engine, synced BWF `.WAV`, and per-frame gyro/EXIF packing |
| [host/decode_sraw.py](raw_rec/host/decode_sraw.py) / [host/raw_rec_ctl.py](raw_rec/host/raw_rec_ctl.py) | CLI SRAW v3 decoder (DNG + GCSV export) and control helper |
| [tests/test_raw_rec_offline.py](raw_rec/tests/test_raw_rec_offline.py) | Offline regression for SRAW v3 P0/P1/P2, power-loss recovery, DNG EXIF, Gyroflow GCSV, exFAT, and USB SSD FSM |

---

## Build Requirements & Reproduction

- To reproduce `appFw.so`, `libmpr.so`, and `CPAPP-B.BIN` from official Ver. 6.02 without a cross-compiler, use the zero-dependency [patch/apply.py](../patch/apply.py).
- To cross-compile from `src/` (including `librawrec.so` and `librawrec_core.so`):
  - **Toolchains**: `arm-none-eabi-gcc` (CP Thumb-2), `aarch64-linux-gnu-gcc` (AP & RAW plugin AArch64), Python 3 (`pyelftools`; offline regressions also use `unicorn` / `qemu-aarch64`).
  - **Official Baseline**: Extract your own Sony Ver. 6.02 binaries (`CPAPP-B.BIN`, `appFw.so`, `libmpr.so`, `AV-CAM.BIN`).
  - **Architecture Guides**: See [docs/technical/en/README.md](../docs/technical/en/README.md).
