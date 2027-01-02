# SRAW v3 Binary Format & On-Camera USB-C SSD Recording Architecture

[简体中文](../sraw-v3-format-and-recording.md) | English | [Back to Technical Index](README.md)

This document covers two topics:
1. **On-camera USB-C SSD RAW recording subsystem** (`RAW6` plugin, `RawPluginBridge`, DWC3 Host, and zero-second-copy exFAT streaming);
2. **Open SRAW v3 (`.SRAW`) binary container overview** (for the full byte-level specification, see [tools/sraw_studio/docs/SRAW_V3_SPEC.md](../../../tools/sraw_studio/docs/SRAW_V3_SPEC.md)).

---

## 1. On-Camera USB-C SSD RAW Recording Architecture

```mermaid
flowchart TB
    subgraph AP["AP: appFw.so + RawPluginBridge (0x8F60F00)"]
        LOADER["Unified Loader /usr/lib/liba7iv_loader.so (v1)<br/>Invokes a7iv_plugin_init() sequentially"]
        CORE["Monolithic Plugin /usr/lib/librawrec.so (v1)<br/>Registers menu 1568 & owns capture/storage/UI"]
        UI["UI / REC Key / Status Hooks<br/>RAW1 · NO SSD · R&REC · Timer/Border"]
        LOADER --> CORE --> UI
    end

    subgraph CAP["Zero-Copy Capture & Metadata"]
        DMA["CP DDR Dual-Slot RAW Frames<br/>-> AP DMM (cached + O_SYNC mmap)"]
        RING["4 MiB-Aligned Lock-Free Ring<br/>(Zero Second Copy)"]
        META["P0 HW VFC + RTC SMPTE TC<br/>+ P1 Live EXIF + Gyro Slots + BWF WAV"]
        DMA --> RING
        META --> RING
    end

    subgraph USB["External USB-C SSD Backend"]
        PD["libUsbBusPower::SetPortRole<br/>(/dev/usb/buspwr ioctl 0xF20D)"]
        HOST["libUsbControl::UsbIfWrapper<br/>DWC3 xHCI StartHost / StopHost"]
        EXFAT["Userspace Zero-Copy exFAT Engine<br/>O_DIRECT QD=2 to /A7IV_RAW/"]
        PD --> HOST --> EXFAT
    end

    CORE --> DMA
    CORE --> PD
    RING --> EXFAT
```

### Key Engineering Decisions

1. **Unified Loader + Monolithic Plugin Architecture (see [unified-plugin-loader.md](unified-plugin-loader.md))**:
   - After Extended Format initialization completes, `appFw.so` loads `/usr/lib/liba7iv_loader.so` (zero `.init_array` constructors) and initializes the monolithic `/usr/lib/librawrec.so` (`v1`) over `RawPluginBridge` (`0x8F60F00`), registering the orthogonal `RAW Rec` menu (`menu 1568`) and Setup > USB menu (USB menu implementation built with reference to [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware)).
   - Capture, exFAT storage, and UI callbacks live in one monolithic `librawrec.so` placed alongside `liba7iv_loader.so`, `libclk.so`, and `libaf.so` in `/usr/lib/` (supporting `/log/librawrec.so` dev overrides and `/log/disable_rawrec` kill switch).
2. **Independent USB-C Host, UASP 32-Stream & Userspace exFAT Streaming**:
   - Toggles Type-C PD role (`libUsbBusPower`) and DWC3 xHCI Host (`libUsbControl`) independently without interfering with Wi-Fi, Wired LAN, or internal SD/CFexpress slots.
   - Pairs with GPLv2 kernel modules `/usr/kmod/{uas.ko,usb-storage.ko}` (RTL9210 blacklist removed, reproducible via [src/raw_rec/build_uasp_kmod.py](../../../src/raw_rec/build_uasp_kmod.py)) for automatic **32-stream UASP (`qd=30`)** handoff and lock-free `QD=2` dual-slot writes (measured **943.6 MB/s**); large frames (>10.48 MiB) use a 4-stripe × 6-slot pipeline inside the single 20 MiB DMM pool, backed by a `0.98` speed gate and sustained-slow auto-stop protection.
   - Auto-discovers `/dev/sd[a-z]` link speed (SuperSpeed / SuperSpeedPlus) and exFAT VBR geometry, streaming `/A7IV_RAW/Cxxxx.SRAW` + companion `Cxxxx.WAV` via **4/8 MiB-aligned `O_DIRECT`** with `fdatasync` and clean unmount after every clip (skipping metadata writes on I/O disconnect to protect exFAT integrity).
3. **In-Camera A/V Sync & Power-Save Inhibition**:
   - Writes standard Broadcast WAV (`bext` chunk with `TimeReference`) already aligned by `sync_adjust_frames` so audio sample 0 matches video frame 0.
   - Inhibits Sony UPM MSS + APS auto power-off while RAW recording is active.

---

## 2. SRAW v3 Binary Container Summary

**Specification**: `SRAW Format v3` (`A7M4SRAW` / `FRM3` / `A7M4INDX`), **Little-Endian** throughout.

```text
+---------------------------------------------------------------+  offset = 0
|  File Header (4 KiB aligned, valid 416..=65536 B, def 4096 B) |
+---------------------------------------------------------------+  offset = header_size
|  Frame 0: [FRM3 Header (frame_hdr_size)]                      |
|           [RAW Payload (payload_len)]                         |
|           [Gyro Tail   (gyro_bytes)]                          |
+---------------------------------------------------------------+
|  Frame 1 .. Frame N-1                                         |
+---------------------------------------------------------------+  offset = index_off
|  Footer Index Header ("A7M4INDX", 32 B, FNV-1a 64-bit CRC)    |
|  FrameEntry Table   (count × 16 B)                            |
|  Optional Tail Gyro (tail_gbytes B)                           |
+---------------------------------------------------------------+  EOF
```

### 1. File Header Highlights (4 KiB O(1) Scan)
- `0..8`: `magic = "A7M4SRAW"`; `8..12`: `version = 3`; `12..16`: `mode_key`
- `16..32`: `width`, `height` (`1..=16384`), `active_w`, `active_h`
- `48..52`: `raw_fmt`:
  - **`6` = `RDC6`**: Sony hardware 128-byte fixed-block compressed Bayer (each 128 B tile covers `64×2` Bayer pixels, ~12-bit / ~8 bpp);
  - **`13..=16` = `RAW16`**: Sony 2×2 RGGB interleaved 16-bit unsigned little-endian linear Bayer (8 bytes per 2×2 superpixel: `[R, Gr, Gb, B]`).
- `52..64`: `fps_num`, `fps_den`, `vfc_us` (vertical field period in µs)
- `72..88`: `cfa` (RGGB), `black_level` (default `512`), `white_level` (default `65535`), `bit_depth`
- `96..128`: `sync_adjust_frames` (diagnostic only—players must not re-apply), `tc_packed` (BCD `HH:MM:SS:FF`, SMPTE ST 12-3 half-timebase for `>=100p`), `bext_time_ref`, audio params (`audio_sr` / `audio_ch` / `audio_bits`), `wb_kelvin`
- `176..272`: `reel_name`, `wav_name`, `datetime_str`, `index_off`
- `400..412`: `gyro_slots_total`, `gyro_samples_total` (40 samples per 512 B slot), `first_lmb_seq`
- `416..4095` (**SRAW v3.1 `STLV` Extension**): `416..447` holds the 32 B `STLV` header (decoupled `stlv_crc64` + bound base-header hash preventing legacy-trim self-poisoning), and `512..4095` stores sector-aligned `TCMX`, `GEOM` (gravity vector & crop origin), `CLKA` (real UTC epoch ns anchor derived from `mpr::time::GetLTM()`), and `HLTH` records; `FRM3+4` upgrades to monotonic `seq_mode=1` frame numbering for drop-frame timecode skipping.

### 2. Index Checksum & Crash Recovery
- Cleanly closed clips write `"A7M4INDX"` + `count × 16 B` frame entries + optional tail gyro protected by **FNV-1a 64-bit** (`offset_basis = 0xCBF29CE484222325`, `prime = 0x00000100000001B3`).
- **Mandatory Fallback**: If `index_off == 0`, the CRC fails, or any entry is out of bounds (e.g., sudden power loss), parsers fall back to sequential `FRM3` scanning from `header_size` and recover all complete frames.

### 3. Complete Specification & Workstation Architecture
For the full byte-offset table, rational WAV sync formula, 6 lossless-trim invariants, and CinemaDNG 1.4 mapping rules, see **[SRAW v3 Binary Format Spec](../../../tools/sraw_studio/docs/SRAW_V3_SPEC.md)** and **[SRAW Studio Architecture](../../../tools/sraw_studio/docs/ARCHITECTURE.md)**.
