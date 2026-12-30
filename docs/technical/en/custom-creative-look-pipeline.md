# Creative Look+ (`.clk` v1) Cross-Core Color Pipeline, Container & Offline Fitting

[简体中文](../custom-creative-look-pipeline.md) | English | [Back to Technical Index](README.md)

> [!NOTE]
> Verified on hardware across Still & Movie modes and covered by offline CP/AP regressions ([test_cp_clk.py](../../../src/cp/tests/test_cp_clk.py), [test_clk.py](../../../src/clk/test_clk.py), [test_clk_plugin.py](../../../src/clk/test_clk_plugin.py)); `libclk.so` (`v1`) is bundled in [patch/plugins/](../../../patch/plugins/manifest.json).

This guide explains the cross-core software architecture of **Creative Look+ (`.clk` v1)**: the fixed `2,560 B` binary recipe container and optional `1,312 B` icon chunk, the monolithic AP plugin `libclk.so`, the chunked `'CLK1'` UIPC protocol, the tear-free 3-bank CP color pipeline, and the offline/in-browser fitting converter.

---

## 1. End-to-End Data Flow

```mermaid
flowchart LR
    CARD["SD / CFA Card<br/>PRIVATE/SONY/PRO/CLK/<br/>or SONY/PRO/CLK/"] --> PLUGIN["AP: libclk.so (v1)<br/>Verify CRC-32 & Import to /cert/clk/<br/>Merge Into Stock Creative Look + Fn + Main1"]
    PLUGIN -->|"64 x 40 B Chunked 'CLK1' UIPC<br/>OP_CHUNK -> OP_COMMIT / OP_OFF"| SHM["CP: 3-Bank Ring Control Block (CLKB)<br/>Odd/Even Seqlock + 8 Per-TCB Shadow Slots"]
    SHM --> CC1["CC1 3x8 Chroma Phase/Gain Deltas"]
    SHM --> LMX["DevLmx 3-Illuminant x 16-Sector Matrix<br/>+ Monochrome Suppression"]
    SHM --> GMA["DevGma 572 B Tone Curve"]
    SHM --> LUT["DevLut 5x9x9 YCbCr 3D-LUT<br/>(Clamped Slot 3 Commit)"]
```

---

## 2. `.clk` v1 Container Format ([clk_abi.h](../../../src/abi/clk_abi.h))

A `.clk` file consists of a fixed **`2,560 B`** (`0xA00`, 5 sectors) `CLK1` recipe payload plus an optional trailing **`1,312 B`** (`0x520`) `CLKI` custom icon chunk (max `3,872 B`):

### 2.1 `CLK1` Primary Payload (`a7iv_clk_recipe_v1_t`, `2,560 B`)

| Offset | Size | Field | Description |
| --- | ---: | :--- | :--- |
| `+0x000` | `8 B` | `magic / version / flags` | `"CLK1"`, version `1`, enable bitmask (`bit0..7`: `DevGma / DevLmx / DevLut / DevLut_SD / CC1 / 3-illum LMX / Monochrome / Default Sliders`) |
| `+0x008` | `24 B` | `name[24]` | NUL-padded UTF-8 in-camera display name |
| `+0x020` | `15 B` | `hw_profile / base_look_id / gain_y / gain_c / default_strength / slider_mask / sliders[8]` | Target profile `0x0704` (A7 IV), fallback native Creative Look & EXIF baseline, Q7 luma/chroma gains, default strength, and 8 stock slider defaults |
| `+0x03C` | `4 B` | `crc32` | IEEE CRC-32 covering `[0..0x3C)` and `[0x40..0xA00)` |
| `+0x040` | `48 B` | `cc1[3][8]` | 3 illuminants (`B`, `A1-B`, `A2-B`) × 8 `int16` chroma phase/gain deltas |
| `+0x070` | `576 B` | `devlmx[3][96]` | 3 illuminants × 16 hue sectors × 6 `int16` (Q10) color matrices |
| `+0x2B0` | `572 B` | `devgma[572]` | 129-node tone curve table, 12-byte segment shifts, and 44-byte tail metadata |
| `+0x4EC` | `1,215 B` | `devlut[3][405]` | Planar `5×9×9` `dY / dCb / dCr` signed offsets (clamped to `[-64, +63]`) |

### 2.2 Optional `CLKI` Icon Chunk (`a7iv_clk_icon_chunk_v1_t`, `1,312 B`)
- `70×35` pixel bitmap centered inside an `80`-pixel aligned buffer (`xoff = 5`) using 4-bit 16-color dual RGBA4444 palettes (`pal_norm[16]` + `pal_sel[16]`) with an independent IEEE CRC-32. When omitted, AP falls back to a clean high-contrast text badge.

---

## 3. Monolithic AP Plugin (`libclk.so` v1)

- **Native Menu Merge**: Loaded by `liba7iv_loader.so` at boot, [clk_core.c](../../../src/clk/plugin/src/clk_core.c) merges up to **47** imported `.clk` looks directly into Sony's stock `Creative Look` menu (`raw_page=498 / ui_id=486`, appended immediately after the 18 stock looks) so Main Menu, Main1 tile, Fn menu, and custom keys all share one unified list, plus a `Manage Creative Look` submenu (Import Slot 1 / Slot 2, Sync, Delete).
- **Lossless Slider Slot Borrowing**: Active `.clk` looks reuse the `ST` slider slot (Slot 0) for Sony's 8 fine-tune sliders, backing up and restoring `ST` losslessly whenever switching back to stock looks; stock `FL2 / FL3` (Slots 16/17) remain completely untouched.
- **Dual-Slot Import & Persistence**: Scans `PRIVATE/SONY/PRO/CLK/` (SD) and `SONY/PRO/CLK/` (CFA) across Slot 1 and Slot 2, validates magic/size/CRC-32, persists looks under `/cert/clk/` + `active.state`, and automatically replays the active recipe after card removal or cold boot.

---

## 4. Chunked `'CLK1'` Protocol & Tear-Free CP Engine

### 4.1 Chunked UIPC Transfer
AP streams each `2,560 B` recipe over Task 160 UIPC (`0x92AE085A`) as **64 × 40 B** `OP_CHUNK` frames into CP's inactive bank, followed by `OP_COMMIT` (`crc32` + `flags`) for atomic bank flip, or `OP_OFF` to restore stock Creative Look processing.

### 4.2 Four-Stage CP Injection & Concurrency Guards ([cp_clk.c](../../../src/cp/clk/cp_clk.c))
- **3-Bank Ring + Odd/Even Seqlock**: CP manages a dynamically allocated control block (`"CLKB"`) with 3 full recipe banks and an odd/even seqlock so back-to-back look switching never exposes half-written recipes to reader tasks; `DevGma` adds an **8-slot Per-TCB shadow pool** to eliminate cross-task read contention.
- **Four Injection Stages**:
  1. **CC1 (`0x6A4E76`)**: Adds `3×8` illuminant chroma phase/gain deltas atop the stock sensor baseline;
  2. **DevGma (`0x3D0726`)**: Validates segment shifts and resamples automatically for `col < 6` output modes while preserving stock tail metadata;
  3. **DevLmx (`0x6A3EFE`)**: Applies 3-illuminant × 16-sector Q10 matrices with clean monochrome chroma suppression when flagged;
  4. **DevLut (`0x6A0742`)**: Stages and commits `[-64, +63]`-clamped `5×9×9` YCbCr 3D-LUT data into stock-unused Slot 3 (safely bypassed whenever `CP_DEVLUT_SLOT3_EN == 0`).
- **Automatic PP / Log Bypass**: Inactive recipes cost one pointer check per frame; whenever **Picture Profile / S-Log3 / Log Shooting** is active (`color_mode == 0xFF`), CP bypasses `.clk` cleanly so Log & 3D-LUT pipelines never collide.

---

## 5. Offline & In-Browser Color Fitting Toolchain

- **Source Tools ([src/clk/](../../../src/clk/))**: [clk_format.py](../../../src/clk/clk_format.py) handles `.clk` encoding/decoding, while [clk_fit.py](../../../src/clk/clk_fit.py), [clk_convert.py](../../../src/clk/clk_convert.py), and [clk_profile_import.py](../../../src/clk/clk_profile_import.py) fit `.cube` 3D LUTs, Adobe `.xmp`/`.dcp`/`.xml`, and community `.json`/`.bin` color recipes into the 4-stage `.clk` parameter model.
- **Client-Side Web App**: [A7 IV Color & AF Lab](https://xcsilent.github.io/a7iv-video-extensions/) ([site/](../../../site/README.md)) runs the exact same Python converter locally in-browser via Pyodide WebAssembly with live local-photo comparison.
