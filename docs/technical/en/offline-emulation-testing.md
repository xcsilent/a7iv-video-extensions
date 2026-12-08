# Offline Emulation & Verification Guide (Unicorn + Dual-ASLR QEMU)

[简体中文](../offline-emulation-testing.md) | English | [Technical Index](README.md)

[src/tests/](../../../src/tests/) provides a complete offline regression suite for validating CP (ARM Thumb-2) and AP (AArch64) firmware patches on a host PC before ever touching camera hardware.

---

## 1. Offline Verification Pipeline

```mermaid
flowchart LR
    SRC["Edit src/ap/ or src/cp/ Sources"] --> BUILD["Cross-Compile & Link onto Stock 6.02 Baseline"]
    BUILD --> CPUT["CP Tests (Unicorn ARM Thumb-2): SplitEE / Breathing L2 / 3.5K OG / DDX / MLUT Drain"]
    BUILD --> APUT["AP Tests (Unicorn AArch64): Menu / Rates / Photo & Direct-Rec Isolation / Base ISO"]
    BUILD --> QEMU["AP Dual-ASLR Menu Tests (qemu-aarch64): Two Randomized Load Bases"]
    CPUT --> DIFF["Export Classified patch/*.json (0 Unclassified)"]
    APUT --> DIFF
    QEMU --> DIFF
    DIFF --> APPLY["Zero-Dependency python patch/apply.py Byte-Exact Rebuild Check"]
```

---

## 2. Host Requirements

| Tool / Library | Purpose | Used By |
| --- | --- | --- |
| **Python 3.10+** | Build and test runners | All |
| **`unicorn`** (`pip install unicorn`) | Instruction-level emulation of real ARM Thumb-2 (CP) and AArch64 (AP) machine code | `test_hs4k_cp.py`, `test_hs4k_ap.py`, `test_hs4k_ddx.py`, etc. |
| **`pyelftools`** (`pip install pyelftools`) | ELF `PT_LOAD`, symbol, and section parsing | `build_hs4k_cp.py`, `build_hs4k_ap.py` |
| **`arm-none-eabi-gcc` / `aarch64-linux-gnu-gcc`** | Freestanding cross-compilers for CP & AP C/ASM | Rebuilding from `src/` |
| **`qemu-aarch64`** (Linux / WSL) | Executes `test_hs4k_ap_ext_menu.c` under two distinct ASLR bases | `test_hs4k_ap_ext_menu.py` |
| **Read-Only Stock Ver. 6.02 Binaries** | Original `CPAPP-B.BIN`, `appFw.so`, `libmpr.so`, `AV-CAM.BIN` | All |

---

## 3. Regression Suite Coverage

- **CP (`src/tests/`)**:
  - [test_hs4k_cp.py](../../../src/tests/test_hs4k_cp.py): SplitEE dual build/bind, **Breathing Comp L2 main descriptor reconfig**, Pin 0–3 sink contracts, VFX MLUT init / 124-byte grid DMA / **S-Log3 `a9` tail-frame drain hold**.
  - [test_hs4k_cp_profiles.py](../../../src/tests/test_hs4k_cp_profiles.py): 4K Full / 3.5K OG / 3.5K HD equivalence guards, target dimensions, 65×31 ZPD Focus Map, and rear LCD touch-tracking frame mapping.
  - [test_hs4k_ddx.py](../../../src/tests/test_hs4k_ddx.py): SplitEE 2×2 phase-preserving bad-pixel re-projection, overlap retention, heapsort merge, sentinel padding, and cache invalidation.
  - [test_hs4k_35k_cp.py](../../../src/tests/test_hs4k_35k_cp.py) · [test_hs4k_canvas_cp.py](../../../src/tests/test_hs4k_canvas_cp.py) · [test_opengate_lcd_refresh.py](../../../src/tests/test_opengate_lcd_refresh.py): 3.5K OG geometry, canvas sizing, and playback/LiveView 3:2 refresh.
- **AP (`src/tests/`)**:
  - [test_hs4k_ap.py](../../../src/tests/test_hs4k_ap.py): Menu hooks, rate guards, **Photo & Direct-Rec disable for Extended Format & Log Shooting**, Movie→Still `pre-0x3003` tag preservation, lazy restore, S-Log3 Base ISO 800 (`0x4029`), and cold-boot PPLUT replay.
  - [test_hs4k_ap_ext_menu.py](../../../src/tests/test_hs4k_ap_ext_menu.py) + [test_hs4k_ap_ext_menu.c](../../../src/tests/test_hs4k_ap_ext_menu.c): Dual-ASLR `qemu-aarch64` menu registry replay.

---

## 4. Verification Boundaries

- **Emulation ≠ Hardware Acceptance**: Unicorn/QEMU catches ABI errors, stack overflows, NULL dereferences, and state-machine races, but never replaces physical spare-body recording, decoding, and thermal testing.
- **Never Weaken Assertions**: Always add a failing regression case for new bugs first, apply the minimal fix, and keep the entire existing suite green.
