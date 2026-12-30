# Unified AArch64 Plugin Loader (`liba7iv_loader.so`) & Monolithic Plugin Architecture

[简体中文](../unified-plugin-loader.md) | English | [Back to Technical Index](README.md)

> [!NOTE]
> Verified by the 4-plugin multi-gate QEMU/ELF offline regression suite ([test_loader.py](../../../src/plugin_loader/test_loader.py)) and hardware cold-boot acceptance; all 4 original open-source `.so` binaries ship under [patch/plugins/](../../../patch/plugins/manifest.json).

This document explains how the **unified plugin loader (`liba7iv_loader.so`, `v1`)** consolidates Video RAW Recording (`librawrec.so`), Creative Look+ (`libclk.so`), and Custom AF Subject Models (`libaf.so`) into one conflict-free, subset-packable AArch64 architecture—replacing the earlier single-purpose dual-file `librawrec_core.so` design.

---

## 1. Architecture & Boot Sequence

```mermaid
sequenceDiagram
    participant AP as appFw.so (ext_load_raw_plugin)
    participant LD as /usr/lib/liba7iv_loader.so (v1)
    participant RAW as librawrec.so (v1)
    participant CLK as libclk.so (v1)
    participant AF as libaf.so (v1)

    AP->>AP: Complete Extended Format Init (ext_ready == 1)
    AP->>LD: dlopen(RTLD_NOW | RTLD_LOCAL)
    Note over AP,LD: Zero .init_array constructors; init runs after dlopen returns
    AP->>LD: a7iv_loader_init(appfw_base, bridge)
    LD->>LD: Check /log/disable_plugins & ext_ready == 1
    LD->>RAW: a7iv_plugin_init(appfw_base, bridge)
    LD->>CLK: a7iv_plugin_init(appfw_base, bridge)
    LD->>AF: a7iv_plugin_init(appfw_base, bridge)
    Note over RAW,AF: Missing or disabled plugins skip cleanly with zero residue
```

---

## 2. Core Contract ([a7iv_plugin_abi.h](../../../src/plugin_loader/include/a7iv_plugin_abi.h))

### 2.1 Zero-Constructor Rule (Preventing `_dl_load_lock` Deadlocks)
- Both the loader and all monolithic business plugins (`librawrec.so`, `libclk.so`, `libaf.so`) are build-verified to contain **zero `.init_array` / `.fini_array` constructors** and link strictly against stock `GLIBC ≤ 2.25` libraries (`libc.so.6`, `libpthread.so.0`, `libdl.so.2`).
- `appFw.so` finishes `dlopen()` (releasing glibc's internal `_dl_load_lock`) before calling `a7iv_loader_init(appfw_base, bridge)`. The loader then loads each whitelisted plugin with `RTLD_NOW | RTLD_LOCAL` and invokes its single exported entry point `a7iv_plugin_init(appfw_base, bridge)`.

### 2.2 Production `/usr/lib/` Placement & Dev Override / Kill Switches
- **Production Deployment (`/usr/lib/` = `dev/nflasha15/lib/`)**: All 4 `.so` binaries reside alongside `appFw.so` in read-only `/usr/lib/` (never `/log`), enabling full out-of-the-box functionality on clean SSH-free packages.
- **Deterministic Resolution & Kill Switches** ([a7iv_loader.c](../../../src/plugin_loader/src/a7iv_loader.c)):
  - **Global kill switch**: `/log/disable_plugins` skips all business plugins immediately;
  - **Per-plugin kill switch**: `/log/disable_<name>` (`disable_rawrec`, `disable_clk`, `disable_af`) disables only that plugin;
  - **Strict dev override**: If `/log/lib<name>.so` exists, the loader loads **only** the `/log` copy (never silently falling back to `/usr/lib/` if a test build fails to open); otherwise it loads `/usr/lib/lib<name>.so`, or skips cleanly if absent—enabling subset builds with zero leftover menus or hooks.

---

## 3. Shared Bridge & Conflict-Free Collaboration

### 3.1 `RawPluginBridge` Hub ([raw_bridge_abi.h](../../../src/abi/raw_bridge_abi.h))
- Located at `0x8F60F00` in `appFw.so`'s owned BSS tail, `RawPluginBridge` serves as the shared coordinator across all plugins. Even in subset builds without `librawrec.so`, the loader initializes `bridge->magic` so `libclk.so` and `libaf.so` initialize normally.
- **Chained Callbacks & Disjoint ID Ranges**: Plugins chain layout callbacks (e.g., `bridge->on_layout_clk`) without overwriting each other and occupy strictly disjoint menu page, UI, row, and dynamic string ID ranges:

| Plugin | Menu Page IDs | Dynamic String IDs | Persistent Storage |
| :--- | :--- | :--- | :--- |
| `librawrec.so` | `1591..1595` | `0x0200FFD0..0x0200FFEF` | External USB-C SSD `/A7IV_RAW/` |
| `libclk.so` | `1596..1602` | `0x0200FF80..0x0200FFCF` | `/cert/clk/` |
| `libaf.so` | Merged stock `537` + Manage | Dedicated string pool | `/cert/af/` (staged in `/tmp_wbshd/af_active/`) |

### 3.2 Shared Build Verifier & Multi-Gate Offline Regression
- All 4 plugins share [src/common/plugin_build.py](../../../src/common/plugin_build.py), producing `schema=2` `manifest.json` files that verify source hashes, ELF `PT_LOAD` layout, `GLIBC <= 2.25` symbol caps, and zero `.init_array` entries.
- [test_loader.py](../../../src/plugin_loader/test_loader.py) runs multi-gate offline QEMU/ELF checks covering all 4 `.so` binaries, 20-slot menu/hook interoperability, `/log` override semantics, subset builds, and kill switches.
