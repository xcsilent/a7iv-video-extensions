# SRAW Studio (`tools/sraw_studio`, v0.11)

[简体中文](README.md) | English | [Back to Project Home](../../README_EN.md)

<img src="assets/sraw-studio-icon.png" alt="SRAW Studio Icon" width="84" />

A cross-platform native desktop workstation (Windows / macOS / Linux) built with **Rust + egui + wgpu** for **SRAW v3** RAW video recorded by **Sony α7 IV (`ILCE-7M4` v6.02)** custom firmware—combining real-time zero-copy GPU playback, CinemaDNG + Gyroflow virtual mounting, lossless trimming, one-click Live Photo export, hybrid temporal/AI denoising, and a mutually exclusive 3-way color pipeline.

---

## UI Walkthrough

![SRAW Studio v0.1 main workspace](../../assets/sraw-studio-ui-demo.jpg)

The screenshot above shows **SRAW Studio v0.1** playing a `3504×2336 50.00p RDC6 12-bit` clip, organized into five dedicated zones:

| Workspace Zone | What You See in the Screenshot |
| :--- | :--- |
| **1. Top Toolbar & Telemetry Bar** | One-click toggles for Clip Library, companion `WAV`, `LUT`, Batch Export, `Trim` (lossless head/tail trim), `Live` (Live Photo mode), zoom (`Fit / 100% / 200%`), monitoring overlays (`WB Eyedropper / A/B Split / False Color / Zebras / Focus Peaking / EXIF HUD`), plus live resolution, codec (`RDC6`), GPU frame time (`0.9ms`), and active color pipeline (`REC.709 FILMIC`). |
| **2. Left Clip Library & DNG Virtual Mount** | Top half: **4 KiB O(1) clip library** showing resolution, frame rate, `RDC6`, `WAV`, and `GYRO` badges per clip. Bottom half: **DNG Virtual Mount** with automatic `WinFsp Ready` detection (FUSE-T/macFUSE/libfuse2 on macOS/Linux) to mount the folder as CinemaDNG 1.4 + `.WAV` + Gyroflow `.gcsv` on a chosen drive letter. |
| **3. Main Viewport & Per-Frame EXIF HUD** | Zero-copy GPU RAW viewport showing **`B` split-screen A/B compare** (drag the amber divider to compare before/after AI denoise in real time). Below the frame sits the **`H` per-frame EXIF HUD**, decoding live `FRM3` shooting metadata (aperture, shutter, ISO, focal length, EV comp, white balance, lens model, and format). |
| **4. Right Inspector, Temporal + AI Denoise & GPU Scopes** | Top: real-time RAW Exposure / Contrast / Highlights / Shadows / Temp / Tint / Saturation sliders with recall/reset. Middle: **Hybrid Temporal + AI Denoise Engine** (`Off / Spatial / Temporal / AI / Hybrid`) running local ONNX Runtime (`DirectML (GPU)` with `scunet_color_real_psnr`) and live blend slider. Bottom: **zero-readback GPU scopes** switching between Luma Waveform, RGB Parade, Histogram, and Vectorscope. |
| **5. Bottom Timeline & Transport Bar** | Timecode and frame counter (`645 / 1220`), frame stepping, loop, In/Out markers, `0.5x / 1x / 2x` shuttle speeds, companion audio volume, and live background task status. |

---

## Core Features

1. **Zero-Copy GPU RAW Playback & Monitoring**
   - Natively decodes `RDC6` (128-byte block-compressed 12-bit Bayer) and `RAW16` (`raw_fmt ∈ 13..=16`, 2×2 RGGB 16-bit linear Bayer);
   - Real-time GPU scopes (Luma Waveform / RGB Parade / Vectorscope / Histogram), focus peaking, false color, zebras, aspect masks, click white-balance eyedropper, zero-lag `B` split-screen A/B compare, and `H` per-frame EXIF HUD;
   - Sample-accurate companion `.WAV` A/V sync using the DAC audio master clock (`sync_adjust_frames` already applied in-camera).
2. **Clip Library & CinemaDNG + Gyroflow Virtual Mount (`srawfs`)**
   - 4 KiB O(1) header scan across entire `.SRAW` clip folders;
   - Automatically detects WinFsp (Windows), FUSE-T / macFUSE (macOS), or libfuse2 (Linux) to mount clips as standard **CinemaDNG 1.4** sequences + companion **`.WAV`** + **Gyroflow `.gcsv`** directly into DaVinci Resolve, Premiere Pro, Lightroom, and Gyroflow, with watchdog cleanup on exit and native Windows system tray minimization to keep virtual mounts active in the background.
3. **Hybrid Temporal + AI Denoising (Real-Time GPU Temporal + Local ONNX AI)**
   - Real-time GPU 3/5-frame motion-adaptive temporal denoising with lazy VRAM allocation (freed immediately when disabled);
   - Optional local ONNX SCUNet AI denoising (Windows DirectML / macOS CoreML / multi-threaded CPU fallback) for stills, async batch video export, and Live Photo export with live progress and cancellation.
4. **iOS-Style Lossless Head/Tail Trimming**
   - One-click Trim mode with live storage-savings estimate;
   - **Save as New Clip (default)**: 16 MiB sequential stream copy + synchronized `.WAV` / BWF timecode trim + recalculated gyro counters + `.sraw.json` sidecar copy;
   - **Overwrite Original**: Zero-extra-space tail truncation when `In == 0`, or atomic replace / low-space in-place shift for head trims.
5. **One-Click Live Photo / Motion Photo Export**
   - Drag the gold cover-frame handle to slide the 3 s (`2s` / `3s` / `5s`) Live window together, preview live, and choose 3-way AI denoise (`Off` / `CoverOnly` / `AllFrames`);
   - Exports both **Apple Live Photo** (pure-Rust Apple MakerNote `ContentIdentifier` UUID `.JPG` + paired `.MOV`) and **Android Motion Photo** (single-file `GCamera:MotionPhoto` XMP + `.MP4`).
6. **Mutually Exclusive 3-Way Color Pipeline (Built-in 709 / 3D LUT / Adobe XMP·DCP)**
   - Segmented selector (`Built-in 709` | `3D LUT` | `Adobe XMP/DCP`) eliminates double-applied curves/matrices while keeping independent caches for instant A/B comparison, backed by an **S-Gamut3 grading pipeline with Local Tone Mapping (LTM) and Highlight Recovery**;
   - Pure-Rust parser for Adobe Camera Raw / Lightroom `.xmp` / `.xml` (Basic, ToneCurve, 8-Band HSL, ASCII85+zlib `RGBTable`) and binary `.dcp` camera profiles (`ColorMatrix`, `HueSatMap`, `LookTable`, `ToneCurve`), baking to a `33³ RGBA16F` GPU 3D LUT in milliseconds.

---

## Engineering Docs & Standards

- **System Architecture & Design**: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **SRAW v3 Binary Format & Parser Specification**: [docs/SRAW_V3_SPEC.md](docs/SRAW_V3_SPEC.md)

---

## Keyboard Shortcuts

| Key | Action |
| :--- | :--- |
| `Space` | Play / Pause |
| `J` / `K` / `L` | Reverse / Pause / Fast-Forward shuttle |
| `←` / `→` | Step frame |
| `I` / `O` | Set In / Out point |
| `W` | Toggle white-balance eyedropper |
| `H` | Toggle per-frame EXIF HUD |
| `P` / `C` / `Z` / `N` / `B` | Peaking / False Color / Zebras / Denoise / A/B Split |
| `PgUp` / `PgDn` | Previous / Next clip |
| `Tab` | Collapse / Expand right inspector |

---

## Build & Test

```bash
# Run unit tests (SRAW boundary parser, lossless trim, Live Photo mux, Adobe XMP/DCP baking)
cargo test

# Build native Release binaries (sraw_studio + srawfs)
cargo build --release

# macOS .app bundle (including srawfs)
./scripts/build_macos_app.sh
```

> **Optional Runtime Dependencies**: Batch ProRes / H.265 and Live Photo video export require `ffmpeg` on `PATH` (or next to the executable); AI denoising requires the ONNX Runtime shared library and SCUNet `.onnx` weights provided separately (large binaries and model weights are not committed to this repository). 16-bit PNG export, lossless trimming, Adobe XMP/DCP baking, GPU playback, and DNG virtual mounting run purely in Rust.
