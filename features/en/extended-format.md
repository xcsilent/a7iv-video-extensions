# Extended Format Menu

[简体中文](../extended-format.md) | English | [Back to README](../../README_EN.md)

In **Movie** mode, a dedicated **Extended Format** submenu is added under `Shooting → Image Quality`, allowing quick switching between **4K Full**, **3.5K OG**, and **3.5K HD**. The camera remembers your selection across cold boots.

## Shooter Guide: Selecting & Switching Modes

1. **Open the menu**: Turn the mode dial to **Movie**, then navigate to `Menu → Shooting → Image Quality → Extended Format`.
2. **Choose by delivery goal**:

| Shooting / Delivery Goal | Extended Format | Main Clip Specification |
| --- | --- | --- |
| Standard UHD 16:9 widescreen editing | [XAVC HS 4K Full](4k-full.md) | HEVC, 3840×2160, 16:9, 50p / 59.94p |
| Multi-aspect reframing (16:9 + 9:16 vertical) | [XAVC HS 3.5K OG](open-gate.md) | HEVC, 3456×2304, 3:2, 50p / 59.94p |
| Lightweight direct-delivery Full HD | [XAVC S 3.5K HD](3k5-hd.md) | H.264, 1920×1080, 16:9, 50p / 59.94p |

3. **Bitrate & bit depth**: **Extended Format** selects the aspect ratio and codec family; **Record Setting** selects bitrate, chroma subsampling (4:2:2 / 4:2:0), and bit depth (10-bit / 8-bit). Switching from OG (HEVC) to HD (H.264) changes codec family—check **Record Setting** afterwards to confirm your target profile.
4. **Return to stock formats**: Simply select any stock format in the native **File Format** menu (e.g., XAVC S 4K or XAVC HS 4K) to exit Extended Format immediately.
5. **Photo, Direct Rec & S&Q isolation**: Switching to Photo or S&Q—or pressing REC from Photo mode (Direct Rec)—automatically disables Extended Format and Log Shooting so stock stills, direct recording, and S&Q stay unaffected; returning to Movie mode restores your previous extended selection (`v6.03-beta2` eliminates transient APS-C crop glitches during mode switches; see [AP/CP Protocol & Mode Isolation](../../docs/technical/en/ap-cp-protocol-and-menu.md)).

## Patch Locations & Implementation Details

| Component & VA | Role & Technical Details |
| --- | --- |
| `appFw.so` · `0x17379B0`, `0x1C15C18` | Zero-UXC approach: dynamically registers the standalone menu page (`menu 1567`) and three entries at boot, attaching it to the Movie Image Quality menu while keeping it hidden in non-Movie modes. |
| `appFw.so` · `0x18C4C38`, `0x18B48AC` | Hooks both menu list labels and live-view HUD format strings so the camera clearly distinguishes each extended format on screen. |
| `appFw.so` · `0x1C9F054`, `0x1CD2F40`, `0x317AAF8` | Constrains selectable frame rates per extended profile (50p / 59.94p), clears the extended state when any stock format is confirmed, and safely restores saved state on cold boot (avoiding retired 8K frame-rate assertions). |
| `appFw.so` · `0x35F8DF8`, `0x35E5474`, `0x35F2DE0` | Appends a format token (`0xA6` = 4K Full, `0xA7` = 3.5K OG, `0xA8` = 3.5K HD) to the 20-byte `0x4000` AP→CP format message while synchronizing crop and aspect flags. |
| `CPAPP-B.BIN` · `0x30448A`, `0x3044F8`, `0x7D50FA`, `0xA21E3A` | Captures the extended token at `0x4000` parse start/end (supporting both NTSC `sysfr=0` and PAL `sysfr=1`), bumps generation epoch, and mirrors it into the VSYNC working snapshot. |
| `CPAPP-B.BIN` · `0x449902` | All three profiles share internal sensor mode `0x5002`; the plan-equivalence hook returns `0` whenever the extended profile token changes, forcing a full pipeline and AF-grid rebuild. |

**Device Validation**: Switching across all three profiles, cold-boot restore, returning to stock formats, and Photo/S&Q isolation have been verified on development hardware.
