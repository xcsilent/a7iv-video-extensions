.text
.balign 4

.ifdef full_hevc_hs4k
.equ full_encoder_format, 6
.equ full_wire_tag, 0xa6
.else
.equ full_encoder_format, 7
.equ full_wire_tag, 0xa5
.endif

/* Current NTSC/PAL model, independent of the legacy 8K rate holder. */
.macro full_rate_enum result, scratch
    .ifdef full_pal_rate
    adrp \scratch, native_video_standard
    ldr \result, [\scratch, :lo12:native_video_standard]
    and \result, \result, #1
    .else
    mov \result, #0
    .endif
.endm

.macro full_rate_selector result, rate
    .ifdef full_pal_rate
    neg \result, \rate, lsl #1
    add \result, \result, #20
    .else
    mov \result, #20
    .endif
.endm

/* Preserve native HS quality enums and translate retired FULL saves. */
.macro normalize_full_quality result, source, scratch
    .ifdef full_hevc_hs4k
    cmp \source, #(full_hs_quality_end - full_hs_quality_table - 1)
    mov \scratch, #13
    csel \scratch, \source, \scratch, ls
    adr x12, full_hs_quality_table
    ldrb \result, [x12, \scratch, uxtw]
    .else
    cmp \source, #8
    mov \scratch, #13
    csel \result, \source, \scratch, eq
    .endif
.endm

.ifdef full_hevc_hs4k
full_hs_quality_table:
    .byte 12,12,12,12,12,12,12,12  /* 0-7 */
    .byte 8,21,12,12,12,12,12,12  /* 8-15 */
    .byte 16,12,12,12,12,21,12,12 /* 16-23 */
    .byte 12,12,26,12,12,12,26,8  /* 24-31 */
    .byte 16                     /* 32 */
full_hs_quality_end:
.balign 4
.endif

.macro branch_unless_movie exposure, scratch, stock
    cmp \exposure, #15
    b.hi \stock
    mov \scratch, #0x83e0
    lsr \scratch, \scratch, \exposure
    tbz \scratch, #0, \stock
.endm

/* Movie settings can be refreshed while retaining FULL in a still exposure.
   The r23 mask is the union of the native still and ordinary movie masks. */
.macro branch_unless_movie_settings exposure, scratch, stock
    .ifdef full_still_settings
    cmp \exposure, #23
    b.hi \stock
    movz \scratch, #0x83ff
    movk \scratch, #0xfe, lsl #16
    .else
    cmp \exposure, #15
    b.hi \stock
    mov \scratch, #0x83ff
    .endif
    lsr \scratch, \scratch, \exposure
    tbz \scratch, #0, \stock
.endm

.ifdef full_ap_diagnostics
/* The logger only uses x0-x4 and x8, and does not touch SIMD registers. */
.macro diagnostic_frame
    sub sp, sp, #96
    str x30, [sp, #56]
    bl full_diagnostic_save
.endm

.macro diagnostic_emit slot
    mov w0, #\slot
    bl full_diagnostic_restore
    ldr x30, [sp, #56]
    add sp, sp, #96
.endm
.endif

.global full_eframing_rate
full_eframing_rate:
    /* The sequence reads the old 8K rate before reaching the submit hook. */
    ldr w8, [x0, #0x164]
    cmp w8, #5
    b.ne stock_eframing_rate
    ldr w8, [x0, #0x230]
    branch_unless_movie w8, w9, stock_eframing_rate
    .ifdef full_pal_rate
    b full_record_rate
    .else
    mov w0, #0
    ret
    .endif
stock_eframing_rate:
    stp x29, x30, [sp, #-0x20]!
    b native_eframing_rate_continue

.ifdef full_record_settings
.global full_mpr_record_settings
full_mpr_record_settings:
    .ifdef full_eframing_mpr
    mov w16, #0
    .endif
check_full_mpr_record_settings:
    cmp w19, #5
    b.ne stock_mpr_record_settings
    adrp x8, native_exposure_mode
    ldr w8, [x8, :lo12:native_exposure_mode]
    .ifdef full_menu_presentation
    branch_unless_movie_settings w8, w9, stock_mpr_record_settings
    .else
    branch_unless_movie w8, w9, stock_mpr_record_settings
    .endif
    mov w8, #full_encoder_format
    str w8, [x28, #0xc4]
    .ifdef full_hevc_hs4k
    /* Resume the original format switch with the HS 4K register inputs. */
    mov w19, #full_encoder_format
    normalize_full_quality w21, w27, w9
    full_rate_enum w25, x8
    .else
    normalize_full_quality w8, w27, w8
    str w8, [x29, #0xc0]
    .ifdef full_pal_rate
    full_rate_enum w24, x8
    .endif
    .endif
    .ifdef full_ap_diagnostics
    diagnostic_frame
    .ifdef full_hevc_hs4k
    stp w27, w21, [sp, #64]
    mov w1, #full_encoder_format
    full_rate_selector w2, w25
    .else
    ldr w1, [x29, #0xc0]
    stp w27, w1, [sp, #64]
    mov w1, #full_encoder_format
    full_rate_selector w2, w24
    .endif
    stp w1, w2, [sp, #72]
    .ifdef full_eframing_mpr
    str w16, [sp, #80]
    .endif
    diagnostic_emit 1
    .endif
    .ifndef full_hevc_hs4k
    .ifndef full_pal_rate
    mov w24, #0
    .endif
    .ifdef full_eframing_mpr
    .ifdef full_menu_presentation
    cmp w16, #2
    b.hs full_mpr_consumer_60
    .endif
    cbnz w16, eframing_s4k_60
    .endif
    .ifdef full_pal_rate
    cbz w24, 1f
    b native_s4k_50_mpr_settings
1:
    .endif
    b native_s4k_60_mpr_settings
    .endif
stock_mpr_record_settings:
    sub w1, w19, #5
    .ifdef full_eframing_mpr
    .ifdef full_menu_presentation
    cmp w16, #2
    b.hs full_mpr_consumer_continue
    .endif
    cbnz w16, eframing_mpr_settings_continue
    .endif
    b native_mpr_record_settings_continue

.ifdef full_eframing_mpr
.global full_eframing_mpr_settings
full_eframing_mpr_settings:
    mov w16, #1
    b check_full_mpr_record_settings
    .ifndef full_hevc_hs4k
eframing_s4k_60:
    .ifdef full_pal_rate
    cbz w24, 1f
    b native_eframing_s4k_50
1:
    .endif
    b native_eframing_s4k_60
    .endif
eframing_mpr_settings_continue:
    b native_eframing_mpr_settings_continue
.ifdef full_menu_presentation
/* The checked instantiations use W19/W27, X28+0xc4 and FP+0xc0 alike.
   Their thunks and continuation tables are emitted from MPR_CONSUMERS. */
    .ifndef full_hevc_hs4k
full_mpr_consumer_60:
    adrp x8, full_mpr_consumer_60_table
    add x8, x8, :lo12:full_mpr_consumer_60_table
    .ifdef full_pal_rate
    lsl w10, w24, #7
    .endif
    b full_mpr_consumer_branch
    .endif
full_mpr_consumer_continue:
    adrp x8, full_mpr_consumer_continue_table
    add x8, x8, :lo12:full_mpr_consumer_continue_table
    .ifdef full_pal_rate
    mov w10, #0
    .endif
full_mpr_consumer_branch:
    sub w16, w16, #2
    /* Entries are signed displacements from their own slot. The AP library
       is relocated by the loader, so unrelocated function VAs cannot be used. */
    add x8, x8, w16, uxtw #2
    ldrsw x17, [x8]
    add x8, x8, x17
    .ifdef full_pal_rate
    add x8, x8, x10
    .endif
    br x8
.endif
.endif

.global full_movie_format_rate
full_movie_format_rate:
    /* The movie format sequence has its own format and exposure fields. */
    ldr w8, [x0, #0x24]
    cmp w8, #5
    b.ne stock_movie_format_rate
    ldr w8, [x0, #0x18]
    branch_unless_movie w8, w9, stock_movie_format_rate
    .ifdef full_pal_rate
    b full_record_rate
    .else
    mov w0, #0
    ret
    .endif
stock_movie_format_rate:
    stp x29, x30, [sp, #-0x20]!
    b native_movie_format_rate_continue

.global full_vdt_file_format
full_vdt_file_format:
    /* VDT pin setup consumes the HS 4K canvas, independently of CP selection. */
    ldr w0, [x19, #0x24]
    cmp w0, #5
    b.ne 1f
    ldr w8, [x19, #0x18]
    branch_unless_movie w8, w9, 1f
    mov w0, #full_encoder_format
1:  ret

.global full_transition_movie_rate
full_transition_movie_rate:
    /* Preserve the shared getter's preceding lock and state refresh. */
    sub x8, x20, #0x1000
    ldr w9, [x8, #0xa64]
    cmp w9, #5
    b.ne stock_transition_movie_rate
    ldr w9, [x8, #0x904]
    branch_unless_movie w9, w8, stock_transition_movie_rate
    full_rate_enum w19, x8
    b native_transition_movie_rate_return
stock_transition_movie_rate:
    ldr w0, [x20, #0x558]
    b native_transition_movie_rate_continue
.endif

.global full_format_input
full_format_input:
    /* The disabled 8K slot has its own persisted AP format value. */
    ldr w8, [x0, #0x20]
    cmp w8, #5
    b.ne stock_format_input
    ldr w8, [x19, #0x230]
    branch_unless_movie w8, w9, stock_format_input
    .ifdef full_native_4k
    mov w8, #4
    str w8, [x19, #0x2b4]
    .else
    str wzr, [x19, #0x2b4]
    .endif
    .ifdef full_pal_rate
    full_rate_enum w8, x9
    .endif
    full_rate_selector w8, w8
    str w8, [x19, #0x2b8]
    b write_full_format_input

.ifdef full_record_settings
.global full_movie_format_input
full_movie_format_input:
    ldr w8, [x19, #0x24]
    cmp w8, #5
    b.ne stock_format_input
    ldr w8, [x19, #0x18]
    branch_unless_movie w8, w9, stock_format_input
    b write_full_format_input

.global full_transition_format_input
full_transition_format_input:
    /* x19 points to the transition object's +0xF000 bank. */
    ldr w8, [x19, #0xa64]
    cmp w8, #5
    b.ne stock_format_input
    ldr w8, [x19, #0x904]
    branch_unless_movie w8, w9, stock_format_input
.endif

write_full_format_input:
    .ifdef full_ap_diagnostics
    diagnostic_frame
    ldp x1, x2, [x0]
    stp x1, x2, [sp, #64]
    ldr w1, [x0, #16]
    adrp x8, native_image_base
    ldr x2, [sp, #56]
    sub x2, x2, x8
    stp w1, w2, [sp, #80]
    diagnostic_emit 0
    .endif
    /* Keep the known 5002 imaging request shape. This is the AP-to-CP
       imaging request only. The encoder uses a separate AP sequence. */
    .ifdef full_native_4k
    mov w8, #4
    str w8, [x0, #4]
    .else
    str wzr, [x0, #4]
    .endif
    mov w8, #2
    str w8, [x0, #8]
    .ifdef full_pal_rate
    full_rate_enum w8, x9
    .endif
    full_rate_selector w8, w8
    str w8, [x0, #0xc]
    mov w8, #1
    str w8, [x0, #0x10]
    str wzr, [x0, #0x14]
    mov w9, #0x4655
    movk w9, #0x4c4c, lsl #16
    str w9, [x0, #0x18]
    .ifdef full_native_4k
    str wzr, [x0, #0x1c]
    .else
    str w8, [x0, #0x1c]
    .endif
    mov w8, #5
    str w8, [x0, #0x20]
stock_format_input:
    b native_format_wrapper

.global full_format_wire
full_format_wire:
    .ifdef full_ap_diagnostics
    strb wzr, [x29, #0x4c]
    .endif
    ldr w8, [x19, #4]
    .ifdef full_native_4k
    cmp w8, #4
    b.ne movie_format_tail
    .else
    cbnz w8, movie_format_tail
    .endif
    ldr w8, [x19, #0x20]
    cmp w8, #5
    b.ne movie_format_tail
    ldr w8, [x19, #0x18]
    mov w9, #0x4655
    movk w9, #0x4c4c, lsl #16
    cmp w8, w9
    b.ne movie_format_tail
    .ifdef full_ap_diagnostics
    /* +0x4c is local stack padding past the 20-byte message. */
    mov w8, #1
    strb w8, [x29, #0x4c]
    .ifndef full_native_4k
    strb wzr, [x29, #0x4b]
    .endif
    .else
    mov w8, #full_wire_tag
    strb w8, [x29, #0x4b]
    .endif
    .ifdef full_native_4k
    mov w8, #full_wire_tag
    strb w8, [x29, #0x4b]
    .endif
movie_format_tail:
    ldrh w0, [x29, #0x3a]
    b native_movie_format_tail

.ifdef full_ap_diagnostics
.global full_diagnostic_send
full_diagnostic_send:
    ldrb w16, [x29, #0x4c]
    cbz w16, 1f
    diagnostic_frame
    ldp x2, x3, [x1]
    ldr w4, [x1, #16]
    stp x2, x3, [sp, #64]
    str w4, [sp, #80]
    diagnostic_emit 2
1:  b native_imaging_send

.global full_diagnostic_reply
full_diagnostic_reply:
    ldrb w8, [x29, #0x4c]
    cbz w8, 1f
    diagnostic_frame
    ldr w1, [x29, #0x30]
    ldr x2, [x29, #0x28]
    stp w1, w0, [sp, #64]
    str x2, [sp, #72]
    diagnostic_emit 3
1:  ldr w0, [x29, #0x30]
    b native_imaging_reply_continue

.global full_diagnostic_assert
full_diagnostic_assert:
    diagnostic_frame
    adrp x8, native_image_base
    sub x0, x0, x8
    sub x2, x2, x8
    ldr x3, [sp, #56]
    sub x3, x3, x8
    stp w1, w3, [sp, #64]
    stp w0, w2, [sp, #72]
    diagnostic_emit 4
    stp x29, x30, [sp, #-0x40]!
    b native_assert_continue

full_diagnostic_save:
    stp x0, x1, [sp]
    stp x2, x3, [sp, #16]
    stp x4, x8, [sp, #32]
    mrs x8, nzcv
    str x8, [sp, #48]
    stp xzr, xzr, [sp, #64]
    stp xzr, xzr, [sp, #80]
    ret

full_diagnostic_restore:
    add x1, sp, #64
    str x30, [sp, #-16]!
    bl full_diagnostic_write
    ldr x30, [sp], #16
    ldr x8, [sp, #48]
    msr nzcv, x8
    ldp x4, x8, [sp, #32]
    ldp x2, x3, [sp, #16]
    ldp x0, x1, [sp]
    ret

/* Fixed slots start after the 32-byte session header created by the collector.
   Use a volatile gate, an existing file, and one synchronous write per event. */
full_diagnostic_write:
    stp x0, x1, [sp, #-32]!
    mov x0, #-100
    adr x1, diagnostic_gate_path
    mov w2, #0x8000                      /* O_NOFOLLOW */
    mov w8, #56                          /* openat */
    svc #0
    tbnz x0, #63, 1f
    mov w8, #57                          /* close */
    svc #0
    mov x0, #-100
    adr x1, diagnostic_log_path
    mov w2, #0x9001                      /* O_NOFOLLOW | O_DSYNC | O_WRONLY */
    mov w8, #56
    svc #0
    tbnz x0, #63, 1f
    str x0, [sp, #16]
    ldp x3, x1, [sp]
    mov w2, #0x5041
    movk w2, #0x3254, lsl #16           /* APT2 */
    stp w2, w3, [x1, #24]
    add x3, x3, #1
    lsl x3, x3, #5
    mov w2, #32
    mov w8, #68                          /* pwrite64 */
    svc #0
    ldr x0, [sp, #16]
    mov w8, #57
    svc #0
1:  add sp, sp, #32
    ret

diagnostic_gate_path: .asciz "/dev/a7m4-full-ap.arm"
diagnostic_log_path: .asciz "/log/a7m4-full-ap.bin"
.balign 4
.endif

.ifdef full_record_settings
.ifdef full_native_4k
.global full_mpr_main_params
full_mpr_main_params:
    cmp w1, #5
    b.ne stock_mpr_main_params
    .ifdef full_menu_presentation
    branch_unless_movie_settings w0, w9, stock_mpr_main_params
    .else
    branch_unless_movie w0, w9, stock_mpr_main_params
    .endif
    /* Both callers pass a private stack argument block. */
    adrp x9, native_full_quality
    ldr w9, [x9, :lo12:native_full_quality]
    normalize_full_quality w9, w9, w10
    .ifdef full_hevc_hs4k
    str w9, [sp, #0x18]
    mov w1, #full_encoder_format
    full_rate_enum w3, x9
    .else
    str w9, [sp, #0x30]
    mov w1, #full_encoder_format
    full_rate_enum w4, x9
    .endif
stock_mpr_main_params:
    stp x29, x30, [sp, #-0x90]!
    b native_mpr_main_params_continue
.endif

.global full_record_rate
full_record_rate:
    full_rate_enum w0, x8
    ret

.global full_record_quality
full_record_quality:
    .ifdef full_hevc_hs4k
    normalize_full_quality w0, w20, w1
    .else
    normalize_full_quality w0, w20, w0
    .endif
    b native_quality_return

.ifdef full_menu_presentation
.global full_quality_legacy_conversion
full_quality_legacy_conversion:
    /* Other callers and all original exclusion IDs keep their own domain. */
    cmp w1, #0x535
    b.ne 1f
    .ifdef full_hevc_hs4k
    normalize_full_quality w2, w2, w9
    .else
    cmp w2, #31
    b.eq 2f
    cmp w2, #2
    b.ne 1f
2:  mov w2, #13
    .endif
1:  stp x29, x30, [sp, #-0x40]!
    b native_quality_conversion_continue

/* Reuse diagnostic slot 0 only while changing FULL quality. The marker
   distinguishes these milestones from the normal format-submit record.
   Preserve all argument registers, NZCV, LR and the caller's stack frame. */
.macro quality_milestone phase, selected
    diagnostic_frame
    mov w0, #\phase
    movk w0, #0x5153, lsl #16
    .ifc \selected,w0
    ldr w1, [sp]
    .else
    mov w1, \selected
    .endif
    .ifdef full_pal_rate
    bl full_quality_milestone_fields
    .else
    quality_milestone_fields
    .endif
    diagnostic_emit 0
.endm

.macro quality_milestone_fields
    stp w0, w1, [sp, #64]
    adrp x2, native_full_rate
    ldr w2, [x2, :lo12:native_full_rate]
    adrp x3, native_full_rate_current
    ldr w3, [x3, :lo12:native_full_rate_current]
    stp w2, w3, [sp, #72]
    adrp x2, native_full_quality
    ldr w2, [x2, :lo12:native_full_quality]
    str w2, [sp, #80]
    adrp x3, native_image_base
    ldr x2, [sp, #56]
    sub x2, x2, x3
    str w2, [sp, #84]
.endm

.ifdef full_pal_rate
full_quality_milestone_fields:
    quality_milestone_fields
    ret
.endif

.global full_quality_page_set
full_quality_page_set:
    quality_milestone 1, w0
    stp x29, x30, [sp, #-0x70]!
    b native_quality_page_set_continue

.global full_quality_model_save
full_quality_model_save:
    /* Already in the format-5 case of the original model API. */
    quality_milestone 2, w19
    b native_quality_model_save

.global full_quality_action_after_save
full_quality_action_after_save:
    /* Replaces a BL; return to its caller after the original save completes. */
    stp x19, x30, [sp, #-16]!
    mov w19, w1
    bl native_quality_model_api
    adrp x8, native_movie_format_value
    ldr w8, [x8, :lo12:native_movie_format_value]
    cmp w8, #5
    b.ne 1f
    quality_milestone 3, w19
1:  ldp x19, x30, [sp], #16
    ret
.endif

/* Check the two model words used by the native File Format getter and
   exposure classifier. The selected movie format persists in photo mode. */
.macro branch_unless_full_movie stock
    adrp x9, native_movie_format_value
    ldr w9, [x9, :lo12:native_movie_format_value]
    cmp w9, #5
    b.ne \stock
    adrp x9, native_exposure_mode
    ldr w9, [x9, :lo12:native_exposure_mode]
    branch_unless_movie w9, w10, \stock
.endm

.macro branch_unless_full_movie_callback stock
    .ifdef full_native_4k
    /* These four hooks replace function entries. X11 is caller-saved. */
    mov x11, x30
    bl full_movie_callback_guard
    mov x30, x11
    cbz w9, \stock
    .else
    branch_unless_full_movie \stock
    .endif
.endm

/* This guard is only for movie-setting consumers, including their still-mode
   refresh. Imaging selection and photo menu policies use their own guards. */
.macro branch_unless_full_settings stock
    .ifdef full_menu_presentation
    adrp x9, native_movie_format_value
    ldr w9, [x9, :lo12:native_movie_format_value]
    cmp w9, #5
    b.ne \stock
    adrp x9, native_exposure_mode
    ldr w9, [x9, :lo12:native_exposure_mode]
    branch_unless_movie_settings w9, w10, \stock
    .else
    branch_unless_full_movie_callback \stock
    .endif
.endm

.ifdef full_native_4k
full_movie_callback_guard:
    adrp x9, native_movie_format_value
    ldr w9, [x9, :lo12:native_movie_format_value]
    cmp w9, #5
    b.ne 1f
    adrp x9, native_exposure_mode
    ldr w9, [x9, :lo12:native_exposure_mode]
    cmp w9, #15
    b.hi 1f
    mov w10, #0x83e0
    lsr w10, w10, w9
    and w9, w10, #1
    ret
1:  mov w9, #0
    ret
.endif

.ifdef full_system_frequency
.global full_system_frequency_60p
full_system_frequency_60p:
    /* The effective format has already dispatched to case 5. */
    branch_unless_full_settings stock_system_frequency
    .ifdef full_pal_rate
    full_rate_enum w9, x10
    cbz w9, 1f
    b native_system_frequency_50p
1:
    .endif
    b native_system_frequency_60p
stock_system_frequency:
    cmp w22, #3
    b native_system_frequency_continue

.global full_frequency_format_family
full_frequency_format_family:
    /* The companion publication in the same callback uses format families. */
    cmp w0, #5
    b.ne stock_frequency_format_family
    branch_unless_full_settings stock_frequency_format_family
    mov w0, #full_encoder_format
stock_frequency_format_family:
    cmp w0, #12
    b native_frequency_format_family_continue
.endif

.ifdef full_hdmi_snapshot
.global full_hdmi_movie_snapshot
full_hdmi_movie_snapshot:
    /* The HDMI sequence uses its own snapshot for rate, quality and format. */
    ldr w8, [x19, #0x24]
    cmp w8, #5
    b.ne stock_hdmi_movie_snapshot
    ldr w8, [x19, #0x20]
    .ifdef full_menu_presentation
    branch_unless_movie_settings w8, w9, stock_hdmi_movie_snapshot
    .else
    branch_unless_movie w8, w9, stock_hdmi_movie_snapshot
    .endif
    .ifndef full_hevc_hs4k
    adrp x8, native_full_quality
    ldr w8, [x8, :lo12:native_full_quality]
    normalize_full_quality w8, w8, w9
    .endif
    mov w9, #full_encoder_format
    str w9, [x19, #0x24]
    .ifdef full_hevc_hs4k
    full_rate_enum w9, x10
    str w9, [x19, #0x30]
    .else
    .ifdef full_pal_rate
    full_rate_enum w9, x10
    str w9, [x19, #0x34]
    .else
    str wzr, [x19, #0x34]
    .endif
    str w8, [x19, #0x4c]
    .endif
stock_hdmi_movie_snapshot:
    mov x0, x20
    b native_hdmi_snapshot_continue
.endif

.ifdef full_record_setting_getter
.global full_movie_record_setting
full_movie_record_setting:
    /* Case 5 is the FULL slot for ordinary movie on this build. */
    branch_unless_full_settings stock_movie_record_setting
    adrp x8, native_full_quality
    ldr w8, [x8, :lo12:native_full_quality]
    normalize_full_quality w0, w8, w9
    b native_movie_record_setting_return
stock_movie_record_setting:
    ldr w0, [x1]
    b native_movie_record_setting_continue
.endif

.ifdef full_menu_presentation
/* The movie-format widget uses the same ordinal for the icon, resource and
   fallback text. Its six tables use row 0 for 8K and row 2 for S 4K. */
full_view_movie_format_guard:
    ldr w8, [x19, #0x208]
    cmp w8, #5
    b.ls full_movie_callback_guard
    mov w9, #0
    ret

.global full_view_movie_format_index_x1
full_view_movie_format_index_x1:
    ldrsw x1, [x19, #0x20c]
    cbnz w1, 1f
    mov x11, x30
    bl full_view_movie_format_guard
    mov x30, x11
    cbz w9, 1f
    mov w1, #2
1:  ret

.global full_view_movie_format_index_w0
full_view_movie_format_index_w0:
    ldr w0, [x19, #0x20c]
    cbnz w0, 1f
    mov x11, x30
    bl full_view_movie_format_guard
    mov x30, x11
    cbz w9, 1f
    mov w0, #2
1:  ret

/* Select the native high-rate column for this render pass. Keep the widget's
   stored index and the renderer's unavailable/other-layout entries intact. */
.global full_view_movie_rate_index
full_view_movie_rate_index:
    ldr w8, [x19, #0x20c]
    cmp w8, #8
    b.hs 1f
    ldr w9, [x19, #0x208]
    cmp w9, #19
    b.hi 1f
    mov x11, x30
    bl full_movie_callback_guard
    mov x30, x11
    cbz w9, 1f
    mov w8, #4
    .ifdef full_pal_rate
    full_rate_enum w9, x10
    sub w8, w8, w9
    .endif
1:  str w8, [x29, #0x58]
    ldr w6, [x19, #0x1d8]
    ret

/* The stock still-exposure mask is 0xFE001F. Project FULL to the
   native HS 4K format only in the format snapshots used by AP sequences. */
.macro project_still_format value, exposure_offset
    cmp \value, #5
    b.ne 1f
    .if \exposure_offset
    ldr w9, [x19, #\exposure_offset]
    .else
    adrp x9, native_exposure_mode
    ldr w9, [x9, :lo12:native_exposure_mode]
    .endif
    cmp w9, #23
    b.hi 1f
    mov w10, #0x1f
    movk w10, #0xfe, lsl #16
    lsr w10, w10, w9
    tbz w10, #0, 1f
    mov \value, #full_encoder_format
1:
.endm

.macro still_format_store name, format_offset, exposure_offset
.global full_still_\name
full_still_\name:
    project_still_format w0, \exposure_offset
    str w0, [x19, #\format_offset]
    ret
.endm

.macro still_format_load name, result, exposure_offset
.global full_still_\name
full_still_\name:
    ldr \result, [x0]
    project_still_format \result, \exposure_offset
    ret
.endm

still_format_store transition_holder, 0xa64, 0x904
still_format_store transition_current, 0xa68, 0x904
still_format_load transition_derived, w20, 0x904
still_format_store movie_holder, 0x24, 0x18
still_format_store movie_current, 0x28, 0x18
still_format_load movie_derived, w22, 0x18
/* Eframing captures its exposure field later in the constructor. */
still_format_store eframing_holder, 0x164, 0
still_format_store eframing_current, 0x168, 0
still_format_load eframing_derived, w21, 0
.endif

.global full_apsc_wire
full_apsc_wire:
    .ifdef full_eframing_mpr
    branch_unless_full_movie_callback stock_apsc_wire
    .else
    branch_unless_full_movie stock_apsc_wire
    .endif
    mov w0, #2
stock_apsc_wire:
    cmp w0, #1
    b native_apsc_wire_continue

.global full_frame_size_wire
full_frame_size_wire:
    ldr w0, [x0, #8]
    .ifdef full_eframing_mpr
    branch_unless_full_movie_callback stock_frame_size_wire
    .else
    branch_unless_full_movie stock_frame_size_wire
    .endif
    mov w0, #0
stock_frame_size_wire:
    b native_frame_size_wire_continue

.global full_super35_value
full_super35_value:
    branch_unless_full_movie_callback stock_super35_value
    mov w0, #2
    ret
stock_super35_value:
    stp x29, x30, [sp, #-0x30]!
    b native_super35_value_continue

.global full_super35_restricted
full_super35_restricted:
    branch_unless_full_movie_callback stock_super35_restricted
    mov w0, #1
    ret
stock_super35_restricted:
    stp x29, x30, [sp, #-0x30]!
    b native_super35_restricted_continue

/* The descriptor has separate direct-write and dialog action callbacks. */
.global full_super35_set
full_super35_set:
    branch_unless_full_movie_callback stock_super35_set
    ret
stock_super35_set:
    stp x29, x30, [sp, #-0x70]!
    b native_super35_set_continue

.global full_super35_action
full_super35_action:
    branch_unless_full_movie_callback stock_super35_action
    ret
stock_super35_action:
    stp x29, x30, [sp, #-0x30]!
    b native_super35_action_continue
.endif

.section .note.GNU-stack,"",%progbits
