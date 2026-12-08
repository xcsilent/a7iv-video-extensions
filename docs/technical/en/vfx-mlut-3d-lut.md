# Native 17³ VFX MLUT Hardware 3D-LUT & Tail-Frame Drain

[简体中文](../vfx-mlut-3d-lut.md) | English | [Technical Index](README.md)

The CXD90057 SoC includes a hardware **17×17×17 RGB 3D-LUT engine (VFX MLUT)**, and official α7 IV 6.02 firmware already ships most of the menu and DMA infrastructure—gated off by model-column flags, stubbed AP calls, and a CP disable byte.

---

## 0. Native 17³ VFX MLUT End-to-End Process Architecture

```mermaid
flowchart TD
    SD["SD Card /PRIVATE/SONY/PRO/LUT/*.cube"] --> STOR["AP Persistent Import -> /setting/lut (Redirected from /usr/data/lut)"]
    STOR --> DMM["Load DMM 0x62A: 48,000 B (17^3 Table) + 124 B (Non-Uniform Grid)"]
    MENU["AP Menu Unlock (menu_col=19 / 11 HAITA / PPLUT1-4)"] --> ISP["S-Log3 ISP Sync: DRO=OFF, CL=OFF, Base ISO=800 (0x4029)"]
    DMM --> UIPC["AP Sends 56 B 'LUT1' UIPC (QID 0x92AE085A)"]
    UIPC --> T160["CP Task 160 + DMAC-5 (Clear Disable Byte 0x0143C9F5)"]
    T160 --> STEP1["1. DMA 48,000 B LUT Table"]
    STEP1 --> STEP2["2. Load Look Template (incl. Look 5 SG3CTOSG3)"]
    STEP2 --> STEP3["3. MLUT_CONFIG_ENABLE (0x4C334443): DMA 124 B -> MLUT+0x400 + Enable"]
    STEP3 --> VSYNC["Per-VSYNC Output Routing: k60_mlut_frame_apply()"]
    ISP --> VSYNC
    VSYNC --> LOG["Log Mode: Out0 Pure S-Log3 | Out1..3 LUT Monitor"]
    VSYNC --> PPLUT["PPLUT1-4: Out0..3 Baked Direct Output"]
    VSYNC --> DRAIN["Drain Hold (drain_hold): Follow Per-Frame a9[0..3] Until Empty"]
```

## 1. AP Unlock: Menus, HAITA & `/setting/lut` Storage

- **Menu & HAITA Tables**: Enables 9 LUT menu descriptors, 33 option rows (`menu_col = 19`), 11 HAITA availability entries (with `PPLUT1–4` bounds guards), and exposes `PPLUT1–PPLUT4` (`VA 0x4AB7CBC..0x4AB7CBF`).
- **Persistent Storage Redirect**: Redirects the absent `/usr/data/lut` mount (`VA 0x4B95C59`, `0x4B95C6B`, `0x313A8E8`, `0x313A938`) to writable `/setting/lut` with auto-mkdir, enabling persistent `User1–User16` imports and native MP4 `ELUT`/`SONYBCUB` embedding.

---

## 2. AP → CP `'LUT1'` UIPC Protocol & S-Log3 ISP Sync

`ap_lut_uipc.c` links into 16 verified `0-xref` dead slots in `model_user_lut_files.cpp` (`0x3137FE0..0x313B8BC`) to replace the 4 stubbed calls (`0x35E7A60..0x35E7A78`):

- **56-Byte `'LUT1'` Control Frame (CP Task 160 QID `0x92AE085A`)**:
  `m[0] = 0x4C555431 ('LUT1')`, `m[1] = op` (`1` = SetLutParam, `2` = ApplyMode `0=PPLUT / 1=Log Monitor / 2=Bypass`, `3` = SetUserLut carrying DMM `0x62A` phys address `qword_8A8B100 + offset` and size `48000 B`).
- **Live-Model S-Log3 & Base ISO 800 Sync**: Reads live AP globals (`g_shoot_mode`, `g_direct_rec`, `g_still_movie_switch`, `g_log_shooting`, `g_picture_prof`, `g_select_lut`) across single commands and bulk `0x4063` replays. Active only in Movie/S&Q when not in Photo Direct Rec (`g_still_movie_switch != 0 && g_direct_rec != 0`). Forces DRO OFF (`0x4010 = 0`), Creative Look OFF (`0x402F = 0xFF`), PP8/PP9 S-Log3 (`gamma = 12`, `detail = -7`, `knee_slope = +5`), and `0x4029` `pp_min = 20` (ISO 800) / `pp_max = 41` (ISO 102400).

---

## 3. CP Driver & 124-Byte Non-Uniform Grid DMA (`MLUT_CONFIG_ENABLE`)

`vfx_mlut.c` clears factory disable byte `0x0143C9F5`, activates Task 160 (`QID 0x02AE085A`), opens DMAC-5 + IRQ `0x17F`, and replaces the 5 stubbed `ddl_VfxSetMlut*` calls.

Each DMM `0x62A` user LUT contains **`48,000 B`** (`12,000` words) of 17³ RGB entries followed by **`124 B`** (`31` words) of non-uniform sampling grid config for `MLUT+0x400`. Because A7M4's stock Task 160 dispatcher lacks a case for the 124-byte transfer, `vfx_mlut.c` posts a serialized 3-step sequence where `k60_mlut_config_enable()` runs the stock DMA chain builder (`0x0049BE95`) and executor (`0x00A64CA9`) before enabling the LUT:

```c
mlut_uipc_post(1u, 0u, ch, 0u, cp_addr, MLUT_USER_WORDS, 0u);              /* 48000 B LUT table */
mlut_uipc_post(0u, lookname, ch, 0u, 0u, 0u, 0u);                          /* Look template */
mlut_uipc_post(MLUT_CONFIG_ENABLE, 0u, ch, cb, cp_addr + 0xBB80u, 31u, 1u);/* 124 B -> MLUT+0x400 + enable */
```

Hardware verification measured **`0.996`** identity LUT luminance slope and **`0.43%`** ASTIA direct-output MAE.

---

## 4. Per-VSYNC Output Routing & S-Log3 Tail-Frame Drain (`v6.03-beta2`)

At each VSYNC (`VA 0xA9520A`, `0xA97E7A`, `0xA97EA0`), `k60_mlut_frame_apply()` routes outputs:
- **Active (`ready_on`)**: `g_apply == 0` (PPLUT) bakes all active outputs (`Out0..3`); `g_apply == 1` (Log + Display LUT) leaves `Out0` untouched (pure 10-bit S-Log3) and clears bypass only on `Out1..3` monitoring channels.
- **Tail-Frame Drain Guard (`drain_hold`, `v6.03-beta2`)**: When stopping recording, exiting Log, or switching Movie → Still, AP's `0x4063` (`pp_enable = 0`) and `LUT1` disable arrive before in-flight S-Log3 frames finish draining. `k60_mlut_frame_apply()` now inspects each frame's prepared per-frame flag `a9[i]` (`a1[active_off[i] + 27u]`):

```c
u32 drain_hold = (!ready_on &&
                  want_lookname == 0u &&
                  *MLUT_FW_LOOK != 0u &&
                  !all_bypassed &&
                  *MLUT_DBG_OVERRIDE != 0xFFu &&
                  (g[0xB94u / 4u] == 11u || g[0x200u / 4u] == 0u)) ? 1u : 0u;

for (u32 i = 0; i < 4u; ++i) {
    if (a1[active_off[i]] == 0u)
        continue;
    if (ready_on ? (g_apply == 0u || i >= 1u) : (a1[active_off[i] + 27u] != 0u)) {
        v13[i] = 0u;
        any = 1u;
    }
}
```

This holds VFX MLUT across draining S-Log3 tail frames until `a9[0..3] == 0`, without affecting manual Display LUT OFF toggles in live Movie mode (`pp_enable == 1 && look != 11`).
