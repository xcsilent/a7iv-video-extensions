# XAVC HS 4K Full

[简体中文](../4k-full.md) | English | [Back to README](../../README_EN.md)

**XAVC HS 4K Full** routes the internal `0x5002` split-window sensor path to **3840×2160 (16:9 UHD)** using **XAVC HS (HEVC / H.265)** in **PAL 50p** and **NTSC 59.94p**, supporting 10-bit 4:2:2 / 4:2:0 S-Log3 and concurrent custom 3D-LUT monitoring.

## Shooter Guide & Practical Notes

- **When to use it**: Ideal when you want 50p / 59.94p UHD widescreen without the stock 1.5× Super 35 crop. Theoretical sensor readout time is ~`11.55 ms` (vs. ~`12.99 ms` for stock S35 4K; not independently measured on hardware).
- **S-Log3 & Custom LUT**: Works concurrently with native custom 3D-LUTs—record clean 10-bit S-Log3 while monitoring with a `.cube` LUT on LCD/EVF, or bake directly via PPLUT (see [Native Custom 3D-LUT](custom-lut.md)).
- **Media recommendation**: Use a V60/V90 SD card or CFexpress Type A card and verify short record/stop/playback/decode cycles on a spare card first.

## Clips & Live-View Validation Status

- Development builds have recorded fully decodable 270-frame `3840×2160` 59.94p dark-frame HEVC clips as well as matched-scene S-Gamut3 / S-Gamut3.Cine 10-bit HEVC test clips. Continuous LCD + EVF refresh, half-press AF, and fixed hot-pixel suppression have been verified (see [Extended Bad-Pixel Mapping](bad-pixels.md)).
- **Still pending quantification**: "Full" is the in-camera menu label. Exact horizontal FOV comparison against stock FF 4K30, frame-by-frame independent exposure cadence at 59.94p, and extended thermal stability still await dedicated motion/FOV test clips.

## Patch Locations & Implementation Details

| Component & VA | Role & Technical Details |
| --- | --- |
| `appFw.so` · `0x359F2CC`, `0x35F8DF8` | Preserves native 5-tier 10-bit XAVC HS (HEVC) MPR encoding parameters while tagging `0x4000` with `0xA6`, keeping stock S35 HS 4K untouched. |
| `appFw.so` · `0x35E5474`, `0x35F2DE0` | Synchronizes APS-C / Super 35 crop off and full-frame request flags so prior S35 settings do not leak into 4K Full. |
| `CPAPP-B.BIN` · `0xA1E48E`, `0x439990`, `0x441200`, `0x454952` | Selects the `0x5002` plan when `0xA6` is active, tracks `mode_epoch`, and constructs the dual-side SplitEE `family` and 12 cache slots on a private 16 KB stack for left/right receiver and geometry preparation. |
| `CPAPP-B.BIN` · `0x431890`, `0x4456B4`, `0xAFF302` | Locks `prepared` and RC target dimensions to `3840×2160` and expands PFR DMM dual-slot buffer capacity (`0x25B480 → 0x303600` at `0xAFF302`) for high-throughput frame delivery. |
| `CPAPP-B.BIN` · `0xA20550`, `0xA20582`, `0xA2073C` | Connects Pin 0 main recording (`unit 729`, validating `13,271,040 B` buffer size and dimensions before handoff) alongside Pin 1/2/3 preview outputs (LCD, EVF, HDMI, proxy, UVC) so live view and AF stay active during recording. |
| `CPAPP-B.BIN` · SplitEE L2 main descriptors (`v6.03-beta2`) | Populates SplitEE L2 main descriptors during runtime geometry reconfiguration so Focus Breathing Compensation and zoom rect updates work cleanly (see [CP SplitEE & Breathing Comp](../../docs/technical/en/cp-splitee-pipeline.md)). |
