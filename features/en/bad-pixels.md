# Extended-Format Bad-Pixel Mapping

[简体中文](../bad-pixels.md) | English | [Back to README](../../README_EN.md)

All three extended formats (4K Full, 3.5K OG, and 3.5K HD) share the split left/right SplitEE sensor frontend. Because stock firmware lacks defect-table entries for this split readout layout, fixed hot pixels could otherwise remain visible at high ISO in low light. This patch automatically projects **your camera's own factory and user-added calibration tables** onto both halves in real time.

## Shooter Notes

- **Completely automatic**: No menu toggle or external defect file is required—it activates automatically whenever you select any extended format.
- **Per-camera calibration**: Defect coordinates are unique to every sensor; the patch reads your body's native calibration catalog directly and never mixes tables across cameras.
- **Covers all three formats**: Correction runs in the raw Bayer domain before scaling or cropping, so 4K Full, 3.5K OG, and 3.5K HD all benefit before output generation.

## Dark-Frame Measurements

Measured on a single test body at **ISO 3200, 1/60 s, S-Log3, body cap on**. For each pixel location, mean luma across 270 frames was compared to its local neighborhood (10-bit luma code values; delta `> 8` counted as an over-threshold fixed hot pixel):

| Main File | Decoded Frames | Max Luma Delta | Over-Threshold Hot Pixels |
| --- | ---: | ---: | ---: |
| **4K Full** (3840×2160) | 270 | 2.92 | **0** |
| **3.5K HD** (1920×1080) | 270 | 3.99 | **0** |

> Scope: Results reflect two dark-frame clips on one test body where previous fixed peaks across left, right, and overlap zones were eliminated. 3.5K OG shares the identical frontend correction but was not separately tallied; live cache refresh after running in-camera Pixel Mapping still awaits dedicated verification.

## Patch Locations & Implementation Details

| `CPAPP-B.BIN` VA | Role & Technical Details |
| --- | --- |
| `0x7D9EA6` | Intercepts `sub_7D9DA2 → sub_7D9472` defect loading: performs 2×2 Bayer phase-preserving projection of factory and user tables into four hardware tables covering left, right, and overlap windows (`idx=25/26`), followed by an explicit ARM L1+L2 D-Cache clean (`0x56DED8`) before hardware DMA. |
| `0x7DDA94` | Intercepts calibration-catalog write convergence so any runtime calibration update invalidates the cached projections safely. |
| `0x7DA8B2` | Intercepts user defect-table clearing (`sub_7DA868`) to invalidate the projected user tables before invoking the stock clear routine. |
