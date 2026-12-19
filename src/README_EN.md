# Main-Branch Core Source Code (`main` · incl. 5.8K/50p)

[简体中文](README.md) | English | [Back to Home](../README_EN.md) | [Technical Manuals](../docs/technical/en/README.md)

This directory publishes the complete AP/CP extension source code (**with 5.8K oversampled 4K/HD 50p completed and merged into `main`**), build scripts, and offline regression tests for community review, reproduction, and further research.

> **Scope**: Covers all stable `main`-branch features (XAVC HS 5.8K>4K / 5.8K>HD / 4K Full / 3.5K OG / 3.5K HD, SplitEE bad-pixel re-projection, native 17³ VFX MLUT, 4-byte third-party lens model-ID filter bypass, Breathing Compensation L2 rect reconfig fix, Photo/Direct-Rec isolation, and S-Log3 tail-frame drain protection). **No proprietary Sony firmware binaries are included.**

---

## Directory & Module Responsibilities

### 1. AP Source (`src/ap/`, Linux / AArch64, `appFw.so` + `libmpr.so`)

| File | Responsibility |
| --- | --- |
| [ap_ext_menu.c](ap/ap_ext_menu.c) | Zero-UXC standalone Extended Format submenu (`menu 1567`), Main1 tile plus Screen 749 / Screen 212 (Fn & Custom Key) merged lists, persistent restore, Photo/Direct-Rec isolation, `0x4000` tail-byte signaling, and `/dev/mem` runtime `AV-CAM.BIN` idempotent patching |
| [ap_lut_uipc.c](ap/ap_lut_uipc.c) | 56-byte `'LUT1'` UIPC sender, DMM `0x62A` shared-memory handoff, S-Log3 Base ISO 800 (`0x4029`) alignment, and cold-boot PPLUT replay |
| [hs4k_menu_format.S](ap/hs4k_menu_format.S) | AArch64 assembly bridges for AP menu and format hooks |
| [build_hs4k_ap.py](ap/build_hs4k_ap.py) | Cross-compiles, links into verified `0-xref` dead slots, and builds `appFw.so` + `libmpr.so` onto the stock Ver. 6.02 baseline (always compiles the full 6-row Extended Format menu including 5.8K; current public patch uses `--lut-storage cert-link`, paired with `data/lut -> /cert/lut` symlink in `dev/nflasha15`) |
| [plans/](ap/plans/) | 3.5K Open Gate offset tables (`libmpr.so` & `AV-CAM.BIN`, JSON) |

### 2. CP Source (`src/cp/`, RTOS / ARM Thumb-2, `CPAPP-B.BIN`)

| File | Responsibility |
| --- | --- |
| [cp_boot.S](cp/cp_boot.S) | CP boot loader helper (loads `.text` bridge region and `.stream` resident region) |
| [hs4k_splitee.c](cp/hs4k_splitee.c) / [hs4k_splitee.h](cp/hs4k_splitee.h) | `0x5002` SplitEE dual-pair builder & binder, private 16 KB stack management, Breathing Compensation L2 main descriptor (`0xBF5EC8/0xBF6A80`) fix |
| [hs4k_pipeline.c](cp/hs4k_pipeline.c) | Extended profile selection, PFR DMM expansion, Pin 0–3 sink contracts, 3.5K OG geometry / dual-screen layout / 65×31 ZPD Focus Map / rear LCD touch-tracking frame mapping |
| [hs4k_ddx.c](cp/hs4k_ddx.c) / [hs4k_ddx.h](cp/hs4k_ddx.h) | Per-body `0x5002` SplitEE left/right window bad-pixel re-projection and cache invalidation |
| [hs58k_catalog.c](cp/hs58k_catalog.c) / [hs58k_catalog.h](cp/hs58k_catalog.h) / [hs58k_hooks.S](cp/hs58k_hooks.S) / [hs58k50_geometry.py](cp/hs58k50_geometry.py) | Independent `0x0882` 5.8K oversampled (`5760×3240` → 4K/HD PAL 50p) catalog attachment, full-screen AF, native 4K Focus Map margins, and long-recording link guard |
| [vfx_mlut.c](cp/vfx_mlut.c) / [vfx_mlut_hooks.S](cp/vfx_mlut_hooks.S) | Native 17³ VFX MLUT hardware driver, Task 160 / DMAC-5 activation, `MLUT_CONFIG_ENABLE` 124-byte grid DMA, per-VSYNC output routing, and S-Log3 `a9` tail-frame drain hold |
| [hs4k_format.S](cp/hs4k_format.S) / [hs4k_hooks.S](cp/hs4k_hooks.S) / [hs4k_trace_hooks.S](cp/hs4k_trace_hooks.S) | ARM Thumb-2 ROM hook trampolines and register-preserving bridges |
| [build_hs4k_cp.py](cp/build_hs4k_cp.py) | Cross-compiles, links, and patches stock Ver. 6.02 `CPAPP-B.BIN` (always compiles the full feature set: 5.8K + all extended formats + Custom LUT + 4-byte third-party lens filter bypass) |

### 3. Offline Regression Tests (`src/tests/`)

Targeted host-side regression suites built on **Unicorn (ARM Thumb-2 / AArch64)** and **QEMU (dual-ASLR)**:
- **CP**: `test_hs4k_cp.py`, `test_hs4k_cp_profiles.py`, `test_hs4k_ddx.py`, `test_lens_unfiltered.py`, `test_opengate_lcd_refresh.py`
- **5.8K**: `test_hs58k_619.py`, `test_hs58k_ap.py`, `test_hs58k_catalog.py`, `test_hs58k_cp.py`, `test_hs58k50_geometry.py`, `test_hs58k_slvs_exception_policy.py`
- **AP**: `test_hs4k_ap.py`, `test_hs4k_ap_ext_menu.py`, `test_hs4k_ap_ext_menu.c`

---

## Build & Reproduction Notes

- To simply reproduce the three target binaries from stock Ver. 6.02 and verify SHA-256 digests with zero toolchain dependencies, use [patch/apply.py](../patch/apply.py).
- To rebuild from C/assembly sources in `src/`:
  - **Toolchains**: `arm-none-eabi-gcc` (CP Thumb-2) and `aarch64-linux-gnu-gcc` (AP AArch64), Python 3 (`pyelftools`; plus `unicorn` and `qemu-aarch64` for offline tests).
  - **Baseline**: Supply your own extracted official Sony Ver. 6.02 binaries (`CPAPP-B.BIN`, `appFw.so`, `libmpr.so`, `AV-CAM.BIN`).
  - **Architecture & Testing Guides**: See [docs/technical/en/README.md](../docs/technical/en/README.md) and [Offline Emulation Guide](../docs/technical/en/offline-emulation-testing.md).
