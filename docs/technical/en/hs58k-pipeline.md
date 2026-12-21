# 5.8K Oversampled (`0x0882` Custom Frontend & Full Pipeline) Architecture

[简体中文](../hs58k-pipeline.md) | English | [Technical Index](README.md)

This guide explains the core architecture behind **`XAVC HS 5.8K>4K 1.2x`** and **`XAVC S 5.8K>HD 1.2x`** (PAL 50p): a custom **`0x0882` frontend mode** (`5760×3240` 16:9 readout, **`7008/5760 ≈ 1.22×`** crop vs. full-frame `7008×3942`, retaining 82.2% FOV; `1.5×` linear oversampling to 4K / `3.0×` to HD) wired cleanly into the downstream SplitEE imaging pipeline, full-screen phase-detect AF, native 4K Focus Map margins, 1:1 dynamic bad-pixel mapping, cross-mode cache-key isolation, and long-recording link protection—with zero regression to stock modes or the `0x5002` extended formats.

---

## 1. End-to-End 5.8K Pipeline Architecture

```mermaid
flowchart TD
    AP["AP: Zero-UXC Extended Format Menu + Main1 Tile (5597 / 5598, PAL 50p)"] --> WIRE["0x4000 Tail Token: 0xA9 (5.8K>4K) / 0xAA (5.8K>HD)"]
    WIRE --> CAT["CP Custom 0x0882 Catalog: hs58k_catalog.c (Stock 0..29 Intact, Dynamic Row 30)"]
    CAT --> FRONT["Custom 0x0882 Mode Frontend (5760x3240 16:9 50p Readout)"]
    FRONT --> SPLIT["SplitEE Left/Right Frontend (left=448, Cache Key Mixed with Mode Code)"]
    DDX["0x0882 1:1 SplitEE DDX (hs4k_ddx.c, Private Index 27/28, Zero New ROM Hooks)"] --> SPLIT
    ESD["0x3459BC Long-Rec Link Guard (Scoped Strictly to 0x0882)"] --> FRONT
    SPLIT --> AF["Full-Screen Phase-Detect AF + 0x9452C4 Native 4K Focus Map ([3,2,74,41])"]
    SPLIT --> RC["ISP Developing + RC 5.8K Oversampling -> 3840x2160 (HEVC) / 1920x1080 (XAVC S HD)"]
    RC --> LUT["Native 17^3 VFX MLUT (S-Log3 Monitor Split / Baked PPLUT Concurrency)"]
    LUT --> OUT["Pin 0 Main Rec (HEVC / XAVC S HD) + Pin 1..3 LCD/EVF/HDMI/Proxy"]
```

---

## 2. AP Dual-Profile Menu, Main1 Tile & Native Codec Reuse (`src/ap/ext_menu/ap_ext_menu.c`)

With `K58_MENU` enabled (`build_hs4k_ap.py --hs58k`), the Zero-UXC Extended Format menu (`menu = 1567`) expands from 4 to **6 rows**, accompanied by a live Main1 tile (`0x18A5AFC`) and Main-tab Screen 749 (menu 34) merge:

| Item ID | Menu Label | Main1 Tile | HUD Label | Base Stock Format | `0x4000` Token | Target Output |
| --- | --- | --- | --- | --- | --- | --- |
| `5597` | `XAVC HS 5.8K>4K 1.2x` | `5.8K>4K 1.2x` | `4K 5.8K` | `format = 6` (XAVC HS 4K) | `0xA9` | `3840×2160` 10-bit HEVC (PAL 50p) |
| `5598` | `XAVC S 5.8K>HD 1.2x` | `5.8K>HD 1.2x` | `HD 5.8K` | `format = 8` (XAVC S HD, native icon `0x4007970`) | `0xAA` | `1920×1080` H.264 Long-GOP (PAL 50p) |

- **PAL 50p Gating & Mode Isolation**: `ext_matches()` restricts `sel ∈ {4, 5}` to PAL 50p (`ext_video_standard & 1`) and inherits `ext_is_movie_mode()` so Photo, Direct Rec, S&Q, and Timelapse stay completely isolated.
- **Zero Container/Codec Patching**: Reusing stock `format = 6` (XAVC HS 4K) and `format = 8` (XAVC S HD, sharing the same Long-GOP codec/bitrate and non-50p frame-rate restriction chain as `3.5K>HD`) keeps MP4 muxing, Record Settings, in-camera playback, and NLE compatibility 100% native.

---

## 3. Custom `0x0882` Frontend & Dynamic Catalog Attachment (`src/cp/hs58k/cp_hs58k_catalog.c`)

1. **Untouched Stock Catalog**: Stock entries `0..29` in ROM remain byte-for-byte identical. CP dynamically attaches row 30 (`0x0882`, `5760×3240`) in a private catalog and intercepts lookup hooks (`0x255988`, `0x255FE4`, `0x2562E4`, `0x89B9EA`, `0xA24E68`, `0xC98314`) only when `0x0882` is active.
2. **Seamless Downstream Integration**: The custom `0x0882` frontend feeds `5760×3240` directly into symmetric SplitEE processing, ISP developing, RC oversampling to 4K/HD, and concurrent 17³ VFX MLUT 3D-LUT processing.
3. **Balanced Resident Footprint**: Coexists alongside all `0x5002` profiles and VFX MLUT within the existing `.text` / `.stream` reservations (`65` hooks total, `.text = 6928/7712 (89.8%)`, `.stream = 13800/15344 (89.9%)`).

---

## 4. Downstream Subsystems: AF, Focus Map, 1:1 DDX & Long-Rec Guard

1. **Full-Screen Phase-Detect AF & Off-Center Coordinate Translation (`0x457C9C` / `0x93D37A` / `0x91238A`)**: `k58_init_zaf_sgc()` atomically publishes an immutable per-boot AF timing table dedicated to `0x0882`, while `k58_zpd_scale_bridge` (`0x91238A`) translates off-center `rc_sensor` coordinates (`left = 448`) into the PDAF `640×428` coordinate space (`rev_640x480 = [319, 239]` at center), keeping 50p continuous AF and tracking accurately aligned across the frame.
2. **Native 4K Focus Map Margins (`0x9452C4`)**: Aligns Focus Map boundaries to native 4K proportions (`[3, 2, 74, 41]`, and `[4, 2, 72, 41]` under active EIS) exclusively for `0x0882`, leaving stock `0x0880` / `0x0821` untouched.
3. **Zero-New-ROM-Hook `0x0882` 1:1 SplitEE Bad-Pixel Mapping (`hs4k_ddx.c`)**: Reuses existing `0x7D9EA6` / `0x7DDA94` / `0x7DA8B2` hooks to crop per-body factory and user defect tables 1:1 onto the SplitEE left/right windows (private indices `27 / 28`; see [SplitEE DDX Guide](splitee-ddx-and-black-level.md)).
4. **Long-Recording Link Guard (`0x3459BC`)**: Scoped strictly to `0x0882` in `hs58k_hooks.S` to prevent rare link counter anomalies from stalling or resetting long recordings while passing all stock modes straight through.
5. **Cross-Mode SplitEE Preview Cache-Key Isolation (`hs4k_pipeline.c`)**: `k60_preview_cache_key` XOR-mixes the active mode code into the cache key (`(u32)f ^ word(r + 0x20)`), preventing Receiver / IPL0 / IPL1 / IPL2 cache collisions when switching between `0x0882` (5.8K) and `0x5002` (3.5K profiles) sharing the same private `family` address.
