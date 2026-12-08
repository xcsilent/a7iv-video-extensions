# CP Mode Decision, State Snapshots & Tear-Free Switching

[简体中文](../cp-mode-decision-and-sync.md) | English | [Technical Index](README.md)

This guide explains how CP processes AP's `0x4000` format command through **table-driven validation → `DesiredState` → transactional `Snapshot` → completion callback → RC geometry generation** for tear-free mode switches.

---

## 1. Mode Decision & State Sync Flow

```mermaid
flowchart TD
    AP["AP 0x35F8E30 -> 0x35ED6E0: Send 20 B 0x4000 (8 B hdr + 12 B payload)"] --> DISP["CP Dispatch Table 0xFB0748 (317 entries) -> 0x4000 -> Thumb 0x3042E9"]
    DISP --> CHK["Validate Combo Table 0xE1124B (index size*7 + freq_idx) + raw Gate"]
    CHK --> G["Write Global DesiredState G (0x10FE5D0): size / freq / raw / yuvbit"]
    G --> PEND["0x304558 Registers Pending Callback 0x30461D @ 0x10FF2F8+0x0C"]
    PEND --> COPY["VSYNC/Task Boundary 0x7D50DA: Atomic Copy 0xD14 B -> Snapshot B (0x11CF8B8)"]
    COPY --> ACT["Promote Pending -> Active Callback Slot (0x10FF2E8+0x0C)"]
    ACT --> EQ["Plan Equivalence Hook 0x449902: Force Rebuild on Extended Token Change"]
    EQ --> RC["RC Geometry CalcRC (0x445A38) + 0x4455A4 (Queries 0x6C618C / 0x6C5DAC)"]
    RC --> ACK["All Conditions Met -> 0x30461D Writes response+8 = 0xF000 to AP"]
```

---

## 2. `0x4000` Dispatch & Validation

- AP sends a 20-byte `0x4000` message to `0x90030001` (`0x35F8E30 → 0x35ED6E0`) and checks `response + 8 == 0xF000`.
- CP dispatches via the 317-entry table at `VA 0xFB0748` (entry 0 → `0x3042E9`), maps `sysfr / ilmode` to internal frequency index `0..6`, and checks the static table at `VA 0xE1124B` (`size * 7 + freq_idx`) along with `raw` guards.

---

## 3. `DesiredState (G)` → `Snapshot (B)` Double-Buffered Contract

| Structure | CP VA | Size | Role |
| --- | --- | ---: | --- |
| **`DesiredState (G)`** | `0x10FE5D0` | `0xD14` B | Receives AP IPC writes (`+0x28 size`, `+0x2C freq`, `+0x34 mode`, `+0x58 raw`, `+0x5C yuvbit`, plus custom LUT fields `+0xB94..+0xBA4`) |
| **`Snapshot (B)`** | `0x11CF8B8` | `0xD14` B | Atomically copied from `G` at `0x7D50DA` / `0xA21E3A` so mode selection, RC, and VSYNC read a consistent generation |

Callback `0x30461D` is staged in `pending` (`0x10FF2F8+0x0C`), promoted to `active` (`0x10FF2E8+0x0C`) upon `G → B` copy, and only returns `0xF000` via `0x7D4DA2` once all readiness predicates in `B` hold.

---

## 4. RC Geometry Generation & Generation Consistency

`CalcRC` (`0x445A38`) and `0x4455A4` query ROM descriptors via `0x6C618C` and `0x6C5DAC` (`0x0880` → `7008×3942`, `0x0821` → `4672×2628`, stock `0x5002` preset → `1280×854`). Extended formats intercept at two key points:
1. **`0x449902` (`k60_mode_plans_equivalent_bridge`)**: Forces plan inequality whenever the extended token changes across shared mode `0x5002`;
2. **`0x431890` / `0x4456B4`**: Overrides `prepared` and RC targets (`3840×2160` / `3456×2304` / `1920×1080`) consistently with the active `Snapshot (B)` generation.
