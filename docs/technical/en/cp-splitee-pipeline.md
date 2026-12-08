# CP `0x5002` SplitEE Pipeline, Breathing Comp & Bad-Pixel Mapping

[简体中文](../cp-splitee-pipeline.md) | English | [Technical Index](README.md)

This guide covers how `CPAPP-B.BIN` (ARM Thumb-2, `VA = file_offset + 0x108000`) bypasses the stock 4K 50p/60p Super 35 crop using the internal `0x5002` SplitEE dual-path frontend, fixes Breathing Compensation L2 rect reconfiguration, and re-projects per-body defect tables.

---

## 1. `0x5002` SplitEE Pipeline Architecture

```mermaid
flowchart TD
    TOK["AP 0x4000 Token (0xA6 / 0xA7 / 0xA8)"] --> EQ["0x449902 Equivalence Guard (Force Rebuild on Token Change)"]
    EQ --> STK["Private 16 KB Stack: k60_split5002_build()"]
    STK --> BLDR["Call Stock Dual Builder 0x6CCDBF -> config[0..1]"]
    BLDR --> L2["Populate L2 Main Descriptors (+4 = 0xBF5EC8 / 0xBF6A80)"]
    L2 --> RECONF["Breathing Comp / Zoom Rect Reconfig (0x6CE7A2 Reads +0x250)"]
    L2 --> BIND["k60_split5002_bind() -> Bind Parent Controller (0x11CC B)"]
    BIND --> CANVAS["Left/Right SplitEE Merge -> 4352x2904 Intermediate Canvas"]
    BPC["Per-Body Factory/User Defect Table -> SplitEE Re-Projection + Cache Invalidate"] --> CANVAS
    CANVAS --> RC["RC Scale Output (3840x2160 / 3456x2304 / 1920x1080)"]
    RC --> DMM["PFR DMM Dual-Slot Expansion (0x25B480 -> 0x303600 @ 0xAFF302)"]
    DMM --> PIN0["Pin 0 Main Rec (unit 729, 13,271,040 B Checked)"]
    DMM --> PIN13["Pin 1/2/3 Live View (LCD / EVF / HDMI / Proxy / UVC)"]
```

## 2. Resident Memory Layout

CP patches live in two verified zero-initialized regions:
- **`.text` bridges (`0x10441E0..0x1046000`, `7,712 B`, currently `4,540 B` used)**: Loaded via boot helper (`0x1044110..0x10441E0`), hosting Thumb-2 `BL`/`B` hook trampolines.
- **`.stream` core logic & state (`0x1564410..0x1568000`, `15,344 B`, currently `11,936 B` used)**: Hosts `hs4k_splitee.c`, `hs4k_pipeline.c`, and `vfx_mlut.c` with zero `libgcc` dependencies.

---

## 2. `0x5002` SplitEE Pair Construction (`hs4k_splitee.c`)

Internal sensor mode `0x5002` (theoretical readout ~`11.55 ms`) splits active readout across two overlapping EE channels merged into a **`4352×2904`** intermediate canvas, which RC then scales to `3840×2160` (`0xA6`), `3456×2304` (`0xA7`), or `1920×1080` (`0xA8`).

`k60_split5002_build()` validates the 592-byte `k60_split5002_inputs` struct on a private 16 KB stack and invokes the stock dual-EE builder (`0x6CCDBF`) to populate the 6,352-byte `k60_split5002_pair`:

```c
_Static_assert(sizeof(struct k60_split5002_inputs) == 592,  "inputs ABI");
_Static_assert(sizeof(struct k60_split5002_pair)   == 6352, "pair ABI");
_Static_assert(sizeof(struct k60_split5002_scope)  == 20,   "scope ABI");

static const u32 aux[2] = { 1u, 0u };
u32 rc = ((builder_fn)(uintptr_t)0x6ccdbfu)(
    p->config[0], in->source80, in->signal80, 0u, 0u,
    in->control36, in->parameters12, aux,
    in->coefficients20, in->target, p->config[1]);
```

`k60_split5002_bind()` then binds the pair to the `0x11CC`-byte parent controller after verifying non-overlapping spans (`separate()`) and issuing `dmb ish`.

---

## 3. Breathing Compensation / Zoom Rect L2 Reconfig Fix (`v6.03-beta2`)

When Focus Breathing Compensation or electronic zoom updates geometry at runtime, CP invokes the **Layer 2 dynamic rect reconfig routine (`0x6CE7A2`)**, which dereferences the main channel descriptor pointer at `p->config[i] + 4` (to read `control36` at `+0x250`).

Because `0x6CCDBF` leaves `p->config[i] + 4` as `NULL`, enabling Breathing Compensation previously failed on L2 reconfiguration. `v6.03-beta2` explicitly populates the stock `0x0880` `cam14`/`cam26` main descriptor pointers (`0xBF5EC8`, `0xBF6A80`, whose `+0x250` points to `0xBF6118`):

```c
static const u32 main_desc[2] = { 0xbf5ec8u, 0xbf6a80u };
for (u32 i = 0; i < 2u; ++i) {
    if (!word(p->config[i] + 0xcu + 45u * 4u) ||
        word(p->config[i] + 0xcu + 130u * 4u) == UINT32_MAX)
        return K60_SPLIT_INVALID;
    /* Populate cam14/cam26 descriptor pointers so 0x6CE7A2 never derefs NULL */
    copy(p->config[i] + 4u, (const u8 *)&main_desc[i], 4u);
}
```

---

## 4. Buffer Expansion, Sink Routing & Equivalence Guard

1. **PFR DMM Dual-Slot Expansion (`VA 0xAFF302`)**: Expands PFR DMM buffer capacity from `0x25B480` to `0x303600` for sustained 50p/59.94p throughput.
2. **Pin 0–3 Multi-Sink Routing (`VA 0xA20550` / `0xA20582` / `0xA2073C`)**: Connects `Pin 0` main recording (`unit 729`, validating `13,271,040 B` buffer size) alongside `Pin 1/2/3` live view (LCD, EVF, HDMI, proxy, UVC).
3. **Plan-Equivalence Guard (`VA 0x449902`)**: Because all three extended formats share `0x5002`, `k60_mode_plans_equivalent_bridge` returns `0` whenever the extended profile token changes, forcing a clean output and AF-grid rebuild.

---

## 5. Extended-Format Hardware Bad-Pixel Mapping

Stock static defect tables assume single-window sensor indexing and misalign with SplitEE's overlapping left/right windows. CP reads **each camera's own factory and user defect tables** directly (zero hardcoded coordinates), re-projects them onto the SplitEE left/right window offsets and scaling factors, and invalidates the calibration cache on extended-format transitions—reducing ISO 3200 dark-frame over-threshold fixed hot pixels to `0` across 270 frames.
