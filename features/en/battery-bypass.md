# Third-Party NP-FZ100 Battery Certification Bypass (`battery-bypass`)

[简体中文](../battery-bypass.md) | English | [Back to Home](../../README_EN.md)

> [!NOTE]
> **Sync Status**: Included in `patch/appFw.so.json` (feature `battery-bypass`, 4 single-instruction patches) and [src/ap/build_ap.py](../../src/ap/build_ap.py).

Resolves Ver. 6.02's "The operation and safety of this battery cannot be guaranteed" boot warning popup and hidden battery percentage on third-party NP-FZ100 batteries at the AP application layer.

## Coverage & Effect

- **No Boot Nag Popup**: Third-party batteries boot straight into shooting without requiring manual confirmation every power cycle.
- **Restored Battery Percentage**: Restores normal remaining-percentage icons on both LCD and EVF.
- **Body + Vertical Grip**: Covers both the single camera body battery slot and both slots of official/third-party vertical battery grips (4 auth-check sites).

## Safety Boundary

- Only bypasses AP's software authentication flag check; **all kernel-level hardware protections in `upm.ko`** (voltage monitoring, thermal cutoff, overcurrent/undervoltage shutdown, and charging safeguards) remain 100% active.
- Always use reputable NP-FZ100 batteries with proper protection circuitry; **always use a fully charged genuine Sony battery when flashing firmware**.

## Technical Deep Dive

See [Dual Base ISO `800 / 3200` Cine EI / Cine EI Quick & Third-Party Battery Unlock (Section 4)](../../docs/technical/en/cine-ei-dual-base-iso.md#4-third-party-battery-soft-certification-bypass-battery-bypass).
