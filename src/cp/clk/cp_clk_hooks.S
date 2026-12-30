.syntax unified
.arch armv7-a
.thumb

.section .text.clk_bridges,"ax",%progbits

/* Hook at 0x6A4E76 (prologue of cp_CC_LoadCc1Chroma3Illum, replacing f0b5 03af).
 * Calls k60_clk_cc1_load(out_24, look_idx, ctx): if non-zero (active CC1 recipe),
 * returns directly; otherwise restores entry state, executes the replaced prologue,
 * and resumes native body at 0x6A4E7B. */
.global k60_clk_cc1_bridge
.type k60_clk_cc1_bridge,%function
.thumb_func
k60_clk_cc1_bridge:
    push {r0, r1, r2, r3, r4, lr}
    ldr r4, 1f
    blx r4
    cbz r0, 2f
    add sp, sp, #16
    pop {r4, pc}
2:
    pop {r0, r1, r2, r3, r4, lr}
    push {r4-r7, lr}
    add r7, sp, #0xC
    ldr.w pc, 3f
    .balign 4
1:  .word k60_clk_cc1_load
3:  .word 0x006A4E7B

/* Hook at 0x3D0726 (ldr.w r1, [r1, r2, lsl #2] inside cp_CamDev_GetMainGammaTable).
 * Executes the original table load, then passes r1 (orig_tbl) and r2 (col 0..6) to
 * k60_clk_devgma_override(orig_tbl, col). */
.global k60_clk_devgma_bridge
.type k60_clk_devgma_bridge,%function
.thumb_func
k60_clk_devgma_bridge:
    ldr.w r1, [r1, r2, lsl #2]
    push {r0, r2, r3, r4, r12, lr}
    mov r0, r1
    mov r1, r2
    ldr r4, 1f
    blx r4
    mov r1, r0
    pop {r0, r2, r3, r4, r12, pc}
    .balign 4
1:  .word k60_clk_devgma_override

/* Hook at 0x6A3EFE (BL 0x6A4C24 cp_CC_LoadDevLmxSectorTable inside cp_CC_CalcDevLmx16Sector). */
.global k60_clk_devlmx_bridge
.type k60_clk_devlmx_bridge,%function
.thumb_func
k60_clk_devlmx_bridge:
    ldr.w pc, 1f
    .balign 4
1:  .word k60_clk_devlmx_load

/* Hook at 0x6A0742 (BL 0x2231B4 cp_CC_UpdateDevLutState inside cp_CC_RunColorPipeline). */
.global k60_clk_devlut_bridge
.type k60_clk_devlut_bridge,%function
.thumb_func
k60_clk_devlut_bridge:
    ldr.w pc, 1f
    .balign 4
1:  .word k60_clk_devlut_update

.section .note.GNU-stack,"",%progbits
