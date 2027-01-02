/*
 * Pure Electronic Shutter (Silent Mode) high-speed shutter unlock hook (Phase 2: 14-bit / 12-bit dynamic split).
 *   - 14-bit still (0xA000/0xA030: Single, Bracket, Lossless/Uncompressed RAW):
 *       * 1/3 EV step (state12+0x350 != 2): 1/12800 s (0x1DAA, N=2, -0.180 EV positive microgain)
 *       * 1/2 EV step (state12+0x350 == 2): 1/12000 s (0x1D80, exact 1/2 EV grid)
 *   - 12-bit still (0xA100/0xA130: Cont Lo/Mid/Hi/Hi+/Self-Timer Cont/Cont Bracket + Compressed RAW/JPEG/HEIF):
 *       * 1/3 EV step (state12+0x350 != 2): 1/25600 s (0x1EAA, N=2, -0.187 EV positive microgain)
 *       * 1/2 EV step (state12+0x350 == 2): 1/16000 s (0x1E00, N=4, -0.025 EV positive microgain;
 *                                                      avoids 1/24000 N=3 +0.200 EV negative attenuation)
 *
 * Hook site: 0x2CC412 inside cp_Ec_ComputeFpsShutterRange (0x2CBC50),
 * replacing 4-byte `LDRH.W R4, [R4, #0xB8]` (b4f8b840).
 *
 * Entry invariants verified in official 6.02 CPAPP-B.BIN:
 *   - R4  = 0x0148A4CE (NVRAM Backup ID 0x02A6000C shutter capability shadow)
 *   - R11 = state12 (0x01A0FB70)
 *   - LR  = 0x2CC417 (returns to `CMP R4, #0; IT EQ; MOVEQ.W R4, #0x1C00`)
 *   - APSR is immediately overwritten at 0x2CC416 (`CMP R4, #0`).
 *
 * Safety & isolation contract:
 *   - Always executes stock `LDRH.W R4, [R4, #0xB8]` first (0x0148A586 = 0x1D00).
 *   - Elevates R4 ONLY when ALL hold:
 *       1) R4 != 0                       (valid NVRAM baseline; preserves 0 -> 0x1C00 fallback)
 *       2) u32[R11 + 0x4A8] == 1         (SilentShutterMode ON; Mech=0 & EFCS=0 stay 1/8000)
 *       3) (u32[R11 + 0x314] - 1) >= 3   (Still shooting only; Movie/S&Q {1,2,3} untouched)
 *       4) R4 < target_tv                (unsigned LO; never lowers an already higher cap)
 *   - 12-bit tier matches stock sub_A2A91E / sub_46ED4C bit-for-bit on cp_FormatSnapshot_B
 *     (0x011CF970 fmt_mask, 0x011CF974 raw_type, 0x011CF9B4 cap_mode) and u32[0x0143C738]
 *     capability bits (bit0=FF 0xA100, bit1=APS-C 0xA130), failing safe to 14-bit otherwise.
 *   - Preserves all registers except R4 (output) and APSR.
 *   - Zero NVRAM writes, zero SHR_min changes, zero Flash X-Sync changes.
 */
.syntax unified
.arch armv7-a
.thumb

.section .text.eshutter_bridges,"ax",%progbits

.global k60_eshutter_max_tv_bridge
.type k60_eshutter_max_tv_bridge,%function
.thumb_func
k60_eshutter_max_tv_bridge:
    ldrh.w r4, [r4, #0xb8]
    cmp r4, #0
    beq 1f
    push {r0, r1, r2}
    ldr.w r0, [r11, #0x4a8]
    cmp r0, #1
    bne 2f
    ldr.w r0, [r11, #0x314]
    subs r0, r0, #1
    cmp r0, #3
    blo 2f

    /* Check IMX710 12-bit hw capability bit (0x0143C738: bit0=FF 0xA100, bit1=APS-C 0xA130). */
    movw r0, #0xc738
    movt r0, #0x0143
    ldr r0, [r0]
    ldr.w r1, [r11, #0x274]
    movs r2, #1
    cmp r1, #1
    it eq
    moveq r2, #2
    tst r0, r2
    beq 3f

    /* Check cp_FormatSnapshot_B (+0xB8 fmt_mask, +0xBC raw_type, +0xFC cap_mode). */
    movw r2, #0xf970
    movt r2, #0x011c
    ldr r0, [r2, #0x00]
    ldr r1, [r2, #0x04]
    cmp r0, #1
    beq 4f
    cmp r0, #4
    beq 4f
    tst r0, #2
    beq 3f
    cmp r1, #0
    bne 3f
4:
    ldr r1, [r2, #0x44]
    subs r1, r1, #1
    cmp r1, #0x1a
    bhi 3f
    movw r0, #0x0093
    movt r0, #0x0784
    lsr.w r0, r0, r1
    tst r0, #1
    beq 3f

    /* 12-bit still tier: 1/3 EV -> 1/25600 (0x1EAA), 1/2 EV -> 1/16000 (0x1E00). */
    ldr.w r0, [r11, #0x350]
    cmp r0, #2
    ite eq
    movweq r0, #0x1e00
    movwne r0, #0x1eaa
    b 5f

3:
    /* 14-bit still tier: 1/3 EV -> 1/12800 (0x1DAA), 1/2 EV -> 1/12000 (0x1D80). */
    ldr.w r0, [r11, #0x350]
    cmp r0, #2
    ite eq
    movweq r0, #0x1d80
    movwne r0, #0x1daa

5:
    cmp r4, r0
    it lo
    movlo r4, r0
2:
    pop {r0, r1, r2}
1:
    bx lr
.size k60_eshutter_max_tv_bridge,.-k60_eshutter_max_tv_bridge

.section .note.GNU-stack,"",%progbits
