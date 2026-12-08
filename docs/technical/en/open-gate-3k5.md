# End-to-End 3.5K Open Gate (`3456×2304`, 3:2) Implementation

[简体中文](../open-gate-3k5.md) | English | [Technical Index](README.md)

Delivering a complete **3:2 Open Gate (`3456×2304`, HEVC 50p/59.94p)** workflow coordinates six subsystems end to end: CP geometry, MPR muxing, codec runtime patching, dual-screen display, Focus Map, and rear LCD touch tracking.

---

## 0. End-to-End 3.5K Open Gate Process Architecture

```mermaid
flowchart LR
    S1["1. CP Geometry: 0xA7 -> 3456x2304, cp_CalcRcParams=3:2"] --> S2["2. Container & XML: ext_sync_libmpr_og(), MP4 + M01.XML"]
    S2 --> S3["3. Codec Hot-Patch: /dev/mem 0x401000000, 16 Idempotent Sites + I-cache"]
    S1 --> S4["4. Dual-Screen & Playback: 0x631A90 / 0x1E59A8, LCD/EVF 3:2 <-> 16:9"]
    S1 --> S5["5. 65x31 Focus Map: ZPD 27->31 Rows (2015 Blocks) + 36 AF Queries"]
    S4 --> S6["6. Rear Touch Frame: sub_1297E8 (0x129930), OG+LCD Index 4->3"]
```

## 1. Zero Vertical Crop Passthrough (`0xA7` Token)

When AP sends `0xA7` in `0x4000`:
- `k60_profile_prepared_wh` (`VA 0x431890`) and `k60_profile_rc_wh` (`VA 0x4456B4`) set `prepared` and RC targets to `3456×2304`.
- Both `cp_CalcRcParams` aspect queries (`VA 0x445DE6`, `0x445E72`) return `2` (`3:2`), bypassing the stock 16:9 top/bottom crop.

---

## 2. AP + `libmpr.so` Container & XML Sync

- `ext_sync_libmpr_og()` in `appFw.so` validates the `libmpr.so` GOT slot (`0x5A58C30`), ELF `PH1.p_memsz`, and hook word before updating `libmpr_base + 0x45EE80`.
- `libmpr.so` (`VA 0xD2B74`, `0xD2B7C`, `0x222BDC`, `0x1181D8`, `0x10CCEC`) propagates `3456×2304` to encoder setup, MP4 track headers, and `M01.XML` `<VideoLayout>`, while routing 3:2 proxy targets (`1728×1152` HEVC / `1152×768` AVC) via `VA 0x222CE4` / `0x222B6C`.

---

## 3. Idempotent Runtime `AV-CAM.BIN` Hot-Patching via `/dev/mem`

Rather than modifying `AV-CAM.BIN` on flash, `ext_ensure_av_cam_35k()` patches the resident codec image in reserved DRAM (`phys 0x401000000`) at runtime:

1. **Direct AArch64 Syscalls**: Inline `svc #0` (`sys6()`) opens `/dev/mem` and maps the target physical pages with zero external library calls.
2. **Idempotent Fast Path (~5 µs)**: Verifies the 16 resolution/aspect guard sites (`0x214780`, `0x21480C`, `0x20E7F8`, `0x2354E4`, `0x213834`, etc.), returning immediately if already patched or applying the 3:2 `3456×2304` encode/decode patches in place.
3. **Cache Coherency**: Flushes modified lines with `dc cvac` → `dsb ish` → `ic ivau` → `dsb ish; isb`.
4. **Cold-Boot Pre-Patch**: `ext_load_sidecar()` invokes `ext_ensure_av_cam_35k()` at boot so existing 3.5K OG clips on SD cards play back in native 3:2 immediately after power-on.

---

## 4. Dual-Screen Live View & Mixed Playback Self-Healing

Across Live View (`VA 0x631A90`) and playback (`VA 0x1E59A8`), CP dynamically updates rear LCD and EVF target rectangles between 3:2 and 16:9 based on each clip's actual dimensions, automatically re-laying out on playback exit so mixed 3:2 / 16:9 cards never squash or letterbox incorrectly.

---

## 5. 65×31 Full-Height Focus Map (In-Place ZPD Expansion)

While preserving the smooth 65-column Movie path (`id48 = 0`), CP expands the ZPD hardware table in place (`VA 0xA3C976`, `0xA3CC96`, `0xA3CC00`) from 27 rows to **31 rows (`y0 = 1`, 2,015 blocks)**, synchronizing IDT/SubOut2 (`VA 0x44159A`, `0x441AFC`, `0xA23D3E`), 36 AF aspect queries (`VA 0x8AA9EA`), and `appFw.so` (`VA 0x18B7C08`).

---

## 6. Rear LCD Touch-Tracking Frame Mapping (`sub_1297E8`)

At `CPAPP-B.BIN VA 0x129930` (`k60_tracking_lcd_aspect`), only when 3.5K OG is active on the `720×480` full-screen rear LCD path (`group == 1` with LCD bit set), the local table index is mapped from `4` (16:9) to `3` (3:2), leaving EVF, HDMI, and all non-OG modes untouched.
