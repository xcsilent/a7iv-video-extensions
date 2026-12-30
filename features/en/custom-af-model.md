# Custom AF Subject Models (`.afm` / `AFM1 v1`)

[简体中文](../custom-af-model.md) | English | [Back to Home](../../README_EN.md)

> [!NOTE]
> **Sync Status**: Verified on hardware; `libaf.so` (`v1`) is bundled in `patch/plugins/` and open-sourced under [src/af_plugin/](../../src/af_plugin/) alongside the [src/sa07_af/](../../src/sa07_af/README.md) trainer.

**Custom AF Subject Models (`.afm` / `AFM1 v1`)** let ILCE-7M4 load community or self-trained CXD90057 SA07 neural-network dictionaries, merging up to **16** custom subject models (cars, airplanes, insects, etc.) directly into Sony's native **Subject Detection** list, Fn menu, and custom key cycle—while keeping stock Human, Animal, and Bird AF 100% intact.

## `AED2` vs. `BED` Dual-Host Modes

| Host Type | Dictionary Layout | Size | Characteristics |
| :--- | :--- | ---: | :--- |
| **`AED2` (Primary, Recommended)** | 4-file dual-view dual dictionary (`dic1 + dic2 + dica_s2f + dicb_s2f`) | ~`1.03 MB` | Higher capacity, multi-angle & low-light/defocus robustness; hot-reloads via Animal host |
| **`BED` (Lightweight)** | 2-file single dictionary (`dic1 + dic2`) | ~`540 KB` | Compact footprint, fast training iteration; hot-reloads via Bird host |

Both host types coexist seamlessly in the camera library; switching back to stock Human, Animal, or Bird automatically restores factory read-only dictionaries.

## Quick Setup & Import

1. **Download Published Models**: Visit the AF Model Library in **[A7 IV Color & AF Lab ↗](https://xcsilent.github.io/a7iv-video-extensions/)**:
   - **`Car 2026 · AED2 v1`** (`car_aed2_2026.afm`) — dual-view car/vehicle detection;
   - **`Airplane 2026 · AED2 v1`** (`airplane_aed2_2026.afm`) — dual-view aircraft detection.
2. **Copy to Memory Card** (both slots scan automatically; max `1.5 MiB` per file):
   - **SD Card**: `/PRIVATE/SONY/PRO/AF/`
   - **CFexpress Type A (CFA)**: `/SONY/PRO/AF/`
3. **Import & Switch**:
   - Open `Manage AF Models` in the Focus menu to import `.afm` files into the camera's persistent library (up to 16 models, automatically reserving free headroom on `/cert`);
   - Select imported models directly inside Sony's native **Subject Detection Target** list (Main Menu, Fn menu, or custom key)—switching takes ~0.2 s with no reboot required and persists across card swaps and battery pulls.

## Train Your Own & Technical Deep Dive

- **Training Knowledge Base & SOP**: [Custom SA07 AF Model Training Knowledge Base](../../docs/technical/en/sa07-af-training-guide.md) (network topology, fixed-point zero-saturation rules, pitfall matrix, and 4-step new-subject checklist).
- **Open-Source Trainer**: [src/sa07_af/README.md](../../src/sa07_af/README.md) provides hardware-exact PyTorch QAT training, lossless dictionary codecs, and `pack_afm.py` verification.
- **Plugin & Hot-Reload Architecture**: See [Custom AF Subject Models (`.afm` / `AFM1 v1`), Dual-Host Hot Reload & SA07 Training Pipeline](../../docs/technical/en/custom-af-model-sa07.md).
