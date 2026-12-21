# Core Code Implementation Principles & Technical Architecture

[简体中文](../README.md) | English | [Back to Home](../../../README_EN.md)

This directory documents the **memory layouts, data structures, cross-core IPC protocols, hardware registers, and core C/assembly implementation principles** behind **A7 IV Video Extensions** (targeting Sony α7 IV / CXD90057 on official firmware Ver. 6.02).

> All addresses, struct offsets, and logic below correspond to the stock Ver. 6.02 baseline, the open `main` source code in [src/](../../../src/README_EN.md), and the fully classified JSON diffs in [patch/](../../../patch/) (`0` unclassified runs). No proprietary Sony firmware binaries are redistributed.

---

## Technical Deep-Dive Index

| Guide | Core Topics Covered | Source Code |
| --- | --- | --- |
| [1. AP/CP Protocol, Zero-UXC Menu Injection & Mode Isolation](ap-cp-protocol-and-menu.md) | Zero-UXC dynamic menu registration (`menu 1567`), `State` layout, `0x4000` tail-byte tokens (`0xA6..0xAA`), Photo & Direct-Rec isolation, lazy restore before `0x4063/0x40A2` | [ap_ext_menu.c](../../../src/ap/ext_menu/ap_ext_menu.c) · [hs4k_menu_format.S](../../../src/ap/ext_menu/ap_ext_menu.c) |
| [2. 5.8K Oversampled (`0x0882` Custom Frontend & Full Pipeline)](hs58k-pipeline.md) | Custom `0x0882` (`5760×3240`) frontend attachment, PAL 50p dual profiles, full-screen AF, native 4K Focus Map margins, `0x0882` 1:1 DDX & long-rec link guard | [hs58k_catalog.c](../../../src/cp/hs58k/cp_hs58k_catalog.c) · [hs58k_hooks.S](../../../src/cp/hs58k/cp_hs58k_hooks.S) · [hs4k_ddx.c](../../../src/cp/splitee/cp_ddx.c) |
| [3. CP `0x5002` SplitEE Pipeline, Breathing Comp & Bad-Pixel Mapping](cp-splitee-pipeline.md) | `k60_split5002_build`/`bind` ABI, private 16 KB stack, `4352×2904` intermediate canvas, L2 main descriptor (`0xBF5EC8/0xBF6A80`) fix, PFR DMM expansion, Pin 0–3 sinks & defect re-projection | [hs4k_splitee.c](../../../src/cp/splitee/cp_splitee.c) · [hs4k_pipeline.c](../../../src/cp/splitee/cp_pipeline.c) · [hs4k_ddx.c](../../../src/cp/splitee/cp_ddx.c) |
| [3. End-to-End 3.5K Open Gate (`3456×2304`, 3:2)](open-gate-3k5.md) | RC 3:2 aspect bypass, `libmpr.so` / `M01.XML` sync, `/dev/mem` idempotent runtime `AV-CAM.BIN` hot-patching (16 sites), 65×31 ZPD in-place expansion & `sub_1297E8` touch-tracking frame mapping | [ap_ext_menu.c](../../../src/ap/ext_menu/ap_ext_menu.c) · [plans/](../../../src/ap/open_gate/) · [hs4k_pipeline.c](../../../src/cp/splitee/cp_pipeline.c) |
| [4. S35 4K 3:2 (`0x0822`) Pipeline, DDX & EVF 3:2 Layout](s35-4k-32-pipeline.md) | 32-entry catalog Row 31 (`4672×3114` → `4336×2890` → `3840×2560` PAL 50p), ZafSgcTable, 31-row ZPD, 4-side DDX (tables 29/30), EVF 3:2 Focus Map & tracking frame sync | [cp_hs58k_catalog.c](../../../src/cp/hs58k/cp_hs58k_catalog.c) · [cp_pipeline.c](../../../src/cp/splitee/cp_pipeline.c) |
| [5. Native 17³ VFX MLUT Hardware 3D-LUT & Tail-Frame Drain](vfx-mlut-3d-lut.md) | `menu_col=19` / HAITA unlock, `cert-link` (`AAA` layer ID preservation + `nflasha15` `/cert/lut` symlink), 56-byte `'LUT1'` UIPC frames, DMM `0x62A` phys mapping, `MLUT_CONFIG_ENABLE` 124-byte grid DMA, VSYNC routing & S-Log3 `a9` drain hold | [ap_lut_uipc.c](../../../src/ap/lut/ap_lut_uipc.c) · [vfx_mlut.c](../../../src/cp/vfx_mlut/cp_vfx_mlut.c) |
| [6. ISP Frontend, DMM Memory Domains & Multi-Output Pipeline](isp-and-multi-output-pipeline.md) | Four ISP hardware layers (`CamHead`→`Layer 1/2`→`Post-ISP`), separate AP/CP DMM pools & unit selection, `Pin 0–3` per-pin shared references & `prepared` pool lifetime | [hs4k_pipeline.c](../../../src/cp/splitee/cp_pipeline.c) · [hs4k_hooks.S](../../../src/cp/splitee/cp_hooks.S) |
| [7. Recording & Codec Backend Pipeline (MPR / AVBBC / Imola2)](recording-codec-backend.md) | `ExecReady`/`ExecEncStart`, AVBBC `0x210` queue `0x80550122` forwarding, Imola2 hardware VCD limits, and why 3.5K OG vs. 3.5K HD differ | [ap_ext_menu.c](../../../src/ap/ext_menu/ap_ext_menu.c) · [plans/](../../../src/ap/open_gate/) |
| [8. CP Mode Decision, State Snapshots & Tear-Free Switching](cp-mode-decision-and-sync.md) | `0x4000` dispatch & combo validation, `DesiredState (G)` → `Snapshot (B)` double-buffered copy, completion callback `0x30461D` & RC generation consistency | [hs4k_pipeline.c](../../../src/cp/splitee/cp_pipeline.c) · [hs4k_format.S](../../../src/cp/profiles/cp_profiles.S) |
| [9. SplitEE Bad-Pixel Re-Projection (DDX) & Black-Level Pipeline](splitee-ddx-and-black-level.md) | `2×2` phase-preserving projection, overlap retention, O(1)-stack heapsort & sentinel packing, L1+L2 D-Cache clean, writer invalidation & 4-layer black-level loop | [hs4k_ddx.c](../../../src/cp/splitee/cp_ddx.c) · [hs4k_ddx.h](../../../src/cp/splitee/cp_ddx.h) |
| [10. SRAW v3 Binary Format & USB-C SSD Recording Architecture](sraw-v3-format-and-recording.md) | `RawPluginBridge` thin-shell / hot-reload plugin, USB-C PD/DWC3 Host + 4 MiB `O_DIRECT` exFAT streaming, open `A7M4SRAW`/`FRM3`/`RDC6`/`RAW16`/`A7M4INDX` container & lossless trim spec | [tools/sraw_studio/](../../../tools/sraw_studio/README_EN.md) · [SRAW_V3_SPEC.md](../../../tools/sraw_studio/docs/SRAW_V3_SPEC.md) |
| [11. Offline Emulation & Verification Guide (Unicorn + QEMU)](offline-emulation-testing.md) | Running ARM Thumb-2 / AArch64 Unicorn and dual-ASLR QEMU regression suites on host without camera hardware | [src/tests/](../../../src/README.md) |

---

## Dual-Core System Architecture

```mermaid
flowchart TB
    subgraph AP["AP: Linux / AArch64 (appFw.so + libmpr.so)"]
        M["Zero-UXC Dynamic Menu (menu 1567)"]
        ISO["Photo/Direct-Rec Isolation & Lazy Restore"]
        MPR["libmpr.so + M01.XML 3:2 Sync"]
        AVP["/dev/mem Idempotent AV-CAM.BIN Hot-Patch"]
        LUTAP["LUT Menu/HAITA + /usr/data/lut -> /cert/lut + S-Log3 ISP"]
        M --> ISO
        M --> MPR
        M --> AVP
    end

    subgraph IPC["Cross-Core IPC & Shared DRAM"]
        CMD4000["0x4000 Tail Token (0xA6 / 0xA7 / 0xA8)"]
        CMD4063["0x4063 / 0x40A2 / 0x4029 / 0x4056"]
        UIPC["'LUT1' 56 B UIPC (QID 0x92AE085A) + DMM 0x62A"]
    end

    subgraph CP["CP: RTOS / ARM Thumb-2 (CPAPP-B.BIN)"]
        BOOT["Boot Loader -> .text (7712 B) + .stream (15344 B)"]
        SPLIT["0x5002 SplitEE Dual Builder + L2 Main Desc"]
        BPC["SplitEE Per-Body Defect Re-Projection"]
        OG["3.5K OG Geometry + ZPD 65x31 + Touch Frame"]
        MLUT["Task 160 + DMAC-5 + 124 B Grid DMA + VSYNC"]
        SPLIT --> BPC
        SPLIT --> OG
        OG --> MLUT
    end

    ISO --> CMD4000
    ISO --> CMD4063
    LUTAP --> CMD4063
    LUTAP --> UIPC
    CMD4000 --> SPLIT
    CMD4063 --> SPLIT
    CMD4063 --> MLUT
    UIPC --> MLUT
```

---

## Dual-Core Division & Resident Memory Map

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ AP: Linux / AArch64 (appFw.so + libmpr.so)                                   │
│  ├─ Dynamic Menu: menu=1567 / raw_page=1589 (Zero UXC edits, Zero .rela.dyn) │
│  ├─ Verified 0-xref Dead Slots: ext_init / ext_display / ext_callbacks /     │
│  │    ext_wire + lut_main / lut_isp / lut_iso / lut_sync (0x3137FE0+)        │
│  ├─ Owned Tail BSS: ext_state @ 0x8F60000 (<=4 KB), g_lut_isp_state @ 0x8F5FFD0│
│  └─ IPC: 0x4000 tail token (0xA6/A7/A8) · 'LUT1' UIPC (QID 0x92AE085A)       │
└────────────────────────────────────┬─────────────────────────────────────────┘
                                     │ UIPC / Infra Exec / DMM 0x62A Shared DRAM
┌────────────────────────────────────▼─────────────────────────────────────────┐
│ CP: RTOS / ARM Thumb-2 (CPAPP-B.BIN, VA = file_offset + 0x108000)            │
│  ├─ Boot Loader Helper: 0x1044110..0x10441E0 -> .text @ 0x10441E0 (7712 B)   │
│  ├─ Main Logic & State: .stream @ 0x1564410..0x1568000 (15344 B, no libgcc)  │
│  ├─ SplitEE Pipeline: 0x5002 dual frontend + L2 main desc + Pin 0–3 + BPC    │
│  └─ VFX MLUT Driver: Task 160 + DMAC-5 + 124 B grid DMA + per-VSYNC routing  │
└──────────────────────────────────────────────────────────────────────────────┘
```

### Engineering Constraints & Offline Verification Gates

1. **Zero `.rela.dyn` & Freestanding Toolchains**:
   - AP patches compile as freestanding AArch64 (`-fvisibility=hidden`) linked into verified `0-xref` dead slots and `PT_LOAD[0]` tail without adding dynamic relocations.
   - CP patches compile as freestanding ARM Thumb-2 (no `.data`, no `.bss`, no `libgcc` division helpers), mapping all persistent words explicitly into `.stream`.
2. **Stock-Path Passthrough**: Every ROM/ELF hook falls straight through to unmodified stock behavior when extended formats and custom LUTs are inactive.
3. **Automated Offline Regression**:
   - **CP Unicorn (Thumb-2)** covers SplitEE construction, Breathing Compensation L2 rect reconfig, 3.5K OG geometry/Focus Map/touch-tracking, and VFX MLUT init/DMA/tail-frame drain.
   - **AP Unicorn + Dual-ASLR QEMU** covers menu injection, frame-rate guards, Photo/Direct-Rec isolation, and S-Log3 Base ISO 800 sync.
   - **Classified JSON Audit**: Every diff run in [patch/](../../../patch/) is tagged (`recording-profiles`, `open-gate`, `bad-pixels`, `lut`, `shared-runtime`) with `0` unclassified entries and byte-identical `patch/apply.py` rebuild verification.
