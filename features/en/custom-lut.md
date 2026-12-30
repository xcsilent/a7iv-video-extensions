# Native Custom 3D-LUT

[简体中文](../custom-lut.md) | English | [Back to README](../../README_EN.md)

Unlocks the α7 IV silicon's built-in **17×17×17 RGB hardware 3D-LUT engine (VFX MLUT)** and Sony's hidden native LUT menus. Import custom `.cube` files into **User1–User16** or use the built-in **s709** and **709(800%)** looks across both stock video modes and all five extended formats.

## Usage Workflow & Key Capabilities

### Step 1: Import `.cube` Files

1. Copy standard **17³ or 33³ `.cube`** files into `/PRIVATE/SONY/PRO/LUT/` on an **SD card**, or `/SONY/PRO/LUT/` on a **CFexpress Type A (CFA) card**.
2. Open `Menu → Shooting → Image Quality → Manage User LUT` and import into any `User1–User16` slot.
3. Imported LUTs are stored persistently inside the camera (`/cert/lut` via the `/usr/data/lut -> /cert/lut` symlink) and survive card swaps, power cycles, and battery removal (when packaging locally, follow [AGENTS_EN.md](../../AGENTS_EN.md) to create and verify `data/lut -> /cert/lut` in `dev/nflasha15`).

### Step 2: Choose Your Workflow

| Workflow | Camera Setup | LCD / EVF Preview | Recorded Main File | Embedded MP4 LUT |
| --- | --- | --- | --- | --- |
| **Log Shooting + LUT Monitoring (for grading)** | Enable **Log Shooting (Flexible ISO)** → select LUT → turn **Display LUT** ON | Real-time 3D-LUT preview (toggle **Display LUT** OFF to view raw Log instantly) | **Clean 10-bit S-Log3** (`S-Gamut3` or `S-Gamut3.Cine`) | When **Embed LUT File** is ON, embeds the selected user `.cube` inside the MP4 & `M01.XML` |
| **Baked PPLUT Direct Output (ready to deliver)** | Turn **Log Shooting** OFF → select Picture Profile **`PPLUT1–PPLUT4`** (linked to your LUT) | Real-time 3D-LUT preview | **3D-LUT baked directly into recorded pixels** (do not re-apply the same LUT in post) | Not embedded |

### Key Runtime Capabilities

- **Automatic S-Log3 Base ISO 800 alignment**: Enabling Log Shooting automatically disables DRO and Creative Look, applies S-Log3 ISP parameters, and aligns Base ISO to 800 to match stock PP8 metering.
- **Accurate direct-output contrast**: Loads the 124-byte non-uniform hardware sampling grid via DMA so baked user LUTs match offline transforms (verified identity LUT luminance slope is **`0.996`**, and ASTIA direct output matches offline LUT application within **`0.43%` MAE**).
- **Cold-boot auto-restore**: After power cycling, sleep-wake, or returning from playback, both PPLUT direct output and Log Display LUT automatically reload your active LUT without manual re-selection.
- **Custom Key / Dial shortcuts**: Unlocks **Display LUT Switch** (Movie + Playback) and **Select LUT** (Movie) in Custom Key/Dial Set so you can bind LUT toggling and selection directly to physical buttons while keeping Still mode strictly native.

## Patch Locations & Implementation Details

| Component & VA | Role & Technical Details |
| --- | --- |
| `appFw.so` · `0x5928AB0`, `0x5907342`, `0x5904962`, `0x5910A3A`, `0x560C110` | Unlocks 9 LUT menu descriptors, 33 option rows for model column `menu_col=19`, and 11 HAITA availability entries (including `PPLUT1–4` bounds clamps). |
| `appFw.so` · `0x3F9E6CA`, `0x3F44F9E` | Unlocks `col19` flags in the Custom Key/Dial Set table (`dword_3F1DBC8`) for **Display LUT Switch** (`0x59C`, Movie + Playback) and **Select LUT** (`0x1F5`, Movie), keeping Still mode flags strictly disabled. |
| `appFw.so` · `0x313A8E8`, `0x313A938` (stock `0x4B95C59..0x4B95C78` untouched) | Preserves stock `/usr/data/lut/AAA\0` and `/usr/data/lut\0` byte-for-byte so the shared `0x4B95C67` (`AAA\0`) UX layer ID stays intact; the boot mount hook auto-creates `/cert/lut` and `/cert/lut/AAA` on the camera's existing `/cert` partition, paired with the `data/lut -> /cert/lut` symlink inside `dev/nflasha15` (ext2) for persistent imports and native MP4 `ELUT`/`SONYBCUB` embedding. |
| `appFw.so` · `0x35E7A60`, `0x35E7A68`, `0x35E7A70`, `0x35E7A78` | Replaces four stubbed LUT IPC calls (`SetDisplayLut`, `SetLutParam`, `ApplyLut`, `SetUserLut`) with `'LUT1'` UIPC messages carrying slot state, display toggle, and DMM `0x62A` physical buffer addresses to CP. |
| `appFw.so` · `0x35F4A74`, `0x35F66FC`, `0x35EEE70`, `0x359EFB4` | Synchronizes S-Log3 ISP (DRO/CL off + PP8/9), Base ISO 800 (`0x4029`), and bulk `0x4063` boot/wake/playback replay; keeps the PPLUT ISP source in S-Log3/SG3.Cine so `S-Gamut3` user slots perform a single gamut conversion via CP Look 5 `SG3CTOSG3`, and reloads the full `48,000 + 124 B` table after bulk reply for automatic cold-boot restore. |
| `appFw.so` · `0x4AB7CBC..0x4AB7CBF` | Enables the four `PPLUT1–PPLUT4` slots in the Picture Profile table. |
| `CPAPP-B.BIN` · `0x150A66`, `0xA64ACA`, `0xA94A0C..0xA94AA4` | Clears factory disable byte `0x0143C9F5`, activates Task 160 and DMAC-5, replaces the five stubbed `ddl_VfxSetMlut*` drivers, and adds `MLUT_CONFIG_ENABLE (0x4C334443)` at `0xA94A7E` / `0xA64ACA` to DMA the trailing **124-byte (31-word) non-uniform sampling grid config** to `MLUT+0x400` before enabling 3D-LUT. |
| `CPAPP-B.BIN` · `0xA9520A`, `0xA97E7A`, `0xA97EA0` | Per-VSYNC output routing: keeps `Out0` bypassed (clean Log) while toggling `Out1..3` flicker-free in Log mode (including FHD channel split), enables all outputs in PPLUT mode, preserves `bit21/bit28` across secondary reloads, and in `v6.03-beta2` holds VFX MLUT via per-frame `a9` state across draining S-Log3 tail frames (see [VFX MLUT 3D-LUT Implementation](../../docs/technical/en/vfx-mlut-3d-lut.md)). |

**Device Validation**: `.cube` import, Base ISO 800 alignment, recording/monitoring split, dual-gamut switching, MP4 `SONYBCUB` embedding, PPLUT direct-output luminance accuracy (identity & ASTIA), and cold-boot auto-restore have all passed on hardware. Live color-chart comparison for the PPLUT `S-Gamut3` user slot remains pending.
