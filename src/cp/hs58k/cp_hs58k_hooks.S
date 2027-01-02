.syntax unified
.arch armv7-a
.thumb
.section .text.k58_hooks,"ax",%progbits

/* Alias only descriptor-template lookup/default factors. The real request,
 * imager key, sensor history and generated inline configurations stay 0882/0822. */
.global k58_main_descriptor_bridge
.type k58_main_descriptor_bridge,%function
.thumb_func
k58_main_descriptor_bridge:
    ldr r1,[r0]
    movw r2,#0x882
    cmp r1,r2
    it eq
    moveq.w r1,#0x880
    movw r2,#0x822
    subs r2,r1,r2
    cmp r2,#1
    it ls
    movls.w r1,#0x821
    movw r2,#0x5220
    cmp r1,r2
    it eq
    moveq.w r1,#0x5002
    movw r2,#0x5020
    ldr pc,=0x25598f
.size k58_main_descriptor_bridge,.-k58_main_descriptor_bridge

.global k58_defaults_bridge
.type k58_defaults_bridge,%function
.thumb_func
k58_defaults_bridge:
    movw r1,#0x882
    cmp r0,r1
    it eq
    moveq.w r0,#0x880
    movw r1,#0x822
    subs r1,r0,r1
    cmp r1,#1
    it ls
    movls.w r0,#0x821
    movw r1,#0x5220
    cmp r0,r1
    it eq
    moveq.w r0,#0x5002
    movw r1,#0x5020
    ldr pc,=0x2562e9
.size k58_defaults_bridge,.-k58_defaults_bridge

/* Original logging-only flags table has thirty entries. Map appended
 * indices 30->9 (0880) and 31/32->23 (0821) before replaying pointer load. */
.global k58_log_index_bridge
.type k58_log_index_bridge,%function
.thumb_func
k58_log_index_bridge:
    cmp r0,#30
    it eq
    moveq r0,#9
    subs r1,r0,#31
    cmp r1,#1
    it ls
    movls r0,#23
    cmp r0,#33
    it eq
    moveq r0,#5
    ldr r1,=0x104c6b0
    ldr pc,=0x89b9f3
.size k58_log_index_bridge,.-k58_log_index_bridge

/* Serve the dynamically built 624-byte ZafSgcTable for 0x0882 & 0x0822 (flip=[0,0])
 * at cp_LookupZafSgcTable (0x255FE4) so both CamCore and ZpdPre accept them. */
.global k58_zaf_table_bridge
.type k58_zaf_table_bridge,%function
.thumb_func
k58_zaf_table_bridge:
    ldr r1,[r0]
    movw r2,#0x882
    cmp r1,r2
    beq 1f
    movw r2,#0x822
    subs r2,r1,r2
    cmp r2,#1
    bls 1f
    movw r2,#0x5220
    cmp r1,r2
    beq 1f
    movw r2,#0x501f
    ldr pc,=0x255feb
1:  ldrb r2,[r0,#8]
    ldrb r3,[r0,#9]
    orrs r2,r2,r3
    beq 2f
    movs r0,#0
    bx lr
2:  mov r0,r1
    b.w k58_zaf_sgc_table_ptr
.size k58_zaf_table_bridge,.-k58_zaf_table_bridge

/* 0882 aliases 0880 correlator profile; 0822 aliases 0821 correlator profile. */
.macro k58_e2_alias name,continuation
.global \name
.type \name,%function
.thumb_func
\name:
    movw r12,#0x882
    cmp r0,r12
    it eq
    moveq.w r0,#0x880
    movw r12,#0x822
    sub.w r12,r0,r12
    cmp.w r12,#1
    it ls
    movls.w r0,#0x821
    movw r12,#0x5220
    cmp r0,r12
    it eq
    moveq.w r0,#0x5002
    push {r4-r7,lr}
    add r7,sp,#12
    ldr pc,=\continuation
.size \name,.-\name
.endm
k58_e2_alias k58_zpd_range_bridge,0x93d37f

/* Only mode classification is aliased; the original encoded mode is not
 * stored by these native functions. Keep the caller's dimensions intact. */
.macro k58_e3_alias name,continuation
.global \name
.type \name,%function
.thumb_func
\name:
    movw r12,#0x882
    cmp r1,r12
    it eq
    moveq.w r1,#0x880
    movw r12,#0x822
    sub.w r12,r1,r12
    cmp.w r12,#1
    it ls
    movls.w r1,#0x821
    push {r4-r7,lr}
    add r7,sp,#12
    ldr pc,=\continuation
.size \name,.-\name
.endm
k58_e3_alias k58_upm_mode_bridge,0x457ca1
k58_e3_alias k58_upm_check_bridge,0xa24e6d
/* 0x0882 ARFOCUS Focus Map window: align to native 4K [3,2,74,41] inset and
 * spatially matched ZPD sub-grid (also fixes left=448 right-edge overflow).
 * Only touches ARFOCUS DSP descriptor; AF/D_AF/RT:ZPD/Z73 are untouched. */
.global k58_arfocus_window_bridge
.type k58_arfocus_window_bridge,%function
.thumb_func
k58_arfocus_window_bridge:
    b.w k58_arfocus_window_impl
.size k58_arfocus_window_bridge,.-k58_arfocus_window_bridge

.global k58_arfocus_orig_call
.type k58_arfocus_orig_call,%function
.thumb_func
k58_arfocus_orig_call:
    push {r4-r7,lr}
    add r7,sp,#12
    ldr pc,=0x9452c9
.size k58_arfocus_orig_call,.-k58_arfocus_orig_call

.global k58_zpd_scale_orig_call
.type k58_zpd_scale_orig_call,%function
.thumb_func
k58_zpd_scale_orig_call:
    push {r4,r5,r7,lr}
    add r7,sp,#8
k58_zpd_scale_cont:
    ldr pc,=0x91238f
.size k58_zpd_scale_orig_call,.-k58_zpd_scale_orig_call

/* 0x0882 PDAF off-center crop translation at 0x91238A (cp_ZpdScaleRectAroundCenter).
 * Fast-paths all non-0x0882 modes straight into 0x91238F with zero extra stack frame. */
.arch_extension idiv
.section .text.k58_stream,"ax",%progbits
.global k58_zpd_scale_bridge
.type k58_zpd_scale_bridge,%function
.thumb_func
k58_zpd_scale_bridge:
    push {r4,r5,r7,lr}
    add r7,sp,#8
    ldr r5,=0x011d09e8
    ldr r4,[r5]
    sub.w r4,r4,#0x880
    cmp r4,#2
    bne 1f
    ldr r4,[r7,#8]
    cmp r4,#4096
    bne 1f
    push {r4,r6}                @ [sp]=4096 (arg4), [sp,#4]=saved r6, 8B aligned
    add.w r6,r5,#0x90c          @ 0x011d12f4 (rc_sensor)
    mov r5,r0                   @ box
    mov r4,r1                   @ center
    bl k58_zpd_scale_orig_call
    movs r7,#4
2:  adds r1,r6,r7
    ldr r0,[r1]                 @ pos
    ldr r1,[r1,#8]              @ len
    ldr r2,[r4,r7]              @ c
    cbz r1,3f
    adds r1,r0,r1               @ pos + len
    movw r3,#7032
    cbz r7,4f
    movw r3,#4688
    subs r0,r0,#8               @ Y guard delta: +24 - 8 = +16 (2*8)
4:  cmp r1,r3
    bhi 3f
    adds r0,r0,r1               @ 2*pos + len (or -8 for Y)
    subs r1,r2,#1
    lsrs r1,r1,#16
    bne 3f                      @ !(1 <= c <= 65536)
    adds r0,r0,#24              @ +24 (X) / +16 (Y)
    subs r0,r0,r3               @ - full
    lsrs r1,r3,#1
    muls r0,r2,r0               @ sets N flag for sign of p
    it mi
    negmi r1,r1
    adds r0,r0,r1
    sdiv r0,r0,r3
    adds r2,r5,r7
    ldr r1,[r2]
    adds r1,r1,r0
    str r1,[r2]
    ldr r1,[r2,#8]
    adds r1,r1,r0
    str r1,[r2,#8]
3:  subs r7,r7,#4
    bpl 2b
    pop {r4,r6}
    adds r0,r5,#12
    pop {r4,r5,r7,pc}
1:  b.w k58_zpd_scale_cont
.size k58_zpd_scale_bridge,.-k58_zpd_scale_bridge

/* ImagerCtrl vtable[+0xFC] (0xC9831C -> stock 0x89ACCC): prevent OOB reads on
 * 30-entry ROM seamless-group table 0xFB401C for custom indices 30..33
 * (idx 31 0x0822 & idx 33 0x5220 both read OOB 0 -> false seamless switch -> freeze). */
.global k58_seamless_group_bridge
.type k58_seamless_group_bridge,%function
.thumb_func
k58_seamless_group_bridge:
    ldrb r1,[r1]
    ldrb r2,[r2]
    cmp r1,r2
    beq 1f
    cmp r1,#30
    bhs 2f
    cmp r2,#30
    bhs 2f
    ldr r0,=0x00fb401c
    ldr r1,[r0,r1,lsl #2]
    ldr r2,[r0,r2,lsl #2]
    cmp r1,r2
    beq 1f
2:  movs r0,#1
    bx lr
1:  movs r0,#0
    bx lr
.size k58_seamless_group_bridge,.-k58_seamless_group_bridge
.ltorg

.section .text.k58_hooks,"ax",%progbits
/* 0x0882 SLVS-EC ESD safeguard at 0x3459BC: in active 0x0882 only, skip
 * synchronous backup stall (0x89965C) and ESD null-deref crash (0x3459D8) so
 * cumulative H=420 RX0 (~0.06/chk) never trips reboot on long recordings (>75s)
 * when g_slvsec_esd_crash_en==1. All other modes run stock path untouched. */
.global k58_slvsec_policy_bridge
.type k58_slvsec_policy_bridge,%function
.thumb_func
k58_slvsec_policy_bridge:
    ldr r0,=0x011d09e8
    ldr r0,[r0]
    movw r1,#0x882
    cmp r0,r1
    beq 1f
    ldr r0,=0x89965d
    blx r0
    ldr pc,=0x3459c1
1:  ldr pc,=0x3459e9
.size k58_slvsec_policy_bridge,.-k58_slvsec_policy_bridge

/* 0x5220 (3.2K 100p) LMB/CutOut metadata enable at cp_UpdateLmbEnableFlags+0x8A (0x476066).
 * Stock firmware sets a6[1]=1 for internal_frequency 5/6 (100p/200p), disabling
 * tc_collo_notify_lmb, CutOut valid bits, distortion mesh and MDT_OPEN.
 * Clear a6[1]=0 strictly when active1_mode (0x011D0D28) == 0x5220; all other modes
 * (including stock FHD 100p 0x0AE0) stay untouched. Uses non-linking B because LR holds v7. */
.global k58_lmb_100p_bridge
.type k58_lmb_100p_bridge,%function
.thumb_func
k58_lmb_100p_bridge:
    cbz r1,1f
    push {r2,r4}
    ldr r4,=0x011d0d28
    ldr r4,[r4]
    movw r2,#0x5220
    cmp r4,r2
    it eq
    moveq r1,#0
    pop {r2,r4}
1:  strb.w r1,[r12,#1]
    ldr pc,=0x47606b
.size k58_lmb_100p_bridge,.-k58_lmb_100p_bridge

/* 0xA1E6E2 (cp_ClampAndCommitFrameDivisor): replaces 4B `LDR R3,[R2]; CBZ R1,0xA1E6EE`.
 * When 0xAD..0xB0 drives native 47.952 Hz MTG via G.internal_frequency=3, stock
 * cp_ClampAndCommitFrameDivisor sees R3==3 (23.976p) and forces 2V half-rate divisor.
 * For our custom 0x0882 (5.8K 47.952p), 0x0822 (4K 3:2 47.952p) and 0x5220 (3.2K 95.904p)
 * mode plans at [R11], override R3=0 so the sensor/backend runs at 1V full-rate.
 * All stock modes (0x0880, 0x0821, etc.) remain untouched. */
.global k58_clamp_divisor_freq_bridge
.type k58_clamp_divisor_freq_bridge,%function
.thumb_func
k58_clamp_divisor_freq_bridge:
    ldr r3,[r2]
    cmp r3,#3
    bne 1f
    push {r0,r2}
    ldr r0,[r11]
    movw r2,#0x882
    cmp r0,r2
    beq 2f
    movw r2,#0x822
    cmp r0,r2
    beq 2f
    movw r2,#0x5220
    cmp r0,r2
    bne 3f
2:  movs r3,#0
3:  pop {r0,r2}
1:  cbz r1,4f
    ldr pc,=0xa1e6e7
4:  ldr pc,=0xa1e6ef
.size k58_clamp_divisor_freq_bridge,.-k58_clamp_divisor_freq_bridge

/* 0x2E0F86 (sub_2E0DA4) & 0x7A655E (sub_7A61C8): clear state12[+0x23D] (2V
 * half-rate movie flag) strictly when active_mode (0x011D09E8) is 0x0882
 * (5.8K 47.952p), 0x0822 (4K 3:2 47.952p), or 0x5220 (3.2K 95.904p). Keeps
 * state12[+0x238]=1 (48Hz shutter table: 1/48s=5526 -> 1V) while preventing
 * AE/EC (sub_2E0DA4, sub_79B78E, sub_7A9A64) from forcing 2V half-rate (SVR=1). */
.global k58_ec_ae_23d_bridge
.type k58_ec_ae_23d_bridge,%function
.thumb_func
k58_ec_ae_23d_bridge:
    cbz r0,1f
    push {r1,r2}
    ldr r1,=0x011d09e8
    ldr r1,[r1]
    movw r2,#0x882
    cmp r1,r2
    beq 2f
    movw r2,#0x822
    cmp r1,r2
    beq 2f
    movw r2,#0x5220
    cmp r1,r2
    bne 3f
2:  movs r0,#0
3:  pop {r1,r2}
1:  strb.w r0,[r9,#0x23d]
    ldr pc,=0x2e0f8b
.size k58_ec_ae_23d_bridge,.-k58_ec_ae_23d_bridge

.global k58_ec_vd_23d_bridge
.type k58_ec_vd_23d_bridge,%function
.thumb_func
k58_ec_vd_23d_bridge:
    cbz r0,1f
    push {r1,r2}
    ldr r1,=0x011d09e8
    ldr r1,[r1]
    movw r2,#0x882
    cmp r1,r2
    beq 2f
    movw r2,#0x822
    cmp r1,r2
    beq 2f
    movw r2,#0x5220
    cmp r1,r2
    bne 3f
2:  movs r0,#0
3:  pop {r1,r2}
1:  strb.w r0,[r11,#0x23d]
    ldr pc,=0x7a6563
.size k58_ec_vd_23d_bridge,.-k58_ec_vd_23d_bridge

/* 0x2E1E4A (sub_2E0DA4): Movie Auto/P minimum shutter floor (-256 drops
 * 1/48s=5526 to 1/24s=5270 for 24p). Gate on BOTH [+0x238] and [+0x23D] so
 * stock 24p (238=1,23D=1) keeps 1/24s while 48p/96p (238=1,23D=0) stays at
 * 1/48s (5526, 1V). Touches only R1 (original destination register). */
.global k58_ec_ae_floor_bridge
.type k58_ec_ae_floor_bridge,%function
.thumb_func
k58_ec_ae_floor_bridge:
    ldrb.w r1,[r9,#0x238]
    cbz r1,1f
    ldrb.w r1,[r9,#0x23d]
1:  ldr pc,=0x2e1e4f
.size k58_ec_ae_floor_bridge,.-k58_ec_ae_floor_bridge

/* 0x7B123E (sub_7B0982): replaces 4B `MOVW R0, #0x95E` (23.98 fps target when
 * [+0x238]!=0). When [+0x23D]==0 (48p/96p full-rate), report 4795 (0x12BB) for
 * 0x0882/0x0822 or 9590 (0x2576) for 0x5220; all other modes stay 0x95E.
 * R2 is dead (overwritten at 0x7B1248). */
.global k58_ec_fps_238_bridge
.type k58_ec_fps_238_bridge,%function
.thumb_func
k58_ec_fps_238_bridge:
    movw r0,#0x95e
    ldrb.w r2,[r4,#0x23d]
    cbnz r2,1f
    ldr r2,=0x011d09e8
    ldr r2,[r2]
    movw r0,#0x882
    cmp r2,r0
    beq 2f
    movw r0,#0x822
    cmp r2,r0
    beq 2f
    movw r0,#0x5220
    cmp r2,r0
    beq 3f
    movw r0,#0x95e
    b 1f
2:  movw r0,#0x12bb
    b 1f
3:  movw r0,#0x2576
1:  ldr pc,=0x7b1243
.size k58_ec_fps_238_bridge,.-k58_ec_fps_238_bridge

/* 0x431324 (cp_BuildPreparedIspFrameConfig): replaces 4B `STR.W R0,[R10,#0x448]`.
 * prepared+0x448 stores the ISP/YC frame-cadence code (0=50p/60p 1V, 2..4=30p/25p/24p
 * 2:1 odd/even VFC drop, 5=100p/120p HFR). For NTSC 48p/96p (G.internal_frequency=3),
 * hardware MTG/SysV (47.952 Hz) is driven by b_plus_D18+0x14, whereas prepared+0x448==3
 * triggers 2:1 odd/even VFC YC frame drops in sub_4311F0/437574/4394A8/43B5C0/443F7C.
 * Map 3->0 for 0x0882 (5.8K 47.952p 1V) and 3->5 for 0x5220 (3.2K 95.904p HFR);
 * all stock modes (0x0880, 0x0821, PAL 50p/100p) stay untouched.
 * R4 & APSR are dead (overwritten by `MOVS R4,#0` at 0x431328). */
.global k58_prepared_freq_bridge
.type k58_prepared_freq_bridge,%function
.thumb_func
k58_prepared_freq_bridge:
    cmp r0,#3
    bne 1f
    ldr r4,[r11]
    movw r0,#0x882
    cmp r4,r0
    beq 2f
    movw r0,#0x822
    cmp r4,r0
    beq 2f
    movw r0,#0x5220
    cmp r4,r0
    beq 3f
    movs r0,#3
    b 1f
2:  movs r0,#0
    b 1f
3:  movs r0,#5
1:  str.w r0,[r10,#0x448]
    ldr pc,=0x431329
.size k58_prepared_freq_bridge,.-k58_prepared_freq_bridge
.ltorg
