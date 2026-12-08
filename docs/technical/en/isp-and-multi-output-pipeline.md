# ISP Frontend, DMM Memory Domains & Multi-Output Pipeline

[简体中文](../isp-and-multi-output-pipeline.md) | English | [Technical Index](README.md)

This guide documents the CP-side Sony α7 IV (CXD90057 / BIONZ XR) imaging pipeline from **hardware ISP layers** and **DMM buffer allocation domains** to **Pin 0–3 multi-output handoff and `prepared` object lifetime**.

---

## 1. End-to-End Imaging & Output Architecture

```mermaid
flowchart TD
    L0["Layer 0 CamHead (0x241288): SNR / PGA / OLC-KRO / DDX / MXC / SHD / LGA"] --> L1["Layer 1 Optics & Temporal (0x2415D4): Arc -> Cas -> Dcv -> Nrv (3D TNR)"]
    L1 --> L2["Layer 2 Spatial NR & Dev (0x241904): Nrs -> Sig (Demosaic) -> Lrc -> Dev (13 Blocks)"]
    L2 --> POST["Post-ISP (0x43B148): TDL (SplitEE Merge) -> DST/RC -> MBL -> VFX/MLUT -> SRC"]
    POST --> PRE["Channel Planning & Dedup: preflight_channels (0x446D7C) -> mapped[0..3]"]
    PRE --> UNIT["DMM Unit Selection: setup_channels (0xA1FAE0 / calc_yc_bytes 0x444814)"]
    UNIT --> U661["<= 3.31 MB -> unit 661 / 1219"]
    UNIT --> U729["<= 13.27 MB -> unit 729 (4K Main Rec)"]
    UNIT --> U1087["> 13.27 MB -> unit 1087 / 1220"]
    U729 --> SYNC["SyncYCOut (0x13CA78): Per-Pin DMM AllocShare (0xA328C8) + 72 B SSYC"]
    U661 --> SYNC
    SYNC --> P0["Pin 0 (k60_sink_local @ 0xA20550): AV Main Video Encoder"]
    SYNC --> P13["Pin 1/2/3 (k60_sink_global @ 0xA20582): LCD / EVF / HDMI / Proxy / UVC"]
    SYNC --> VD["Stock VD Dispatch Chain (0x44FAEC -> 0x451AA2 -> 0x3EB4A4)"]
```

---

## 2. Four ISP Hardware Layers & Per-Frame Refresh Order

CP `CamCore` programs hardware stages in strict pipeline order:

| Layer | Core IP Blocks | Key CP VA | Responsibilities |
| --- | --- | --- | --- |
| **Layer 0 `CamHead`** | `HeadSnr`, `HeadPga/Pwg`, `HeadOlc/Kro`, `HeadDdx`, `HeadMxc`, `HeadShd/Sca`, `HeadLga` | `0x241288`, `0x12DE80` (SplitEE MMIO `0xF3C10000` / `0xF3510000`) | RAW pre-NR, pre-WB gain, OLC/KRO dark level & 2D dark current, static/dynamic bad-pixel DDX, 4-ch crosstalk, lens shading & local gain |
| **Layer 1 Optics & Temporal** | `CamArc` → `CamCas` → `CamDcv` → `CamNrv` | `0x2415D4` | Black-level align, RAW scale/WB, lateral CA correction, diffraction deconvolution, 3D temporal NR |
| **Layer 2 Spatial NR & Dev** | `CamNrs` → `CamSig` → `CamLrc` → `CamDev` | `0x241904` | Multi-band spatial NR (NLAP/LFNR/CNR), demosaic & sharpening, local geometry, 13-block developing (`Ofst/Awc/Lmx/Lut/Kne/Gma/Yc/Edge/Yap/Pfr`) |
| **Post-ISP** | `TDL` → `DST` → `MBL` → `VFX/SPC` → `SRC` | `0x43B148`, `0x332838`, `0x6F605C` | SplitEE merge (`TDL`), distortion/crop/resize (`DST`/RC), YUV multi-band NR (`MBL`), 3D-LUT & multi-output |

Per-frame refresh runs in three ordered phases: `HS_Main` (`0x44AE9C → 0x330428`), `BOF LV / CamHead` (9-step refresh at `0x330080 → 0x843364`), and `Developing` (10-step Layer 1/2 refresh at `0xA11B26 → 0x843534`).

---

## 3. Separate AP & CP DMM Allocation Domains

Although AP and CP share the same `DmmCfg` binary schema, they operate independent pools and dispatchers:

| Domain | Config Source | Parsed Layout | Key Units |
| --- | --- | --- | --- |
| **CP Domain** | `/cp/DMMCFG.BIN` (`ilc8g8g32m-ipsxcp`) | 1 root, 169 alloc groups, 339 unique units | `661` (3.31 MB), `662` (2.79 MB), `729` (13.27 MB main rec), `1087`, `1219/1220` |
| **AP Domain** | `/setting/DmmCfg.bin` (`ilc32g32m-ipsxmp`) | 1 root, 293 alloc groups, 596 unique units | `0x62A` (user 3D-LUT shared buffer), `1880` (8 MiB), etc. |

In CP `setup_channels` (`0xA1FAE0`), `calc_yc_bytes(W, H, comp, bd)` (`0x444814`) picks DMM units automatically: `<= 3,317,760` → `661` (`1219`), `<= 13,271,040` → `729`, `> 13,271,040` → `1087` (`1220`).

---

## 4. Four-Pin Output Contract & Buffer Lifetime

- **Channel Dedup & Allocation**: `preflight_channels` (`0x446D7C`) merges identical logical outputs into `mapped[0..3]`; `0x43A512` allocates buffers for `refcnt != 0` channels; `0x43B440` binds VFX secondary ports `0xB / 0xC / 0xD`.
- **Per-Pin Shared Reference (`0x13CA78` `SyncYCOut.cpp`)**: `Pin 0` (`k60_sink_local @ 0xA20550`) feeds the main encoder (`unit 729`, `13,271,040 B`), while `Pin 1–3` (`k60_sink_global @ 0xA20582`) feed LCD/EVF/HDMI/Proxy/UVC. Each active pin acquires its own DMM share handle via `0xA328C8` (`AllocShare`, `type 33 / selector 85`) and writes 72-byte `SSYC` metadata. `Extra` (`0xA2073C`, `SyncRawOut.cpp`) safely returns `1` in YC-only `0x5002`.
- **`prepared` Object Pool**: Fixed 12-slot pool (`0x143F718`), refcounted via vtable `0xD34CB4` (`retain 0xA1CEEC` / `release 0xA1CF2A`). Final release runs `cp_ClearPreparedBufferDescriptors` (`0x431158`) → `0xA329A2` (`Free`, `type 35 / selector 85`) without disturbing independent share handles handed to downstream pins.
