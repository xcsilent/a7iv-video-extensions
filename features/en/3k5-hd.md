# XAVC S 3.5K>HD FF (Full-Frame 3.5K Oversampled HD)

[简体中文](../3k5-hd.md) | English | [Back to README](../../README_EN.md)

**XAVC S 3.5K>HD FF** reuses the same fast `0x5002` full-frame readout path as `3.5K>4K FF` and `3.5K OG` (theoretical sensor readout ~`11.55 ms`), oversampling in-camera to **1920×1080 (16:9, 50p / 59.94p)** in **XAVC S (H.264)**. Files are compact and effortless to edit, ideal for full-frame FOV, fast Full HD delivery, or long-form event capture (if you want higher sharpness in PAL 50p and can accept a ~1.22× crop, see [XAVC S 5.8K>HD 1.2x](5k8-oversampled.md)).

## Usage & Key Specifications

- **Menu Path & Mapping**: In Movie mode, open `Menu → Shooting → Image Quality → Extended Format → XAVC S 3.5K>HD FF` (or tap the `3.5K>HD FF` tile on **Main1**). Reuses stock `format = 8` (XAVC S HD) on the `0x5002` frontend (CP token `0xA8`, theoretical sensor readout ~`11.55 ms`).
- **Record Settings (auto-matches 59.94p in NTSC / 50p in PAL)**:

| Nominal Bitrate | Chroma & Bit Depth | Output & Best Use |
| --- | --- | --- |
| **50 Mbps** | 4:2:2, 10-bit | H.264, 1920×1080; best for S-Log3 grading in HD |
| **50 Mbps** | 4:2:0, 8-bit | H.264, 1920×1080; broadest NLE and mobile compatibility |
| **25 Mbps** | 4:2:0, 8-bit | H.264, 1920×1080; lightweight direct delivery & card savings (V30+ SD card suffices) |

> Note: "3.5K" refers to the pre-scaling full-frame sensor path; recorded files are standard **1920×1080** with native in-camera playback, automatic `0x5002` bad-pixel mapping, and full custom 3D-LUT support.

## Patch Locations & Implementation Details

| Component & VA | Role & Technical Details |
| --- | --- |
| `appFw.so` · `0x1C9F054`, `0x35F8DF8` | Hooks onto the native XAVC S HD (`format=8`) H.264 base, restricting options to the supported 50p / 59.94p combinations and sending token `0xA8` to CP. |
| `CPAPP-B.BIN` · `0x431890`, `0x4456B4` | Locks `prepared` and RC geometry outputs to `1920×1080` (16:9) when `0xA8` is active so the ISP hardware performs clean downscaling. |
| `CPAPP-B.BIN` · `0x449902` | Forces full pipeline reconfiguration when switching into HD from 4K Full or 3.5K OG so display and output geometry immediately revert to 16:9 HD. |

**Device Validation**: Encoding, MP4 muxing, and playback reuse the stock XAVC S HD pipeline; all three recording settings have been verified on development hardware (long-recording thermal stability pending).
