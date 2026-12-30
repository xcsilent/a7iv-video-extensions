#!/usr/bin/env python3
"""Unicorn behavioral tests for CP-side Custom Creative Look (.clk v1) engine."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import sys
import zlib

import numpy as np

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "tools"))

from clk.camdev_sim import conv_sd_devlut  # noqa: E402
from clk.clk_format import (  # noqa: E402
    CLK_SIZE,
    FLAG_DEVLUT_CONV_SD,
    FLAG_ENABLE_CC1,
    FLAG_ENABLE_DEVGMA,
    FLAG_ENABLE_DEVLMX,
    FLAG_ENABLE_DEVLUT,
    FLAG_LMX_3ILLUM,
    FLAG_MONOCHROME,
    ClkRecipe,
    pack_devlut_8bank_sram,
)
from clk.rom_tables import (  # noqa: E402
    DEVGMA_FL_STILL_COL0_Y129,
    DEVGMA_FL_STILL_COL6_Y129,
    devgma_knots_x,
)

CLK_MAGIC_U32 = 0x314B4C43

BASE = 0x108000
CLK_SHM_PTR_VA = 0x01567FC4
CLK_DIAG_VA = 0x01567FC8
CP_DESIRED_COLOR_MODE_VA = 0x010FE5D0 + 0x9FC
CP_DEVLUT_SLOT3_VA = 0x014B59D2

NATIVE_ALLOC_VA = 0x00580498
ORIG_UIPC_VA = 0x00A64B04
ORIG_CC1_LOAD_VA = 0x006A4E76
ORIG_CC1_BASE_VA = 0x006A4F54
ORIG_LOAD_DEVLMX_VA = 0x006A4C24
ORIG_UPDATE_DEVLUT_VA = 0x002231B4
ORIG_PACK_DEVLUT_VA = 0x00223978
ORIG_NEED_CONV_SD_VA = 0x006A0832
CP_DEVLUT_SLOT3_EN_VA = 0x0122A57A
CP_CC1_SENSOR_BASE_VA = 0x0148511E  # gain[4..7] u8 @ +0..3, phase[0..3] i8 @ +4..7
CP_CC1_IDX_MAP_VA = 0x0122B618      # 0x122A418 + 0x1200
CP_CC1_TABLE_BASE_VA = 0x0122B668   # 0x122A418 + 0x1250 (stride 64 B)

ROM_DEVGMA_ST_COL0_VA = 0x00CB07AC
ROM_DEVGMA_ST_COL6_VA = 0x00CB09E8
ROM_DEVGMA_MOV_ST_COL6_VA = 0x00CB198C
ROM_DEVGMA_HLG_ROW28_VA = 0x00CB2DA8

DIAG_SLOT3_GATED = 1 << 0
DIAG_GMA_SHIFT_MM = 1 << 1
DIAG_GMA_COL05 = 1 << 2
DIAG_SEQ_TORN = 1 << 3

# a7m4_clk_cp_shm_t offsets
SHM_OFF_ACTIVE = 0x08
SHM_OFF_ACTIVE_BANK = 0x0C
SHM_OFF_SEQ = 0x10
SHM_OFF_APPLIED_SEQ = 0x18
SHM_OFF_DIAG_FLAGS = 0x1C
SHM_OFF_BANK0 = 0x20
SHM_OFF_LV_INVAL_SEQ = SHM_OFF_BANK0 + 3 * CLK_SIZE
SHM_OFF_SLOT3_RW = SHM_OFF_LV_INVAL_SEQ + 4
SHM_OFF_GMA_SLOTS = SHM_OFF_SLOT3_RW + 4
SHM_OFF_DEVGMA_SHADOW = SHM_OFF_GMA_SLOTS + 16  # slot 0 shadow
GMA_SLOT_STRIDE = 16 + 572
SHM_OFF_DEVLUT_STAGE = SHM_OFF_GMA_SLOTS + 8 * GMA_SLOT_STRIDE
CP_CUR_TCB_TBL_VA = 0x01508980


def run_tests(cp_dir: Path) -> None:
    import unicorn as uc
    import unicorn.arm_const as arm

    meta = json.loads((cp_dir / "manifest.json").read_text(encoding="utf-8"))
    cp_bytes = (cp_dir / meta["output"]).read_bytes()
    syms = meta["parts"]["resident"]["symbols"]

    for name in (
        "k60_mlut_uipc_bridge",
        "k60_clk_uipc_ctl",
        "k60_clk_cc1_bridge",
        "k60_clk_cc1_load",
        "k60_clk_devgma_bridge",
        "k60_clk_devgma_override",
        "k60_clk_devlmx_bridge",
        "k60_clk_devlmx_load",
        "k60_clk_devlut_bridge",
        "k60_clk_devlut_update",
    ):
        assert name in syms, f"missing symbol: {name}"

    mu = uc.Uc(uc.UC_ARCH_ARM, uc.UC_MODE_ARM)
    # Map CP ROM + RAM + heap + stack
    mu.mem_map(0x00100000, 0x01600000)  # 0x00100000..0x01700000
    mu.mem_map(0x02000000, 0x00100000)  # scratch / heap / stack
    mu.mem_write(BASE, cp_bytes)

    # Copy .stream from payload storage (0x1048000) to runtime VA (0x1564410)
    stream_va = int(meta["stream_va"], 16)
    stream_storage = int(meta["stream_storage"], 16)
    stream_bytes = int(meta["stream_bytes"])
    mu.mem_write(stream_va, cp_bytes[stream_storage - BASE : stream_storage - BASE + stream_bytes])

    heap_next = [0x02020000]
    calls: list[tuple[str, int, int, int, int]] = []
    devlut_seen_slots: list[int] = []
    STOP = 0x020FF000

    def hook_code(emu, address, size, user_data):
        if address == NATIVE_ALLOC_VA:
            sz = emu.reg_read(arm.UC_ARM_REG_R0)
            ptr = heap_next[0]
            heap_next[0] = (ptr + sz + 15) & ~15
            calls.append(("native_alloc", sz, ptr, 0, 0))
            emu.reg_write(arm.UC_ARM_REG_R0, ptr)
            emu.reg_write(arm.UC_ARM_REG_PC, emu.reg_read(arm.UC_ARM_REG_LR))
        elif address in (ORIG_UIPC_VA, ORIG_LOAD_DEVLMX_VA, ORIG_UPDATE_DEVLUT_VA):
            tag = {
                ORIG_UIPC_VA: "orig_uipc",
                ORIG_LOAD_DEVLMX_VA: "orig_devlmx",
                ORIG_UPDATE_DEVLUT_VA: "orig_devlut_update",
            }[address]
            calls.append((
                tag,
                emu.reg_read(arm.UC_ARM_REG_R0),
                emu.reg_read(arm.UC_ARM_REG_R1),
                emu.reg_read(arm.UC_ARM_REG_R2),
                emu.reg_read(arm.UC_ARM_REG_R3),
            ))
            if address == ORIG_UPDATE_DEVLUT_VA:
                a1_arg = emu.reg_read(arm.UC_ARM_REG_R0)
                a2_arg = emu.reg_read(arm.UC_ARM_REG_R1)
                v8_ptr = struct.unpack("<I", emu.mem_read(a2_arg + 8, 4))[0]
                if v8_ptr:
                    devlut_seen_slots.append(emu.mem_read(v8_ptr + 4, 1)[0])
                    # Simulate native cp_CC_UpdateDevLutState writing default Q5 gain_y=32, gain_c=32
                    emu.mem_write(v8_ptr + 25, bytes((32, 32)))
                    # Simulate Still snapshot copy v8[0x18..0x2B] -> a2[1]+0x4C when a1_0[1]!=0 && a1_0[3]!=0
                    if a1_arg:
                        a1_0_ptr = struct.unpack("<I", emu.mem_read(a1_arg, 4))[0]
                        a2_1_ptr = struct.unpack("<I", emu.mem_read(a2_arg + 4, 4))[0]
                        if a1_0_ptr and a2_1_ptr:
                            if emu.mem_read(a1_0_ptr + 1, 1)[0] and emu.mem_read(a1_0_ptr + 3, 1)[0]:
                                emu.mem_write(a2_1_ptr + 0x4C, bytes(emu.mem_read(v8_ptr + 0x18, 20)))
            emu.reg_write(arm.UC_ARM_REG_PC, emu.reg_read(arm.UC_ARM_REG_LR))

    for stub_va in (
        NATIVE_ALLOC_VA,
        ORIG_UIPC_VA,
        ORIG_LOAD_DEVLMX_VA,
        ORIG_UPDATE_DEVLUT_VA,
    ):
        mu.hook_add(uc.UC_HOOK_CODE, hook_code, begin=stub_va, end=stub_va + 2)

    def call_thumb(va: int, r0=0, r1=0, r2=0, r3=0, stack_args: tuple[int, ...] = ()) -> int:
        sp = 0x02080000
        if stack_args:
            mu.mem_write(sp, struct.pack("<" + "I" * len(stack_args), *stack_args))
        mu.reg_write(arm.UC_ARM_REG_SP, sp)
        mu.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
        mu.reg_write(arm.UC_ARM_REG_R0, r0)
        mu.reg_write(arm.UC_ARM_REG_R1, r1)
        mu.reg_write(arm.UC_ARM_REG_R2, r2)
        mu.reg_write(arm.UC_ARM_REG_R3, r3)
        mu.emu_start(va | 1, STOP)
        assert mu.reg_read(arm.UC_ARM_REG_SP) == sp, "SP imbalance"
        return mu.reg_read(arm.UC_ARM_REG_R0)

    def push_blob(blob: bytes, flags: int = 0) -> int:
        assert len(blob) == CLK_SIZE
        crc32 = struct.unpack_from("<I", blob, 0x3C)[0]
        msg_va = 0x02000100
        for off in range(0, CLK_SIZE, 40):
            chunk = blob[off : off + 40]
            msg = struct.pack("<4I", CLK_MAGIC_U32, 1, off, len(chunk)) + chunk
            mu.mem_write(msg_va, msg)
            call_thumb(syms["k60_mlut_uipc_bridge"], msg_va)
        commit_msg = struct.pack("<14I", CLK_MAGIC_U32, 2, crc32, flags, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
        mu.mem_write(msg_va, commit_msg)
        call_thumb(syms["k60_mlut_uipc_bridge"], msg_va)
        return crc32

    def push_recipe(recipe: ClkRecipe) -> tuple[bytes, int]:
        blob = recipe.to_bytes()
        return blob, push_blob(blob, recipe.flags)

    # Creative Look active (ST = 0); enable Slot 3 global gate; set up real CC1 sensor base + stock RAM table
    mu.mem_write(CP_DESIRED_COLOR_MODE_VA, b"\x00")
    mu.mem_write(CP_DEVLUT_SLOT3_EN_VA, b"\x01")
    mu.mem_write(CP_CC1_SENSOR_BASE_VA, struct.pack("<4B4b", 110, 112, 114, 116, -10, 5, -20, 15))
    mu.mem_write(CP_CC1_IDX_MAP_VA, b"\x01")
    stock_b = (1, 2, 3, 4, 5, 6, 7, 8)
    stock_a1 = (10, -10, 20, -20, 30, -30, 40, -40)
    stock_a2 = (-5, 5, -15, 15, -25, 25, -35, 35)
    mu.mem_write(CP_CC1_TABLE_BASE_VA + 64, struct.pack("<24h", *(stock_b + stock_a1 + stock_a2)))
    cc1_ctx_va = 0x02000B00
    cc1_a0_va = 0x02000C00
    mu.mem_write(cc1_ctx_va, struct.pack("<I", cc1_a0_va))
    mu.mem_write(cc1_a0_va, bytes(0x200))
    sensor_base = (-10, 5, -20, 15, 110, 112, 114, 116)

    # 0. ISSUE-7: k60_mlut_uipc_bridge(NULL) must fall back to original UIPC without dereferencing NULL
    calls.clear()
    call_thumb(syms["k60_mlut_uipc_bridge"], 0)
    assert [c[0] for c in calls] == ["orig_uipc"] and calls[0][1] == 0

    # 1. Cold boot inactive -> all 4 hooks fall back to stock (REAL ROM 0x6A4E76 + 0x6A4F54!)
    assert call_thumb(syms["k60_clk_devgma_override"], ROM_DEVGMA_ST_COL6_VA, 6) == ROM_DEVGMA_ST_COL6_VA
    assert call_thumb(syms["k60_clk_devgma_override"], 0, 0) == 0

    cc1_out = 0x02000E00
    mu.mem_write(cc1_out, bytes(48))
    call_thumb(ORIG_CC1_LOAD_VA, cc1_out, 0, cc1_ctx_va)
    exp_stock_b = tuple(sensor_base[i] + stock_b[i] for i in range(8))
    exp_stock_a1 = tuple(exp_stock_b[i] + stock_a1[i] for i in range(8))
    exp_stock_a2 = tuple(exp_stock_b[i] + stock_a2[i] for i in range(8))
    assert struct.unpack("<24h", mu.mem_read(cc1_out, 48)) == exp_stock_b + exp_stock_a1 + exp_stock_a2

    out_lmx = 0x02001000
    ctx_va = 0x02001200
    f4_va = 0x02001400
    mu.mem_write(ctx_va, struct.pack("<2I", 0, f4_va))
    mu.mem_write(f4_va + 0x1A0, struct.pack("<3H", 1024, 1024, 1024))
    calls.clear()
    call_thumb(syms["k60_clk_devlmx_load"], out_lmx, 0, ctx_va, 8)
    assert any(c[0] == "orig_devlmx" for c in calls)

    a1_va = 0x02001800
    a1_0_va_mu = 0x02001900
    a2_va = 0x02001C00
    v4_va = 0x02001E00
    v8_va = 0x02002000
    mu.mem_write(a1_va, struct.pack("<I", a1_0_va_mu))
    mu.mem_write(a1_0_va_mu, bytes(0x20))
    mu.mem_write(a2_va + 4, struct.pack("<2I", v4_va, v8_va))
    calls.clear()
    call_thumb(syms["k60_clk_devlut_update"], a1_va, a2_va)
    assert [c[0] for c in calls] == ["orig_devlut_update"]

    # 2. Build a 2,560-byte .clk recipe with 3-illum CC1 + 3-illum DevLmx + DevGma + DevLut (ConvSD + custom gains)
    recipe = ClkRecipe(
        name="TestLook",
        flags=(
            FLAG_ENABLE_DEVGMA
            | FLAG_ENABLE_DEVLMX
            | FLAG_ENABLE_DEVLUT
            | FLAG_DEVLUT_CONV_SD
            | FLAG_ENABLE_CC1
            | FLAG_LMX_3ILLUM
        ),
        gain_y=96,
        gain_c=160,
        devgma_y129=np.asarray(DEVGMA_FL_STILL_COL6_Y129, dtype=np.uint32),
    )
    recipe.cc1_3x8[0] = [-40, 12, -30, 8, -20, 15, 10, -5]
    recipe.cc1_3x8[1] = [5, -6, 7, -8, 9, -10, 11, -12]
    recipe.cc1_3x8[2] = [-3, 4, -5, 6, -7, 8, -9, 10]
    recipe.devlmx_3x16x6[0, 0] = [10, 20, -30, 40, 50, -60]
    recipe.devlmx_3x16x6[1, 0] = [11, 21, -31, 41, 51, -61]
    recipe.devlmx_3x16x6[2, 0] = [12, 22, -32, 42, 52, -62]
    recipe.devlut_3x405[0, 0] = 17

    calls.clear()
    blob, _ = push_recipe(recipe)

    assert any(c[0] == "native_alloc" for c in calls)
    assert not any(c[0] == "orig_uipc" for c in calls)
    shm_ptr = struct.unpack("<I", mu.mem_read(CLK_SHM_PTR_VA, 4))[0]
    assert shm_ptr >= 0x02020000
    diag0, diag1 = struct.unpack("<2I", mu.mem_read(CLK_DIAG_VA, 8))
    assert (diag0 >> 31) == 1
    assert (diag1 >> 16) == 65  # 64 chunks + 1 commit
    # Odd/even seqlock: first OP_COMMIT advances seq 0 -> 1 -> 2
    assert struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_SEQ, 4))[0] == 2
    assert struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_ACTIVE_BANK, 4))[0] == 1

    # 3. Verify all 4 hooks are active (including REAL ROM 0x6A4E76 -> sensor base + 3x8 CC1 deltas!)
    mu.mem_write(cc1_out, bytes(48))
    call_thumb(ORIG_CC1_LOAD_VA, cc1_out, 0, cc1_ctx_va)
    exp_b = tuple(sensor_base[i] + int(recipe.cc1_3x8[0, i]) for i in range(8))
    exp_a1 = tuple(exp_b[i] + int(recipe.cc1_3x8[1, i]) for i in range(8))
    exp_a2 = tuple(exp_b[i] + int(recipe.cc1_3x8[2, i]) for i in range(8))
    assert struct.unpack("<24h", mu.mem_read(cc1_out, 48)) == exp_b + exp_a1 + exp_a2

    # 3a. ISSUE-2: DevGma NULL preservation, Movie col=6 tail inheritance, non-std shift bypass, col<6 resampling
    assert call_thumb(syms["k60_clk_devgma_override"], 0, 0) == 0, "NULL orig_tbl must stay NULL"

    # Movie col=6: curve from recipe (528 B), tail (44 B, clamp_a=0x1DE00) inherited from Movie ROM
    gma_mov_ptr = call_thumb(syms["k60_clk_devgma_override"], ROM_DEVGMA_MOV_ST_COL6_VA, 6)
    assert gma_mov_ptr == shm_ptr + SHM_OFF_DEVGMA_SHADOW
    assert bytes(mu.mem_read(gma_mov_ptr, 528)) == blob[0x2B0 : 0x2B0 + 528]
    mov_tail = bytes(mu.mem_read(ROM_DEVGMA_MOV_ST_COL6_VA + 528, 44))
    assert bytes(mu.mem_read(gma_mov_ptr + 528, 44)) == mov_tail
    assert struct.unpack_from("<I", mov_tail, 16)[0] == 0x1DE00

    # HLG row=28 non-standard shift[12] must bypass safely and record DIAG_GMA_SHIFT_MM
    assert call_thumb(syms["k60_clk_devgma_override"], ROM_DEVGMA_HLG_ROW28_VA, 0) == ROM_DEVGMA_HLG_ROW28_VA
    assert (struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_DIAG_FLAGS, 4))[0] & DIAG_GMA_SHIFT_MM) != 0

    # Still col=0 (white_x=32768) resampling via REAL ASM bridge k60_clk_devgma_bridge!
    ptr_grid_va = 0x02000A00
    mu.mem_write(ptr_grid_va, struct.pack("<7I", *(ROM_DEVGMA_ST_COL0_VA,) * 6, ROM_DEVGMA_ST_COL6_VA))
    sp = 0x02080000
    mu.reg_write(arm.UC_ARM_REG_SP, sp)
    mu.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
    mu.reg_write(arm.UC_ARM_REG_R0, 0x12345678)
    mu.reg_write(arm.UC_ARM_REG_R1, ptr_grid_va)
    mu.reg_write(arm.UC_ARM_REG_R2, 0)  # col = 0
    mu.reg_write(arm.UC_ARM_REG_R3, 0x87654321)
    mu.emu_start(syms["k60_clk_devgma_bridge"] | 1, STOP)
    assert mu.reg_read(arm.UC_ARM_REG_SP) == sp
    assert mu.reg_read(arm.UC_ARM_REG_R0) == 0x12345678
    assert mu.reg_read(arm.UC_ARM_REG_R2) == 0
    assert mu.reg_read(arm.UC_ARM_REG_R3) == 0x87654321
    gma_col0_ptr = mu.reg_read(arm.UC_ARM_REG_R1)
    assert gma_col0_ptr == shm_ptr + SHM_OFF_DEVGMA_SHADOW
    col0_y = struct.unpack("<129I", mu.mem_read(gma_col0_ptr, 516))
    # x=32768 (idx 120) must equal col=6 white at x=16384 (idx 104); x=65536 (idx 128) == col=6 at x=32768 (idx 120)
    assert abs(col0_y[120] - DEVGMA_FL_STILL_COL6_Y129[104]) <= 1
    assert abs(col0_y[128] - DEVGMA_FL_STILL_COL6_Y129[120]) <= 1
    # Must match exact piecewise-linear f_col6(x / 2) within <= 1 LSB across ALL 129 knots
    kx = np.asarray(devgma_knots_x(), dtype=np.float64)
    exp_col0 = np.round(np.interp(kx / 2.0, kx, np.asarray(DEVGMA_FL_STILL_COL6_Y129, dtype=np.float64))).astype(np.int64)
    max_interp_err = max(abs(col0_y[i] - int(exp_col0[i])) for i in range(129))
    assert max_interp_err <= 1, f"col=0 resampling error vs f_col6(x/2) too large: {max_interp_err}"
    # On shared knot coordinates (even idx in 0..104 where x/2 lands on a col=6 knot), must match ROM FL_col0 to 0 LSB
    max_rom_err = max(abs(col0_y[i] - DEVGMA_FL_STILL_COL0_Y129[i]) for i in range(0, 105, 2))
    assert max_rom_err == 0, f"col=0 shared-knot error vs ROM FL_col0: {max_rom_err}"
    assert bytes(mu.mem_read(gma_col0_ptr + 528, 44)) == bytes(mu.mem_read(ROM_DEVGMA_ST_COL0_VA + 528, 44))
    assert (struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_DIAG_FLAGS, 4))[0] & DIAG_GMA_COL05) != 0

    # Still col=6 restore check
    gma_ptr = call_thumb(syms["k60_clk_devgma_override"], ROM_DEVGMA_ST_COL6_VA, 6)
    assert gma_ptr == shm_ptr + SHM_OFF_DEVGMA_SHADOW
    assert bytes(mu.mem_read(gma_ptr, 528)) == blob[0x2B0 : 0x2B0 + 528]
    assert bytes(mu.mem_read(gma_ptr + 528, 44)) == bytes(mu.mem_read(ROM_DEVGMA_ST_COL6_VA + 528, 44))

    calls.clear()
    call_thumb(syms["k60_clk_devlmx_load"], out_lmx, 0, ctx_va, 8)
    assert not any(c[0] == "orig_devlmx" for c in calls)
    mats = struct.unpack("<27h", mu.mem_read(out_lmx, 54))
    assert mats[0:9] == (1024 + 30, -10, -20, 30, 1024 + 10, -40, -50, 60, 1024 - 10)
    assert mats[9:18] == (1024 + 32, -11, -21, 31, 1024 + 10, -41, -51, 61, 1024 - 10)
    assert mats[18:27] == (1024 + 34, -12, -22, 32, 1024 + 10, -42, -52, 62, 1024 - 10)

    # 3b. ISSUE-1: DevLut update in Still mode (a1_0[1]=1, a1_0[3]=1) updates BOTH v8[25..26] and a2[1]+0x4D..4E
    mu.mem_write(a1_0_va_mu + 1, b"\x01")
    mu.mem_write(a1_0_va_mu + 3, b"\x01")
    mu.mem_write(v4_va, bytes(0x80))
    mu.mem_write(v8_va, bytes(0x200))
    mu.mem_write(v8_va + 4, b"\xFF")
    mu.mem_write(CP_DEVLUT_SLOT3_VA, bytes(1215))
    calls.clear()
    devlut_seen_slots.clear()
    call_thumb(syms["k60_clk_devlut_update"], a1_va, a2_va)
    assert [c[0] for c in calls] == ["orig_devlut_update"]
    assert devlut_seen_slots == [0x13], f"expected native to see Slot 3 + ConvSD (0x13), got {devlut_seen_slots}"
    assert mu.mem_read(v8_va + 4, 1) == b"\xFF", "v8[4] must be restored after UpdateDevLutState"
    assert tuple(mu.mem_read(v8_va + 25, 2)) == (24, 40)
    assert tuple(mu.mem_read(v4_va + 0x4D, 2)) == (24, 40), "Still snapshot a2[1]+0x4D..4E must match v8[25..26]"
    assert bytes(mu.mem_read(CP_DEVLUT_SLOT3_VA, 1215)) == blob[0x4EC : 0x4EC + 1215]
    assert struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_APPLIED_SEQ, 4))[0] == 2
    mu.mem_write(a1_0_va_mu + 1, b"\x00")
    mu.mem_write(a1_0_va_mu + 3, b"\x00")

    # 3c. Corrupted/dropped middle chunk must be rejected by real CRC-32 verification
    bad_recipe = ClkRecipe(name="BadChunk", flags=FLAG_ENABLE_DEVGMA)
    bad_blob = bytearray(bad_recipe.to_bytes())
    bad_crc = struct.unpack_from("<I", bad_blob, 0x3C)[0]
    bad_blob[0x500] ^= 0x5A
    msg_va = 0x02000100
    for off in range(0, CLK_SIZE, 40):
        chunk = bytes(bad_blob[off : off + 40])
        mu.mem_write(msg_va, struct.pack("<4I", CLK_MAGIC_U32, 1, off, len(chunk)) + chunk)
        call_thumb(syms["k60_mlut_uipc_bridge"], msg_va)
    mu.mem_write(msg_va, struct.pack("<14I", CLK_MAGIC_U32, 2, bad_crc, bad_recipe.flags, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
    call_thumb(syms["k60_mlut_uipc_bridge"], msg_va)
    assert struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_SEQ, 4))[0] == 2, "corrupt recipe must not bump seq"
    assert bytes(mu.mem_read(call_thumb(syms["k60_clk_devgma_override"], ROM_DEVGMA_ST_COL6_VA, 6), 528)) == blob[0x2B0 : 0x2B0 + 528]

    # 3d. ISSUE-4: Out-of-range external .clk devlut bytes must be clamped to [-64, +63] on CP side
    raw_clamp_blob = bytearray(ClkRecipe(name="ClampTest", flags=FLAG_ENABLE_DEVLUT).to_bytes())
    test_vals = (-128, -65, -64, 0, 63, 64, 127)
    raw_clamp_blob[0x4EC : 0x4EC + len(test_vals)] = struct.pack(f"<{len(test_vals)}b", *test_vals)
    new_crc = zlib.crc32(bytes(raw_clamp_blob[:0x3C]) + bytes(raw_clamp_blob[0x40:])) & 0xFFFFFFFF
    struct.pack_into("<I", raw_clamp_blob, 0x3C, new_crc)
    push_blob(bytes(raw_clamp_blob), FLAG_ENABLE_DEVLUT)
    assert struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_ACTIVE_BANK, 4))[0] == 2  # 3-bank ring: 1 -> 2
    mu.mem_write(CP_DEVLUT_SLOT3_VA, bytes(1215))
    call_thumb(syms["k60_clk_devlut_update"], a1_va, a2_va)
    written_vals = struct.unpack(f"<{len(test_vals)}b", mu.mem_read(CP_DEVLUT_SLOT3_VA, len(test_vals)))
    assert written_vals == (-64, -64, -64, 0, 63, 63, 63), f"expected clamped [-64..63], got {written_vals}"

    # 3e. ISSUE-5: Global Slot 3 gate (0x0122A57A == 0) skips 0x014B59D2 overwrite & v8[4] patch, sets diag bit
    rec_gate = ClkRecipe(name="GateTest", flags=FLAG_ENABLE_DEVLUT)
    rec_gate.devlut_3x405[0, 0] = 33
    push_recipe(rec_gate)
    assert struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_ACTIVE_BANK, 4))[0] == 0  # 3-bank ring wraps 2 -> 0
    mu.mem_write(CP_DEVLUT_SLOT3_EN_VA, b"\x00")
    mu.mem_write(CP_DEVLUT_SLOT3_VA, b"\x5A" * 16)
    mu.mem_write(v8_va + 4, b"\xFF")
    devlut_seen_slots.clear()
    call_thumb(syms["k60_clk_devlut_update"], a1_va, a2_va)
    assert bytes(mu.mem_read(CP_DEVLUT_SLOT3_VA, 16)) == b"\x5A" * 16, "Slot 3 RAM must stay untouched when gated"
    assert devlut_seen_slots == [0xFF], f"v8[4] must not be patched when gated, got {devlut_seen_slots}"
    assert (struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_DIAG_FLAGS, 4))[0] & DIAG_SLOT3_GATED) != 0
    mu.mem_write(CP_DEVLUT_SLOT3_EN_VA, b"\x01")

    # 3f. ISSUE-3: Seqlock odd state & mid-copy preemption must safely defer without tearing 0x014B59D2
    cur_seq = struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_SEQ, 4))[0]
    mu.mem_write(shm_ptr + SHM_OFF_DIAG_FLAGS, struct.pack("<I", 0))
    mu.mem_write(shm_ptr + SHM_OFF_SEQ, struct.pack("<I", cur_seq + 1))  # odd = writer active
    assert call_thumb(syms["k60_clk_devgma_override"], ROM_DEVGMA_ST_COL6_VA, 6) == ROM_DEVGMA_ST_COL6_VA
    calls.clear()
    call_thumb(syms["k60_clk_devlmx_load"], out_lmx, 0, ctx_va, 8)
    assert any(c[0] == "orig_devlmx" for c in calls)
    mu.mem_write(CP_DEVLUT_SLOT3_VA, b"\x77" * 16)
    devlut_seen_slots.clear()
    call_thumb(syms["k60_clk_devlut_update"], a1_va, a2_va)
    assert bytes(mu.mem_read(CP_DEVLUT_SLOT3_VA, 16)) == b"\x77" * 16
    assert devlut_seen_slots == [0xFF]
    assert (struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_DIAG_FLAGS, 4))[0] & DIAG_SEQ_TORN) != 0
    mu.mem_write(shm_ptr + SHM_OFF_SEQ, struct.pack("<I", cur_seq))  # restore even seq

    # Mid-copy preemption: hook write to shm->devlut_stage[600] and simulate concurrent OP_COMMIT bumping seq!
    stage_probe_va = shm_ptr + SHM_OFF_DEVLUT_STAGE + 600
    preempted = [False]

    def hook_stage_write(emu, access, address, size, value, user_data):
        if not preempted[0]:
            preempted[0] = True
            s_now = struct.unpack("<I", emu.mem_read(shm_ptr + SHM_OFF_SEQ, 4))[0]
            emu.mem_write(shm_ptr + SHM_OFF_SEQ, struct.pack("<I", s_now + 2))

    h_preempt = mu.hook_add(uc.UC_HOOK_MEM_WRITE, hook_stage_write, begin=stage_probe_va, end=stage_probe_va)
    prev_applied = struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_APPLIED_SEQ, 4))[0]
    mu.mem_write(CP_DEVLUT_SLOT3_VA, b"\x66" * 16)
    mu.mem_write(shm_ptr + SHM_OFF_DIAG_FLAGS, struct.pack("<I", 0))
    devlut_seen_slots.clear()
    call_thumb(syms["k60_clk_devlut_update"], a1_va, a2_va)
    mu.hook_del(h_preempt)
    assert preempted[0], "preemption hook must have fired during devlut staging"
    assert bytes(mu.mem_read(CP_DEVLUT_SLOT3_VA, 16)) == b"\x66" * 16, "preempted copy must NOT tear 0x014B59D2"
    assert devlut_seen_slots == [0xFF], "preempted frame must NOT patch v8[4]"
    assert struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_APPLIED_SEQ, 4))[0] == prev_applied
    assert (struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_DIAG_FLAGS, 4))[0] & DIAG_SEQ_TORN) != 0

    # 3g. P1-2: Multi-TCB lock-free 8-slot DevGma pool (zero cross-task clobber + full-pool fallback)
    push_recipe(recipe)
    mu.mem_write(CP_CUR_TCB_TBL_VA, struct.pack("<I", 0x01800100))  # Task A
    ptr_a = call_thumb(syms["k60_clk_devgma_override"], ROM_DEVGMA_ST_COL6_VA, 6)
    snap_a = bytes(mu.mem_read(ptr_a, 572))
    mu.mem_write(CP_CUR_TCB_TBL_VA, struct.pack("<I", 0x01800200))  # Task B (different orig & col=0)
    ptr_b = call_thumb(syms["k60_clk_devgma_override"], ROM_DEVGMA_ST_COL0_VA, 0)
    snap_b = bytes(mu.mem_read(ptr_b, 572))
    assert ptr_a != ptr_b and abs(ptr_a - ptr_b) >= 572, f"TCB A/B must get disjoint shadow slots: {ptr_a:#x} vs {ptr_b:#x}"
    assert bytes(mu.mem_read(ptr_a, 572)) == snap_a, "Task B must NOT clobber Task A DevGma shadow!"
    assert snap_a[:516] != snap_b[:516], "col=6 and resampled col=0 must differ"
    # Fill remaining slots (up to 8 total) -> 9th distinct TCB must safely fall back to orig_tbl
    for k in range(3, 12):
        mu.mem_write(CP_CUR_TCB_TBL_VA, struct.pack("<I", 0x01800000 + k * 0x100))
        p_k = call_thumb(syms["k60_clk_devgma_override"], ROM_DEVGMA_ST_COL6_VA, 6)
        if k >= 10:
            assert p_k == ROM_DEVGMA_ST_COL6_VA, f"overflow TCB {k} must fall back to orig_tbl, got {p_k:#x}"
    mu.mem_write(CP_CUR_TCB_TBL_VA, struct.pack("<I", 0x01800100))

    # 3h. P1-3: Lock-free slot3_rw contention (writer busy & active reader -> single-frame yield, zero deadlock)
    rec_p13 = ClkRecipe(name="P13Contend", flags=FLAG_ENABLE_DEVLUT)
    rec_p13.devlut_3x405[0, 0] = 42
    push_recipe(rec_p13)
    mu.mem_write(CP_DEVLUT_SLOT3_VA, b"\x55" * 16)
    # Writer lock held (bit31=1): must yield without touching Slot 3 or patching v8[4]
    mu.mem_write(shm_ptr + SHM_OFF_SLOT3_RW, struct.pack("<I", 0x80000000))
    devlut_seen_slots.clear()
    call_thumb(syms["k60_clk_devlut_update"], a1_va, a2_va)
    assert bytes(mu.mem_read(CP_DEVLUT_SLOT3_VA, 16)) == b"\x55" * 16
    assert devlut_seen_slots == [0xFF]
    assert struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_SLOT3_RW, 4))[0] == 0x80000000
    # Active reader held (count=1): writer CAS 0->0x80000000 fails without touching Slot 3
    mu.mem_write(shm_ptr + SHM_OFF_SLOT3_RW, struct.pack("<I", 1))
    devlut_seen_slots.clear()
    call_thumb(syms["k60_clk_devlut_update"], a1_va, a2_va)
    assert bytes(mu.mem_read(CP_DEVLUT_SLOT3_VA, 16)) == b"\x55" * 16
    assert devlut_seen_slots == [0xFF]
    assert struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_SLOT3_RW, 4))[0] == 1
    # Release contention -> next frame automatically converges cleanly and returns slot3_rw to 0
    mu.mem_write(shm_ptr + SHM_OFF_SLOT3_RW, struct.pack("<I", 0))
    devlut_seen_slots.clear()
    call_thumb(syms["k60_clk_devlut_update"], a1_va, a2_va)
    assert mu.mem_read(CP_DEVLUT_SLOT3_VA, 1) == bytes((42,))
    assert devlut_seen_slots == [0x03]
    assert struct.unpack("<I", mu.mem_read(shm_ptr + SHM_OFF_SLOT3_RW, 4))[0] == 0

    # Restore recipe 1 so section 4 (PP gate) tests active CC1 + DevGma + DevLmx + DevLut
    push_recipe(recipe)

    # 4. Picture Profile / Log Shooting gate (color_mode == 0xFF) must bypass all 4 hooks
    mu.mem_write(CP_DESIRED_COLOR_MODE_VA, b"\xFF")
    mu.mem_write(cc1_out, bytes(48))
    call_thumb(ORIG_CC1_LOAD_VA, cc1_out, 0, cc1_ctx_va)
    assert struct.unpack("<24h", mu.mem_read(cc1_out, 48)) == exp_stock_b + exp_stock_a1 + exp_stock_a2
    assert call_thumb(syms["k60_clk_devgma_override"], ROM_DEVGMA_ST_COL6_VA, 6) == ROM_DEVGMA_ST_COL6_VA
    calls.clear()
    call_thumb(syms["k60_clk_devlmx_load"], out_lmx, 0, ctx_va, 8)
    assert any(c[0] == "orig_devlmx" for c in calls)
    mu.mem_write(v8_va + 4, b"\xFF")
    calls.clear()
    devlut_seen_slots.clear()
    call_thumb(syms["k60_clk_devlut_update"], a1_va, a2_va)
    assert [c[0] for c in calls] == ["orig_devlut_update"]
    assert devlut_seen_slots == [0xFF]
    assert mu.mem_read(v8_va + 4, 1) == b"\xFF"
    assert tuple(mu.mem_read(v8_va + 25, 2)) == (32, 32)

    # 5. Monochrome suppression: standalone BT.709, custom DEVLMX row-0, and non-uniform d0/d1/d2 (ISSUE-7)
    mu.mem_write(CP_DESIRED_COLOR_MODE_VA, b"\x00")
    mono_bt709 = ClkRecipe(name="Mono709", flags=FLAG_MONOCHROME)
    push_recipe(mono_bt709)
    calls.clear()
    call_thumb(syms["k60_clk_devlmx_load"], out_lmx, 0, ctx_va, 8)
    assert not any(c[0] == "orig_devlmx" for c in calls)
    mats = struct.unpack("<27h", mu.mem_read(out_lmx, 54))
    assert mats == (218, 732, 74) * 9

    mono_custom = ClkRecipe(name="MonoRed", flags=FLAG_MONOCHROME | FLAG_ENABLE_DEVLMX)
    mono_custom.devlmx_3x16x6[0, 0] = [-300, -100, 0, 0, 0, 0]  # wr=624, wg=300, wb=100
    push_recipe(mono_custom)
    calls.clear()
    call_thumb(syms["k60_clk_devlmx_load"], out_lmx, 0, ctx_va, 8)
    mats = struct.unpack("<27h", mu.mem_read(out_lmx, 54))
    assert mats == (624, 300, 100) * 9

    # Non-uniform diagonals d0=1024, d1=512, d2=2048 -> each row scales proportionally and sums to di
    mu.mem_write(f4_va + 0x1A0, struct.pack("<3H", 1024, 512, 2048))
    call_thumb(syms["k60_clk_devlmx_load"], out_lmx, 0, ctx_va, 8)
    mats = struct.unpack("<27h", mu.mem_read(out_lmx, 54))
    assert mats[0:9] == (624, 300, 100, 312, 150, 50, 1248, 600, 200)
    mu.mem_write(f4_va + 0x1A0, struct.pack("<3H", 1024, 1024, 1024))

    # 6. OP_OFF deactivates cleanly even when color_mode == 0
    msg_va = 0x02000100
    off_msg = struct.pack("<14I", CLK_MAGIC_U32, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    mu.mem_write(msg_va, off_msg)
    call_thumb(syms["k60_mlut_uipc_bridge"], msg_va)
    assert call_thumb(syms["k60_clk_devgma_override"], ROM_DEVGMA_ST_COL6_VA, 6) == ROM_DEVGMA_ST_COL6_VA

    # 7. End-to-end real-ROM DevLut cache coherence regression (Bug 2):
    #    Executes Sony's REAL cp_CC_UpdateDevLutState (0x2231B4) + sub_223588 (0x223588)
    #    + sub_3D222C (0x3D222C) + sub_24D2AC (0x24D2AC) without stubbing 0x2231B4.
    mu2 = uc.Uc(uc.UC_ARCH_ARM, uc.UC_MODE_ARM)
    mu2.mem_map(0x00100000, 0x01600000)
    mu2.mem_map(0x02000000, 0x00100000)
    mu2.mem_write(BASE, cp_bytes)
    mu2.mem_write(stream_va, cp_bytes[stream_storage - BASE : stream_storage - BASE + stream_bytes])
    mu2.mem_write(CP_DESIRED_COLOR_MODE_VA, b"\x00")
    mu2.mem_write(CP_DEVLUT_SLOT3_EN_VA, b"\x01")

    heap2 = [0x02020000]
    pack_events: list[tuple[int, int]] = []  # (first_byte_of_slot3, active_channel)
    stub_pack_devlut = [True]

    def hook_code2(emu, address, size, user_data):
        if address == NATIVE_ALLOC_VA:
            sz = emu.reg_read(arm.UC_ARM_REG_R0)
            ptr = heap2[0]
            heap2[0] = (ptr + sz + 15) & ~15
            emu.reg_write(arm.UC_ARM_REG_R0, ptr)
            emu.reg_write(arm.UC_ARM_REG_PC, emu.reg_read(arm.UC_ARM_REG_LR))
        elif address == ORIG_NEED_CONV_SD_VA:
            emu.reg_write(arm.UC_ARM_REG_R0, 0)
            emu.reg_write(arm.UC_ARM_REG_PC, emu.reg_read(arm.UC_ARM_REG_LR))
        elif address == ORIG_PACK_DEVLUT_VA and stub_pack_devlut[0]:
            first_b = emu.mem_read(CP_DEVLUT_SLOT3_VA, 1)[0]
            camdev_va = struct.unpack("<I", emu.mem_read(a1_0_va + 492, 4))[0]
            is_bcast = emu.mem_read(camdev_va + 1632, 1)[0]
            ch_idx = 2 if is_bcast else 0
            pack_events.append((first_b, ch_idx))
            emu.reg_write(arm.UC_ARM_REG_PC, emu.reg_read(arm.UC_ARM_REG_LR))

    for stub_va in (NATIVE_ALLOC_VA, ORIG_NEED_CONV_SD_VA, ORIG_PACK_DEVLUT_VA):
        mu2.hook_add(uc.UC_HOOK_CODE, hook_code2, begin=stub_va, end=stub_va + 2)

    def call_thumb2(va: int, r0=0, r1=0) -> int:
        sp = 0x02080000
        mu2.reg_write(arm.UC_ARM_REG_SP, sp)
        mu2.reg_write(arm.UC_ARM_REG_LR, STOP | 1)
        mu2.reg_write(arm.UC_ARM_REG_R0, r0)
        mu2.reg_write(arm.UC_ARM_REG_R1, r1)
        mu2.emu_start(va | 1, STOP)
        assert mu2.reg_read(arm.UC_ARM_REG_SP) == sp, "SP imbalance in mu2"
        return mu2.reg_read(arm.UC_ARM_REG_R0)

    def push_recipe2(rec: ClkRecipe) -> None:
        raw = rec.to_bytes()
        crc = struct.unpack_from("<I", raw, 0x3C)[0]
        mva = 0x02000100
        for off in range(0, CLK_SIZE, 40):
            chunk = raw[off : off + 40]
            mu2.mem_write(mva, struct.pack("<4I", CLK_MAGIC_U32, 1, off, len(chunk)) + chunk)
            call_thumb2(syms["k60_mlut_uipc_bridge"], mva)
        mu2.mem_write(mva, struct.pack("<14I", CLK_MAGIC_U32, 2, crc, rec.flags, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        call_thumb2(syms["k60_mlut_uipc_bridge"], mva)

    # Construct real Sony a1 / a2 / CamDev descriptors matching sub_69FEDE + sub_223588
    a1_va2 = 0x02004000
    a1_0_va = 0x02004100   # *a1 (LV input state: +1=v5=0, +46=color_mode=0 ST, +492=camdev, +857=sram_done)
    a1_1_va = 0x02004600   # a1[1] (+3=0, +6=0 non-SA)
    a2_va2 = 0x02004800
    a2_1_va = 0x02004880   # a2[1] (Still debug snapshot @ +0x4C)
    a2_2_va = 0x02004900   # v8 (+4=slot, +36=write_trig, +40=pending)
    a2_3_va = 0x02004C00   # state (+39=state_cnt, +54=gen[0], +57=last_slot[0], +1712=sram_pool)
    a2_4_va = 0x02005400   # (+11=v3=0)
    a2_5_va = 0x02005500   # hw_state (+0=hw_valid[0], +88=hw_gen[0..3])
    sram_pool_va = 0x02006000
    camdev_va = 0x02007000  # +388=EE0 MMIO 0xF3830000, +404=Bcast MMIO 0xF3A30000, +1632=is_splitee

    mu2.mem_write(a1_va2, struct.pack("<2I", a1_0_va, a1_1_va))
    mu2.mem_write(a1_0_va + 492, struct.pack("<I", camdev_va))
    mu2.mem_write(a2_va2, struct.pack("<6I", 0, a2_1_va, a2_2_va, a2_3_va, a2_4_va, a2_5_va))
    mu2.mem_write(a2_2_va + 4, b"\xFF")  # stock ST has no DevLut
    mu2.mem_write(a2_3_va + 1712, struct.pack("<I", sram_pool_va))
    mu2.mem_write(camdev_va + 388, struct.pack("<I", 0xF3830000))  # ch=0 (EE0 Left / Single-EE)
    mu2.mem_write(camdev_va + 404, struct.pack("<I", 0xF3A30000))  # ch=2 (Broadcast = EE0 + EE1)

    def run_lv_cycle() -> None:
        # Advance LV 0->1->2->3->4 (HW write done) ->5->0
        for step in range(6):
            mu2.mem_write(a1_0_va + 857, b"\x01" if step == 4 else b"\x00")
            call_thumb2(syms["k60_clk_devlut_update"], a1_va2, a2_va2)

    rec_a = ClkRecipe(name="FilterA", flags=FLAG_ENABLE_DEVLUT)
    rec_a.devlut_3x405[0, 0] = 0x22
    rec_b = ClkRecipe(name="FilterB", flags=FLAG_ENABLE_DEVLUT)
    rec_b.devlut_3x405[0, 0] = 0x3A

    # Step 1: Split-EE (Broadcast ch=2) with Filter A -> must pack Filter A on ch=2
    mu2.mem_write(camdev_va + 1632, b"\x01")
    push_recipe2(rec_a)
    run_lv_cycle()
    assert pack_events == [(0x22, 2)], f"Step 1 expected Filter A on Bcast, got {pack_events}"
    assert bytes(mu2.mem_read(a2_5_va + 88, 3)) == b"\x00\x00\x41"

    # Step 2: Switch Filter A -> Filter B in Split-EE with IDENTICAL ST + sliders -> MUST repack Filter B on ch=2
    push_recipe2(rec_b)
    run_lv_cycle()
    assert pack_events == [(0x22, 2), (0x3A, 2)], f"Step 2 expected Filter B repack on Bcast, got {pack_events}"
    assert bytes(mu2.mem_read(a2_5_va + 88, 3)) == b"\x00\x00\x41"

    # Step 3: Steady-state Split-EE -> ZERO extra packs
    run_lv_cycle()
    assert len(pack_events) == 2, f"Step 3 steady-state Split-EE should not repack: {pack_events}"

    # Step 3b: Idempotent same-CRC32 re-commit (AP mode-transition re-sync while CP stayed powered)
    #          MUST NOT bump seq, switch active_bank, invalidate a2[3]+36, or trigger Slot 3 repack.
    shm2_va = struct.unpack("<I", mu2.mem_read(CLK_SHM_PTR_VA, 4))[0]
    assert shm2_va != 0
    seq_before_dedup = struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_SEQ, 4))[0]
    bank_before_dedup = struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_ACTIVE_BANK, 4))[0]
    mu2.mem_write(a2_3_va + 36, b"\x00")
    push_recipe2(rec_b)
    assert struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_SEQ, 4))[0] == seq_before_dedup
    assert struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_ACTIVE_BANK, 4))[0] == bank_before_dedup
    assert (mu2.mem_read(CLK_DIAG_VA + 3, 1)[0] & 0x80) == 0x80
    run_lv_cycle()
    assert len(pack_events) == 2, f"Step 3b same-CRC32 re-commit should not repack: {pack_events}"
    assert mu2.mem_read(a2_3_va + 36, 1) == b"\x00", "same-CRC32 re-commit must not invalidate a2[3]+36"
    assert (struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_DIAG_FLAGS, 4))[0] & DIAG_SEQ_TORN) == 0

    # Step 3c: Corrupted payload with same claimed CRC32 is rejected without touching active_bank/seq;
    #          followed by a distinct valid recipe (rec_c) -> switches bank, bumps seq+=2, repacks Slot 3 cleanly!
    corrupt_b = bytearray(rec_b.to_bytes())
    orig_crc_b = struct.unpack_from("<I", corrupt_b, 0x3C)[0]
    corrupt_b[0x80] ^= 0x55
    for off in range(0, CLK_SIZE, 40):
        ch = bytes(corrupt_b[off : off + 40])
        mu2.mem_write(0x02000100, struct.pack("<4I", CLK_MAGIC_U32, 1, off, len(ch)) + ch)
        call_thumb2(syms["k60_mlut_uipc_bridge"], 0x02000100)
    mu2.mem_write(0x02000100, struct.pack("<14I", CLK_MAGIC_U32, 2, orig_crc_b, rec_b.flags, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
    call_thumb2(syms["k60_mlut_uipc_bridge"], 0x02000100)
    assert struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_SEQ, 4))[0] == seq_before_dedup
    assert struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_ACTIVE_BANK, 4))[0] == bank_before_dedup

    rec_c = ClkRecipe(name="FilterC", flags=FLAG_ENABLE_DEVLUT)
    rec_c.devlut_3x405[0, 0] = 0x1D
    push_recipe2(rec_c)
    assert struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_SEQ, 4))[0] == seq_before_dedup + 2
    assert struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_ACTIVE_BANK, 4))[0] == (bank_before_dedup + 1) % 3
    run_lv_cycle()
    assert pack_events[-1] == (0x1D, 2), f"Step 3c expected FilterC repack on Bcast, got {pack_events}"
    # Restore rec_b so Step 4/5 continue expecting 0x3A
    push_recipe2(rec_b)
    run_lv_cycle()
    assert pack_events[-1] == (0x3A, 2)
    assert (struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_DIAG_FLAGS, 4))[0] & DIAG_SEQ_TORN) == 0
    pack_events[:] = pack_events[:2]  # Normalize count for downstream Step 4b len(pack_events)==3 check

    # Step 4: Switch Split-EE -> Single-EE (EE0 Left, ch=0) -> packs EE0 and invalidates hw_gen[2]
    mu2.mem_write(camdev_va + 1632, b"\x00")
    run_lv_cycle()
    assert pack_events[-1] == (0x3A, 0), f"Step 4 expected EE0 pack, got {pack_events}"
    assert bytes(mu2.mem_read(a2_5_va + 88, 3)) == b"\x41\x00\x00"

    # Step 4b: Steady-state Single-EE -> ZERO extra packs
    run_lv_cycle()
    assert len(pack_events) == 3, f"Step 4b steady-state Single-EE should not repack: {pack_events}"

    # Step 5: Switch Single-EE -> Split-EE (Broadcast ch=2) WITHOUT changing recipe/sliders -> MUST re-broadcast!
    mu2.mem_write(camdev_va + 1632, b"\x01")
    run_lv_cycle()
    assert pack_events[-1] == (0x3A, 2), f"Step 5 expected Broadcast reload after Single-EE, got {pack_events}"
    assert bytes(mu2.mem_read(a2_5_va + 88, 3)) == b"\x00\x00\x41"

    # Step 6: CC1-only recipe switch & OP_OFF must invalidate a2[3]+36 (last_cc_look_idx -> 0xFF)
    #         in LiveView once per seq so cp_CC_CalColorParamSlct bypasses the slow slew-rate limiter.
    mu2.mem_write(a2_3_va + 36, b"\x00")
    call_thumb2(syms["k60_clk_devlut_update"], a1_va2, a2_va2)
    assert mu2.mem_read(a2_3_va + 36, 1) == b"\x00", "steady-state LV must not re-invalidate a2[3]+36"

    rec_cc1 = ClkRecipe(name="CC1Only", flags=FLAG_ENABLE_CC1)
    push_recipe2(rec_cc1)
    call_thumb2(syms["k60_clk_devlut_update"], a1_va2, a2_va2)
    assert mu2.mem_read(a2_3_va + 36, 1) == b"\xFF", "CC1 commit must invalidate a2[3]+36 for instant LV snap"

    mu2.mem_write(a2_3_va + 36, b"\x00")
    off_msg2 = struct.pack("<14I", CLK_MAGIC_U32, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    mu2.mem_write(0x02000100, off_msg2)
    call_thumb2(syms["k60_mlut_uipc_bridge"], 0x02000100)
    call_thumb2(syms["k60_clk_devlut_update"], a1_va2, a2_va2)
    assert mu2.mem_read(a2_3_va + 36, 1) == b"\xFF", "OP_OFF must invalidate a2[3]+36 for instant LV snap back to stock"

    # Step 6b: Re-committing same recipe AFTER OP_OFF (active==0) MUST bump seq += 2 and re-activate
    seq_after_off = struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_SEQ, 4))[0]
    push_recipe2(rec_cc1)
    assert struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_ACTIVE, 4))[0] == 1
    assert struct.unpack("<I", mu2.mem_read(shm2_va + SHM_OFF_SEQ, 4))[0] == seq_after_off + 2
    mu2.mem_write(a2_3_va + 36, b"\x00")
    call_thumb2(syms["k60_clk_devlut_update"], a1_va2, a2_va2)
    assert mu2.mem_read(a2_3_va + 36, 1) == b"\xFF", "re-commit after OP_OFF must invalidate a2[3]+36"

    # Step 7 (ISSUE-6 bit-exact cross-check): Execute REAL Sony cp_CC_PackDevLut5x9x9Sram (0x00223978)
    # with ConvSD=1 on a random 405-vertex int8 LUT and verify 100% bit-exactness with Python conv_sd_devlut()!
    stub_pack_devlut[0] = False
    rng = np.random.default_rng(2026)
    rand_lut = rng.integers(-64, 64, size=(3, 405), dtype=np.int8)
    mu2.mem_write(CP_DEVLUT_SLOT3_VA, rand_lut.tobytes())
    mu2.mem_write(a1_0_va + 3, b"\x00")    # quiet logging
    mu2.mem_write(a1_0_va + 47, b"\x00")   # full strength
    mu2.mem_write(a1_0_va + 54, b"\x00")   # no 6-hue color-depth offset
    mu2.mem_write(a1_1_va + 6, b"\x00")    # non-SA
    mu2.mem_write(a2_4_va + 11, b"\x00")   # ch 0 -> sram_pool_va + 0
    mu2.mem_write(a2_2_va + 388, struct.pack("<I", CP_DEVLUT_SLOT3_VA))
    mu2.mem_write(a2_2_va + 392, b"\x01")  # 3D LUT mode
    mu2.mem_write(a2_2_va + 393, b"\x01")  # ConvSD = 1
    mu2.mem_write(sram_pool_va, bytes(1620))
    call_thumb2(ORIG_PACK_DEVLUT_VA, a1_va2, a2_va2)
    hw_sram = bytes(mu2.mem_read(sram_pool_va, 1620))
    py_sram = pack_devlut_8bank_sram(conv_sd_devlut(rand_lut))
    assert hw_sram == py_sram, "Python conv_sd_devlut() must match real Sony 0x00223978 ConvSD bit-for-bit!"

    print(
        f"PASS test_cp_clk: text={meta['text_bytes']}/{meta['text_reserved_bytes']}, "
        f"ext_code={meta.get('ext_code_bytes', 'n/a')}/{meta.get('ext_code_reserved_bytes', 'n/a')}, "
        f"stream={meta['stream_bytes']}/{meta['stream_usable_bytes']}, hooks={meta['hook_count']}"
    )


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "build/dev/cp-hs58k"
    run_tests(target)
