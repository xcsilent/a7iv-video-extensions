# Recording & Codec Backend Pipeline (MPR / AVBBC / Imola2)

[简体中文](../recording-codec-backend.md) | English | [Technical Index](README.md)

This guide traces the recording backend from AP control (`appFw.so` + `libmpr.so`) through AVBBC message forwarding (`libInfraAvbbc.so`) to the video codec coprocessor (`AV-CAM.BIN` / Imola2 hardware VCD).

---

## 1. Recording Start & Codec Backend Architecture

```mermaid
flowchart LR
    AP["appFw.so: Format & Record Control"] --> MPR["libmpr.so: ExecReady (0xDC830)"]
    MPR --> READY["SetMainReadyParam (0xCBCF4) / SetProxyReadyParam (0xCBFB4)"]
    READY --> START["ExecEncStart -> Codec::EncStart (0x2833DC): MsgId=0x210, Cmd=1"]
    START --> AVIF["libInfraAvbbc.so: InfraAvbbcIf::Main (0xA29F4)"]
    AVIF --> FWD["0x210 Cmd 0/1 -> OsalSndMsg (0x139188) -> QID 0x80550122"]
    FWD --> ENC["InfraMovieEncoder::Main (0xADC64) -> ExecuteCommand (0xAE75C)"]
    ENC --> AVCAM["AV-CAM.BIN (Reserved DRAM 0x401000000): Validation & Job Dispatch"]
    AVCAM --> IMOLA["Imola2 Hardware VCD (EBC Ref Compression + H.264 / H.265)"]
    CP["CP Pin 0 (unit 729 YC Stream)"] --> IMOLA
    IMOLA --> MUX["XavcsMovieWriter -> MP4 Track + M01.XML (<VideoLayout>)"]
```

---

## 2. MPR → AVBBC Recording Sequence

1. **Ready Phase (`libmpr.so` `ExecReady @ 0xDC830`)**: Invokes `Codec::SetBufferInfo` (`0x288FAC`), `SetMainReadyParam` (`0xCBCF4`), and `SetProxyReadyParam` (`0xCBFB4`) to populate `XavcsMovieWriter::RecAttribute`, `BufferAreaInfo`, and `TableAreaInfo`.
2. **Start Command (`ExecEncStart` → `Codec::EncStart @ 0x2833DC`)**: `SetEncStartParam` (`0xCB840`) builds the `0x80`-byte start payload and dispatches `MessageId = 0x210, CommandId = 1` (distinct from encoder open `0x210 / 0`) to AVBBC.
3. **AVBBC Queue Forwarding (`libInfraAvbbc.so`)**: `InfraAvbbcIf::Main` (`0xA29F4`) receives outer messages via `ReceiveCommand` (`0x139B94`), matches `0x210` (cmd `0/1`), and forwards via `OsalSndMsg` (`0x139188`) to `InfraMovieEncoder` queue **`0x80550122`**, which dispatches through vtable `+0x30` to `InfraMovieEncoder::ExecuteCommand` (`0xAE75C`).

---

## 3. Imola2 Hardware VCD Capabilities & Hard Limits

Verified statically against `AV-CAM.BIN` and `vcd_firmware_imola2.bin`:

| Capability | Hardware Support | Notes |
| --- | --- | --- |
| **Codecs (`CodecType`)** | `1`: **H.264/AVC** (Main / High / High 4:2:2 / Intra, up to Level 6.1); `2`: **H.265/HEVC** (Main / Main 10 / Main 4:2:2 10, Level 5.0–6.1) | `0` (MPEG-2) exists only in microcode (0 entries in A7M4's 675-row table) |
| **Bit Depth** | **8-bit (`0`) / 10-bit (`1`)** | `AV-CAM.BIN` rejects `BitDepth > 1` at `0x26B2D0`, `0x26E8B0`, `0x26EA90` (no 12-bit video) |
| **Reference Compression (EBC)** | 8 fixed ratios (`EBC_10_10x2` .. `EBC_8_4`) | Reduces DDR bandwidth for 4:2:2 10-bit reconstructed references |
| **Unsupported Codecs** | No hardware ProRes, DNxHD, AV1, or VP9 | ProRes strings belong to shared cinema-camera FPGA control enums |
| **Core Constraints** | No DDR + ESRAM mixing on one VCD core; `UseCore == 2` forbids `ChMode == 1` | Enforced in `AV-CAM.BIN` validation |

---

## 4. Architectural Implications for Extended Formats

- **Why 3.5K HD (`1920×1080`) needs zero `AV-CAM.BIN` / `libmpr.so` patches**: Reusing stock `format = 8` (XAVC S HD, H.264) hits stock Imola2 and `libmpr.so` whitelists for all three bitrate tiers, MP4 headers, and playback.
- **Why 3.5K Open Gate (`3456×2304`) patches `AV-CAM.BIN` in RAM**: Imola2 silicon handles 16-aligned HEVC 10-bit frames natively, while `AV-CAM.BIN` software tables only whitelist 16:9 sizes. Idempotently hot-patching 16 guard sites in reserved DRAM (`0x401000000`) unlocks native `3456×2304` encode and 3:2 decode without flashing `AV-CAM.BIN`.
