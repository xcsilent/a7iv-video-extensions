# SplitEE Bad-Pixel Re-Projection (DDX) & Black-Level Pipeline

[简体中文](../splitee-ddx-and-black-level.md) | English | [Technical Index](README.md)

This guide details how `src/cp/splitee/cp_ddx.c` dynamically maps each camera's native factory and user defect tables onto both the `0x5002` (2×2 phase-preserving) and `0x0882` 5.8K (1:1 local crop) SplitEE frontends, and summarizes the four-layer BIONZ XR black-level loop.

---

## 1. SplitEE DDX Mapping Architecture (`0x5002` + `0x0882` 5.8K)

```mermaid
flowchart TD
    CAL["Per-Body Calibration Objects: Factory 0x012762A4 + User 0x01278394 (idx0: 7032x4688)"] --> MODE{"Active SplitEE Mode?"}
    MODE -- "0x5002 (4K Full / 3.5K OG / HD)" --> PHASE["2x2 Phase-Preserving Projection: phase(p) = (p // 4) * 2 + (p & 1) -> Index 25 / 26"]
    PHASE --> SORT["Non-Recursive In-Place Heapsort O(1) Stack -> Merge 4-Pixel Masks"]
    MODE -- "0x0882 (5.8K>4K / 5.8K>HD)" --> CROP["Exact 1:1 Local Crop (x - w->x, y - w->y): Left [448,702,3176,3256] Idx 27 / Right [2968,702,3264,3256] Idx 28"]
    CROP --> MONO["w->x % 4 == 0 Preserves Monotonic Order (Zero Scratch, attr=0, rm=1)"]
    SORT --> PAD["8 B Align + 0x3FFEFFE0 Sentinel + 16 B DMA Align"]
    MONO --> PAD
    PAD --> CACHE["0x56DED8 L1+L2 D-Cache Clean (DCCIMVAC + L2C Clean + DSB/ISB)"]
    CACHE --> DMA["0x24D4EC DMA Submit to HeadDdx SRAM (0x00000000..0x80000000 1:1 Map)"]
    INV["0x7DDA94 Catalog Writer / 0x7DA8B2 User Table Clear"] --> INVALID["Invalidate Both Caches -> Dynamically Rebuild on Next Entry"]
```

---

## 2. Root Cause & Stock Lookup Chain

Stock factory (`0x012762A4`) and user (`0x01278394`) defect objects contain no entries for `mode = 0x5002, flags = 0x01 / 0x02`, causing `0x319BD8` to return `300` (missing) and skip static DDX loading. Key stock hooks:
- `0x7D9DA2` (unique caller `0x7D9EA6 → 0x7D9472`): top-level DDX loader coordinator;
- `0x7DD994`: resolves `idx0` base pointer directly at object `+0x08`;
- `0x24D4EC`: DMA submission (`0x00000000..0x80000000` is 1:1 DMA-accessible from CP heap);
- `0x7DDA94`: single convergence point for all 5 stock calibration table writes (boot reload, Pixel Mapping save `0x7DBBAC`, clear `0x7DBEE8`).

---

## 3. Phase-Preserving Projection (`src/cp/splitee/cp_ddx.c`)

All 4 tables (Left/Right × Factory/User) are synthesized dynamically at runtime from **each camera's own `idx0` (`7032×4688`) table**—never hardcoded:
1. **2×2 Phase-Preserving Map**: Applies `phase(p) = (p // 4) * 2 + (p & 1)` independently to `x` and `y` to preserve Bayer RGGB phase.
2. **Split Windows & Overlap Retention**: Left `(0, 0, 2024, 2344)` (`x = 0`), Right `(1368, 0, 2148, 2344)` (`x = 1368`, local `x -= 1368`). Overlap defects (`1368 <= x < 2024`) are retained in both tables so TDL seam merging leaves zero missed pixels.
3. **O(1)-Stack Sort & Cache Coherency**: In-place heapsort merges 4-pixel block masks, aligns to 8 B + `0x3FFEFFE0` sentinel + 16 B DMA length (capped at `0x30000` / 192 KB per side), and flushes L1+L2 D-Cache via `0x56DED8` before DMA. Hardware dark-frame tests (ISO 3200, 270 frames) measured **`0`** over-threshold fixed hot pixels across left-only, overlap, and right-only zones.

---

## 3.5 `0x0882` 5.8K 1:1 SplitEE Bad-Pixel Cropping (Zero New ROM Hooks)

Because `0x0882` (`5760×3240`) operates at 1×1 full pixel resolution, it applies **exact 1:1 local window cropping `(x - w->x, y - w->y)`** (`attr = 0`, `rm = 1`), matching stock 1×1 SplitEE modes:

- **Zero New ROM Hooks**: Reuses existing `0x7D9EA6`, `0x7DDA94`, and `0x7DA8B2` hooks with a dedicated 112-byte `k58_ddx_runtime` state alongside `0x5002`.
- **Dynamic Window Tracking & Zero Scratch Allocation**: Tracks the left (`[448, 702, 3176, 3256]`, private index **`27`**) and right (`[2968, 702, 3264, 3256]`, private index **`28`**) windows passed by `0x7D9EB2`. Because `w->x` is 4-pixel aligned, 1:1 cropping preserves monotonic `(y, x >> 2)` order with zero scratch sorting buffers (~`6.9 KB` total heap).
- **Hardware Dark-Frame Verification**: Across 336 10-bit HEVC dark frames, all `1,566` factory + user calibrated defects within the ROI measured **`<= 1.125 LSB`** 3×3 residual, `0` over-threshold defects in overlap/right-only zones, zero center seam (`0.151`), and zero right-edge color cast.

---

## 4. Four-Layer Black-Level Closed Loop

Extended formats inherit BIONZ XR's stock four-layer black-level loop unchanged:
1. **Sensor Clamp** (`0x405B0C → 0x41F514`, 4-state `*(prepared + 0x61C)` = `NOTYET / D_OK / A_OK / A_D_OK`);
2. **OPB Optical Black** (`0x3F6830`, stock baseline `100 / 0x64`);
3. **Layer 0 `CamHead` OLC / KRO** (`sub_808594` 14-bit baseline `512` / 19-bit `16384`, written to `CamHead +0x4800..+0x4C94`);
4. **Downstream 6-Stage `*Ofst` + `Clp`** (`sub_805E00` symmetrically programs Left/Right `Arc/Cas/Nrv/Sig/Nrs/Lrc/Dev` offsets + `DevelopingMain Clp` & `PQD [Black]`).
