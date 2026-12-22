# S35 4K 3:2 (`0x0822`) Pipeline, DDX & EVF 3:2 Layout

[简体中文](../s35-4k-32-pipeline.md) | English | [Back to Technical Index](README.md)

> [!NOTE]
> Hardware-verified with full Unicorn / QEMU regression (`CP .text 87.5%`, `.stream 89.6%`, **zero new ROM hooks**), and included in the current public `patch/*.json` and [src/](../../../src/README_EN.md).

This guide documents how **S35 4K 3:2 (`XAVC HS 4K 3:2 S35`, `0x0822`, `5024×3350` 1.395× → `3840×2560` PAL 50p, token `0xAB`)** and **3.5K S35 3:2 (`0x0823`, `4672×3114` exact 1.50× → `3456×2304` PAL 50p / NTSC 60p, token `0xA5`)** extend the private catalog to **33 entries (Row 31 / Row 32)** on top of stock S35 timing (`0x0821`, `H=356 / 4.945 µs`), alongside **EVF 3:2 Focus Map/Tracking Frame auto-layout** and the `3.5K OG` APS-C S35 toggle.

---

## 1. End-to-End Data Flow

```mermaid
flowchart LR
    AP["AP: menu 1567 Row 6<br/>ITEM_S35_OG=5599<br/>0x4000 Token 0xAB"] --> CP_CAT["CP: 32-Entry Catalog Row 31<br/>0x0822 (cloned from 0x0821)<br/>4672x3114, H=356 (4.945 µs)"]
    CP_CAT --> SPLIT["SplitEE Dual Frontend<br/>4336x2890 Intermediate<br/>4-Side DDX (Tables 29/30)"]
    SPLIT --> ENC["Imola2 HEVC Encode<br/>3840x2560 3:2 PAL 50p<br/>mpr_og_flag = 2"]
    SPLIT --> AF["ZafSgcTable + 31-Row ZPD<br/>S35 Phase-Detect AF Grid"]
    SPLIT --> EVF["EVF 3:2 Auto-Layout<br/>cp_VdfRecalcLcdLayout(dev=2)<br/>Tracking Frame 0x129930"]
```

---

## 2. CP Architecture (Zero New ROM Hooks)

### 2.1 32-Entry Private Frontend Catalog (Row 31 = `0x0822`)
Stock `CPAPP-B.BIN` ships 30 catalog rows (`0..29`), previously extended to Row 30 (`0x0882` 5.8K). `0x0822` expands the private catalog to **32 entries (Row 31)**:
- **Cloned from immutable stock Row 23 (`0x0821` S35 4K60)**: Preserves stock NTSC (`view[11]`) and PAL (`view[12]`) SGC timing (`H = 356`, line period ~`4.945 µs`).
- **Full-height 3:2 vertical readout (`3114` rows)**: Expands active height from `2628` (16:9) to `3114` (3:2), yielding ~`15.40 ms` theoretical active readout—comfortably inside the `20.00 ms` PAL 50p frame period.
- **Exact table updates**: Patches `f5` (`778 / 16`), `f8` (`778 / 787`), `primary[13] = 3114`, `secondary[13] = 65`, `derived[4] = 43`, and `derived[8] = 1599`, leaving stock rows `0..29` byte-identical.

### 2.2 ZafSgcTable & 31-Row S35 ZPD Grid
- Clones the 624-byte stock `0x0821` `ZafSgcTable` (`0xC127D0`) and patches ZAF vertical window parameters for `3114` active rows (preserving S35 horizontal span `w0 = 0x09E0`, `vb = 316`).
- Extends the ZPD phase-detect AF grid to 31 rows so the added vertical 3:2 headroom maintains full AF and Focus Map coverage.

### 2.3 4-Side SplitEE DDX Static Bad-Pixel Mapping
- SplitEE processes `0x0822` into a `4336×2890` intermediate canvas with **4-side DDX static bad-pixel mapping (private table keys `29/30`)**, accurately re-projecting per-body factory and user defect tables across the cropped boundaries.

### 2.4 EVF 3:2 Focus Map & Tracking Frame Auto-Layout (Also Benefits 3.5K OG)
- Invokes `cp_VdfRecalcLcdLayout(dev=2)` to recalculate EVF 3:2 layout automatically while preserving existing VDF sub-crops.
- Synchronizes the EVF Tracking Frame transform (`0x129930`) for both `3.5K OG` (`0xA7`) and `S35 4K 3:2` (`0xAB`), with clean restoration when returning to 16:9 or Photo mode.

---

## 3. AP / `libmpr.so` / `AV-CAM.BIN` Coordination

| Layer | Mechanism |
| :--- | :--- |
| **AP Menu & HUD** | Adds Row 6 (`ITEM_S35_OG = 5599`, `XAVC HS 4K 3:2 S35`) to `menu 1567`, Main1 tile `4.7K>4K S35 OG`, HUD label `4K OG S35`, and `0x4000` tail token `0xAB`. |
| **APS-C S35 Indicator** | `ext_s35_value` reports `0` (On) for `sel == 6` and `2` (Off) for `sel == 1..5`, keeping UI indicators consistent with the physical S35 image circle. |
| **3:2 Record, Playback & Proxy** | Extends `mpr_og_flag` to 3 states (`0 = 16:9`, `1 = 3.5K OG 3456×2304`, `2 = S35 4K OG 3840×2560`) and supports 3:2 proxy recording (HEVC `1728×1152` / AVC `1152×768`). |
| **Idempotent Sentinels** | Tightens `libmpr.so` (`+0xD2B7C`) and `AV-CAM.BIN` (`0x21B8B4`) runtime hot-patch sentinels and widens `ext_wire` / `ext_bb` dead-slot headroom for 6 profiles. |
