/*
 * XAVC HS 4K FULL (0xA6 tag) format selection & UHD (selector=3) sizing hooks.
 */
.syntax unified
.arch armv7-a
.thumb
.section .text.preflight_bridges,"ax",%progbits

.global k60_full_format_begin
.type k60_full_format_begin,%function
.thumb_func
k60_full_format_begin:
    /* The following BHI still uses CMP R1,#12 from the native handler. */
    push {r0,r2,r3,lr}
    mrs r2,apsr
    ldr r0,=k60_full_format_desired
    ldr r3,[r0]
    bic r3,r3,#15
    add r3,r3,#17
    str r3,[r0]
    dmb ish
    mov r3,r5
    cbnz r3,1f
    cbz r6,1f
    ldrb r0,[r6,#19]
    cmp r0,#0xad
    beq 2f
    cmp r0,#0xae
    beq 2f
    cmp r0,#0xb0
    bne 1f
2:  mov r3,#3
1:  strd r1,r3,[r8,#0x28]
    msr apsr_nzcvq,r2
    pop {r0,r2,r3,pc}
.size k60_full_format_begin,.-k60_full_format_begin

.global k60_full_format_end
.type k60_full_format_end,%function
.thumb_func
k60_full_format_end:
    str.w r0,[r8,#0x5c]
    push.w {r0-r3,r12,lr}
    mov r0,r6
    bl k60_full_format_commit
    pop.w {r0-r3,r12,pc}
.size k60_full_format_end,.-k60_full_format_end

.global k60_full_format_copy
.type k60_full_format_copy,%function
.thumb_func
k60_full_format_copy:
    push {r4-r6,lr}
    ldr r4,=k60_full_format_desired
    ldr r5,[r4]
    dmb ish
    mov r6,r0
    ldr r12,=0x585fb8
    blx r12
    ldr r12,=0x11cf8b8
    cmp r6,r12
    bne 2f
    ldr r6,[r4]
    dmb ish
    cmp r5,r6
    it ne
    movne r5,#0
    and r6,r5,#15
    sub r6,r6,#2
    cmp r6,#11
    it hi
    movhi r5,#0
    cmp r6,#10
    it eq
    moveq r5,#0
    dmb ish
    ldr r12,=k60_full_format_snapshot
    str r5,[r12]
2:  pop {r4-r6,pc}
.size k60_full_format_copy,.-k60_full_format_copy

.global k60_full_rc_size_bridge
.type k60_full_rc_size_bridge,%function
.thumb_func
k60_full_rc_size_bridge:
    push {r1-r3,r12,lr}
    sub sp,sp,#4
    mov r0,r6
    bl k60_full_output_selector
    add sp,sp,#4
    pop.w {r1-r3,r12,lr}
    cmp r0,#12
    bx lr
.size k60_full_rc_size_bridge,.-k60_full_rc_size_bridge

.global k60_full_prepared_size_bridge
.type k60_full_prepared_size_bridge,%function
.thumb_func
k60_full_prepared_size_bridge:
    push {r1-r3,r12,lr}
    mrs r1,apsr
    push {r1}
    mov r0,r11
    bl k60_full_output_selector
    pop {r1}
    msr apsr_nzcvqg,r1
    pop.w {r1-r3,r12,pc}
.size k60_full_prepared_size_bridge,.-k60_full_prepared_size_bridge

/* R11/R6 are the native prepared/RC plan; R0 is the native size table. */
.macro profile_wh name,plan,offset
.global \name
.type \name,%function
.thumb_func
\name:
    push.w {r1-r4,r12,lr}
    mrs r4,apsr
    mov r2,r0
    mov r0,\plan
    mov r1,#\offset
    bl k60_profile_output_wh
    msr apsr_nzcvqg,r4
    pop.w {r1-r4,r12,pc}
.size \name,.-\name
.endm
profile_wh k60_profile_prepared_wh,r11,0x80
profile_wh k60_profile_rc_wh,r6,0x88

/* 0x631A90 (BL 0x63214E): pure-CP LCD 3:2 / 16:9 auto-aspect for 3.5K OG LV & PB.
 * Live across 0x63214E: R4..R8, R10, R11, SP0%8==0, H=u32[SP0+0x70], dev=u32[SP0+0x60], Sub=R10. */
.global k60_lcd_aspect_hook
.type k60_lcd_aspect_hook,%function
.thumb_func
k60_lcd_aspect_hook:
    push {r4,lr}
    ldr r4,[sp,#0x78]
    ldr r12,=0x63214f
    blx r12
    mov r0,r4
    ldr r1,[sp,#0x68]
    mov r2,r10
    bl k60_lcd_aspect_update
    pop {r4,pc}
.size k60_lcd_aspect_hook,.-k60_lcd_aspect_hook

/* 0x449902 (BL cp_AreModePlansEquivalentForReuse): tail-call into .stream C body. */
.global k60_mode_plans_equivalent_bridge
.type k60_mode_plans_equivalent_bridge,%function
.thumb_func
k60_mode_plans_equivalent_bridge:
    b.w k60_mode_plans_equivalent_impl
.size k60_mode_plans_equivalent_bridge,.-k60_mode_plans_equivalent_bridge

/* 0x1E59A8 (BL sub_629A9A): tail-call into .stream C body preserving [SP,#0]=vdf_ctx. */
.global k60_pb_lcd_aspect_bridge
.type k60_pb_lcd_aspect_bridge,%function
.thumb_func
k60_pb_lcd_aspect_bridge:
    b.w k60_pb_lcd_aspect_impl
.size k60_pb_lcd_aspect_bridge,.-k60_pb_lcd_aspect_bridge

/* 0x44159A / 0x441AFC (LDR.W R0,[R9,#0x458]) & 0xA23D3E (LDR.W R0,[R5,#0x458]):
 * override *(o + 0x458) for IDT / SubOut2 AFMAP_FOPD / AF-window while preserving R1-R4,R12,APSR. */
.macro idt_aspect name,reg,callee
.global \name
.type \name,%function
.thumb_func
\name:
    push.w {r1-r4,r12,lr}
    mrs r4,apsr
    mov r0,\reg
    bl \callee
    msr apsr_nzcvqg,r4
    pop.w {r1-r4,r12,pc}
.size \name,.-\name
.endm
idt_aspect k60_idt_aspect_r9,r9,k60_idt_aspect_impl
idt_aspect k60_idt_aspect_r5,r5,k60_afwin_aspect_impl

/* 0xA3C976 (sub_A3C976 entry B.W): expand Movie FF Table 1 e[1] from 65x27@y=7 to 65x31@y=1 in 3.5K OG. */
.global k60_zpd_hw_table_bridge
.type k60_zpd_hw_table_bridge,%function
.thumb_func
k60_zpd_hw_table_bridge:
    b.w k60_zpd_hw_table_impl
.size k60_zpd_hw_table_bridge,.-k60_zpd_hw_table_bridge

/* 0xA3CC96 (sub_A3CC96 entry B.W, replacing PUSH {R7,LR}; MOV R7,SP): return 65x31 e[1] for Table 1 in 3.5K OG. */
.global k60_zpd_grid_desc_bridge
.type k60_zpd_grid_desc_bridge,%function
.thumb_func
k60_zpd_grid_desc_bridge:
    push {r0,r1,r2,r3,r4,lr}
    bl k60_zpd_grid_desc_impl
    cbz r0,1f
    add sp,sp,#16
    pop {r4,pc}
1:  pop {r0,r1,r2,r3,r4,lr}
    push {r7,lr}
    mov r7,sp
    ldr.w pc,2f
    .balign 4
2:  .word 0xa3cc9b
.size k60_zpd_grid_desc_bridge,.-k60_zpd_grid_desc_bridge

/* 0xA3CC00 (sub_A3CC00 entry B.W, replacing PUSH {R4-R7,LR}; ADD R7,SP,#12): return 65x31 area for Table 1 id48=0. */
.global k60_zpd_area_desc_bridge
.type k60_zpd_area_desc_bridge,%function
.thumb_func
k60_zpd_area_desc_bridge:
    push {r0,r1,r2,r3,r4,lr}
    bl k60_zpd_area_desc_impl
    cbz r0,1f
    add sp,sp,#16
    pop {r4,pc}
1:  pop {r0,r1,r2,r3,r4,lr}
    push {r4-r7,lr}
    add r7,sp,#12
    ldr.w pc,2f
    .balign 4
2:  .word 0xa3cc05
.size k60_zpd_area_desc_bridge,.-k60_zpd_area_desc_bridge

/* 0x8AA9EA (sub_8AA9EA entry B.W): AF aspect getter preserving R1-R4,R12,APSR. */
.global k60_af_aspect_bridge
.type k60_af_aspect_bridge,%function
.thumb_func
k60_af_aspect_bridge:
    push.w {r1-r4,r12,lr}
    mrs r4,apsr
    bl k60_af_aspect_impl
    msr apsr_nzcvqg,r4
    pop.w {r1-r4,r12,pc}
.size k60_af_aspect_bridge,.-k60_af_aspect_bridge

/* sub_1297E8 has already selected the output and computed its pixel bounds. */
.global k60_tracking_lcd_aspect
.type k60_tracking_lcd_aspect,%function
.thumb_func
k60_tracking_lcd_aspect:
    add r1,sp,#4
    mov r2,r5
    b.w k60_tracking_lcd_aspect_impl
.size k60_tracking_lcd_aspect,.-k60_tracking_lcd_aspect
.section .note.GNU-stack,"",%progbits
