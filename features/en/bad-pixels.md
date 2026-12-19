# Extended-Format Bad-Pixel Mapping

[简体中文](../bad-pixels.md) | English | [Back to README](../../README_EN.md)

All five extended formats (**5.8K>4K / 5.8K>HD** on the `0x0882` frontend, plus **4K Full / 3.5K OG / 3.5K HD** on the `0x5002` frontend) use split left/right SplitEE imaging frontends. Because stock firmware lacks defect-table entries for both modes, this patch automatically reads **your camera's own factory and user-added calibration tables** and builds four hardware tables in real time—using **exact 1:1 local window cropping (`0x0882` 5.8K)** or **2×2 phase-preserving projection (`0x5002`)**.

## Behavior & Key Characteristics

- **Completely automatic**: No menu toggle or external defect file is required—it activates automatically whenever you select any extended format.
- **Per-camera calibration**: Defect coordinates are unique to every sensor; the patch reads your body's native calibration catalog directly and never mixes tables across cameras.
- **Covers all five formats**: Correction runs in the raw Bayer domain before scaling or cropping, so 5.8K>4K, 5.8K>HD, 4K Full, 3.5K OG, and 3.5K HD all benefit before output generation.

## Dark-Frame Measurements

Measured on a spare test body with body cap on across decoded main recording clips:

| Main File | Frontend Mode | Decoded Frames | Key Metric | Over-Threshold Hot Pixels |
| --- | --- | ---: | --- | ---: |
| **5.8K>4K** (3840×2160, 50p) | `0x0882` (1:1 crop) | 336 | All `1,566` calibrated defects in ROI **`<= 1.125 LSB`** 3×3 residual; zero center seam (`0.151`) & zero right-edge cast | **0** in overlap / right-only |
| **4K Full** (3840×2160, ISO 3200) | `0x5002` (2×2 project) | 270 | Max luma delta `2.92` (10-bit luma, threshold `> 8`) | **0** |
| **3.5K HD** (1920×1080, ISO 3200) | `0x5002` (2×2 project) | 270 | Max luma delta `3.99` (10-bit luma, threshold `> 8`) | **0** |

> Scope: Results reflect dark-frame clips on one test body where calibrated peaks across left, right, and overlap zones were eliminated. 3.5K OG and 5.8K>HD share their respective frontend corrections; live cache refresh after running in-camera Pixel Mapping still awaits dedicated verification.

## Patch Locations & Implementation Details

| `CPAPP-B.BIN` VA | Role & Technical Details |
| --- | --- |
| `0x7D9EA6` | Intercepts `sub_7D9DA2 → sub_7D9472` defect loading (shared by `0x0882` and `0x5002`, zero new ROM hooks): (1) `0x5002` performs 2×2 Bayer phase-preserving projection into four tables (`idx=25/26`); (2) `0x0882` (5.8K) dynamically tracks the stock SplitEE left/right windows and applies exact 1:1 local cropping (`idx=27/28`, `attr=0, rm=1`, zero scratch allocation); both run an explicit ARM L1+L2 D-Cache clean (`0x56DED8`) before hardware DMA. |
| `0x7DDA94` | Intercepts calibration-catalog write convergence so any runtime calibration update invalidates the cached projections safely. |
| `0x7DA8B2` | Intercepts user defect-table clearing (`sub_7DA868`) to invalidate the projected user tables before invoking the stock clear routine. |
