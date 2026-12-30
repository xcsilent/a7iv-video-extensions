/*
 * ILCE-7M4 CP-Side Custom Creative Look (.clk v1) CamDev Engine.
 *
 * Receives 2,560-byte .clk recipes from AP via chunked 'CLK1' UIPC messages
 * on Task 160 (0x02AE085A / remote 0x92AE085A), stores them in a dynamically
 * allocated 3-bank ring + odd/even seqlock a7m4_clk_cp_shm_t (zero .bss / .data),
 * and injects:
 *   1. CC1 3x8 DevYc chroma phase+gain deltas (0x6A4E76 -> k60_clk_cc1_load, additive over sensor base)
 *   2. DevGma 572 B tone curve (0x3D0726 -> k60_clk_devgma_override, tail-preserving & col<6 resampled)
 *   3. DevLmx 3-illuminant x 16-sector Q10 matrix + Monochrome (0x6A3EFE -> k60_clk_devlmx_load)
 *   4. DevLut 5x9x9 YCbCr 3D-LUT via sub_223588 + PackDevLutSram (0x6A0742 -> k60_clk_devlut_update)
 *
 * Safety:
 *   - Inactive by default until AP sends OP_COMMIT (1 pointer check = ~3 cycles).
 *   - Automatically bypassed whenever cp_DesiredFormatState_G.color_mode == 0xFF
 *     (Picture Profile / S-Log3 / Log Shooting ON).
 *   - Seqlock + 3-bank ring + staged [-64,+63] clamped DevLut commit prevent cross-task tearing.
 */

#include <stdint.h>
#include "clk_abi.h"
#include "cp_diag_abi.h"
#include "cp_mem_utils.h"

typedef uint32_t u32;
typedef int32_t  s32;

extern void *k60_native_alloc(u32 size);

#define CP_DESIRED_STATE_VA       0x010FE5D0u
#define CP_DESIRED_COLOR_MODE_VA  (CP_DESIRED_STATE_VA + 0x9FCu) /* u8: 0xFF = OFF (PP/Log active) */
#define CP_DEVLUT_SLOT3_EN_VA     0x0122A57Au /* u8: !=0 enables 3D Slot 3 @ 0x014B59D2; 0 reuses for 2D mode-2 */
#define CP_DEVLUT_SLOT3_VA        0x014B59D2u /* Stock-unused 3D-LUT Slot 3 (1,215 B planar int8) */
#define CLK_SHM_PTR               ((a7m4_clk_cp_shm_t * volatile *)A7M4_CP_CLK_SHM_PTR_VA)
#define CLK_DIAG                  ((volatile u32 *)A7M4_CP_CLK_DIAG_VA)

typedef void (*fn_cc1_base_t)(int16_t *base_8, void *ctx);
typedef void (*fn_load_devlmx_t)(int16_t *out, u32 sector, const u32 *ctx, u32 a4);
typedef void (*fn_cc_stage_t)(void *a1, void *a2);

#define CP_CC1_LOAD_BASE_ORIG     ((fn_cc1_base_t)0x006A4F55u)
#define CP_LOAD_DEVLMX_ORIG       ((fn_load_devlmx_t)0x006A4C25u)
#define CP_UPDATE_DEVLUT_ORIG     ((fn_cc_stage_t)0x002231B5u)

static inline void clk_dmb_ish(void) {
    __asm__ volatile("dmb ish" ::: "memory");
}

static inline void clk_dsb_sy(void) {
    __asm__ volatile("dsb sy" ::: "memory");
}

static inline uint8_t clk_gain_q7_to_q5(u32 g_q7) {
    u32 q5 = (g_q7 + 2u) >> 2;
    return (uint8_t)(q5 > 64u ? 64u : q5);
}

static u32 clk_crc32_bytes(const uint8_t *p, u32 len, u32 crc) {
    for (u32 i = 0u; i < len; ++i) {
        crc ^= p[i];
        for (u32 b = 0u; b < 8u; ++b)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return crc;
}

static u32 clk_recipe_crc32(const a7m4_clk_recipe_v1_t *r) {
    const uint8_t *p = (const uint8_t *)r;
    u32 crc = clk_crc32_bytes(p, 0x3Cu, 0xFFFFFFFFu);
    crc = clk_crc32_bytes(p + 0x40u, A7M4_CLK_FILE_SIZE - 0x40u, crc);
    return ~crc;
}

static void clk_copy_devlut_clamped(int8_t *dst, const int8_t *src) {
    for (u32 i = 0u; i < A7M4_CLK_DEVLUT_BYTES; ++i) {
        s32 v = (s32)src[i];
        if (v < -64)
            v = -64;
        else if (v > 63)
            v = 63;
        dst[i] = (int8_t)v;
    }
}

static int clk_devgma_shift_valid(const uint8_t *sh) {
    u32 total = 0u;
    for (u32 s = 0u; s < 12u; ++s) {
        u32 span_log2 = (s == 0u) ? 5u : (s + 4u);
        if (sh[s] > span_log2 || sh[s] > 7u)
            return 0;
        total += (1u << sh[s]);
    }
    return total == 128u;
}

static u32 clk_devgma_eval_x(const u32 *y_src, const uint8_t *sh, u32 sx) {
    if (sx == 0u)
        return y_src[0];
    if (sx >= 65536u)
        return y_src[128];
    u32 idx = 0u;
    for (u32 s = 0u; s < 12u; ++s) {
        u32 span_log2 = (s == 0u) ? 5u : (s + 4u);
        u32 start = (s == 0u) ? 0u : (1u << span_log2);
        u32 span = 1u << span_log2;
        u32 cnt = 1u << sh[s];
        if (sx < start + span) {
            u32 step_log2 = span_log2 - sh[s];
            u32 off = sx - start;
            u32 k = off >> step_log2;
            u32 rem = off & ((1u << step_log2) - 1u);
            u32 y0 = y_src[idx + k];
            if (rem == 0u)
                return y0;
            u32 y1 = y_src[idx + k + 1u];
            if (y0 > 0x3FFFFu)
                y0 = 0x3FFFFu;
            if (y1 > 0x3FFFFu)
                y1 = 0x3FFFFu;
            u32 half = 1u << (step_log2 - 1u);
            if (y1 >= y0)
                return y0 + (((y1 - y0) * rem + half) >> step_log2);
            return y0 - (((y0 - y1) * rem + half) >> step_log2);
        }
        idx += cnt;
    }
    return y_src[128];
}

static void clk_devgma_resample_col05(uint8_t *dst_572, const uint8_t *src_572) {
    u32 *y_dst = (u32 *)(void *)dst_572;
    const u32 *y_src = (const u32 *)(const void *)src_572;
    const uint8_t *sh = src_572 + 516u;
    u32 out_idx = 0u;
    for (u32 s = 0u; s < 12u; ++s) {
        u32 span_log2 = (s == 0u) ? 5u : (s + 4u);
        u32 start = (s == 0u) ? 0u : (1u << span_log2);
        u32 cnt = 1u << sh[s];
        u32 step = 1u << (span_log2 - sh[s]);
        for (u32 k = 0u; k < cnt; ++k)
            y_dst[out_idx++] = clk_devgma_eval_x(y_src, sh, (start + k * step) >> 1u);
    }
    y_dst[128] = clk_devgma_eval_x(y_src, sh, 32768u);
    cp_copy(dst_572 + 516u, sh, 12u);
}

/* Each counter occupies an independent byte [0..2], leaving byte [3] (bit 31 active flag)
 * exclusively owned by Task 160 so multi-core updates never clobber one another. */
__attribute__((noinline))
static void clk_bump_hit(u32 shift) {
    volatile uint8_t *b = ((volatile uint8_t *)CLK_DIAG) + (shift >> 3);
    *b = (uint8_t)(*b + 1u);
}

__attribute__((noinline))
static const a7m4_clk_recipe_v1_t *clk_active_recipe_seq(u32 need_mask,
                                                         a7m4_clk_cp_shm_t **shm_out,
                                                         u32 *seq_out) {
    a7m4_clk_cp_shm_t *shm = __atomic_load_n(CLK_SHM_PTR, __ATOMIC_ACQUIRE);
    if (!shm || shm->magic != A7M4_CLK_CP_CTL_MAGIC)
        return (const a7m4_clk_recipe_v1_t *)0;
    /* Never override when Picture Profile / Log Shooting has disabled Creative Look (0xFF). */
    if (*(const volatile uint8_t *)CP_DESIRED_COLOR_MODE_VA == 0xFFu)
        return (const a7m4_clk_recipe_v1_t *)0;
    u32 s0 = __atomic_load_n(&shm->seq, __ATOMIC_ACQUIRE);
    if (s0 & 1u) {
        shm->cp_diag_flags |= A7M4_CLK_DIAG_SEQ_TORN;
        return (const a7m4_clk_recipe_v1_t *)0;
    }
    u32 active = __atomic_load_n(&shm->active, __ATOMIC_RELAXED);
    u32 bank = __atomic_load_n(&shm->active_bank, __ATOMIC_RELAXED);
    clk_dmb_ish();
    if (__atomic_load_n(&shm->seq, __ATOMIC_RELAXED) != s0) {
        shm->cp_diag_flags |= A7M4_CLK_DIAG_SEQ_TORN;
        return (const a7m4_clk_recipe_v1_t *)0;
    }
    if (!active || bank >= A7M4_CLK_CP_BANKS)
        return (const a7m4_clk_recipe_v1_t *)0;
    const a7m4_clk_recipe_v1_t *r = &shm->bank[bank];
    if (!(r->flags & need_mask))
        return (const a7m4_clk_recipe_v1_t *)0;
    if (shm_out)
        *shm_out = shm;
    if (seq_out)
        *seq_out = s0;
    return r;
}

/* 1. Task 160 UIPC receiver for magic 0x314B4C43 ('CLK1'). */
void k60_clk_uipc_ctl(const u32 *msg) {
    if (!msg)
        return;

    a7m4_clk_cp_shm_t *shm = *CLK_SHM_PTR;
    if (!shm) {
        shm = (a7m4_clk_cp_shm_t *)k60_native_alloc((u32)sizeof(a7m4_clk_cp_shm_t));
        if (!shm)
            return;
        cp_zero(shm, (u32)sizeof(a7m4_clk_cp_shm_t));
        shm->magic = A7M4_CLK_CP_CTL_MAGIC;
        shm->version = A7M4_CLK_VERSION;
        clk_dsb_sy();
        __atomic_store_n(CLK_SHM_PTR, shm, __ATOMIC_RELEASE);
    }

    u32 op = msg[1];
    u32 cur_bank = __atomic_load_n(&shm->active_bank, __ATOMIC_RELAXED);
    u32 staging = cur_bank + 1u;
    if (staging >= A7M4_CLK_CP_BANKS)
        staging = 0u;

    if (op == A7M4_CLK_UIPC_OP_OFF) {
        u32 s = __atomic_load_n(&shm->seq, __ATOMIC_RELAXED);
        __atomic_store_n(&shm->seq, s + 1u, __ATOMIC_RELEASE);
        clk_dsb_sy();
        __atomic_store_n(&shm->active, 0u, __ATOMIC_RELAXED);
        __atomic_store_n(&shm->active_crc32, 0u, __ATOMIC_RELAXED);
        clk_dsb_sy();
        __atomic_store_n(&shm->seq, s + 2u, __ATOMIC_RELEASE);
        clk_dsb_sy();
        ((volatile uint8_t *)CLK_DIAG)[3] &= 0x7Fu;
    } else if (op == A7M4_CLK_UIPC_OP_CHUNK) {
        u32 off = msg[2];
        u32 len = msg[3];
        if (len <= A7M4_CLK_UIPC_CHUNK_BYTES && off <= A7M4_CLK_FILE_SIZE &&
            len <= A7M4_CLK_FILE_SIZE - off) {
            cp_copy(((uint8_t *)&shm->bank[staging]) + off, &msg[4], len);
        }
    } else if (op == A7M4_CLK_UIPC_OP_COMMIT) {
        const a7m4_clk_recipe_v1_t *r = &shm->bank[staging];
        if (r->magic == A7M4_CLK_MAGIC && r->version == A7M4_CLK_VERSION &&
            r->crc32 == msg[2] && clk_recipe_crc32(r) == msg[2]) {
            if (__atomic_load_n(&shm->active, __ATOMIC_RELAXED) == 1u &&
                __atomic_load_n(&shm->active_crc32, __ATOMIC_RELAXED) == r->crc32) {
                /* Idempotent re-commit of the already-active recipe (e.g. AP mode-transition
                 * re-sync while CP stayed powered): keep active_bank/seq/Slot3 untouched. */
                ((volatile uint8_t *)CLK_DIAG)[3] |= 0x80u;
            } else {
                u32 s = __atomic_load_n(&shm->seq, __ATOMIC_RELAXED);
                __atomic_store_n(&shm->seq, s + 1u, __ATOMIC_RELEASE);
                clk_dsb_sy();
                __atomic_store_n(&shm->active_bank, staging, __ATOMIC_RELAXED);
                __atomic_store_n(&shm->active_crc32, r->crc32, __ATOMIC_RELAXED);
                __atomic_store_n(&shm->active, 1u, __ATOMIC_RELAXED);
                clk_dsb_sy();
                __atomic_store_n(&shm->seq, s + 2u, __ATOMIC_RELEASE);
                clk_dsb_sy();
                ((volatile uint8_t *)CLK_DIAG)[3] |= 0x80u;
            }
        }
    }

    u32 rx = ((CLK_DIAG[1] >> 16) + 1u) & 0xFFFFu;
    CLK_DIAG[1] = (rx << 16) | (__atomic_load_n(&shm->seq, __ATOMIC_RELAXED) & 0xFFFFu);
}

/* 2. CC1 3x8 DevYc chroma phase/gain hook at 0x6A4E76 (cp_CC_LoadCc1Chroma3Illum):
 *    loads camera sensor baseline (0x6A4F54) and adds recipe->cc1[0..2] (B, A1-B, A2-B)
 *    identically to Sony's native loader, covering all 7 callers (LiveView + Still) and
 *    preserving full 3-illuminant color-temperature interpolation. */
const void *k60_clk_cc1_load(int16_t *out_24, u32 look_idx, void *ctx) {
    a7m4_clk_cp_shm_t *shm = (a7m4_clk_cp_shm_t *)0;
    u32 seq0 = 0u;
    const a7m4_clk_recipe_v1_t *r = clk_active_recipe_seq(A7M4_CLK_FLAG_CC1, &shm, &seq0);
    if (!r || !out_24 || !ctx || (look_idx >= 0x34u && look_idx != 53u))
        return (const void *)0;
    int16_t cc_local[24];
    const uint8_t *cc_src = (const uint8_t *)r +
                            __builtin_offsetof(a7m4_clk_recipe_v1_t, cc1);
    cp_copy(cc_local, cc_src, sizeof(cc_local));
    clk_dmb_ish();
    if (__atomic_load_n(&shm->seq, __ATOMIC_RELAXED) != seq0) {
        shm->cp_diag_flags |= A7M4_CLK_DIAG_SEQ_TORN;
        return (const void *)0;
    }
    int16_t base[8];
    cp_zero(base, sizeof(base));
    CP_CC1_LOAD_BASE_ORIG(base, ctx);
    for (u32 i = 0u; i < 8u; ++i) {
        s32 b = (s32)base[i] + (s32)cc_local[i];
        out_24[i]       = (int16_t)b;
        out_24[i + 8u]  = (int16_t)(b + (s32)cc_local[i + 8u]);
        out_24[i + 16u] = (int16_t)(b + (s32)cc_local[i + 16u]);
    }
    return (const void *)cc_src;
}

/* Read current RTOS task TCB VA from 0x01508980[MPIDR & 3] (exact 0x5567D8 pattern).
 * Falls back to (0x1000 | core) if the table entry is zero (early boot / unit test). */
static __attribute__((noinline)) u32 clk_cur_tcb(void) {
    u32 cpsr, mpidr;
    __asm__ volatile(
        "mrs %0, cpsr\n"
        "cpsid i\n"
        "mrc p15, 0, %1, c0, c0, 5\n"
        : "=&r"(cpsr), "=&r"(mpidr) :: "memory");
    u32 core = mpidr & 3u;
    u32 tcb = *(const volatile u32 *)(0x01508980u + (core << 2));
    __asm__ volatile("msr cpsr_c, %0" :: "r"(cpsr) : "memory");
    return tcb ? tcb : (0x1000u | core);
}

static __attribute__((noinline)) a7m4_clk_gma_slot_t *clk_acquire_gma_slot(a7m4_clk_cp_shm_t *shm,
                                                                           u32 tcb) {
    for (u32 i = 0u; i < A7M4_CLK_GMA_SLOTS; ++i) {
        if (__atomic_load_n(&shm->gma_slots[i].owner_tcb, __ATOMIC_ACQUIRE) == tcb)
            return &shm->gma_slots[i];
    }
    for (u32 i = 0u; i < A7M4_CLK_GMA_SLOTS; ++i) {
        u32 expected = 0u;
        if (__atomic_compare_exchange_n(&shm->gma_slots[i].owner_tcb, &expected, tcb, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            return &shm->gma_slots[i];
        if (expected == tcb)
            return &shm->gma_slots[i];
    }
    return (a7m4_clk_gma_slot_t *)0;
}

static int clk_slot3_try_read_lock(a7m4_clk_cp_shm_t *shm) {
    for (u32 tries = 0u; tries < 8u; ++tries) {
        u32 cur = __atomic_load_n(&shm->slot3_rw, __ATOMIC_ACQUIRE);
        if ((cur & 0x80000000u) != 0u || (cur & 0xFFFFu) >= 0xFFFEu)
            return 0; /* Writer active: yield this frame, NEVER spin! */
        if (__atomic_compare_exchange_n(&shm->slot3_rw, &cur, cur + 1u, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            return 1;
    }
    return 0;
}

/* 3. DevGma override hook at 0x3D0726 (cp_CamDev_GetMainGammaTable):
 *    replaces 572 B ROM table ptr before native Contrast/Highlights/Shadows/Fade synthesis.
 *    Uses an 8-slot lock-free per-TCB shadow pool so concurrent LV/Still/PQD tasks never
 *    overwrite each other's DevGma shadow buffer. */
const void *k60_clk_devgma_override(const void *orig_tbl, u32 col) {
    if (!orig_tbl)
        return orig_tbl;
    a7m4_clk_cp_shm_t *shm = (a7m4_clk_cp_shm_t *)0;
    u32 seq0 = 0u;
    const a7m4_clk_recipe_v1_t *r = clk_active_recipe_seq(A7M4_CLK_FLAG_DEVGMA, &shm, &seq0);
    if (!r)
        return orig_tbl;

    const uint8_t *orig_b = (const uint8_t *)orig_tbl;
    const uint8_t *rec_gma = (const uint8_t *)r +
                             __builtin_offsetof(a7m4_clk_recipe_v1_t, devgma);
    if (!cp_equal(orig_b + 516u, rec_gma + 516u, 12u)) {
        shm->cp_diag_flags |= A7M4_CLK_DIAG_GMA_SHIFT_MM;
        return orig_tbl;
    }

    a7m4_clk_gma_slot_t *slot = clk_acquire_gma_slot(shm, clk_cur_tcb());
    if (!slot)
        return orig_tbl;

    u32 orig_va = (u32)(uintptr_t)orig_tbl;
    if (slot->cache_seq != seq0 || slot->cache_orig != orig_va || slot->cache_col != col) {
        slot->cache_seq = 0u;
        if (col < 6u) {
            if (!clk_devgma_shift_valid(rec_gma + 516u)) {
                shm->cp_diag_flags |= A7M4_CLK_DIAG_GMA_SHIFT_MM;
                return orig_tbl;
            }
            clk_devgma_resample_col05(slot->shadow, rec_gma);
            shm->cp_diag_flags |= A7M4_CLK_DIAG_GMA_COL05;
        } else {
            cp_copy(slot->shadow, rec_gma, 528u);
        }
        cp_copy(slot->shadow + 528u, orig_b + 528u, 44u);
        clk_dmb_ish();
        if (__atomic_load_n(&shm->seq, __ATOMIC_RELAXED) != seq0) {
            slot->cache_seq = 0u;
            shm->cp_diag_flags |= A7M4_CLK_DIAG_SEQ_TORN;
            return orig_tbl;
        }
        clk_dsb_sy();
        slot->cache_orig = orig_va;
        slot->cache_col = col;
        slot->cache_seq = seq0;
    }
    clk_bump_hit(16u);
    return (const void *)slot->shadow;
}

/* 4. DevLmx 3-illuminant x 16-sector + Monochrome hook at 0x6A3EFE (BL cp_CC_LoadDevLmxSectorTable):
 *    expands 6 off-diagonal Q10 coeffs per sector into 3x3 for all 3 illuminants (B/A1/A2),
 *    preserving native WB interpolation, Saturation/Color Depth sliders, and AdobeRGB conversion.
 *    When A7M4_CLK_FLAG_MONOCHROME is set, projects each RGB row with its own diagonal sum (d0/d1/d2)
 *    using row-0 Q10 weights (from devlmx when DEVLMX is also set, or BT.709 [218,732,74]/1024). */
void k60_clk_devlmx_load(int16_t *out, u32 sector, const u32 *ctx, u32 a4) {
    a7m4_clk_cp_shm_t *shm = (a7m4_clk_cp_shm_t *)0;
    u32 seq0 = 0u;
    const a7m4_clk_recipe_v1_t *r = clk_active_recipe_seq(
        A7M4_CLK_FLAG_DEVLMX | A7M4_CLK_FLAG_MONOCHROME, &shm, &seq0);
    if (r && sector < A7M4_CLK_DEVLMX_SECTORS && out && ctx) {
        const uint16_t *f4 = (const uint16_t *)(uintptr_t)ctx[1];
        if (f4) {
            s32 diag[3] = {
                (s32)f4[0x1A0u / 2u],
                (s32)f4[0x1A2u / 2u],
                (s32)f4[0x1A4u / 2u],
            };
            u32 flags = r->flags;
            int16_t tmp[27];
            for (u32 ill = 0u; ill < A7M4_CLK_DEVLMX_ILLUMS; ++ill) {
                int16_t *m = tmp + ill * 9u;
                u32 bank = (flags & A7M4_CLK_FLAG_LMX_3ILLUM) ? ill : 0u;
                const int16_t *c = (const int16_t *)(const void *)((const uint8_t *)r
                    + __builtin_offsetof(a7m4_clk_recipe_v1_t, devlmx)
                    + (bank * 96u + sector * 6u) * 2u);
                s32 c0 = c[0], c1 = c[1];
                if (flags & A7M4_CLK_FLAG_MONOCHROME) {
                    s32 wg_q10 = (flags & A7M4_CLK_FLAG_DEVLMX) ? (-c0) : 732;
                    s32 wb_q10 = (flags & A7M4_CLK_FLAG_DEVLMX) ? (-c1) : 74;
                    for (u32 row = 0u; row < 3u; ++row) {
                        s32 d = diag[row];
                        s32 wg = (d * wg_q10) >> 10;
                        s32 wb = (d * wb_q10) >> 10;
                        s32 wr = d - wg - wb;
                        m[row * 3u + 0u] = (int16_t)wr;
                        m[row * 3u + 1u] = (int16_t)wg;
                        m[row * 3u + 2u] = (int16_t)wb;
                    }
                } else {
                    s32 c2 = c[2], c3 = c[3], c4 = c[4], c5 = c[5];
                    m[0] = (int16_t)(diag[0] + c0 + c1);
                    m[1] = (int16_t)(-c0);
                    m[2] = (int16_t)(-c1);
                    m[3] = (int16_t)(-c2);
                    m[4] = (int16_t)(diag[1] + c2 + c3);
                    m[5] = (int16_t)(-c3);
                    m[6] = (int16_t)(-c4);
                    m[7] = (int16_t)(-c5);
                    m[8] = (int16_t)(diag[2] + c4 + c5);
                }
            }
            clk_dmb_ish();
            if (__atomic_load_n(&shm->seq, __ATOMIC_RELAXED) == seq0) {
                cp_copy(out, tmp, sizeof(tmp));
                if (sector == 0u)
                    clk_bump_hit(8u);
                return;
            }
            shm->cp_diag_flags |= A7M4_CLK_DIAG_SEQ_TORN;
        }
    }
    CP_LOAD_DEVLMX_ORIG(out, sector, ctx, a4);
}

/* 5. DevLut 5x9x9 hook at 0x6A0742 (BL cp_CC_UpdateDevLutState inside cp_CC_RunColorPipeline):
 *    stages clamped recipe->devlut (1,215 B) into idle RAM Slot 3 (0x014B59D2) once per commit_seq,
 *    sets v8[4] = 3 (Slot 3 ID, read by both 0x2231B4 and sub_223588), and delegates 100% of
 *    sub_223588 / 0x223978 / live_devlut.enable_0 commit to Sony's native cp_CC_UpdateDevLutState.
 *
 *    Cache coherence fixes for sub_223588's per-channel hw_gen[0..3] (a2[5] + 88 = 0x019F4988):
 *      - ch=0 (EE0, Left/Single-EE), ch=1 (EE1, Right), ch=2 (Broadcast = EE0+EE1), ch=3 (EE2).
 *      - (a) All .clk looks reuse Slot 3 + ST base, so switching .clk A -> B with identical sliders
 *            does not bump gen[v3]; zeroing hw_gen[0..3] on seq change forces SRAM reprogram.
 *      - (b) Native sub_223588 updates hw_gen[0] on Single-EE without invalidating hw_gen[2]
 *            (Broadcast), leaving EE0 (Left) and EE1 (Right) diverged after SplitEE <-> SingleEE
 *            transitions; cross-invalidating hw_gen[2] <-> hw_gen[0..1] guarantees both halves
 *            always reload cleanly with zero extra writes in steady state. */
void k60_clk_devlut_update(void *a1, void *a2) {
    a7m4_clk_cp_shm_t *shm = __atomic_load_n(CLK_SHM_PTR, __ATOMIC_ACQUIRE);
    uint8_t *v8 = (uint8_t *)0;
    uint8_t *hw_state = a2 ? *(uint8_t **)((uint8_t *)a2 + 20u) : (uint8_t *)0;
    uint8_t *hw_gen = hw_state ? (hw_state + 88u) : (uint8_t *)0;
    uint8_t orig_slot = 0u;
    int patched_slot = 0;
    int slot3_read_held = 0;
    u32 snap_gy = 128u;
    u32 snap_gc = 128u;

    if (shm && shm->magic == A7M4_CLK_CP_CTL_MAGIC && a2) {
        u32 seq0 = __atomic_load_n(&shm->seq, __ATOMIC_ACQUIRE);
        if (seq0 & 1u) {
            shm->cp_diag_flags |= A7M4_CLK_DIAG_SEQ_TORN;
        } else {
            /* On any recipe commit or OP_OFF in LiveView (*a1 + 1 == 0), invalidate Sony's
             * cached last_cc_look_idx (a2[3] + 36) so cp_CC_CalColorParamSlct sets v8[7] = 1
             * on the next frame, bypassing the slow temporal slew-rate limiter for CC1/DevLmx. */
            if (shm->lv_inval_seq != seq0 && a1) {
                const uint8_t *a1_0 = *(const uint8_t * const *)a1;
                if (a1_0 && a1_0[1] == 0u) {
                    uint8_t *cc_state = *(uint8_t **)((uint8_t *)a2 + 12u);
                    if (cc_state)
                        cc_state[36] = 0xFFu;
                    shm->lv_inval_seq = seq0;
                }
            }
            u32 active = __atomic_load_n(&shm->active, __ATOMIC_RELAXED);
            u32 bank = __atomic_load_n(&shm->active_bank, __ATOMIC_RELAXED);
            clk_dmb_ish();
            if (__atomic_load_n(&shm->seq, __ATOMIC_RELAXED) != seq0) {
                shm->cp_diag_flags |= A7M4_CLK_DIAG_SEQ_TORN;
            } else if (active && bank < A7M4_CLK_CP_BANKS &&
                       *(const volatile uint8_t *)CP_DESIRED_COLOR_MODE_VA != 0xFFu) {
                const a7m4_clk_recipe_v1_t *r = &shm->bank[bank];
                u32 r_flags = r->flags;
                snap_gy = r->gain_y;
                snap_gc = r->gain_c;
                if (r_flags & A7M4_CLK_FLAG_DEVLUT) {
                    /* Respect Sony's global Slot 3 gate (0x0122A57A): if 0, 0x014B59D2 may be
                     * reused for 2D mode-2 LUTs, so record diagnostic flag and skip overwrite. */
                    if (*(const volatile uint8_t *)CP_DEVLUT_SLOT3_EN_VA == 0u) {
                        shm->cp_diag_flags |= A7M4_CLK_DIAG_SLOT3_GATED;
                    } else {
                        int lut_ready = 1;
                        if (__atomic_load_n(&shm->cp_applied_seq, __ATOMIC_ACQUIRE) != seq0) {
                            /* Non-blocking single-frame yield write lock (bit31): NEVER spin
                             * on Core 4 (Task 68 prio 72 vs ExTask prio 11 would deadlock). */
                            u32 exp0 = 0u;
                            if (!__atomic_compare_exchange_n(&shm->slot3_rw, &exp0, 0x80000000u, 0,
                                                             __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                                lut_ready = 0;
                            } else {
                                if (__atomic_load_n(&shm->cp_applied_seq, __ATOMIC_ACQUIRE) != seq0) {
                                    const int8_t *lut_src = (const int8_t *)((const uint8_t *)r +
                                        __builtin_offsetof(a7m4_clk_recipe_v1_t, devlut));
                                    clk_copy_devlut_clamped(shm->devlut_stage, lut_src);
                                    clk_dmb_ish();
                                    if (__atomic_load_n(&shm->seq, __ATOMIC_RELAXED) == seq0 &&
                                        __atomic_load_n(&shm->active, __ATOMIC_RELAXED) != 0u) {
                                        cp_copy((void *)CP_DEVLUT_SLOT3_VA, shm->devlut_stage,
                                                A7M4_CLK_DEVLUT_BYTES);
                                        clk_dsb_sy();
                                        __atomic_store_n(&shm->cp_applied_seq, seq0, __ATOMIC_RELEASE);
                                        if (hw_gen)
                                            cp_zero(hw_gen, 4u);
                                        clk_dsb_sy();
                                    } else {
                                        shm->cp_diag_flags |= A7M4_CLK_DIAG_SEQ_TORN;
                                        lut_ready = 0;
                                    }
                                }
                                __atomic_store_n(&shm->slot3_rw, 0u, __ATOMIC_RELEASE);
                            }
                        }
                        if (lut_ready && clk_slot3_try_read_lock(shm)) {
                            slot3_read_held = 1;
                            clk_dmb_ish();
                            if (__atomic_load_n(&shm->cp_applied_seq, __ATOMIC_ACQUIRE) == seq0 &&
                                __atomic_load_n(&shm->seq, __ATOMIC_RELAXED) == seq0 &&
                                __atomic_load_n(&shm->active, __ATOMIC_RELAXED) != 0u) {
                                v8 = *(uint8_t **)((uint8_t *)a2 + 8u);
                                if (v8) {
                                    orig_slot = v8[4];
                                    /* Bit 4 (0x10) triggers Sony's native BT.709->BT.601 ConvSD path. */
                                    v8[4] = (r_flags & A7M4_CLK_FLAG_DEVLUT_SD) ? 0x13u : 0x03u;
                                    patched_slot = 1;
                                    clk_bump_hit(0u);
                                }
                            } else {
                                shm->cp_diag_flags |= A7M4_CLK_DIAG_SEQ_TORN;
                            }
                            if (!patched_slot) {
                                __atomic_fetch_sub(&shm->slot3_rw, 1u, __ATOMIC_RELEASE);
                                slot3_read_held = 0;
                            }
                        }
                    }
                }
            }
        }
    }

    uint8_t prev0 = hw_gen ? hw_gen[0] : 0u;
    uint8_t prev1 = hw_gen ? hw_gen[1] : 0u;
    uint8_t prev2 = hw_gen ? hw_gen[2] : 0u;
    CP_UPDATE_DEVLUT_ORIG(a1, a2);
    if (slot3_read_held) {
        __atomic_fetch_sub(&shm->slot3_rw, 1u, __ATOMIC_RELEASE);
    }
    if (patched_slot) {
        v8[4] = orig_slot;
        int set_gy = (snap_gy != 0u && snap_gy != 128u);
        int set_gc = (snap_gc != 0u && snap_gc != 128u);
        uint8_t gy_q5 = set_gy ? clk_gain_q7_to_q5(snap_gy) : 32u;
        uint8_t gc_q5 = set_gc ? clk_gain_q7_to_q5(snap_gc) : 32u;
        if (set_gy)
            v8[25] = gy_q5;
        if (set_gc)
            v8[26] = gc_q5;
        /* Keep Still debug snapshot at a2[1]+0x4C (copied inside 0x223402 when a1_0[1]!=0 &&
         * a1_0[3]!=0) consistent with v8[25..26] (v8+0x18 -> +1/+2 = +0x4D/+0x4E). */
        if ((set_gy || set_gc) && a1) {
            const uint8_t *a1_0 = *(const uint8_t * const *)a1;
            uint8_t *a2_1 = *(uint8_t **)((uint8_t *)a2 + 4u);
            if (a1_0 && a1_0[1] != 0u && a1_0[3] != 0u && a2_1) {
                if (set_gy)
                    a2_1[0x4Du] = gy_q5;
                if (set_gc)
                    a2_1[0x4Eu] = gc_q5;
            }
        }
    }
    if (hw_gen) {
        int ch01_changed = (hw_gen[0] != prev0) || (hw_gen[1] != prev1);
        int ch2_changed  = (hw_gen[2] != prev2);
        if (ch01_changed && !ch2_changed)
            hw_gen[2] = 0u;
        else if (ch2_changed && !ch01_changed)
            hw_gen[0] = hw_gen[1] = 0u;
        else if (ch01_changed && ch2_changed)
            hw_gen[0] = hw_gen[1] = hw_gen[2] = 0u;
    }
}
