# AP/CP Protocol, Zero-UXC Menu Injection & Mode Isolation

[简体中文](../ap-cp-protocol-and-menu.md) | English | [Technical Index](README.md)

This guide explains how `appFw.so` injects the standalone **Extended Format** submenu without touching Sony's UXC archives, signals profiles to CP via `0x4000`, and enforces strict Photo / Direct-Rec isolation in `v6.03-beta2`.

---

## 1. Zero-UXC Menu Injection & Cross-Core Process Flow

```mermaid
flowchart LR
    INIT["Menu Factory Init (0x17379B0)"] --> BUILD["Build menu=1567 / rows 5593..5596 @ ext_state (0x8F60000)"]
    BUILD --> REG["Register into Movie Image Quality via 7 Stock Tables"]
    REG --> USER["User Selects Extended Format (4K Full / 3.5K OG / 3.5K HD)"]
    USER --> CHK{"ext_is_movie_mode() ? (Movie Dial && !DirectRec)"}
    CHK -- "No (Photo / DirectRec / S&Q)" --> STOCK["Keep Stock Format & Stock Log (selected=0)"]
    CHK -- "Yes (Movie)" --> LAZY["Lazy Restore: ext_active_movie_or_restore()"]
    LAZY --> W1["Send 0x4063 / 0x40A2=Uncropped & 0x40A3=0"]
    W1 --> W2["Send 0x4000 + Tail Token (0xA6 / 0xA7 / 0xA8)"]
    W2 --> CP["CP Captures Token -> Bump mode_epoch -> Enter 0x5002"]
```

### Implementation Details

Rather than unpacking and rebuilding Sony's large UXC menu resources, `appFw.so` registers a standalone menu page purely at runtime:

- **Reusing Stock Container Bases**:
  - `XAVC HS 4K Full` (`ITEM_FULL = 5594`) and `XAVC HS 3.5K OG` (`ITEM_OG = 5595`) reuse stock `format = 6` (XAVC HS 4K, 10-bit HEVC).
  - `XAVC S 3.5K HD` (`ITEM_FHD = 5596`) reuses stock `format = 8` (XAVC S HD, H.264 50M 4:2:2 10b / 50M 4:2:0 8b / 25M 4:2:0 8b), keeping Record Settings, HUD HD icons, MP4 muxing, and playback 100% native.
- **Runtime Registry Construction**:
  - At menu factory init (`VA 0x17379B0` / `0x1C15C18`), `appFw.so` populates `ext_state` (at owned tail BSS `0x8F60000`, `<= 4096 B`) from stock templates (`ext_page_template[24]`, `ext_row_template[16]`) to build `menu = 1567` (`raw_page = 1589`) with 4 rows (`5593` hidden arrow placeholder + `5594..5596`), then inserts them via the stock 7-table registration helpers.
  - Stock **File Format** (`menu = 34`) keeps all 5 native rows intact; selecting any stock format (`VA 0x1CD2F40`) immediately clears `ext_state.selected` and saved preference.

```c
typedef struct {
    u32 ready;         /* 0=uninitialized, 2=menu & state ready */
    u32 av_patched;    /* AV-CAM.BIN runtime patch flag */
    u32 selected;      /* Active extended profile: 0=stock, 1=4K Full, 2=3.5K OG, 3=3.5K HD */
    u32 preference;    /* Persistent user preference across Photo/S&Q switches */
    u64 mpr_og_flag;   /* Verified libmpr+0x45EE80 pointer (guarded via GOT + ELF PH1) */
    u64 page[24];      /* Dynamically built menu=1567 page descriptor */
    u64 rows[4][16];   /* 4 menu item descriptors (5593..5596) */
} State;               /* Fixed in PT_LOAD[1] tail BSS @ 0x8F60000 */
```

---

## 2. AP → CP `0x4000` Tail-Byte Signaling

At `VA 0x35F8DF8`, AP appends a single profile token to the reserved tail of the 20-byte `0x4000` (`SetMovieFormat`) message:

| Extended Profile | AP Base Format | `0x4000` Tail Token | CP Target Output |
| --- | --- | --- | --- |
| Stock format | Stock value | `0x00` (untagged) | Stock pipeline |
| `XAVC HS 4K Full` | `format = 6` (HEVC) | `0xA6` | `3840×2160` (16:9) |
| `XAVC HS 3.5K OG` | `format = 6` (HEVC) | `0xA7` | `3456×2304` (3:2) |
| `XAVC S 3.5K HD` | `format = 8` (H.264) | `0xA8` | `1920×1080` (16:9) |

CP intercepts `0x4000` parse start/end (`VA 0x30448A`, `0x3044F8`, `0x7D50FA`, `0xA21E3A`) across both NTSC (`sysfr = 0`) and PAL (`sysfr = 1`), increments `mode_epoch`, and mirrors the token into the VSYNC working snapshot.

---

## 3. Photo Mode & Direct-Rec Isolation State Machine (`v6.03-beta2`)

### Root Causes Fixed

1. **Still → Movie Wire Ordering Race**: Entering Still mode clears `ext_state.selected` while keeping `preference`. During mode entry, `enter_rec_movie_mode_proc` dispatches `0x4063` (containing `0x40A2 SetAPSCMode`) **before** `0x4000` (`SetMovieFormat`). Reading `selected == 0` allowed stock 4K60 exclusion to push `0x40A2 = 2` (APS-C ON), causing CP to self-inject `0x40A3 = 1` (transient crop glitch).
2. **Photo Direct-Rec Leakage**: Pressing REC directly from Photo mode should stay on stock recording and stock Log state rather than inheriting Movie extended profiles.

### Implementation (`ap_ext_menu.c`)

```c
/* Live AP model globals:
 *   ext_still_movie_switch @ 0x8002328: 0 = Still dial, 1 = Movie/S&Q dial
 *   ext_direct_rec         @ 0x7FE28D8: 0 = Direct Rec ON (from Photo), 1 = OFF
 *   ext_exposure_mode      @ 0x8002E68: Movie exposure mask 0x83E0 */
static u32 ext_is_movie_mode(void) {
    u32 exp = ext_exposure_mode;
    return ext_still_movie_switch != 0U &&
           ext_direct_rec != 0U &&
           exp <= 15U && (((0x83E0U >> exp) & 1U) != 0U);
}
```

Three guards enforce clean transitions:
1. **Strict Photo & Direct-Rec Disable**: Both `ext_load_sidecar()` and `ap_lut_uipc.c`'s `is_log_isp_active()` require `ext_still_movie_switch != 0 && ext_direct_rec != 0`, keeping Photo and Direct Rec 100% stock.
2. **Movie → Still `pre-0x3003` Tag Preservation**: Preserves the `0x4000` extended tag across the pre-`0x3003` transition window while the Movie pipeline drains.
3. **Lazy Restore at Low-Frequency Wire Boundaries (`ext_active_movie_or_restore()`)**: Before `ext_apsc_wire`, `ext_frame_size_wire`, and `ext_prepare_format_input` emit `0x4063/0x40A2` or `0x40A3`, if `ready == 2 && ext_is_movie_mode() && selected == 0 && preference != 0`, `selected` is restored in place—eliminating transient APS-C crop glitches while keeping per-frame hooks side-effect-free.
