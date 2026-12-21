.syntax unified
.arch armv7-a
.thumb
.section .text.cp_trace_bridges, "ax", %progbits

/* Preserve the original call's arguments, flags, stack and link register.
 * The replaced BL supplies the native return address for the tail call. */
.macro trace_job name, kind, target
.global \name
.type \name, %function
.thumb_func
\name:
    push.w {r0-r3, r12, lr}
    mrs r12, apsr
    push.w {r4, r12}
    mov r1, r4
    movs r2, #\kind
.if \kind == 7
    mov r3, r8
.else
    movs r3, #0
.endif
    bl k60_cp_trace_job
    pop.w {r4, r12}
    msr APSR_nzcvqg, r12
    pop.w {r0-r3, r12, lr}
    ldr.w pc, =\target
.size \name, .-\name
.endm

trace_job k60_cp_trace_selected, 6, 0x00a89c23
trace_job k60_cp_trace_final,    7, 0x00a89b93
.ltorg
