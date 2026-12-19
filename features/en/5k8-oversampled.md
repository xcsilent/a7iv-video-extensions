# XAVC 5.8K Oversampled (5.8K>4K 1.2x / 5.8K>HD 1.2x, PAL 50p)

[简体中文](../5k8-oversampled.md) | English | [Back to README](../../README_EN.md)

The **5.8K Oversampled** modes use an independent `0x0882` (`5760×3240`, 16:9) high-resolution pipeline in **PAL 50p** with a **`~1.22×` crop factor** relative to full-frame `7008×3942` (much wider than stock 4K 50p/60p's `1.50×` Super 35 crop), oversampling into **3840×2160 (XAVC HS 4K HEVC, 1.5× linear oversampling)** and **1920×1080 (XAVC S HD H.264 Long-GOP, 3.0× linear oversampling)**.

## Crop Factor & Oversampling Ratio Comparison

| Mode | Active Readout | Crop Factor vs. FF | Retained FOV | Oversampling Ratio | Theoretical Readout |
| --- | --- | ---: | ---: | --- | ---: |
| Stock FF 4K 25p/30p | `7008×3942` | **`1.00×`** (uncropped) | 100.0% | 1.825× linear (→ 4K) | 26.73 ms (29.97p) |
| **`5.8K>4K 1.2x` (PAL 50p)** | **`5760×3240`** | **`1.22×`** (`7008/5760 ≈ 1.217×`) | **82.2%** | **1.50× linear / 2.25× pixel (→ 4K)** | **18.90 ms** |
| **`5.8K>HD 1.2x` (PAL 50p)** | **`5760×3240`** | **`1.22×`** (`7008/5760 ≈ 1.217×`) | **82.2%** | **3.00× linear / 9.00× pixel (→ HD)** | **18.90 ms** |
| Stock S35 4K 50p/60p | `4672×2628` | **`1.50×`** (Super 35) | 66.7% | 1.217× linear (→ 4K) | 12.99 ms (59.94p) |

> Equivalent focal length examples (`~1.22×`): 24 mm ≈ **29 mm** (vs. 36 mm in stock S35); 35 mm ≈ **43 mm** (vs. 52.5 mm); 50 mm ≈ **61 mm** (vs. 75 mm).

## Live Detail & Field-of-View Comparison (3.5K Full vs. 5.8K 1.22×)

Matched **4K 50p HEVC 4:2:2 10-bit** (Rec.709, ~97 Mb/s) comparison (`C0339` 3.5K Full vs. `C0340` 5.8K 1.217× oversampled; frame 300 lossless PNG crops aligned via homography to equal subject size, median edge-gradient increase across 27 frame pairs):

![3.5K Full vs. 5.8K Oversampled 200% lossless detail comparison](../../assets/3k5-vs-5k8-detail-comparison.png)

| Measured Region | Downscale 5.8K Match | Upscale 3.5K Match |
| --- | ---: | ---: |
| Fine bottom text | **+21.9%** | **+25.7%** |
| Notice body copy | **+15.0%** | **+17.4%** |
| Icons & diagonals | **+12.4%** | **+14.9%** |

![3.5K Full 1.00x vs. 5.8K Oversampled 1.22x field-of-view comparison](../../assets/3k5-vs-5k8-fov-comparison.jpg)

> Notes: Edge strength measures normalized 3×3 Sobel gradient ratio (median of 27 pairs); mean Cb/Cr color difference on body copy at t = 6 s is under 1 10-bit code value.

## Extended Profiles Overview

| Menu Name | Main1 Tile | HUD Label | Base Codec | Target Output | Standard & Frame Rate |
| --- | --- | --- | --- | --- | --- |
| **`XAVC HS 5.8K>4K 1.2x`** | `5.8K>4K 1.2x` | `4K 5.8K` | XAVC HS 4K (10-bit HEVC) | `3840×2160` (16:9, oversampled from `5760×3240`) | PAL 50p |
| **`XAVC S 5.8K>HD 1.2x`** | `5.8K>HD 1.2x` | `HD 5.8K` | XAVC S HD (H.264 Long-GOP, native icon) | `1920×1080` (16:9, oversampled from `5760×3240`) | PAL 50p |

## Usage & Key Specifications

- **Menu Path, Standard & Mapping**: Active in **PAL (50p)** mode only. Set **NTSC/PAL Selector** to PAL, switch to Movie mode, and select **`XAVC HS 5.8K>4K 1.2x`** (`format = 6`, CP token `0xA9`) or **`XAVC S 5.8K>HD 1.2x`** (`format = 8`, CP token `0xAA`) under `Shooting → Image Quality → Extended Format` (or the **Main1** tile). Both run on the independent `0x0882` frontend (theoretical sensor readout ~`18.90 ms`).
- **Record Settings (100% Native Bitrate Tiers)**:
  - **`XAVC HS 5.8K>4K 1.2x`**: Reuses all 5 native XAVC HS 4K (PAL 50p) 10-bit HEVC tiers (`200M 4:2:2`, `150M 4:2:0`, `100M 4:2:2`, `75M 4:2:0`, `45M 4:2:0`); V60/V90 SD or CFexpress Type A recommended.
  - **`XAVC S 5.8K>HD 1.2x`**: Reuses all 3 native XAVC S HD (PAL 50p) H.264 tiers (`50M 4:2:2 10-bit`, `50M 4:2:0 8-bit`, `25M 4:2:0 8-bit`); V30+ SD suffices.
- **AF, Focus Map & LUTs**: Supports full-frame phase-detect AF and native 4K Focus Map margins, running concurrently with S-Log3 and native custom 3D-LUT monitoring or PPLUT direct output.

## Patch Locations & Implementation Summary

| Component & Location | Role & Details |
| --- | --- |
| `appFw.so` · `ap_ext_menu.c` (`ITEM_58K_4K = 5597`, `ITEM_58K_HD = 5598`, `0x18A5AFC`) | Extends the Zero-UXC Extended Format submenu with both 5.8K entries (5 extended profiles total, using native `XAVC S HD` `format = 8` + icon template for `5.8K>HD`), adds the Main1 tile and Main-tab Screen 749 merge, signals `0xA9`/`0xAA` via `0x4000`, and retains Photo / Direct-Rec isolation. |
| `CPAPP-B.BIN` · `hs58k_catalog.c`, `hs58k_hooks.S` (VA `0x255988`, `0x255FE4`, `0x2562E4`, `0x89B9EA`, `0xA24E68`, `0xC98314`) | Dynamically attaches an independent row-30 `0x0882` (`5760×3240`) catalog entry without altering stock entries 0..29 or `0x5002`; `k60_preview_cache_key` mixes in the mode code to prevent `0x0882`/`0x5002` SplitEE cache collisions. |
| `CPAPP-B.BIN` · VA `0x457C9C`, `0x93D37A`, `0x9452C4` | Configures dedicated `0x0882` AF timing, full-screen phase-detect AF coverage, and native 4K Focus Map margins (`[3, 2, 74, 41]`). |
| `CPAPP-B.BIN` · VA `0x3459BC` | `0x0882`-scoped long-recording link exception guard preventing stalls or unexpected resets during extended recording. |
| `CPAPP-B.BIN` · `hs4k_ddx.c` (reusing `0x7D9EA6` / `0x7DDA94` / `0x7DA8B2`, zero new ROM hooks) | **`0x0882` 1:1 SplitEE bad-pixel mapping**: Dynamically tracks the left (`[448, 702, 3176, 3256]`, index `27`) and right (`[2968, 702, 3264, 3256]`, index `28`) SplitEE windows, crops per-body factory and user tables 1:1 with zero scratch allocation, cleans L1+L2 D-Cache, and submits via stock DMA (see [Bad-Pixel Mapping](bad-pixels.md)). |

**Validation Scope**: Development hardware tests verified zero-defect 648-frame `5760×3240 → 3840×2160` 50p recording, full-screen phase-detect AF, native 4K Focus Map alignment, concurrent custom 3D-LUTs, and **336-frame dark-frame bad-pixel validation** (all `1,566` factory + user calibrated defects within ROI measured `<= 1.125 LSB` 3×3 residual, `0` over-threshold points in overlap/right-only zones, zero center seam and zero right-edge color cast); full offline Unicorn regressions and strict section budgets passed. Extended multi-minute thermal stability should still be verified on your spare test body.
