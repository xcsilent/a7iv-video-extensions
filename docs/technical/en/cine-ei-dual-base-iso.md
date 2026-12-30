# Dual Base ISO `800 / 3200` Cine EI / Cine EI Quick & Third-Party Battery Unlock

[简体中文](../cine-ei-dual-base-iso.md) | English | [Back to Technical Index](README.md)

> [!NOTE]
> Verified on hardware and covered by offline Unicorn/QEMU contract tests ([test_cine_ei_contract.py](../../../src/ap/tests/test_cine_ei_contract.py), [test_ap.py](../../../src/ap/tests/test_ap.py), [test_cp.py](../../../src/cp/tests/test_cp.py)); synced to `patch/*.json` and [src/](../../../src/README_EN.md).

This document describes the AP/CP software contract for **Dual Base ISO (`800 / 3200`) Cine EI / Cine EI Quick**, the strict monitoring-vs-recording separation guardrails, and the software scope of the **4-instruction third-party NP-FZ100 battery certification bypass**.

---

## 1. Cine EI End-to-End Architecture

```mermaid
flowchart LR
    UI["AP Menus / Fn / HUD / Custom Keys<br/>Log Shooting (4 modes) · Base ISO (800/3200)<br/>Exposure Index (160..51200, 26 steps)"] --> EI["AP Logic<br/>AP_LUT_EI_SLOT / EI2_SLOT<br/>HAITA Rules + ISO 0x4029"]
    EI -->|"Physical Base ISO (800 or 3200)"| REC["CP Recording Main Path<br/>Locked Physical Sensor Gain<br/>Zero EI Gain Baked Into MP4"]
    EI -->|"'LUT1' op=4 (SetEiGain)<br/>active / ei / base_iso"| MON["CP Live Monitoring Path (VFX MLUT)<br/>log2(EI / BaseISO) Display Compensation<br/>Auto-Resets to 1.0x on Exit/Playback"]
```

---

## 2. AP Menu Unlocks, HAITA Rules & Dual Base ISO Mapping

### 2.1 Unlocking All 4 Log Shooting Modes & Controls
Stock Ver. 6.02 ships full Cine EI UI assets disabled on the ILCE-7M4 model column (`col=19`). [build_ap.py](../../../src/ap/build_ap.py) enables them cleanly without modifying UXC packages:
- **Menu & Option Tables**: Unlocks `Log Shooting` (`Off / Flexible ISO / Cine EI Quick / Cine EI`), `Base ISO` (`800 / 3200`), `Base Sensitivity Switch`, `Exposure Index (EI)`, and gamut/LUT option flags (`menu_col19` / `menu_opt_col19`).
- **Quick Controls**: Enables Fn menu entries (`ISO/EI`, `Base ISO`, `Select LUT`, `Display LUT`), Main1 tiles, viewfinder HUD widgets, and custom key/dial bindings (`ISO_EI_0x542`, `BaseISOSwitch_0x543`), while deliberately keeping stock Movie ISO (`0x1C0`) active so existing NVRAM custom dial assignments remain intact.
- **HAITA Constraints**: Updates `HAITA_PRMID_LIMITS` for `setting_log_shooting` (4), `setting_base_iso` (3), `setting_base_iso_switch_ei` (15), `setting_exposure_index_base_iso_{auto,low,high}` (26 / 14 / 26), and `setting_base_sensitivity` (3) so Sony's native mutual-exclusion state machine remains coherent.

### 2.2 Dual Base ISO `800 / 3200` & 26-Step EI Contract
- **Locked Physical Gain**: Under `Cine EI` and `Cine EI Quick`, physical recording gain stays locked at **ISO 800 (Low Base)** or **ISO 3200 (High Base)** (wired via `cine_ei_base3200` and `ISO4029Post`). Changing Exposure Index across its 26 steps (`160..51200`, verified in [test_cine_ei_contract.py](../../../src/ap/tests/test_cine_ei_contract.py)) alters monitoring brightness only—recorded MP4 noise floor and dynamic range stay invariant.
- **Zero-Relocation Placement**: All added AP Cine EI bridge logic lives in verified `0-xref` dead slots `AP_LUT_EI_SLOT` (`0x3196A54`) and `AP_LUT_EI2_SLOT` (`0x3185F4C`) with zero `.rela.dyn` additions.

---

## 3. AP ↔ CP `'LUT1'` `SetEiGain` Protocol & Anti-Bake Guardrails

[lut_uipc_abi.h](../../../src/abi/lut_uipc_abi.h) extends the existing 56-byte `'LUT1'` UIPC channel (`0x92AE085A` / `0x02AE085A`) with `op = 4` (`A7M4_MLUT_OP_SET_EI_GAIN`):

| Word | Field | Valid Range |
| :--- | :--- | :--- |
| `msg[0]` | Protocol magic | `'LUT1'` (`0x4C555431`) |
| `msg[1]` | Opcode | `4` (`A7M4_MLUT_OP_SET_EI_GAIN`) |
| `msg[2]` | `active` flag | `0` (reset neutral `1.0×`) / `1` (enable EI compensation) |
| `msg[3]` | Exposure Index `ei` | `160 .. 51200` |
| `msg[4]` | Current `base_iso` | `800` or `3200` |

### CP Recording Isolation & Auto-Reset Invariants
In [cp_vfx_mlut.c](../../../src/cp/vfx_mlut/cp_vfx_mlut.c), three strict invariants protect recorded footage:
1. **Zero Recording Bake**: Whenever the main recording output is configured to bake looks (e.g., PPLUT direct bake), CP refuses non-unity EIGAIN so display brightness offsets can never contaminate recorded MP4 frames.
2. **S-Log3 Thru + Live EI Preview**: When `Display LUT` is Off in Cine EI, CP switches the monitoring LUT stage to straight-through while keeping EIGAIN active so the S-Log3 preview still reflects EI changes in real time.
3. **Neutral Reset on Exit/Playback**: Leaving Cine EI, entering Still or Playback mode, or receiving `active = 0` immediately resets monitoring gain to `1.0×` (`ei = base_iso = 800`).

---

## 4. Third-Party Battery Soft-Certification Bypass (`battery-bypass`)

To prevent third-party NP-FZ100 batteries from triggering nag popups or hiding remaining percentage, [build_ap.py](../../../src/ap/build_ap.py) applies **4 single-instruction patches (16 bytes total)** inside AP's `infra_wrapper_upm_callback_battery_level` (`0x3642438`):

- **Coverage**: Covers both single-battery body slots (`0x3642634`, `0x3642738`) and dual-slot vertical grip reads (`0x36427E4`, `0x36428E4`), returning `BL_CERTIFICATION_STATUS_OK` (`1`) for the software auth flag.
- **Safety Boundary**: Preserves shared vertical-grip notification logic and leaves every hardware/kernel safety protection in `upm.ko` (voltage, thermal, overcurrent shutdown, and charging safeguards) completely untouched.
