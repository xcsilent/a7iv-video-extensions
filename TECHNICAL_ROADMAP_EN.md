# Technical Architecture & Implementation Roadmap

[简体中文](TECHNICAL_ROADMAP.md) | English | [Back to Home](README_EN.md)

This document outlines the technical implementation routes behind **A7 IV Video Extensions** (targeting Sony α7 IV / CXD90057 on official firmware Ver. 6.02), covering AP/CP dual-core coordination, hardware imaging pipeline modifications, key bug fixes, and offline verification gates.

> All addresses and behaviors below reference the stock Ver. 6.02 baseline and the classified JSON diffs published in [patch/](patch/). **No proprietary Sony firmware binaries are redistributed.**

---

## 1. System Overview: AP / CP Dual-Core Coordination & Zero-UXC Architecture

The Sony α7 IV (CXD90057 platform) splits camera control across two processors:

- **AP (Linux / AArch64, `appFw.so` + `libmpr.so`)**: Manages UI menus, persistent settings, shooting-mode state machines, MPR container muxing (MP4 / XML), and IPC commands to the CP.
- **CP (RTOS / ARM Thumb-2, `CPAPP-B.BIN`)**: Drives CMOS sensor readout modes, the SplitEE dual-path imaging frontend, RC scaling, AF/Focus Map hardware tables, and the VFX MLUT hardware 3D-LUT engine.

### Core Design Principles

1. **Zero UXC Resource Modification**: Instead of altering Sony's large UXC menu resource archives, `appFw.so` dynamically registers a dedicated **Extended Format** page (`menu 1567`) and its three options at menu initialization (`VA 0x17379B0` / `0x1C15C18`), while intercepting menu label and standby HUD rendering.
2. **Backward-Compatible Cross-Core Signaling**:
   - Extended recording modes reuse the stock 20-byte `0x4000` configuration message by tagging a reserved tail byte (`0xA6` = 4K Full, `0xA7` = 3.5K OG, `0xA8` = 3.5K HD). When no tag is present, CP executes the unmodified stock path.
   - Custom 3D-LUTs reuse the stock UIPC transport and DMM `0x62A` shared memory via `'LUT1'` messages carrying slot indices, display toggles, and physical buffer addresses.
3. **Strict Photo & Direct-Rec Mode Isolation (enhanced in `v6.03-beta2`)**:
   - Both Photo mode and **Direct Rec** (pressing REC from Photo mode) explicitly disable Extended Format and Log Shooting by checking `g_direct_rec` and `g_still_movie_switch`, keeping still photography and direct recording isolated from Movie extensions.
   - The `0x4000` extended tag is preserved across the Movie-to-Still `pre-0x3003` transition, while returning to Movie mode lazily restores the extended profile at low-frequency configuration boundaries before `0x4063/0x40A2` and `0x40A3` are dispatched—eliminating transient APS-C crop glitches caused by `0x40A2=2` arriving ahead of `0x4000`.

---

## 2. Route 1: `0x5002` Dual-Path SplitEE Pipeline & Breathing-Compensation Support

### Problem

Stock α7 IV firmware forces a 1.5× Super 35 crop for 4K 50p / 59.94p recording. Our goal is to retain 50p / 59.94p high-frame-rate 10-bit 4:2:2 / 4:2:0 recording with a wider full-frame field of view and faster sensor readout.

### Pipeline Flow

```text
AP: Extended Format selection (0xA6 / 0xA8)
  ──▶ Clear APS-C crop state + send 0x4000 extended tag
  ──▶ CP: Select internal sensor mode 0x5002 (theoretical readout ~11.55 ms)
  ──▶ SplitEE dual-side receiver (private 16 KB stack builds family + 12 buffer slots)
  ──▶ Intermediate canvas 4352×2904 ──▶ RC scale to 3840×2160 (4K Full) / 1920×1080 (3.5K HD)
  ──▶ PFR DMM dual-slot buffer expansion (0x25B480 → 0x303600)
  ──▶ Pin 0 main record (unit 729) + Pin 1/2/3 live view (LCD / EVF / HDMI / Proxy / UVC)
```

- **Mode-Plan Equivalence Guard**: Because 4K Full, 3.5K OG, and 3.5K HD all share internal sensor mode `0x5002`, a CP equivalence hook (`VA 0x449902`) forces a full pipeline rebuild whenever the extended profile token changes, preventing stale dimensions or AF grids from carrying over across formats.
- **Breathing Compensation / Zoom Rect Reconfiguration Fix (`v6.03-beta2`)**: Enabling Focus Breathing Compensation or zoom rectangle updates triggers runtime `SplitEE` geometry reconfiguration. Previously, SplitEE's L2 main descriptors were left unpopulated on this path. `v6.03-beta2` populates the L2 main descriptors during reconfiguration so Breathing Compensation works cleanly alongside extended formats.

---

## 3. Route 2: End-to-End 3.5K Open Gate (`3456×2304`, 3:2)

Delivering a usable 3:2 Open Gate workflow requires coordinating six subsystems end to end:

1. **Zero Vertical Crop Passthrough**: When AP sends tag `0xA7`, CP sets `prepared` and RC targets to `3456×2304` and returns aspect `3:2 (2)` at both `cp_CalcRcParams` aspect queries, bypassing the stock 16:9 vertical crop.
2. **Container & Metadata Sync**: `appFw.so` and `libmpr.so` propagate `3456×2304` to encoder setup, MP4 track headers, and companion `M01.XML` `<VideoLayout>` fields so NLEs recognize native 3:2 clips automatically.
3. **Runtime Codec Hot-Patching**: Rather than modifying `AV-CAM.BIN` on flash, `appFw.so` hot-patches 5 resolution-bound checks in memory at runtime, enabling both `3456×2304` encoding and native 3:2 in-camera decoding.
4. **Dual-Screen Live View & Mixed Playback Layout**: Across Live View and playback transitions, CP dynamically updates rear LCD and EVF target rectangles between 3:2 and 16:9 according to each clip's true aspect ratio.
5. **65×31 Full-Height Focus Map & AF Grid**: While keeping the smooth 65-column Movie path (`id48=0`), the ZPD hardware table is expanded in place from 27 to **31 rows (`y0=1`, 2015 blocks)**, synced with IDT / SubOut2 and 36 AF aspect queries so AF boxes and Focus Map cover the full 3:2 top and bottom edges.
6. **Rear LCD Touch-Tracking Frame Mapping**: At `CPAPP-B.BIN VA 0x129930` (`sub_1297E8`), only when 3.5K OG is active on the `720×480` full-screen rear LCD path, the local table index is mapped from `4` (16:9) to `3` (3:2), leaving EVF, HDMI, and all other modes untouched.

---

## 4. Route 3: Extended-Format Hardware Bad-Pixel Mapping

### Root Cause

The `0x5002` SplitEE frontend splits the active sensor area into overlapping left and right windows. Stock static defect tables are indexed for single-window geometry, leaving uncorrected fixed hot pixels in dark high-ISO scenes.

### Implementation

- **Per-Body Native Calibration**: CP reads each camera's own factory and user pixel-mapping tables directly (never hardcoded or shared across bodies).
- **Split-Window Projection & Cache Invalidation**: Defect coordinates are re-projected onto the left/right SplitEE window offsets and scaling factors, and calibration caches are invalidated on extended-format transitions. Dark-frame testing at ISO 3200 (270 frames) in 4K Full and 3.5K HD measured `0` over-threshold fixed hot pixels.

---

## 5. Route 4: Native 17³ Hardware 3D-LUT (VFX MLUT) & S-Log3 Tail-Frame Drain

The CXD90057 SoC includes a hardware **17×17×17 RGB 3D-LUT engine (VFX MLUT)**, and official α7 IV 6.02 firmware already ships most of the menu infrastructure—disabled by model-column gating, stubbed AP calls, and a CP kill-switch byte. Activation spans four layers:

1. **Menu, HAITA & Persistent Storage (AP)**:
   - Unlocks `menu_col=19` (9 menu descriptors, 33 option rows, 11 HAITA permission checks with `PPLUT1–4` bounds guards) and exposes `PPLUT1–PPLUT4` in the Picture Profile table.
   - Redirects the non-existent `/usr/data/lut` path to writable persistent `/setting/lut` (with auto-mkdir), enabling persistent `User1–User16` `.cube` storage and native MP4 `ELUT`/`SONYBCUB` embedding.
2. **S-Log3 Metering & Gamut Alignment (AP)**:
   - Enabling Log Shooting disables DRO and Creative Look, applies S-Log3 ISP parameters, and aligns Base ISO to `800` (`0x4029`).
   - In PPLUT mode, the ISP source stays on S-Log3 / SG3.Cine so `S-Gamut3` user slots perform a single clean conversion via CP Look 5 `SG3CTOSG3`; cold boot, sleep wake, and playback return automatically replay the full 48,000 + 124 B user table.
3. **CP Hardware Driver & Non-Uniform Grid DMA (CP)**:
   - Clears the factory disable byte `0x0143C9F5` at boot, activates Task 160 and DMAC-5, and replaces the 5 stubbed `ddl_VfxSetMlut*` routines.
   - Adds `MLUT_CONFIG_ENABLE (0x4C334443)` to transfer the trailing **124-byte (31-word) non-uniform sampling grid** into `MLUT+0x400` via the stock DMA descriptor chain before enabling the 3D-LUT—achieving `0.996` identity slope and `0.43%` ASTIA luminance MAE on hardware.
4. **Per-Frame Output Routing & S-Log3 Tail-Frame Drain (`v6.03-beta2`)**:
   - VSYNC routing keeps `Out0` bypassed (clean 10-bit S-Log3 recording) while toggling `Out1..3` monitoring flicker-free in Log mode, and enables all four outputs in PPLUT mode.
   - **S-Log3 Tail-Frame Drain Fix (`v6.03-beta2`)**: When stopping or leaving S-Log3 / Log Shooting, the per-frame `a9` state now holds VFX MLUT routing across draining tail frames so final frames never flash flat/ungraded.

---

## 6. Transparent Builds & Offline Verification Gates

Every public update is gated by reproducible offline checks:

- **Read-Only Stock 6.02 Baseline & Fully Classified JSON Diffs**: Every byte change in `patch/*.json` is tagged (`recording-profiles`, `open-gate`, `bad-pixels`, `lut`, `shared-runtime`) with **`0` unclassified runs**, and verified byte-for-byte via the zero-dependency `patch/apply.py` script.
- **Offline Emulation Regression**: CP changes are verified on ARM Thumb-2 Unicorn tests (covering SplitEE pipeline, Breathing Compensation L2 rect reconfig, 3.5K OG geometry/Focus Map/touch-tracking, and VFX MLUT tail-frame drain); AP changes are verified on AArch64 Unicorn and dual-ASLR QEMU tests (covering menu hooks, HAITA, and Photo/Direct-Rec isolation).
- **Hook Impact & Section Budget Audits**: Automated diff audits enforce strict Hook VA boundaries and resident section budgets prior to every release.
