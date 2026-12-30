# 3.2K 100p (`0x5220`) & Full 100p Gyro/RTMD Pipeline

[简体中文](../k32-100p-and-gyro-pipeline.md) | English | [Back to Technical Index](README.md)

> [!NOTE]
> Verified on hardware and covered by offline CP/AP Unicorn & QEMU regressions; synced into the public `patch/*.json` manifests and [src/](../../../src/README_EN.md).

This guide explains the end-to-end software pipeline of **3.2K 100p (`XAVC HS 3.2K 100p`, mode `0x5220`, cross-core token `0xAC`)**: near-full-frame **`3200×1792` 10-bit 4:2:2 HEVC** in PAL 100p (`~8.96 ms` theoretical readout, `~1.095×` crop), AP bitrate/remaining-time/icon menu alignment, CP `k58_lmb_100p_bridge`, the `libmpr.so` **50 Hz → 100 fps half-slot gyro/RTMD splitter**, and automatic readout-time lookup in `SRAW Studio`.

---

## 1. End-to-End Data Flow

```mermaid
flowchart LR
    AP["AP: menu 1567 Profile 7<br/>Token 0xAC · 280M/200M<br/>28 Native Menu/HUD Icons"] --> CP["CP: Mode 0x5220 (PAL 100p)<br/>6400x3584 2x2 -> 3200x1792<br/>2x2 Phase-Preserving DDX + k58_lmb_100p_bridge"]
    CP --> ENC["Imola2 HEVC Encode<br/>3200x1792 100p 4:2:2 10-bit<br/>mpr_og_flag = 3"]
    CP --> LMB["50 Hz (20 ms) LMB Ring<br/>4 IMU Bursts + OIS/IBIS"]
    LMB --> MPR["libmpr.so: libmpr_gyro_100p<br/>4 PIC Hooks (sub_25D6D4)<br/>Even/Odd 10 ms Half-Slot Synth"]
    MPR --> RTMD["MP4 RTMD Track<br/>Full 100 fps Gyro Metadata"]
```

---

## 2. AP Menu, Bitrate Alignment & Native Icons

### 2.1 Profile 7 & Region Constraints
- **Menu Integration**: [ap_ext_menu.c](../../../src/ap/ext_menu/ap_ext_menu.c) mounts `XAVC HS 3.2K 100p` in the zero-UXC dynamic menu (`menu 1567`), Main1 File Format tile, and Screen 212 / Fn SubBelt merged lists. It requires **PAL** mode and automatically isolates or exits when switching to NTSC, Still, Direct Movie, or S&Q.
- **28 Native Bitmap Icons**: [gen_ext_icons.py](../../../src/ap/ext_menu/gen_ext_icons.py) packs 28 menu, HUD, and Main1 normal/selected PNG icons (under [src/ap/ext_menu/icons/](../../../src/ap/ext_menu/icons/)) into [ap_ext_icons.h](../../../src/ap/ext_menu/ap_ext_icons.h) for crisp native rendering across all 7 extended formats.
- **Fn SubBelt / Screen 212 Cancel Guard**: `ext_bb_cancel_guard` (`0x1C15604`) and `ext_bb_selected_item` hooks prevent pressing `MENU` to cancel in the Fn SubBelt from erroneously reverting an active extended format to a stock mode.

### 2.2 Record Setting (`280M / 200M`) & Remaining Time Alignment
- When 3.2K 100p is active, AP presents matching **`100p 280M 4:2:2 10bit`** / **`100p 200M 4:2:0 10bit`** Record Setting entries and aligns HUD frame-rate labeling and remaining recording-time estimation with actual encoder output.
- AP writes **`3`** to the shared `mpr_og_flag` byte (`libmpr.so` `+0x45EE80`) to signal a 3.2K 100p session (`0 = standard`, `1 = 3.5K OG`, `2 = S35 4K 3:2`, `3 = 3.2K 100p`).

---

## 3. CP `0x5220` Pipeline & LMB Bridge

- **Readout Geometry**: `0x5220` reads a `6400×3584` active region in `2×2` phase-preserving mode to output `3200×1792` (16:9, `~1.095×` crop) with ~`8.96 ms` theoretical active readout inside the `10.00 ms` PAL 100p frame period.
- **Bad-Pixel Mapping**: Reuses the `0x5002`-family **2×2 phase-preserving static defect re-projection (DDX)** and calibration cache invalidation tuned for the `6400×3584` crop window.
- **LMB 100p Bridge (`k58_lmb_100p_bridge`)**: Hooked in [cp_hs58k_hooks.S](../../../src/cp/hs58k/cp_hs58k_hooks.S) (`0x476066`) so CP keeps feeding 50 Hz (20 ms) LMB packets containing all 4 IMU bursts plus OIS/IBIS samples during `0x5220` 100p recording.

---

## 4. `libmpr.so` 100p Gyro/RTMD Half-Slot Splitter

Stock `libmpr.so` only opens LMB channel 0 at `≤ 60p`, disabling gyro metadata at stock FHD 100p/120p. [libmpr_gyro_100p.c](../../../src/ap/open_gate/libmpr_gyro_100p.c) compiles to `1,272 B` of pure PIC, zero-relocation code linked into the verified `0-xref` dead printer `sub_25D6D4` (`0x25D6D4..0x25E718`, `4,164 B` capacity, zero ELF header changes) using 4 hooks:

| Hook & Address | Role & Safety Boundary |
| :--- | :--- |
| **`mpr_hook_lmb_fps_gate`** (`0x109CD0`) | Permits LMB channel 0 when `fps == 100` and (`og_flag == 3` or active session `lmb_state != 0`). Checking `lmb_state` guarantees clean teardown even if AP switches modes before `StreamWorker` finishes stopping; stock FHD 100p remains untouched. |
| **`mpr_hook_lmb_sync_vfc`** (`0x1093E0`) | Clears bit 0 of batch start/end VFC when `FrameRate == 8` (100p) so paired even/odd frames `(sysv_vfc<<8)|0` and `(sysv_vfc<<8)|1` match the same 50 Hz LMB slot. |
| **`mpr_hook_fetch_lmb_100p`** (`0x109404`) | Peeks the 50 Hz `20 ms` LMB slot (with 1-slot dropped-odd catchup) and synthesizes a clean `10 ms` half-slot in the unused `xavcsMovieMeta+0xF0` scratch buffer: halves `frame_ms` (`20.0 → 10.0 ms`), routes IMU bursts `0..1` & OIS/IBIS `0..1` to even frames and bursts `2..3` & `-10000 µs`-shifted OIS/IBIS `2..3` to odd frames, and synthesizes a clamped odd-frame VSYNC sample marker to prevent downstream divide-by-zero NaNs. |
| **`mpr_hook_lmb_pop_100p`** (`0x10A924`) | Skips popping the LMB ring head on even 100p frames so the paired odd frame consumes the second half before advancing the ring. |

---

## 5. Post-Production Integration

- **Gyroflow / Catalyst**: Recorded MP4 files carry standard Sony RTMD tracks usable directly in Gyroflow and Catalyst Browse at 100 fps.
- **SRAW Studio Automatic Readout Lookup**: `default_readout_ms()` in [tools/sraw_studio/src/gyro.rs](../../../tools/sraw_studio/src/gyro.rs) and [srawfs.rs](../../../tools/sraw_studio/src/bin/srawfs.rs) automatically supplies per-mode theoretical readout durations (`0x5220 = 8.961 ms`, `0x5002 = 11.551/11.563 ms`, `0x0882 = 18.898 ms`, `0x0822 = 16.566/16.586 ms`, `0x0823 = 15.398/15.414 ms`) when mounting or exporting `.gcsv`.
