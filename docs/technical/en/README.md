# Core Code Implementation Principles & Technical Architecture

[简体中文](../README.md) | English | [Back to Home](../../../README_EN.md)

This directory documents the **memory layouts, data structures, cross-core IPC protocols, hardware registers, and core C/assembly implementation principles** behind **A7 IV Video Extensions** (targeting Sony α7 IV / CXD90057 on official firmware Ver. 6.02).

> All addresses, struct offsets, and logic below correspond to the stock Ver. 6.02 baseline and the fully classified JSON diffs in [patch/](../../../patch/) (`0` unclassified runs). No proprietary Sony firmware binaries are redistributed.

---

## Technical Deep-Dive Index

| Guide | Core Topics Covered |
| --- | --- |
| [1. AP/CP Protocol, Zero-UXC Menu Injection & Mode Isolation](ap-cp-protocol-and-menu.md) | Zero-UXC dynamic menu registration (`menu 1567`), `State` layout, `0x4000` tail-byte tokens (`0xA6/0xA7/0xA8`), Photo & Direct-Rec isolation, lazy restore before `0x4063/0x40A2` |
| [2. CP `0x5002` SplitEE Pipeline, Breathing Comp & Bad-Pixel Mapping](cp-splitee-pipeline.md) | `k60_split5002_build`/`bind` ABI, private 16 KB stack, `4352×2904` intermediate canvas, L2 main descriptor (`0xBF5EC8/0xBF6A80`) fix, PFR DMM expansion, Pin 0–3 sinks & defect re-projection |
| [3. End-to-End 3.5K Open Gate (`3456×2304`, 3:2)](open-gate-3k5.md) | RC 3:2 aspect bypass, `libmpr.so` / `M01.XML` sync, `/dev/mem` idempotent runtime `AV-CAM.BIN` hot-patching (16 sites), 65×31 ZPD in-place expansion & `sub_1297E8` touch-tracking frame mapping |
| [4. Native 17³ VFX MLUT Hardware 3D-LUT & Tail-Frame Drain](vfx-mlut-3d-lut.md) | `menu_col=19` / HAITA unlock, `/setting/lut` redirect, 56-byte `'LUT1'` UIPC frames, DMM `0x62A` phys mapping, `MLUT_CONFIG_ENABLE` 124-byte grid DMA, VSYNC routing & S-Log3 `a9` drain hold |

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
