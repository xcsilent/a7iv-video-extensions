# Extended Format Menu

[简体中文](../extended-format.md) | English | [Back to README](../../README_EN.md)

In **Movie** mode, a dedicated **Extended Format** submenu (7 profiles with 28 native menu/HUD/Main1 icons) is added under `Shooting → Image Quality`, along with a live **Main1** overview tile and automatic merging into both the Main-tab File Format list (Screen 749) and the **Fn menu / Custom Key File Format list (Screen 212)**. The camera remembers your selection across cold boots.

## Usage & Profile Switching

1. **Open the menu**: Turn the mode dial to **Movie**, then navigate to `Menu → Shooting → Image Quality → Extended Format`, click the File Format tile on the **Main1** screen, or open File Format from the **Fn menu / Custom Key**.
2. **Choose by delivery goal**:

| Shooting / Delivery Goal | Extended Format (Menu Label) | Main1 Tile | Main Clip Specification |
| --- | --- | --- | --- |
| 5.8K oversampled high-detail UHD 16:9 (PAL / NTSC) | [XAVC HS 5.8K>4K 1.2x](5k8-oversampled.md) | `5.8K>4K 1.2x` | HEVC, 3840×2160 (5.8K oversampled), 16:9, PAL 50p / NTSC 47.952p |
| 5.8K oversampled Full HD (PAL / NTSC) | [XAVC S 5.8K>HD 1.2x](5k8-oversampled.md) | `5.8K>HD 1.2x` | XAVC S H.264, 1920×1080 (5.8K oversampled), 16:9, PAL 50p / NTSC 47.952p |
| Standard full-width UHD 16:9 widescreen editing | [XAVC HS 3.5K>4K FF](4k-full.md) | `3.5K>4K FF` | HEVC, 3840×2160, 16:9, 50p / 59.94p |
| Multi-aspect reframing (16:9 + 9:16 vertical) | [XAVC HS 3.5K OG](open-gate.md) | `XAVC HS 3.5K OG` | HEVC, 3456×2304, 3:2, 50p / 59.94p |
| Lightweight direct-delivery Full HD | [XAVC S 3.5K>HD FF](3k5-hd.md) | `3.5K>HD FF` | H.264, 1920×1080, 16:9, 50p / 59.94p |
| S35 framing with true 4K 3:2 reframing (PAL / NTSC) | [XAVC HS 4K 3:2 1.39x](s35-4k-32.md) | `4K OG 1.39x` | HEVC, 3840×2560 (5.0K `1.395×` oversampled), 3:2, PAL 50p / NTSC 47.952p |
| Near-full-frame 100p slow motion + full gyro (PAL) | [XAVC HS 3.2K 1.1x](3k2-100p.md) | `3.2K 1.1x` | HEVC, 3200×1792 (`1.095×` crop), 16:9, PAL 100p (`280M/200M`) |

3. **Bitrate & bit depth**: **Extended Format** selects the aspect ratio and codec family; **Record Setting** selects bitrate, chroma subsampling (4:2:2 / 4:2:0), and bit depth (10-bit / 8-bit). Switching from OG (HEVC) to HD (H.264) changes codec family—check **Record Setting** afterwards to confirm your target profile.
4. **Return to stock formats**: Simply select any stock format in the native **File Format** menu (e.g., XAVC S 4K or XAVC HS 4K) to exit Extended Format immediately.
5. **Photo, Direct Rec & S&Q isolation**: Switching to Photo or S&Q—or pressing REC from Photo mode (Direct Rec)—automatically disables Extended Format and Log Shooting so stock stills, direct recording, and S&Q stay unaffected; returning to Movie mode restores your previous extended selection (`v6.03-beta2` eliminates transient APS-C crop glitches during mode switches; see [AP/CP Protocol & Mode Isolation](../../docs/technical/en/ap-cp-protocol-and-menu.md)).

## Patch Locations & Implementation Details

| Component & VA | Role & Technical Details |
| --- | --- |
| `appFw.so` · `0x17379B0`, `0x1C15C18` | Zero-UXC approach: dynamically registers the standalone menu page (`menu 1567`) and all five extended entries at boot, attaching it to the Movie Image Quality menu while hiding it in non-Movie modes. |
| `appFw.so` · `0x18A5AFC`, `0x2221878`, `0x221F658`, `0x2221054` | Renders the 2-line Main1 overview tile and merges extended formats into Screen 749 (menu 34) strictly on the Main tab, leaving Shooting menu, My Menu, Photo, S&Q, Timelapse, and Direct Rec strictly native. |
| `appFw.so` · `0x1C09EE4`, `0x1C0C09C`, `0x1C0C0B8`, `0x1C02A2C`, `0x2230C60`, `0x2231368` | Merges all five extended formats into the Fn menu / Custom Key black-belt File Format list (Screen 212, menu 34), handling item enumeration, dial stepping, bidirectional index mapping, and initial selection highlight while keeping non-Movie modes strictly native. |
| `appFw.so` · `0x18C4C38`, `0x18B48AC` | Hooks menu list labels, Main1 tile text, and live-view HUD format strings so the camera clearly distinguishes all five extended formats on screen. |
| `appFw.so` · `0x1C9F054`, `0x1CD2F40`, `0x317AAF8` | Constrains selectable frame rates per profile (50p / 59.94p; blocks non-50p/60p on XAVC S HD profiles), clears the extended state when any stock format is confirmed, and safely restores saved state on cold boot. |
| `appFw.so` · `0x35F8DF8`, `0x35E5474`, `0x35F2DE0` | Reuses stock XAVC HS 4K (`format = 6`) and XAVC S HD (`format = 8`) containers while appending format tokens (`0xA5..0xAC`) to the 20-byte `0x4000` AP→CP format message. |
| `CPAPP-B.BIN` · `0x30448A`, `0x3044F8`, `0x7D50FA`, `0xA21E3A` | Captures the extended token at `0x4000` parse start/end (supporting both NTSC `sysfr=0` and PAL `sysfr=1`), bumps generation epoch, and mirrors it into the VSYNC working snapshot. |
| `CPAPP-B.BIN` · `0x449902`, `0x2411B8..0x241934` | Forces full pipeline/AF-grid rebuild whenever the extended token changes; `k60_preview_cache_key` mixes in the mode code to prevent `0x0882`/`0x5002` SplitEE cache collisions. |

**Device Validation**: Switching across all five profiles, Main1 tile and Main-tab merge, cold-boot restore, returning to stock formats, and Photo/Direct-Rec/S&Q isolation have been verified on development hardware.
