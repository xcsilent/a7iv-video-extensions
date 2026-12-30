# Creative Look+ (Custom Creative Look `.clk` v1)

[简体中文](../custom-creative-look.md) | English | [Back to Home](../../README_EN.md)

> [!NOTE]
> **Sync Status**: Verified on hardware across Still & Movie modes; `libclk.so` (`v1`) is bundled in `patch/plugins/` and open-sourced under [src/clk/](../../src/clk/).

**Creative Look+ (`.clk` v1)** brings **still & video** custom in-camera color styles to ILCE-7M4: import up to **47** `.clk` looks directly into Sony's native **Creative Look** list (shared across Main Menu, Main1 tile, Fn menu, and custom keys with icon `U+E662`), complete with Sony's 8 fine-tune sliders and persistent memory across card swaps and cold reboots.

## Quick Setup & Import

1. **Get or Convert `.clk` Files**:
   - Browse **[A7 IV Color & AF Lab ↗](https://xcsilent.github.io/a7iv-video-extensions/)** to download **208** ready-to-shoot `.clk` looks (10 official Fujifilm F-Log2 film simulations, 166 Hearts-Ace `#m4`, 32 Erlla) plus 1:1 paired `.cube` video LUTs;
   - Or use the built-in client-side converter to convert `.xmp / .dcp / .xml / .cube / .json / .bin` into `.clk` with instant local-photo comparison.
2. **Copy to Memory Card** (ASCII filenames recommended; both slots scan automatically):
   - **SD Card**: `/PRIVATE/SONY/PRO/CLK/`
   - **CFexpress Type A (CFA)**: `/SONY/PRO/CLK/`
3. **Import & Shoot**:
   - Open `Exposure/Color → Color/Tone → Manage Creative Look` to import from Slot 1 or Slot 2 (single file, Import All, or Sync);
   - Pick your imported looks directly inside Sony's native `Creative Look` menu, Fn menu, or Main1 tile for live preview and straight-out-of-camera JPEG/video output.

## Notes

- **Persistent Storage**: Imported `.clk` recipes persist in `/cert/clk/` and reload automatically after card swaps or battery pulls.
- **Automatic Log / Picture Profile Isolation**: Whenever Picture Profile or Log Shooting (including Cine EI / 3D-LUT) is enabled, CP automatically bypasses `.clk` to avoid color interference.
- **Lossless Stock Slot Protection**: Active `.clk` looks temporarily borrow the `ST` slider slot and restore original `ST` sliders losslessly when switching back; `FL2 / FL3` are never touched.

## Technical Deep Dive

See [Creative Look+ (`.clk` v1) Cross-Core Color Pipeline, Container & Offline Fitting](../../docs/technical/en/custom-creative-look-pipeline.md).
