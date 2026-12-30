/*
 * Primary CP boot hook (ARM mode, MMU disabled at 0x1086D4, secondaries parked).
 * Copies .stream payload from ROM storage (file 0xF40000 = VA 0x1048000) into
 * the extended BSS reservation (VA 0x1564410..0x1568000, size 0x3BF0) before
 * native runtime zeroing runs, then maps 0x1564000 (+0x4000) and 0x1044000 (+0x2000).
 */
.syntax unified
.arch armv7-a
.arm

.section .boot_entry,"ax",%progbits
.global k60_data_boot_entry
k60_data_boot_entry:
    ldr r0,1f
    add r0,r10,r0
    blx r0
1:  .word 0xf1c120

.section .boot_helper,"ax",%progbits
.global k60_data_boot_helper
k60_data_boot_helper:
    push {r0-r12,lr}
    mrs r0,apsr
    push {r0,r1}
    /* Copy 0x3BF0 bytes from physical text+0xF20000 to BSS.phys+(0x1564410-BSS.VA). */
    ldr r0,=0xf20000
    add r0,r0,r10
    ldr r1,=0x143c410
    add r1,r1,r10
    mov r5,r1
    add r2,r1,#0x3c00
    sub r2,r2,#0x10
2:  ldr r3,[r0],#4
    str r3,[r1],#4
    cmp r1,r2
    blo 2b
    /* Clean D-cache lines before MMU enable & secondary core release. */
    mov r0,r5
3:  mcr p15,0,r0,c7,c10,1
    add r0,r0,#32
    cmp r0,r2
    blo 3b
    dsb sy
    /* Map 0x1564000 (16 KB) -> executable/read-write stream reservation. */
    ldr r0,=0x1564000
    mov r1,#0x4000
    sub r2,r5,#0x410
    mov r3,#14
    ldr r12,=0x108768
    blx r12
    /* Map 0x1044000 (8 KB) -> initialized data tail (.boot_helper + .text). */
    ldr r0,=0x1044000
    mov r1,#0x2000
    ldr r2,[r4,#0x13c]
    ldr r3,[r4,#0x144]
    sub r2,r2,r3
    add r2,r2,r0
    add r2,r2,r10
    mov r3,#14
    ldr r12,=0x108768
    blx r12
    /* Map 0x110000 (96 KB) -> independent RX extended code window (.ext_code).
     * Caller's [SP+0x10] (at [sp,#0x50] after 64 B push) holds text PA:
     * 0x128000 (DRAM) or 0xD0220000 (NOR XIP); subtracting 0x18000 yields
     * 0x110000 (DRAM) or 0xD0208000 (NOR XIP) matching file 0x8000..0x20000. */
    mov r0,#0x110000
    mov r1,#0x18000
    ldr r2,[sp,#0x50]
    sub r2,r2,#0x18000
    mov r3,#15
    ldr r12,=0x108768
    blx r12
    pop {r0,r1}
    msr apsr_nzcvqg,r0
    pop {r0-r12,lr}
    mov r0,#0
    ldr r6,[r4,#0x170]
    mov r1,#0x400
    add lr,lr,#4
    bx lr
.ltorg
.section .note.GNU-stack,"",%progbits
