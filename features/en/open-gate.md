# XAVC HS 3.5K OG (3:2 Open Gate)

[简体中文](../open-gate.md) | English | [Back to README](../../README_EN.md)

**XAVC HS 3.5K OG** removes the 16:9 top/bottom crop and records the full **3:2** frame at **3456×2304 HEVC (50p / 59.94p)**. Rear LCD and EVF live view, native 3:2 full-screen playback, companion XML metadata, the 65×31 full-height Focus Map, and the rear LCD touch-tracking frame are all adapted to 3:2.

## Usage & Key Specifications

- **Menu Path & Mapping**: In Movie mode, open `Menu → Shooting → Image Quality → Extended Format → XAVC HS 3.5K OG` (or tap the `XAVC HS 3.5K OG` tile on **Main1**). Reuses stock `format = 6` (XAVC HS 4K) on the `0x5002` frontend (CP token `0xA7`, theoretical sensor readout ~`11.55 ms`), paired with runtime `AV-CAM.BIN` codec hot-patches and `libmpr.so` container sizing.
- **Record Settings**: Reuses all 5 native XAVC HS 4K 10-bit HEVC tiers (`200M 4:2:2`, `150M 4:2:0`, `100M 4:2:2`, `75M 4:2:0`, `45M 4:2:0`), auto-matching **59.94p** (NTSC) or **50p** (PAL).

| Workflow Stage | What to Expect & Practical Tips |
| --- | --- |
| **Shoot once, deliver horizontal + vertical** | The 3:2 (`3456×2304`) frame captures ~33% more vertical height than 16:9, letting you crop cleanly to 16:9 widescreen (with vertical reframing headroom) and 9:16 vertical social deliverables from the same take—or pair with anamorphic lenses. |
| **Live View & In-Camera Playback** | Both LCD and EVF display true 3:2 geometry (circles remain round). Mixed cards containing both 3.5K OG and standard 16:9 clips automatically switch aspect ratio per clip during playback. |
| **Focus Map & Rear LCD Touch Tracking** | Focus Map expands vertically from 27 rows to **65 cols × 31 rows**, covering the top and bottom edges of the 3:2 frame. Tapping a subject on the rear LCD displays the touch-tracking box normally. |
| **Companion XML & NLE Import** | `M01.XML` writes `3456×2304` and `3:2` into `<VideoLayout>`, so DaVinci Resolve, Premiere Pro, and Final Cut Pro import clips natively at 3:2. |
| **Proxy Files (verify first)** | The patch configures 3:2 proxy target dimensions (`1728×1152` HEVC / `1152×768` AVC); check a test proxy against the main clip before relying on proxy editing. |

## Patch Locations & Implementation Details

| Component & Address | Role & Technical Details |
| --- | --- |
| `appFw.so` VA `0x35F8DF8`, `CPAPP-B.BIN` VA `0x431890`, `0x4456B4`, `0x445DE6`, `0x445E72` | AP sends token `0xA7`; CP sets `prepared` and RC dimensions to `3456×2304` and returns aspect `3:2 (2)` at both `cp_CalcRcParams` sites for zero vertical crop passthrough. |
| `appFw.so` VA `0x361E568`, `0x361E65C`, `libmpr.so` VA `0xD2B74`, `0xD2B7C`, `0x222BDC`, `0x1181D8` | Synchronizes the OG profile before recording starts and propagates `3456×2304` into encoder parameters, MP4 track headers, and `M01.XML` `<VideoLayout>`. |
| `AV-CAM.BIN` offsets `0x214780`, `0x21480C`, `0x20E7F8`, `0x2354E4`, `0x213834` | Applied automatically at runtime by `appFw.so` so the AV encoder records `3456×2304` and the decoder outputs native 3:2 per clip during playback. |
| `libmpr.so` VA `0x10CCEC`, `CPAPP-B.BIN` VA `0x631A90`, `0x1E59A8` | Recognizes OG clip dimensions on playback; CP refreshes and self-heals 3:2 / 16:9 rear LCD layout across Live View and playback transitions, and aligns EVF 3:2 target bounds. |
| `CPAPP-B.BIN` VA `0xA3C976`, `0xA3CC96`, `0xA3CC00`, `0x44159A`, `0x441AFC`, `0xA23D3E`, `0x8AA9EA`, `appFw.so` VA `0x18B7C08` | Expands the native 65-column Movie ZPD table (`id48=0`) in place from 27 rows to **31 rows (`y0=1`, 2,015 blocks)** and synchronizes IDT/SubOut2 plus 36 AF aspect getters so Focus Map and AF frames cover the full 3:2 height. |
| `CPAPP-B.BIN` VA `0x129930` | **Rear LCD touch-tracking frame**: inside `sub_1297E8`'s local table check, remaps aspect index `4` (16:9) to `3` (3:2) strictly when 3.5K OG is active and the call targets full-screen `720×480` LCD (`group=1` with LCD output bit set), displaying touch-tracking boxes without affecting EVF, HDMI, or other modes. |
| `appFw.so` VA `0x35BD250`, `libmpr.so` VA `0x222CE4`, `0x222B6C` | Passes dedicated 3:2 proxy dimensions per proxy codec type. |

**Device Validation**: Main recording, native 3:2 playback, XML sync, 65×31 Focus Map, 3:2 EVF framing, and the **rear LCD touch-tracking frame** have all passed on hardware. Proxy aspect ratio, automatic return to rear LCD after stopping a recording, and long-recording stability remain to be verified.
