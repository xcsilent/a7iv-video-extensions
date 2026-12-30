# Custom AF Subject Models (`.afm` / `AFM1 v1`), Dual-Host Hot Reload & SA07 Training Pipeline

[简体中文](../custom-af-model-sa07.md) | English | [Back to Technical Index](README.md)

> [!NOTE]
> Verified on hardware, covered by QEMU plugin regressions ([test_af_plugin.py](../../../src/af_plugin/test_af_plugin.py), [test_afm.py](../../../src/af_plugin/test_afm.py)) and bit-exact `int64` zero-saturation gates; `libaf.so` (`v1`) is bundled in [patch/plugins/](../../../patch/plugins/manifest.json).

This document details the full stack of **Custom AF Subject Models (`.afm` / `AFM1 v1`)**: the modular container specification, how `libaf.so` (`v1`) merges up to 16 custom models natively into Sony's Subject Detection list, how `AED2` + `BED` dual-host coexistence and background `tmpfs` hot reload work, and how [src/sa07_af/](../../../src/sa07_af/README.md) trains and verifies quantized SA07 dictionaries offline.

---

## 1. End-to-End Data Flow

```mermaid
flowchart LR
    TRAIN["PC Offline Trainer (src/sa07_af/)<br/>Hardware-Exact PyTorch QAT<br/>Bit-Exact int64 Zero-Saturation Gate"] --> PACK["pack_afm.py (AFM1 v1)<br/>256 B Header + Dict Sections + AFMI/AFML/AFMX<br/>--check-invariants Verification"]
    PACK --> CARD["SD / CFA Card<br/>PRIVATE/SONY/PRO/AF/<br/>or SONY/PRO/AF/"]
    CARD --> LIBAF["AP: libaf.so (v1)<br/>Verify CRC-32 & Exact Dict Sizes<br/>Persist in /cert/af/ (up to 16 models)"]
    LIBAF --> MERGE["Stock Subject Detection List<br/>(raw_page=537)<br/>Main Menu / Fn / Custom Keys Shared"]
    LIBAF --> WORKER["Async Worker Thread<br/>Unpack to /tmp_wbshd/af_active/ (tmpfs)<br/>2-Step Unload -> Bind Mount -> CP Reload"]
    WORKER --> SA07["CXD90057 SA07 Inference Engine<br/>AED2 (Target=1) / BED (Target=2)"]
```

---

## 2. `.afm` (`AFM1 v1`) Container Specification ([af_abi.h](../../../src/abi/af_abi.h))

Each `.afm` file (max **`1.5 MiB`** / `1,572,864 B`) packs a `256 B` fixed header, 1–4 contiguous dictionary payload sections, and up to 3 optional trailing chunks—each independently CRC-32 protected:

### 2.1 `AFM1` Header & Exact Stock Dictionary Byte Contracts
- **Header (`256 B`)**: Carries `"AFM1"`, version `1`, `hw_profile = 0x0704`, `host_slot`, `section_count` (`1..4`), `model_ver` (`0x0100 = v1.0`), `subject_class` (for optional stock `70×60` Car/Airplane/Insect icon binding), `badge[4]`, default UTF-8 name/description, author, and `sections[4]`.
- **Exact Read-Only Dictionary Contracts (`/usr/sabin/`)**: Every section size MUST match the stock Ver. 6.02 byte size exactly:

| Host Slot (`host_slot`) | Native Target | Required Dictionary Files & Exact Sizes | Base Size (No Trailing Chunks) |
| :--- | :--- | :--- | ---: |
| **`AED2` (Primary Dual-Dict, slot=4)** | Animal (`Target=1`) | `aed2_dic1.bin` (`460,032 B`) + `aed2_dic2.bin` (`568,000 B`) + `aed2_dica_s2f.bin` (`580 B`) + `aed2_dicb_s2f.bin` (`580 B`) | `1,029,448 B` |
| **`BED` (Lightweight Single-Dict, slot=1)** | Bird (`Target=2`) | `bed_dic1.bin` (`460,032 B`) + `bed_dic2.bin` (`78,828 B`) | `539,116 B` |
| **`HUMAN_PDN` (slot=2)** | Human (`Target=0`) | `pdn_dic.bin` (`72,988 B`) | `73,244 B` |
| **`HUMAN_TRIO` (slot=3)** | Human (`Target=0`) | `fdn_front_dict.bin` (`103,316 B`) + `fdn_side_dict.bin` (`103,316 B`) + `pdn_dic.bin` (`72,988 B`) | `279,876 B` |

### 2.2 Optional Trailing Chunks (Independent IEEE CRC-32)
- **`AFMI` (`2,192 B`)**: `70×60` 4-bit 16-color dual RGBA4444 icon (normal + selected palettes, 80-px aligned), matching stock Subject Detection row icons.
- **`AFML` (variable, up to 34 languages)**: Aligned strictly with ILCE-7M4's 34-language ID table (`0=en`, `1=ja`, `24=zh-TW`, `25=zh-CN`, etc.) for automatic localized names and help descriptions.
- **`AFMX` (4-byte aligned TLV)**: Stores dataset notes, blind-test metrics, recommended AF setting hints, and model fingerprints.

---

## 3. Monolithic AP Plugin & Tear-Free Dual-Host Hot Reload ([af_core.c](../../../src/af_plugin/src/af_core.c))

### 3.1 Native Menu Merge
- `libaf.so` (`v1`) has zero `.init_array` constructors, zero AP code-region edits, and zero RELRO patches. It replaces the option-table pointer of `MAP_PAGES[537]` (stock Subject Detection), appending up to **16** imported `.afm` models directly after `Human / Animal / Bird`, and chains `Manage AF Models` into the menu tree.
- Because Main Menu, Live View Fn menu, and the custom key `Switch Right/Left/Subject (UI=1373)` share `MAP_PAGES[537]`, imported models appear automatically across all three surfaces.
- Icons load strictly on the UI thread with 3-tier fallback (**embedded `AFMI` → stock class icon when `PREFER_STOCK_ICON` is set → synthesized Sony-style box badge**) using atomic publish-before-destroy and negative caching.

### 3.2 `AED2` + `BED` Coexistence & Two-Step Hot Reload
- **Safe `/cert/af/` Persistence**: Imported `.afm` files live in `/cert/af/`. Before every import, `libaf.so` computes 16 KiB cluster-aligned space via `statvfs()` and enforces at least **`2 MiB` free headroom** on `/cert`.
- **On-Demand Background Worker Thread**: Blocking I/O, CRC verification, and mount operations run on a condvar-driven worker thread so the UI never stalls:
  1. If the target host slot is currently active, switch the native subject property away briefly and wait (`~220 ms`) for CP to finish unloading the previous dictionary;
  2. Extract the selected `.afm` dictionary sections into pure RAM **`/tmp_wbshd/af_active/`** (`tmpfs`, zero flash wear), verify CRC-32, and atomically `mount --bind` over read-only `/usr/sabin/<dict>.bin`;
  3. Switch back to the host target (`AED2 → Target=1`, `BED → Target=2`) so CP loads the custom dictionary cleanly into SA07;
  4. Choosing stock `Human / Animal / Bird` unmounts the host slot and reloads stock read-only dictionaries with zero residue.

---

## 4. Offline SA07 Training & Bit-Exact `int64` Verification ([src/sa07_af/](../../../src/sa07_af/README.md))

Developers can train new subject classes directly with [src/sa07_af/](../../../src/sa07_af/README.md):
1. **Bit-Exact Dictionary Codec ([sa07/codec.py](../../../src/sa07_af/sa07/codec.py))**: 0-byte lossless unpack/repack across all 9 stock dictionaries (`--verify-all`).
2. **Hardware-Exact QAT Architectures**:
   - **Primary `AED2` ([sa07/aed2_stage1.py](../../../src/sa07_af/sa07/aed2_stage1.py) + [sa07_stage2_2026.py](../../../src/sa07_af/train/sa07_stage2_2026.py))**: Dual-view (`dicA` front/rear/3-4, `dicB` side/3-4) 28-layer `HardSwish` + SE Stage-1 paired with `OV9` Q7 Stage-2 and split-pool `s2f` calibration—used to produce **`Car 2026`** (`sa07_aed2_car_2026.py`) and **`Airplane 2026`** (`sa07_aed2_airplane_2026.py`).
   - **Lightweight `BED` ([sa07/bed_stage1.py](../../../src/sa07_af/sa07/bed_stage1.py))**: Single-dictionary 28-layer `LeakyReLU` Stage-1 + `OV8` Q11 Stage-2 for fast lightweight targets.
3. **Bit-Exact `int64` Gate ([verify_2026_exports.py](../../../src/sa07_af/verify_2026_exports.py))**: Exported binaries must pass pure `int64` zero-overflow / zero-saturation simulation, orthogonal physical degradation tests (noise/defocus/JPEG/vignetting), and `pack_afm.py verify --check-invariants --strict-filename`.

> **Complete Training Methodology, Fixed-Point Rules, Pitfall Matrix & 4-Step New-Subject SOP**: See [Custom SA07 AF Model Training Knowledge Base](sa07-af-training-guide.md).
