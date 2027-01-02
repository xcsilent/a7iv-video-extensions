# External USB-C SSD Video sRAW Recording (SRAW v3)

[简体中文](../sraw-video.md) | English | [Back to README](../../README_EN.md)

> [!NOTE]
> **Sync & Deployment**: `RawPluginBridge` is enabled by default in `patch/appFw.so.json`. Both the unified loader `liba7iv_loader.so`, monolithic `librawrec.so` (`v1`, with UASP `QD=2` + SRAW v3.1 `STLV`), and GPLv2 UASP kernel modules `uas.ko` / `usb-storage.ko` are 100% open-source (zero proprietary Sony binaries), bundled in [patch/plugins/](../../patch/plugins/manifest.json) and auto-verified/copied by `python patch/apply.py` (or cross-compile locally via [src/raw_rec/build_raw_rec.py](../../src/raw_rec/build_raw_rec.py) and [src/raw_rec/build_uasp_kmod.py](../../src/raw_rec/build_uasp_kmod.py)). Bundle `.so` plugins in `dev/nflasha15/lib/` (`/usr/lib/`) and `.ko` modules in `dev/nflasha15/kmod/` (`/usr/kmod/`) for out-of-the-box 32-stream UASP recording (measured `943.6 MB/s`). Paired desktop workstation: **[tools/sraw_studio/](../../tools/sraw_studio/README_EN.md)**.

**Video sRAW (SRAW v3)** lets the Sony α7 IV record raw sensor Bayer frames directly to an **external USB-C SSD** in the open **`.SRAW` (SRAW v3)** container—bypassing the internal YUV/H.265 encoder—complete with frame-aligned **companion `.WAV` audio**, **per-frame gyroscope telemetry**, and **per-frame shooting EXIF metadata**.

## Key Capabilities

- **Orthogonal `RAW Rec` Menu**: Independent of stock/extended video formats, offering `Off` and `Lossless Comp` (`RAW6`, Sony's hardware 128-byte block-compressed 12-bit Bayer; optional `RAW16` 16-bit linear Bayer in dev builds). The status bar shows `RAW1` (ready) or `NO SSD` (no SSD detected), switching to red `R&REC`, rec dot, timer, and emphasis border while recording.
- **Direct USB-C SSD Capture (No External Recorder)**: Independently manages Sony's Type-C PD role and DWC3 xHCI Host (without disturbing Wi-Fi or Wired LAN), discovers the external SSD's **exFAT** partition, and streams via a **4 MiB-aligned zero-second-copy ring buffer + `O_DIRECT`** into `/A7IV_RAW/`, flushing and unmounting cleanly after every clip.
- **Complete Audio, Gyro & Crash-Safety Loop**:
  - **Synced `.WAV` Audio**: Frame-aligned in-camera (`sync_adjust_frames`) with Broadcast WAV (`bext`) timecode reference.
  - **Per-Frame Gyro & EXIF**: Appends sensor gyro slots to every frame and embeds live P1 camera metadata in each `FRM3` header—exposed automatically as **Gyroflow `.gcsv`** and a live EXIF HUD inside **SRAW Studio**.
  - **Power-Loss Resilient**: Cleanly closed clips append an `A7M4INDX` footer table with FNV-1a 64-bit checksum for O(1) random seeking; truncated clips after sudden power loss are still recoverable via sequential `FRM3` scanning.

## Typical Bitrates & SSD Requirements

`RAW6` compressed Bayer frames are roughly `width × height` bytes (~8 bpp):

| Sensor Mode (Raw Geometry) | Frame Rate | Approximate `RAW6` Sustained Rate | Recommended Media |
| --- | ---: | ---: | --- |
| Full-Frame 3.5K (`3504×2336`) | 59.94p | ~**`490 MB/s`** | USB 3.2 Gen 2 (10 Gbps) SSD |
| S35 4K 3:2 (`5024×3350`) | 50.00p | ~**`842 MB/s`** | High sustained-write USB 3.2 Gen 2 SSD (≥ 850 MB/s post-SLC) |
| S35 4K 16:9 (`4672×2628`) | 59.94p | ~**`736 MB/s`** | High sustained-write USB 3.2 Gen 2 SSD |
| Full-Frame 7K (`7008×3942`) | 29.97p | ~**`828 MB/s`** | High sustained-write USB 3.2 Gen 2 SSD (≥ 850 MB/s post-SLC) |
| 5.8K 1.2x (`5760×3240`) | 50.00p | ~**`933 MB/s`** | Flagship sustained-write USB 3.2 Gen 2 SSD |

> **Media Tip**: Use a certified **USB 3.2 Gen 2 (10 Gbps)** short cable (avoid USB 2.0 charging cables), format the SSD as **exFAT**, choose a drive whose sustained write speed stays above the target bitrate, and ensure ample camera power.

## End-to-End Post-Production Loop with SRAW Studio

```mermaid
flowchart LR
    CAM["α7 IV (RAW Rec)<br/>USB-C Direct to SSD /A7IV_RAW/"] --> FILES[".SRAW (v3) + Companion .WAV<br/>with Gyro & Per-Frame EXIF"]
    FILES --> STUDIO["SRAW Studio (Rust + wgpu)<br/>Zero-Copy GPU Playback / Scopes / Grading"]
    STUDIO --> VFS["srawfs Virtual Mount<br/>CinemaDNG 1.4 + WAV + Gyroflow .gcsv"]
    STUDIO --> TRIM["iOS-Style Lossless Trim<br/>Synced WAV / BWF / Gyro"]
    STUDIO --> LIVE["One-Click Live Photo Export<br/>Apple Live Photo / Android Motion Photo"]
    STUDIO --> EXP["Hardware-Accelerated Batch Export<br/>ProRes / H.265 / 16-bit PNG + AI Denoise"]
    VFS --> NLE["DaVinci Resolve / Premiere / Lightroom / Gyroflow"]
```

- **Desktop Workstation Docs & Source**: [tools/sraw_studio/README_EN.md](../../tools/sraw_studio/README_EN.md)
- **Open Format Spec & Capture Architecture**: [SRAW v3 Binary Format & USB-C SSD Recording Architecture](../../docs/technical/en/sraw-v3-format-and-recording.md)

> **References & Credits**: The on-camera USB menu integration was built with reference to the USB menu code in [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware).
