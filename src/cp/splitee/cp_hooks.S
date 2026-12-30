/*
 * Lean production Thumb-2 hooks for 4K HS FULL (mode 0x5002):
 *   - SplitEE active binding (0x439990) & private stack trampoline
 *   - RC preflight Q/channels (0x44A5A0, 0x44A5AE)
 *   - PFR DMM extent sizing (0xAFF302: 0x25B480 -> 0x303600)
 *   - Sensor/IPL0/NRV/cache-key geometry bridges
 *   - SubOut2/FOPD sync22 isolation gate (0x453384)
 *   - Multi-output YC writer routing (0xA20550/582/73C) & master timing tail
 */
.syntax unified
.arch armv7-a
.thumb

/* ---------------------------------------------------------------------------
 * 1. SplitEE active binding (0x439990)
 * --------------------------------------------------------------------------- */
.section .text.terminal_hooks,"ax",%progbits
.global k60_terminal_active_bridge
.type k60_terminal_active_bridge,%function
.thumb_func
k60_terminal_active_bridge:
    bl active_native
    push.w {r0-r3,r12,lr}
    mrs r12,apsr
    push {r12,lr}
    mov r0,r11
    bl k60_terminal_active
    cmp r0,#0
    bne 1f
    pop {r12,lr}
    msr apsr_nzcvqg,r12
    pop.w {r0-r3,r12,lr}
    ldr.w pc,2f
1:  add sp,sp,#32
    movs r4,#5
    ldr.w pc,3f
    .balign 4
2:  .word 0x439995
3:  .word 0x439657
.thumb_set active_native,0xa1b5d3

/* 1b. SplitEE active binding in 100p HFR executor sub_4331C4 (0x43363C, o in r9) */
.global k60_terminal_active_hfr_bridge
.type k60_terminal_active_hfr_bridge,%function
.thumb_func
k60_terminal_active_hfr_bridge:
    bl active_native
    push.w {r0-r3,r12,lr}
    mrs r12,apsr
    push {r12,lr}
    mov r0,r9
    bl k60_terminal_active
    cmp r0,#0
    bne 1f
    pop {r12,lr}
    msr apsr_nzcvqg,r12
    pop.w {r0-r3,r12,lr}
    ldr.w pc,2f
1:  add sp,sp,#32
    movs r6,#5
    ldr.w pc,3f
    .balign 4
2:  .word 0x433641
3:  .word 0x43332f

/* ---------------------------------------------------------------------------
 * 2. RC preflight Q (0x44A5A0) & channels (0x44A5AE)
 * --------------------------------------------------------------------------- */
.section .text.rc_prepare,"ax",%progbits
.global k60_rc_prepare_call
.type k60_rc_prepare_call,%function
.thumb_func
k60_rc_prepare_call:
    push.w {r0-r3,r12,lr}
    mrs r12,apsr
    push {r12,lr}
    bl k60_rc_prepare_target
    cmp r0,#0
    bne 1f
    pop {r12,lr}
    msr apsr_nzcvqg,r12
    pop.w {r0-r3,r12,lr}
    ldr.w pc,3f
1:  ldr r0,[sp,#8]
    ldr r1,[sp,#12]
    bl k60_rc_prepare_bound
    cmp r0,#0
    bne 2f
    add sp,sp,#8
    pop.w {r0-r3,r12,lr}
    movs r0,#0
    bx lr
2:  add sp,sp,#8
    pop.w {r0-r3,r12,lr}
    ldr.w pc,4f
    .balign 4
3:  .word 0x4455a5
4:  .word 0x44a5b3
.size k60_rc_prepare_call,.-k60_rc_prepare_call

.section .text.preflight_bridges,"ax",%progbits
.global k60_preflight_channel_bridge
.type k60_preflight_channel_bridge,%function
.thumb_func
k60_preflight_channel_bridge:
    ldr.w pc,1f
    .balign 4
1:  .word k60_preflight_channels

/* CalcRC aspect override hooks (0x445DE6 LDR.W R3,[R10,#0x7C], 0x445E72 LDR.W R0,[R10,#0x7C]) */
.global k60_calcrc_aspect_r3
.type k60_calcrc_aspect_r3,%function
.thumb_func
k60_calcrc_aspect_r3:
    push.w {r0-r2,r12,lr}
    mrs r12,apsr
    push {r12}
    mov r0,r10
    bl k60_calcrc_aspect
    mov r3,r0
    pop {r12}
    msr apsr_nzcvqg,r12
    pop.w {r0-r2,r12,pc}

.global k60_calcrc_aspect_r0
.type k60_calcrc_aspect_r0,%function
.thumb_func
k60_calcrc_aspect_r0:
    push.w {r1-r3,r12,lr}
    mrs r12,apsr
    push {r12}
    mov r0,r10
    bl k60_calcrc_aspect
    pop {r12}
    msr apsr_nzcvqg,r12
    pop.w {r1-r3,r12,pc}

/* ---------------------------------------------------------------------------
 * 3. Private 16 KB stack trampoline for k60_family_build
 * --------------------------------------------------------------------------- */
.section .text.stage2_stack,"ax",%progbits
.global k60_stage2_family_on_stack
.type k60_stage2_family_on_stack,%function
.thumb_func
k60_stage2_family_on_stack:
    push {r4,lr}
    mov r4,sp
    bic r2,r2,#7
    mov sp,r2
    push {r4,lr}
    bl k60_family_build
    pop {r4,lr}
    mov sp,r4
    pop {r4,pc}
.size k60_stage2_family_on_stack,.-k60_stage2_family_on_stack

/* ---------------------------------------------------------------------------
 * 4. DMM group row sizing (0xAFF302):
 *    - PFR pair (0x3F0C): 0x25B480 -> 0x303600
 *    - Group 0x2e (unit 1274 / ext 0x689, 0x431C..0x44E8):
 *      22 x 3.16 MiB -> 14 x 7.00 MiB (98.00 MiB <= 102.00 MiB par=0x39)
 *      + bump Group 0x2e mode[0] limit 1 -> 2 (up to 28 slots across 2 slabs)
 *    - Group 0x32 (0x46DC..0x4704, par=0x3f6, 3.16 MiB ext 0x689 fallback):
 *      skip so unit 1274 NEVER spills into a 3.16 MiB preview buffer!
 * --------------------------------------------------------------------------- */
.section .text.pfr_dmm,"ax",%progbits
.global k60_pfr_read_group_row
.type k60_pfr_read_group_row,%function
.thumb_func
k60_pfr_read_group_row:
    push {r4,r5,r6,lr}
    mov r4,r0
    ldr r5,=0xafc57f
    blx r5
    cmp r0,#0
    bne 2f
    ldr r1,=0x1472adc
    ldr r1,[r1]
    movw r2,#0x3f0c
    cmp r1,r2
    beq 3f
    /* Shared check for ext 0x689 (unit 1274), size 0x32A000 */
    ldr r2,[r4,#8]
    movw r3,#0x689
    cmp r2,r3
    bne 2f
    ldr r2,[r4,#12]
    ldr r3,=0x32a000
    cmp r2,r3
    bne 2f
    movw r2,#0x46f0
    cmp r1,r2
    beq 7f
    movw r2,#0x4330
    cmp r1,r2
    blo 2f
    beq 5f
    movw r2,#0x4448
    cmp r1,r2
    bhi 2f
    beq 4f
    b 6f
    /* Bump Group 0x2e (g45 @ 0x01D9C428) mode[0] instance cap: 1 -> 2 */
5:  ldr r2,=0x01d9c428
    ldr r3,[r2,#12]
    cmp r3,#0x2e
    bne 6f
    movs r3,#2
    strb r3,[r2,#16]
6:  mov.w r2,#0x700000
    str r2,[r4,#12]
    b 2f
4:  ldr r1,=0x1472adc
    movw r2,#0x44d4
    str r2,[r1]
7:  mov r0,r4
    movs r1,#20
    blx r5
    b 2f
3:  ldr r3,=1f
    sub.w r1,r4,#20
    movs r2,#5
0:  ldr r12,[r1]
    ldr lr,[r3],#4
    cmp r12,lr
    bne 2f
    ldr r12,[r1,#20]
    cmp r12,lr
    bne 2f
    adds r1,#4
    subs r2,#1
    bne 0b
    ldr r2,=0x303600
    str r2,[r4,#12]
    str r2,[r4,#-8]
2:  pop {r4,r5,r6,pc}
.balign 4
1:  .word 0,7,1578,0x25b480,271
.ltorg

/* ---------------------------------------------------------------------------
 * 5. Sensor / NRV / IPL0 / cache-key / coefficients hooks
 * --------------------------------------------------------------------------- */
.section .text.sensor,"ax",%progbits
.global k60_preview_nrv_query
.type k60_preview_nrv_query,%function
.thumb_func
k60_preview_nrv_query:
    push {r4,lr}
    sub sp,sp,#8
    ldr r4,[sp,#16]
    str r4,[sp]
    str r8,[sp,#4]
    bl k60_preview_nrv_geometry
    add sp,sp,#8
    pop {r4,pc}
.size k60_preview_nrv_query,.-k60_preview_nrv_query

.global k60_preview_ipl0_words
.type k60_preview_ipl0_words,%function
.thumb_func
k60_preview_ipl0_words:
    push {r4,r5,r7,lr}
    add r7,sp,#8
    mov r4,r1
    mov r5,r0
    mov r1,r8
    bl k60_preview_ipl0_source
    cmp r0,#0
    beq 2f
    mov r1,r0
    /* Keep generated IPL0 geometry; select each side's 1x1 tail (+0x95c). */
    ldr r0,[r8,#0x20]
    movw r2,#0x882
    cmp r0,r2
    beq 5f
    push {r1,r2}
    bl k822_ipl0_2_ptr
    pop {r1,r2}
    b 7f
5:  ldr r0,[r5,#4]
    add.w r0,r0,#0x95c
7:  ldr pc,1f
    .balign 4
1:  .word 0x6d81ab
2:  mov r0,r5
    mov r1,r4
    pop.w {r4,r5,r7,lr}
    ldr pc,3f
    .balign 4
3:  .word 0x6d816b
.size k60_preview_ipl0_words,.-k60_preview_ipl0_words

k60_preview_key_common:
    push.w {r1-r3,r6,r12,lr}
    mrs r6,apsr
    mov r0,r5
    mov r1,r4
    bl k60_preview_cache_key
    msr apsr_nzcvqg,r6
    pop.w {r1-r3,r6,r12,pc}
.size k60_preview_key_common,.-k60_preview_key_common

.macro cache_key name,offset,resume
.global k60_preview_key_\name
.type k60_preview_key_\name,%function
.thumb_func
k60_preview_key_\name:
    push {r1,lr}
    bl k60_preview_key_common
    pop {r1,lr}
    str.w r0,[r4,#\offset]
    ldr.w pc,1f
    .balign 4
1:  .word \resume+1
.size k60_preview_key_\name,.-k60_preview_key_\name
.endm
cache_key receiver,0xe8,0x2411be
cache_key ipl0,0xdc,0x2412be
cache_key ipl1,0xe0,0x241602
cache_key ipl2,0xe4,0x24193a

.global k60_preview_ipl0_coefficients
.type k60_preview_ipl0_coefficients,%function
.thumb_func
k60_preview_ipl0_coefficients:
    beq 4f
    push.w {r0-r3,r12,lr}
    mrs r12,apsr
    push {r12,lr}
    ldr r0,[sp,#28]
    ldr r1,1f
    cmp r0,r1
    bne 3f
    mov r0,r4
    mov r1,r8
    bl k60_preview_ipl0_source
    cmp r0,#0
    beq 3f
    ldr r6,1f+4
    /* Choose before restoring APSR and argument registers (per-side 1x1 desc for 0x0882 & 0x0822/0x0823). */
    ldr r0,[r8,#0x20]
    movw r1,#0x5002
    cmp r0,r1
    beq 6f
    movw r1,#0x5220
    cmp r0,r1
    it ne
    ldrne r6,[r4,#4]
6:  pop {r12,lr}
    msr apsr_nzcvqg,r12
    pop.w {r0-r3,r12,lr}
    ldr pc,1f+8
    .balign 4
1:  .word 0x12debb
    .word 0xc01a48
    .word 0x6d86af
3:  pop {r12,lr}
    msr apsr_nzcvqg,r12
    pop.w {r0-r3,r12,lr}
    ldr pc,5f
4:  ldr pc,5f+4
    .balign 4
5:  .word 0x6d893b
    .word 0x6d86ad
.size k60_preview_ipl0_coefficients,.-k60_preview_ipl0_coefficients

/* ---------------------------------------------------------------------------
 * 6. SubOut2 / FOPD sync22 isolation gate (0x453384) & low-code bridges
 * --------------------------------------------------------------------------- */
.section .text.stream_hooks,"ax",%progbits
.global k60_stream_subout_gate
.type k60_stream_subout_gate,%function
.thumb_func
k60_stream_subout_gate:
    push.w {r0-r3,r12,lr}
    mrs r12,apsr
    push {r12,lr}
    mov r0,r8
    bl k60_stream_subout2
    cmp r0,#0
    beq 2f
    mov.w r6,#0
    b 3f
2:  add r6,sp,#72
3:  pop {r12,lr}
    msr apsr_nzcvqg,r12
    pop.w {r0-r3,r12,lr}
    ldr.w pc,1f
    .balign 4
1:  .word 0x45338b

.section .text.stream_bridges,"ax",%progbits
.macro bridge name,target
.global k60_stream_bridge_\name
.type k60_stream_bridge_\name,%function
.thumb_func
k60_stream_bridge_\name:
    ldr.w pc,1f
    .balign 4
1:  .word \target
.endm
bridge geometry,k60_stream_prepare_geometry
#ifdef K60_RAW_FMT_HOOK
bridge rawfmt,k60_raw_fmt_override_impl

.section .text.raw_fmt,"ax",%progbits
.global k60_raw_fmt_override_impl
.type k60_raw_fmt_override_impl,%function
.thumb_func
k60_raw_fmt_override_impl:
    push.w {r0,r2,r3,r4,r12,lr}
    mrs r4,apsr
    mov r0,r11
    bl k60_raw_fmt_select
    mov r1,r0
    msr apsr_nzcvqg,r4
    pop.w {r0,r2,r3,r4,r12,lr}
    str.w r1,[r11,r0]
    bx lr
.size k60_raw_fmt_override_impl,.-k60_raw_fmt_override_impl
#endif

/* Native Pin 1/2 master frame-rate/VD timing tail (entry 0x13CFE8). */
.global k60_preview_master_timing
.type k60_preview_master_timing,%function
.thumb_func
k60_preview_master_timing:
    push {r4-r7,lr}
    add r7,sp,#12
    push.w {r8-r11}
    sub sp,#4
    mov r4,r0
    ldr.w pc,2f
    .balign 4
2:  .word 0x13cfe9
.size k60_preview_master_timing,.-k60_preview_master_timing

/* ---------------------------------------------------------------------------
 * 7. Multi-output YC writer filter (0xA20550 / 0xA20582 / 0xA2073C)
 * --------------------------------------------------------------------------- */
.section .text.preflight_bridges,"ax",%progbits
.macro writer name,kind
.global \name
.type \name,%function
.thumb_func
\name:
    push.w {r0-r12,lr}
    movs r2,#\kind
    b k60_sink_common
.size \name,.-\name
.endm
writer k60_sink_local,0
writer k60_sink_global,1
writer k60_sink_extra,2

k60_sink_common:
    mrs r12,apsr
    push {r2,r12}
    mov r0,r4
    ldr r1,[sp,#0x18c]
    add r3,sp,#8
    bl k60_metadata_filter
    cmp r0,#2
    beq 3f
    cmp r0,#0
    bne 1f
    ldr r2,[sp]
    cmp r2,#1
    blo 4f
    beq 5f
    pop {r2,r12}
    msr apsr_nzcvqg,r12
    pop.w {r0-r12,lr}
    ldr.w pc,6f+8
4:  pop {r2,r12}
    msr apsr_nzcvqg,r12
    pop.w {r0-r12,lr}
    ldr.w pc,6f
5:  pop {r2,r12}
    msr apsr_nzcvqg,r12
    pop.w {r0-r12,lr}
    ldr.w pc,6f+4
1:  pop {r2,r12}
    msr apsr_nzcvqg,r12
    pop.w {r0-r12,lr}
    mov.w r0,#0
    bx lr
3:  pop {r2,r12}
    msr apsr_nzcvqg,r12
    pop.w {r0-r12,lr}
    b.w k60_native_preview_yc_writer
    .balign 4
6:  .word 0x13ca79
    .word 0xa2305d
    .word 0x44670d
.size k60_sink_common,.-k60_sink_common

/* ---------------------------------------------------------------------------
 * 8. 0x5002 SplitEE DDX bad-pixel mapping (0x7D9EA6, 0x7DDA94, 0x7DA8B2)
 * --------------------------------------------------------------------------- */
.global k60_ddx_load_bridge
.type k60_ddx_load_bridge,%function
.thumb_func
k60_ddx_load_bridge:
    /* 0x7D9EA6 (BL sub_7D9472): R0-R3 intact; R6=image_info in caller 0x7D9DA2. */
    push {r4,lr}
    sub sp,sp,#8
    str r6,[sp]
    bl k60_ddx_load_hook
    add sp,sp,#8
    pop {r4,pc}
.size k60_ddx_load_bridge,.-k60_ddx_load_bridge

.global k60_ddx_table_update_bridge
.type k60_ddx_table_update_bridge,%function
.thumb_func
k60_ddx_table_update_bridge:
    /* 0x7DDA94 (B.W replacing PUSH {R4-R7,LR}; ADD R7,SP,#12): invalidate if factory/user obj. */
    push.w {r0-r5,r12,lr}
    mrs r4,apsr
    bl k60_ddx_invalidate_obj
    msr apsr_nzcvqg,r4
    pop.w {r0-r5,r12,lr}
    push {r4-r7,lr}
    add r7,sp,#12
    ldr.w pc,1f
    .balign 4
1:  .word 0x7dda99
.size k60_ddx_table_update_bridge,.-k60_ddx_table_update_bridge

.global k60_ddx_clear_user_bridge
.type k60_ddx_clear_user_bridge,%function
.thumb_func
k60_ddx_clear_user_bridge:
    /* 0x7DA8B2 (BL sub_7DC8EE): invalidate user DDX before native clear. */
    push {r0-r3,r4,lr}
    ldr r0,=0x1278394
    bl k60_ddx_invalidate_obj
    pop {r0-r3,r4,lr}
    ldr.w pc,1f
    .balign 4
1:  .word 0x7dc8ef
.size k60_ddx_clear_user_bridge,.-k60_ddx_clear_user_bridge

.global k60_ddx_find_index_bridge
.type k60_ddx_find_index_bridge,%function
.thumb_func
k60_ddx_find_index_bridge:
    /* 0x319BD8 (ImagerDefectTable::FindIndex entry): ONLY intercept custom SplitEE
     * sides (r2 == 1 or r2 == 2). Stock single-EE 0x5002 (FHD/S&Q 100p/120p) has
     * (r2 & 3) == 0 with optional high flags in bits [7:2] (0x04..0x80) and MUST
     * fall through to native 0x319BDD to preserve factory/user defect tables. */
    sub r12,r2,#1
    cmp r12,#1
    bhi 3f
    movw r12,#0x5002
    cmp r1,r12
    beq 1f
    movw r12,#0x5220
    cmp r1,r12
    beq 1f
    movw r12,#0x0882
    cmp r1,r12
    beq 1f
    movw r12,#0x0822
    cmp r1,r12
    beq 1f
    movw r12,#0x0823
    cmp r1,r12
    beq 1f
3:  push {r4-r7,lr}
    add r7,sp,#12
    ldr.w pc,2f
1:  movw r0,#0x12c
    bx lr
    .balign 4
2:  .word 0x319bdd
.size k60_ddx_find_index_bridge,.-k60_ddx_find_index_bridge

.section .note.GNU-stack,"",%progbits
