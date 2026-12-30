# Dual Base ISO Cine EI / Cine EI Quick (`800 / 3200`)

[简体中文](../cine-ei.md) | English | [Back to Home](../../README_EN.md)

> [!NOTE]
> **Sync Status**: Verified on hardware and synced into the public `patch/*.json` manifests and [src/](../../src/README_EN.md).

Unlocks Sony Cinema Line's complete **4-mode Log Shooting menu (`Off / Flexible ISO / Cine EI Quick / Cine EI`)** on ILCE-7M4, locking physical sensor recording gain to the **`800 / 3200` Dual Base ISO** pair while compensating live monitoring brightness in real time across `EI 160..51200`.

## Mode Comparison

| Log Shooting Mode | Physical Recording ISO | Monitoring Brightness | Best For |
| --- | :--- | :--- | :--- |
| **Flexible ISO** | Changes freely with the ISO dial | Matches recorded brightness | Run-and-gun shooting without locking dual base steps |
| **Cine EI Quick** | Switches automatically between Base ISO `800` and `3200` | Tracks EI in real time | Dual-base dynamic range with single-dial convenience |
| **Cine EI** | Manually locked to Base ISO `800` or `3200` | Only live view tracks EI; recorded MP4 gain stays fixed | Controlled cinema exposure latitude allocation |

## Usage Notes

1. **How to Enable**: In Movie mode, open `Shooting → Image Quality → Log Shooting Setting → Log Shooting` and select `Cine EI` or `Cine EI Quick` (works across stock modes and all 7 extended formats).
2. **Fn & Custom Keys**: Unlocks Fn items, Main1 tiles, HUD widgets, and custom key/dial bindings (`ISO/EI`, `Base ISO Switch`, `Select LUT`, `Display LUT`) while preserving your existing stock Movie `ISO` dial binding.
3. **Zero Recording Contamination**: Adjusting EI affects live monitoring only (whether `Display LUT` is On or Off) and **never bakes brightness offsets into recorded MP4 clips**. Exiting Cine EI or entering Playback automatically restores neutral `1.0×` gain.
4. **Pair with Custom `.cube` LUTs**: Combine with 17³ `.cube` LUTs ([Native Custom 3D-LUT Guide](custom-lut.md)) for clean dual-base recording with accurate monitoring color.

## Technical Deep Dive

See [Dual Base ISO `800 / 3200` Cine EI / Cine EI Quick & Third-Party Battery Unlock](../../docs/technical/en/cine-ei-dual-base-iso.md).
