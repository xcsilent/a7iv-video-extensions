# Core Code Implementation Principles & Technical Architecture

[简体中文](../README.md) | English | [Back to Home](../../../README_EN.md)

This directory documents the software architecture, memory layout, data structures, cross-core protocols, plugin contracts, and core C/assembly pipelines behind **A7 IV Video Extensions** (targeting Sony α7 IV / CXD90057 Official Ver. 6.02).

> All addresses, struct offsets, and code flows align with the official Ver. 6.02 baseline, open main-branch sources in [src/](../../../src/README_EN.md), and fully classified JSON patch manifests (`0` unclassified) in [patch/](../../../patch/). No proprietary Sony binaries are distributed.

---

## Technical Guides Index (18 Guides)

| Technical Guide | Scope | Public Source |
| --- | --- | --- |
| [1. AP/CP Protocol, Zero-UXC Menu Injection & Mode Isolation](ap-cp-protocol-and-menu.md) | Zero-UXC dynamic menu (`menu 1567`), `State` layout, `0x4000` trailing tokens (`0xA5..0xAC`), Still/Direct-Rec isolation & `0x4063/0x40A2` delayed restore | [ap_ext_menu.c](../../../src/ap/ext_menu/ap_ext_menu.c) · [wire_format_abi.h](../../../src/abi/wire_format_abi.h) |
| [2. 5.8K Oversampled (`0x0882` Custom Frontend & Full Pipeline)](hs58k-pipeline.md) | Custom `0x0882` (`5760×3240`) frontend mount, dual PAL 50p profiles, full-frame phase AF, Focus Map padding, 1:1 bad-pixel mapping & thermal/long-rec guards | [cp_hs58k_catalog.c](../../../src/cp/hs58k/cp_hs58k_catalog.c) · [cp_hs58k_hooks.S](../../../src/cp/hs58k/cp_hs58k_hooks.S) · [cp_ddx.c](../../../src/cp/splitee/cp_ddx.c) |
| [3. CP `0x5002` SplitEE Pipeline & Breathing Compensation](cp-splitee-pipeline.md) | `k60_split5002_build`/`bind` ABI, private 16 KB stack, `4352×2904` canvas, L2 descriptor fill, PFR DMM expansion, Pin 0–3 dispatch & SplitEE DDX | [cp_splitee.c](../../../src/cp/splitee/cp_splitee.c) · [cp_pipeline.c](../../../src/cp/splitee/cp_pipeline.c) · [cp_ddx.c](../../../src/cp/splitee/cp_ddx.c) |
| [4. End-to-End 3.5K Open Gate (`3456×2304`, 3:2)](open-gate-3k5.md) | RC 3:2 bypass, `libmpr.so`/`M01.XML` sizing, idempotent `/dev/mem` `AV-CAM.BIN` hot-patching, ZPD 65×31 expansion & touch tracking mapping | [ap_ext_menu.c](../../../src/ap/ext_menu/ap_ext_menu.c) · [open_gate/](../../../src/ap/open_gate/) · [cp_pipeline.c](../../../src/cp/splitee/cp_pipeline.c) |
| [5. S35 4K 3:2 (`0x0822`) & `0x0823` Pipeline, DDX & EVF 3:2 Layout](s35-4k-32-pipeline.md) | 33-entry private catalog Row 31/32 (`5024×3350` 1.395× → `3840×2560` PAL 50p & `4672×3114` 1.50×), ZafSgcTable, 31-row ZPD, 4-side DDX & EVF 3:2 sync | [cp_hs58k_catalog.c](../../../src/cp/hs58k/cp_hs58k_catalog.c) · [cp_pipeline.c](../../../src/cp/splitee/cp_pipeline.c) |
| [6. 3.2K 100p (`0x5220`) & Full 100p Gyro/RTMD Pipeline](k32-100p-and-gyro-pipeline.md) | PAL 100p near-FF `3200×1792` (`8.96 ms`), 28 native menu/HUD icons, `280M/200M` bitrate & remaining-time alignment, CP `k58_lmb_100p_bridge` & `libmpr_gyro_100p` half-slot splitter | [libmpr_gyro_100p.c](../../../src/ap/open_gate/libmpr_gyro_100p.c) · [ap_ext_menu.c](../../../src/ap/ext_menu/ap_ext_menu.c) · [cp_hs58k_hooks.S](../../../src/cp/hs58k/cp_hs58k_hooks.S) |
| [7. Native 17³ VFX MLUT 3D-LUT & Tail-Frame Drain](vfx-mlut-3d-lut.md) | `menu_col=19` / HAITA unlock, `cert-link` (`AAA` preservation + `nflasha15` symlink `/cert/lut`), `'LUT1'` 56 B UIPC, DMM `0x62A`, 124 B grid submit & tail-frame drain | [ap_lut_uipc.c](../../../src/ap/lut/ap_lut_uipc.c) · [cp_vfx_mlut.c](../../../src/cp/vfx_mlut/cp_vfx_mlut.c) |
| [8. Dual Base ISO `800 / 3200` Cine EI & Third-Party Battery Unlock](cine-ei-dual-base-iso.md) | 4-mode Log Shooting unlock, `AP_LUT_EI_SLOT`/`EI2_SLOT`, 26-step EI contract, `'LUT1'` `op=4` `SetEiGain`, zero-bake guardrails & 4-instruction battery bypass | [build_ap.py](../../../src/ap/build_ap.py) · [ap_lut_uipc.c](../../../src/ap/lut/ap_lut_uipc.c) · [cp_vfx_mlut.c](../../../src/cp/vfx_mlut/cp_vfx_mlut.c) |
| [9. Creative Look+ (`.clk` v1) Cross-Core Color Pipeline & Fitting](custom-creative-look-pipeline.md) | `2,560 B` `CLK1` container + `1,312 B` `CLKI` icon chunk, `libclk.so` menu merge, `'CLK1'` 64×40 B UIPC, CP 3-bank seqlock 4-stage engine & offline/Pyodide fitting | [clk_abi.h](../../../src/abi/clk_abi.h) · [clk_core.c](../../../src/clk/plugin/src/clk_core.c) · [cp_clk.c](../../../src/cp/clk/cp_clk.c) |
| [10. Custom AF Subject Models (`.afm` / `AFM1 v1`) & Dual-Host Hot Reload](custom-af-model-sa07.md) | `AFM1 v1` container (`AFMI`/`AFML`/`AFMX`), 9 stock dictionary byte contracts, `libaf.so` menu merge & `AED2`+`BED` `tmpfs` hot reload | [af_abi.h](../../../src/abi/af_abi.h) · [af_core.c](../../../src/af_plugin/src/af_core.c) |
| [11. Custom SA07 AF Model Training Knowledge Base (Architecture, QAT, Pitfalls & SOP)](sa07-af-training-guide.md) | `AED2`/`BED` topology & head polarity, fixed-point zero-saturation rules, 8 QAT training rules, pitfall matrix, `Car/Airplane 2026` metrics, SOP & 4-step adaptation checklist | [sa07_af/](../../../src/sa07_af/README.md) · [pack_afm.py](../../../src/af_plugin/pack_afm.py) |
| [12. Unified AArch64 Plugin Loader (`liba7iv_loader.so`) & Monolithic Plugins](unified-plugin-loader.md) | Zero-`.init_array` deadlock-free loading, `liba7iv_loader.so` dispatching 3 monolithic `.so` plugins from `/usr/lib/`, `RawPluginBridge` chaining, subset builds & kill switches | [a7iv_plugin_abi.h](../../../src/plugin_loader/include/a7iv_plugin_abi.h) · [a7iv_loader.c](../../../src/plugin_loader/src/a7iv_loader.c) · [test_loader.py](../../../src/plugin_loader/test_loader.py) |
| [13. ISP Frontend, DMM Memory Domains & Multi-Output Pipeline](isp-and-multi-output-pipeline.md) | 4-layer ISP domain (`CamHead`→`Layer 1/2`→`Post-ISP`), AP/CP DMM pools & Unit auto-selection, `Pin 0–3` reference contract & `prepared` lifecycle | [cp_pipeline.c](../../../src/cp/splitee/cp_pipeline.c) · [cp_hooks.S](../../../src/cp/splitee/cp_hooks.S) |
| [14. Recording & Codec Backend Pipeline (MPR / AVBBC / Imola2)](recording-codec-backend.md) | `ExecReady`/`ExecEncStart`, AVBBC `0x210` queue `0x80550122` forwarding, Imola2 capabilities & 3.5K OG vs. 3.5K HD codec routing | [ap_ext_menu.c](../../../src/ap/ext_menu/ap_ext_menu.c) · [open_gate/](../../../src/ap/open_gate/) |
| [15. CP Mode Decision, State Snapshots & Tear-Free Switching](cp-mode-decision-and-sync.md) | `0x4000` dispatch & validation, `DesiredState (G)` → `Snapshot (B)` double-buffering, completion ack `0x30461D` & same-epoch RC geometry | [cp_pipeline.c](../../../src/cp/splitee/cp_pipeline.c) · [cp_profiles.S](../../../src/cp/profiles/cp_profiles.S) |
| [16. SplitEE Bad-Pixel Re-Projection (DDX) & Black-Level Pipeline](splitee-ddx-and-black-level.md) | `2×2` phase-preserving projection, overlap retention, O(1) stack heapsort & sentinel packing, cache maintenance, calibration invalidation & 4-layer black level | [cp_ddx.c](../../../src/cp/splitee/cp_ddx.c) · [cp_ddx.h](../../../src/cp/splitee/cp_ddx.h) |
| [17. SRAW v3 Binary Format & USB-C SSD Recording Architecture](sraw-v3-format-and-recording.md) | `liba7iv_loader.so` + monolithic `librawrec.so`, USB-C PD/DWC3 Host + 4 MiB `O_DIRECT` exFAT streaming, `A7M4SRAW`/`FRM3`/`RDC6`/`RAW16`/`A7M4INDX` & lossless trim | [src/raw_rec/](../../../src/raw_rec/build_raw_rec.py) · [SRAW_V3_SPEC.md](../../../tools/sraw_studio/docs/SRAW_V3_SPEC.md) |
| [18. Offline Emulation & Verification Guide (Unicorn + Dual-ASLR QEMU)](offline-emulation-testing.md) | Running ARM Thumb-2 / AArch64 Unicorn, dual-ASLR QEMU & 4-plugin multi-gate regressions without camera hardware | [src/README_EN.md](../../../src/README_EN.md) |

---

## Dual-Core & Unified Plugin Architecture

```mermaid
flowchart TB
    subgraph AP["AP: Linux / AArch64 (appFw.so + libmpr.so + 4 /usr/lib/ Plugins)"]
        M["Zero-UXC 7-Profile Menu (menu 1567) + 28 Native Icons"]
        MPR["libmpr.so: 3:2 Playback + 100p Gyro Half-Slot Splitter"]
        LUTAP["LUT & Dual Base ISO Cine EI + /usr/data/lut -> /cert/lut"]
        BATT["4-Site Third-Party Battery Bypass"]
        LOADER["liba7iv_loader.so (v1) via RawPluginBridge"]
        P_RAW["librawrec.so (v1)<br/>USB-C SSD SRAW v3"]
        P_CLK["libclk.so (v1)<br/>Creative Look+ .clk"]
        P_AF["libaf.so (v1)<br/>Custom AF .afm (tmpfs bind)"]
        M --> MPR
        LOADER --> P_RAW
        LOADER --> P_CLK
        LOADER --> P_AF
    end

    subgraph IPC["Cross-Core IPC & Shared Memory"]
        CMD4000["0x4000 Trailing Tokens (0xA5..0xAC)"]
        UIPC["Task 160 UIPC (0x92AE085A): 'LUT1' (incl. EIGAIN) + 'CLK1' Chunks"]
        LMB["50 Hz LMB Gyro/OIS Shared Ring"]
        SABIN["/usr/sabin/*.bin -> /tmp_wbshd/af_active/"]
    end

    subgraph CP["CP: RTOS / ARM Thumb-2 (CPAPP-B.BIN)"]
        BOOT["Boot Relocator -> .text + .ext_code + .stream"]
        PIPE["SplitEE (0x5002/0x5220) + 33-Entry Catalog (0x0882/0x0822/0x0823) + DDX"]
        MLUT["VFX MLUT 17^3 3D-LUT + Cine EI Monitoring Gain + Tail Drain"]
        CPCLK["CP Creative Look+ 3-Bank Seqlock (CC1/DevGma/DevLmx/DevLut)"]
        SA07["SA07 Inference Engine (AED2 / BED Dual-Host)"]
    end

    M --> CMD4000 --> PIPE
    PIPE --> LMB --> MPR
    LUTAP --> UIPC --> MLUT
    P_CLK --> UIPC --> CPCLK
    P_AF --> SABIN --> SA07
```

---

## Memory Layout & Engineering Constraints

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ AP: Linux / AArch64 (appFw.so + libmpr.so + 4 /usr/lib/ Monolithic Plugins)  │
│  ├─ Menu injection: menu=1567 / raw_page=1589 (zero UXC, zero .rela.dyn)     │
│  ├─ Dead-code slots: ext_* + lut_* / AP_LUT_EI_SLOT / AP_LUT_EI2_SLOT        │
│  ├─ Tail BSS: ext_state @ 0x8F60000, RawPluginBridge @ 0x8F60F00             │
│  ├─ libmpr.so: sub_25D6D4 (4,164 B dead slot) hosting 100p Gyro PIC splitter │
│  └─ Unified plugins: liba7iv_loader.so -> librawrec.so / libclk.so / libaf.so│
└────────────────────────────────────┬─────────────────────────────────────────┘
                                     │ UIPC / LMB / DMM / tmpfs bind-mount
┌────────────────────────────────────▼─────────────────────────────────────────┐
│ CP: RTOS / ARM Thumb-2 (CPAPP-B.BIN, VA = file_offset + 0x108000)            │
│  ├─ Boot relocator: .text (7,648 B) + .ext_code (98,304 B) + .stream         │
│  ├─ Video pipelines: 0x5002 / 0x5220 / 0x0882 / 0x0822 / 0x0823 + DDX + EVF  │
│  ├─ Color pipelines: VFX MLUT (LUT + Cine EI gain) + CP Creative Look+       │
│  └─ Compatibility: 4-byte third-party lens bypass + SA07 AED2/BED reload     │
└──────────────────────────────────────────────────────────────────────────────┘
```

### Core Engineering Invariants

1. **Zero `.rela.dyn` / Zero `.init_array`**:
   - AP firmware patches compile as freestanding AArch64 (`-fvisibility=hidden`) into verified `0-xref` dead slots and the `PT_LOAD[0]` tail with zero added dynamic relocations;
   - All 4 plugins enforce zero `.init_array` constructors and `GLIBC <= 2.25` linkage, initialized sequentially by `liba7iv_loader.so` after `dlopen()` returns;
   - CP builds as freestanding ARM Thumb-2 (no `.data`, `.bss`, or `libgcc` division helpers).
2. **Stock-Safe Interception**: When extended modes, custom LUTs, `.clk` looks, or `.afm` models are inactive, every hook falls straight through to stock behavior with zero regression in stills, playback, or S&Q.
3. **Offline Verification Gates**:
   - **CP Unicorn (Thumb-2)** covering all 7 extended formats, breathing compensation, 3:2 geometry/EVF/touch, VFX MLUT & Cine EI, CP Creative Look+, and DDX;
   - **AP Unicorn + Dual-ASLR QEMU + Plugin Gates** covering menus, Cine EI contracts, 100p gyro, unified loader, and standalone `librawrec` / `libclk` / `libaf` regressions;
   - **Fully Classified JSON Diffs**: Every patch run in [patch/](../../../patch/) belongs to one of 11 feature labels (`recording-profiles`, `hs58k`, `open-gate`, `bad-pixels`, `lut`, `raw-recorder`, `custom-creative-look`, `custom-af-model`, `battery-bypass`, `lens-af`, `shared-runtime`) with `unclassified == 0` and exact `patch/apply.py` verification.
