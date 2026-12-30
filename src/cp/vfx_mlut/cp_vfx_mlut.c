/*
 * Native VFX MLUT (17x17x17 3D-LUT + Built-in Look + EI Gain) engine for ILCE-7M4.
 * Ported from A7C II (ILCE-7CM2 2.01) onto A7M4 6.02 ROM infrastructure.
 *
 * Freestanding Thumb-2 C: no .data, no .bss, no libgcc division helpers.
 * Runs in .stream (0x1564410+) via bridges in .text (0x10441e0+).
 */
#include <stdint.h>
#include "lut_uipc_abi.h"
#include "cp_diag_abi.h"

typedef uint32_t u32;
typedef uint64_t u64;
typedef int32_t  s32;

/* Verified A7M4 6.02 CP ROM functions (Thumb bit set where Thumb; ARM clear where ARM). */
typedef s32  (*fn_act_tsk_t)(s32 tskid);                          /* ARM   0x5567D8 */
typedef s32  (*fn_clr_int_t)(s32 intno);                          /* ARM   0x576EFC */
typedef s32  (*fn_ena_int_t)(u32 intno);                          /* ARM   0x54C984 */
typedef s32  (*fn_dmac_open_t)(u32 ch);                           /* Thumb 0xAD71FD */
typedef s32  (*fn_vfx_handle_ch_t)(s32 type, u32 handle, u32 *ch);/* Thumb 0x4B56A1 */
typedef u32  (*fn_mlut_apply_desc_t)(u32 ch, const u32 *desc);    /* Thumb 0xA64A3B */
typedef s32  (*fn_uipc_alloc_t)(u32 qid, void **msg, u32 sz, u32 flg); /* Thumb 0x4CC3AD */
typedef void (*fn_uipc_set_src_t)(void *msg, u32 qid);            /* Thumb 0xACC4D3 (str r1, [r0, #-0xC]) */
typedef s32  (*fn_uipc_send_t)(u32 qid, void *msg);               /* Thumb 0x4CBCE1 (osal_snd_msg, async!) */
typedef s32  (*fn_uipc_free_t)(u32 qid, void *msg);               /* Thumb 0x4CC4A9 */
typedef s32  (*fn_mtx_t)(s32 mtxid);                              /* ARM   0x549F50 / 0x549908 */
typedef u32  (*fn_get_lookname_t)(u32 a1, u32 a2, u32 a3, u32 a4, u32 a5); /* Thumb 0x458D69 */
typedef s32  (*fn_mlut_exec_cmd_t)(const u32 *msg);               /* Thumb 0xA64B05 (sub_A64B04) */

#define CP_ACT_TSK         ((fn_act_tsk_t)0x005567D8u)
#define CP_CLR_INT         ((fn_clr_int_t)0x00576EFCu)
#define CP_ENA_INT         ((fn_ena_int_t)0x0054C984u)
#define CP_DMAC_OPEN       ((fn_dmac_open_t)0x00AD71FDu)
#define CP_VFX_HANDLE_CH   ((fn_vfx_handle_ch_t)0x004B56A1u)
#define CP_MLUT_APPLY_DESC ((fn_mlut_apply_desc_t)0x00A64A3Bu)
#define CP_UIPC_ALLOC      ((fn_uipc_alloc_t)0x004CC3ADu)
#define CP_UIPC_SET_SRC    ((fn_uipc_set_src_t)0x00ACC4D3u)
#define CP_UIPC_SEND       ((fn_uipc_send_t)0x004CBCE1u)
#define CP_UIPC_FREE       ((fn_uipc_free_t)0x004CC4A9u)
#define CP_LOCK_MTX        ((fn_mtx_t)0x00549F50u)
#define CP_UNLOCK_MTX      ((fn_mtx_t)0x00549908u)
#define CP_GET_LOOKNAME    ((fn_get_lookname_t)0x00458D69u)

#define MLUT_TASK_ID       160
#define MLUT_DMAC_CH       5u
#define MLUT_DMAC_IRQ      0x17Fu
#define MLUT_UIPC_QID      A7M4_MLUT_CP_LOCAL_QID
#define MLUT_USER_BYTES    A7M4_MLUT_USER_BYTES
#define MLUT_USER_WORDS    A7M4_MLUT_USER_WORDS
#define MLUT_CONFIG_WORDS  A7M4_MLUT_CONFIG_WORDS
#define MLUT_CONFIG_ENABLE A7M4_MLUT_CONFIG_ENABLE
#define MLUT_DMA_CHAIN     0x01FFCC44u /* Task 160 workspace used by sub_A64BA0 / A64C66 */
#define CP_DESIRED_STATE_G 0x010FE5D0u  /* cp_DesiredFormatState_G (copied to Snapshot_B every VSYNC) */
#define CP_DESIRED_MTX_ID  30
#define MLUT_FW_STATE      ((volatile u32 *)0x01451B0Cu)
#define MLUT_FW_LOOK       ((volatile u32 *)0x01451B10u)
#define MLUT_FW_TAG        ((volatile u32 *)0x01451B20u)
#define MLUT_DMA_PENDING   ((volatile uint8_t *)0x014F727Eu)
/* 7 owned zero-initialized CP RAM words at tail of .stream (0x1567FD0..0x1567FEB):
 * [0]=pre_cnt [1]=load_cnt [2]=alloc_rc [3]=send_rc [4]=load_info [5]=uipc_ctl [6]=frame_cnt */
typedef struct {
    u32 active;   /* 0 = inactive (unity 1.0x), 1 = Cine EI / Cine EI Quick active */
    u32 ei;       /* target Exposure Index (160..51200) */
    u32 base_iso; /* 800 or 3200 */
    u32 seq;      /* monotonic op=4 update counter */
} cp_ei_state_t;

#define MLUT_DIAG          ((volatile u32 *)A7M4_CP_MLUT_DIAG_VA)
#define MLUT_VEF_MASK      ((volatile u32 *)A7M4_CP_MLUT_VEF_MASK_VA)
#define MLUT_WH_CACHE      ((volatile u32 *)A7M4_CP_MLUT_WH_CACHE_VA)
#define MLUT_EI_STATE      ((volatile cp_ei_state_t *)A7M4_CP_MLUT_EI_STATE_VA)
#define MLUT_VEF_CB        0x0064A3F7u /* VEF playback MLUT callback sub_64A3F6 (Thumb) */

#define VFX_BASE_TBL       ((const u32 *)0x00D54FECu)
#define VFX_SH1100_TBL     ((volatile u32 *)0x01464600u)
#define VFX_HANDLE_TBL     ((const volatile u32 *)0x01464640u) /* 4 x {handle, state}; state cleared first in ddl_VfxClose */
#define VFX_CLK_EN_REG     ((const volatile u32 *)0xF5410828u) /* bit(8+ch) cleared in sub_49F588 before sub_491F40 clock gate */
#define VFX_SH_DUMMY       ((volatile u32 *)0x014645ECu)
#define MLUT_DUMMY_RB      ((volatile u32 *)0x0145C5C8u)
#define MLUT_DBG_OVERRIDE  ((volatile uint8_t *)0x0143C9F5u)
#define MLUT_ON_DESC_TBL   0x0145EDC8u /* 19 entries * 0x90 bytes, populated by sub_A62CBE */

/* A7M4 DDR translation table (0x00B9B5B0): 4 x {u64 cp_base, u64 cp_alias, u64 ap_base, u64 size} */
struct ddr_map_entry {
    u64 cp_base;
    u64 cp_alias;
    u64 ap_base;
    u64 size;
};
#define CP_DDR_MAP_TBL     ((const struct ddr_map_entry *)0x00B9B5B0u)

static inline void dsb_sy(void) {
    __asm__ volatile ("dsb sy" ::: "memory");
}

static inline volatile u32 *mlut_reg(u32 ch, u32 off) {
    return (volatile u32 *)(0xF4009000u + (ch << 20) + off);
}

static __attribute__((noinline)) void mlut_wr(u32 ch, u32 off, u32 val) {
    volatile u32 *p = mlut_reg(ch, off);
    *p = val;
    *MLUT_DUMMY_RB = *p;
    dsb_sy();
}
static __attribute__((noinline)) void mlut_or(u32 ch, u32 off, u32 mask) {
    mlut_wr(ch, off, *mlut_reg(ch, off) | mask);
}

static const uint8_t mlut_clk_offs[4] = { 0x04u, 0x0Cu, 0x08u, 0x00u };
static const uint8_t mlut_ch_mask[7]  = { 1u, 2u, 4u, 8u, 15u, 3u, 12u };

static __attribute__((noinline)) void mlut_clkrst_seq(u32 ch, u32 n, u32 bit16) {
    for (u32 i = 0u; i < n; ++i) {
        u32 off = mlut_clk_offs[i];
        mlut_or(ch, off, 1u);
        if (bit16)
            mlut_or(ch, off, 0x10000u);
    }
}

static void mlut_clkrst_init(u32 ch)  { mlut_clkrst_seq(ch, 4u, 1u); }
static void mlut_clkrst_start(u32 ch) { mlut_clkrst_seq(ch, 4u, 0u); }
static void mlut_clkrst_stop(u32 ch)  { mlut_clkrst_seq(ch, 2u, 0u); }

/* Atomic IRQ- & multi-task-safe RMW on *MLUT_VEF_MASK:
 *   bits [3:0]   = VEF playback active ownership (ch 0..3)
 *   bits [19:16] = VEF playback DMA-in-progress guard (ch 0..3) */
static __attribute__((noinline)) void mlut_vef_mask_upd(u32 set_bits, u32 clr_bits) {
    u32 oldv, newv, st;
    __asm__ volatile (
        "1: ldrex %0, [%3]\n"
        "   bic   %1, %0, %5\n"
        "   orr   %1, %1, %4\n"
        "   strex %2, %1, [%3]\n"
        "   cmp   %2, #0\n"
        "   bne   1b\n"
        "   dsb   sy\n"
        : "=&r"(oldv), "=&r"(newv), "=&r"(st)
        : "r"(MLUT_VEF_MASK), "r"(set_bits), "r"(clr_bits)
        : "cc", "memory"
    );
}

static void mlut_vef_done_cb(s32 rc) {
    /* Clear VEF DMA-busy bits; on DMA error also drop VEF active bits so frames stay bypassed. */
    mlut_vef_mask_upd(0u, rc ? 0x000F000Fu : 0x000F0000u);
    ((void (*)(s32))MLUT_VEF_CB)(rc);
}

static __attribute__((noinline)) void vfx_set_sh1100_bit(u32 ch, u32 bit, u32 val) {
    if (ch >= 7u)
        return;
    u32 mask = 1u << bit;
    u32 cm = mlut_ch_mask[ch];
    for (u32 i = 0u; i < 4u; ++i) {
        if ((cm & (1u << i)) == 0u)
            continue;
        /* Short IRQ-masked RMW critical section narrows race window with native sub_A92B12/A93AEA. */
        u32 cpsr;
        __asm__ volatile("mrs %0, cpsr\ncpsid i" : "=r"(cpsr) :: "memory");
        u32 cur = VFX_SH1100_TBL[i];
        u32 next = val ? (cur | mask) : (cur & ~mask);
        volatile u32 *reg = (volatile u32 *)(VFX_BASE_TBL[i] + 0x1100u);
        *reg = next;
        VFX_SH1100_TBL[i] = next;
        MLUT_WH_CACHE[i] = 0u;
        *VFX_SH_DUMMY = *reg;
        dsb_sy();
        __asm__ volatile("msr cpsr_c, %0" :: "r"(cpsr) : "memory");
    }
    /* NOTE: VFX_SH1100_TBL at 0x01464600 has ONLY 4 entries (ch 0..3);
     * 0x01464610..0x0146461C is VFX_SH1120_TBL[0..3] (sub_A93E6C)! Never write ch >= 4. */
}

static __attribute__((noinline)) u32 vfx_check_ch(u32 ch, u32 chk_bypass) {
    if (ch >= 7u)
        return chk_bypass;
    u32 cm = mlut_ch_mask[ch];
    for (u32 i = 0u; i < 4u; ++i) {
        if ((cm & (1u << i)) == 0u)
            continue;
        if (chk_bypass) {
            u32 mux = *(volatile u32 *)(VFX_BASE_TBL[i] + 0x10FCu);
            if (!(mux & 3u) || (mux & 0x1110u) != 0x1110u)
                return 0u;
        } else if (((VFX_SH1100_TBL[i] >> 21) & 1u) == 0u) {
            return 0u;
        }
    }
    return 1u;
}
static inline u32 vfx_all_bit21_set(u32 ch) { return vfx_check_ch(ch, 0u); }
static inline u32 vfx_all_10fc_bypassed(u32 ch) { return vfx_check_ch(ch, 1u); }

static __attribute__((noinline)) s32 mlut_load_begin(u32 ch, u32 lookname, u32 *cb_io, u32 *vef_out) {
    if (ch >= 7u || lookname == 0u || lookname >= 30u)
        return 1;
    if (!vfx_all_bit21_set(ch))
        return 8;
    MLUT_DIAG[1] = MLUT_DIAG[1] + 1u;
    u32 m = mlut_ch_mask[ch];
    u32 bits = m | (m << 16);
    if (*cb_io == MLUT_VEF_CB) {
        mlut_vef_mask_upd(bits, 0u);
        *MLUT_FW_STATE = 0u;
        *cb_io = (u32)(uintptr_t)mlut_vef_done_cb;
        *vef_out = bits;
    } else {
        *vef_out = 0u;
    }
    return 0;
}

static __attribute__((noinline)) s32 mlut_load_finish(u32 ch, u32 vef_bits, s32 ok) {
    u32 clr = vef_bits;
    if (ok) {
        vfx_set_sh1100_bit(ch, 28u, 1u);
        u32 m = mlut_ch_mask[ch];
        clr = vef_bits ? 0u : (m | (m << 16));
    }
    if (clr)
        mlut_vef_mask_upd(0u, clr);
    return ok ? 0 : 1;
}

static __attribute__((noinline)) u32 resolve_handle(const u32 *handle_ptr) {
    u32 ch = 8u;
    if (!handle_ptr)
        return 8u;
    u32 handle = *handle_ptr;
    if (CP_VFX_HANDLE_CH(0, handle, &ch) != 0 && CP_VFX_HANDLE_CH(1, handle, &ch) != 0)
        return 8u;
    return ch;
}

static __attribute__((noinline)) s32 mlut_uipc_post(u32 w0, u32 w1, u32 w2, u32 w3, u32 w5, u32 w6) {
    void *buf = 0;
    /* Exact A7C II 0xB83282 sequence: alloc(qid, &buf, 0x38, 0) -> set_msg_src(buf, qid) -> snd_msg(qid, buf) */
    s32 rc = CP_UIPC_ALLOC(MLUT_UIPC_QID, &buf, 0x38u, 0u);
    MLUT_DIAG[2] = (u32)rc;
    if (rc != 0 || !buf)
        return 1;
    CP_UIPC_SET_SRC(buf, MLUT_UIPC_QID);
    volatile u32 *dst = (volatile u32 *)buf;
    dst[0] = w0;
    dst[1] = w1;
    dst[2] = w2;
    dst[3] = w3;
    dst[4] = MLUT_UIPC_QID;
    dst[5] = w5;
    dst[6] = w6;
    u32 l3d_on = (w0 >= 2u) ? 1u : 0u;
    for (u32 i = 7u; i < 13u; ++i)
        dst[i] = l3d_on;
    dst[13] = 0u;
    rc = CP_UIPC_SEND(MLUT_UIPC_QID, buf);
    MLUT_DIAG[3] = (u32)rc;
    if (rc != 0) {
        CP_UIPC_FREE(MLUT_UIPC_QID, buf);
        return 1;
    }
    return 0;
}

static __attribute__((noinline)) u32 ap_phys_to_cp(u64 ap_phys, u32 span) {
    for (u32 i = 0; i < 4u; ++i) {
        u64 ab = CP_DDR_MAP_TBL[i].ap_base;
        u64 sz = CP_DDR_MAP_TBL[i].size;
        if (ap_phys >= ab) {
            u64 off = ap_phys - ab;
            if (off < sz && (u32)sz >= span && (u32)off <= (u32)sz - span) {
                u32 base = (u32)CP_DDR_MAP_TBL[i].cp_base;
                u32 o32 = (u32)off;
                if (o32 <= UINT32_MAX - base && base + o32 <= UINT32_MAX - span)
                    return base + o32;
            }
        }
    }
    /* Fallback: if caller already passed a 32-bit CP DRAM address */
    if ((u32)(ap_phys >> 32) == 0u) {
        u32 a32 = (u32)ap_phys;
        if (a32 >= 0x80000000u && a32 <= 0xFE000000u - span)
            return a32;
    }
    return 0u;
}

static u32 udiv32(u32 num, u32 den) {
    u32 q = 0u, rem = 0u;
    if (den == 0u)
        return 0u;
    for (s32 i = 31; i >= 0; --i) {
        rem = (rem << 1) | ((num >> i) & 1u);
        if (rem >= den) {
            rem -= den;
            q |= (1u << i);
        }
    }
    return q;
}

/* 1. Boot init: called right after sub_AD71A6 in sub_1509E4. */
void k60_mlut_boot_init(void) {
    /* A7M4 6.02 factory .data initializes 0x0143C9F5 to 0xFF (disabling sub_458D68 CP_GET_LOOKNAME);
     * clear to 0 at boot so native Log Shooting / PPLUT1..4 LUTs work automatically. */
    *MLUT_DBG_OVERRIDE = 0u;
    (void)CP_ACT_TSK(MLUT_TASK_ID);
    (void)CP_CLR_INT((s32)MLUT_DMAC_IRQ);
    (void)CP_ENA_INT(MLUT_DMAC_IRQ);
    (void)CP_DMAC_OPEN(MLUT_DMAC_CH);
}

static s32 mlut_pre_ch(u32 ch) {
    if (ch >= 7u)
        return 1;
    MLUT_DIAG[0] = MLUT_DIAG[0] + 1u;
    if (!vfx_all_bit21_set(ch)) {
        vfx_set_sh1100_bit(ch, 21u, 1u);
        mlut_clkrst_init(ch);
    } else if (vfx_all_10fc_bypassed(ch)) {
        /* Matches A7C2 a7c2_ddl_VfxSetMlutPre (0xBB2BCA): sub_BB2E22(ch)==0 means ALL bypassed.
         * Only reset MLUT DATA path when already bypassed; resetting while active corrupts the live frame! */
        mlut_or(ch, 0x08u, 1u);
        mlut_clkrst_start(ch);
    }
    vfx_set_sh1100_bit(ch, 28u, 0u);
    /* Disable MLUT sub-blocks 3,4,5,11,12,13 before new Look/LUT DMA (matches A7C2 0xBB2D74..0xBB2DA4) */
    static const u32 zeros[4] = { 0u, 0u, 0u, 0u };
    for (u32 idx = 0u; idx < 19u; ++idx) {
        const u32 *slot = (const u32 *)(MLUT_ON_DESC_TBL + idx * 0x90u);
        u32 id = slot[0];
        if (((id - 3u) < 3u || (id - 11u) < 3u) && slot[3] <= 4u) {
            u32 desc[3] = { slot[1], (u32)(uintptr_t)zeros, slot[3] };
            CP_MLUT_APPLY_DESC(ch, desc);
        }
    }
    return 0;
}

/* 2. ddl_VfxSetMlutPre (0xA94A0C) */
s32 k60_mlut_pre(u32 *handle_ptr) {
    return mlut_pre_ch(resolve_handle(handle_ptr));
}

static s32 mlut_lookname_ch(u32 ch, u32 lookname, u32 cb) {
    u32 vef_bits = 0u;
    s32 gate = mlut_load_begin(ch, lookname, &cb, &vef_bits);
    if (gate != 0)
        return gate;
    return mlut_load_finish(ch, vef_bits, mlut_uipc_post(0u, lookname, ch, cb, 0u, 0u) == 0);
}

/* 3. ddl_VfxSetMlutLookname (0xA94A32) */
s32 k60_mlut_lookname(u32 lookname, u32 cb, u32 *handle_ptr) {
    u32 ch = resolve_handle(handle_ptr);
    if (ch >= 7u)
        return 1;
    s32 rc = mlut_lookname_ch(ch, lookname, cb);
    MLUT_DIAG[4] = (lookname << 16) | ((u32)rc & 0xFFu);
    return rc;
}

static s32 mlut_ei_gain_ch(u32 ch, u32 ei, u32 base_iso) {
    if (ch >= 7u || ei == 0u || base_iso == 0u)
        return 1;
    if (!vfx_all_bit21_set(ch))
        return 8;
    /* Fixed-point gain calculation matching A7C2 0xB7D08E without 16-bit wraparound at ISO 102400
     * ((102400 << 9) / 800 = 0x10000 -> shift=4, g=0x1000 instead of truncated 0), with
     * nearest-integer rounding (+ base_iso/2) to avoid ~0.006 EV truncation bias on 1/3-stop EIs. */
    if (ei > 0x400000u)
        ei = 0x400000u;
    if (base_iso > 0x100000u)
        base_iso = 0x100000u;
    u32 g = udiv32((ei << 9) + (base_iso >> 1), base_iso);
    u32 shift = 0u;
    while (g >= 0x2000u && shift < 12u) {
        g >>= 1;
        ++shift;
    }
    if (g >= 0x2000u)
        g = 0x1FFFu;
    u32 s = (shift + 3u) & 0xFu;
    u32 s_pack = s | (s << 8) | (s << 16);
    u32 g13 = g & 0x1FFFu;

    u32 cpsr;
    __asm__ volatile("mrs %0, cpsr\ncpsid i" : "=r"(cpsr) :: "memory");
    for (u32 off = 0x300u; off <= 0x324u; off += 4u)
        mlut_wr(ch, off, off == 0x31Cu ? 0x7FFFu : 0u); /* +0x31C=0x7FFF per MLUT_EIGAIN_REG_THRU (0xFD849C) */
    mlut_wr(ch, 0x304u, s_pack);
    mlut_wr(ch, 0x314u, g13 | (g13 << 16));
    mlut_wr(ch, 0x318u, g13);
    mlut_wr(ch, 0x300u, 1u);
    __asm__ volatile("msr cpsr_c, %0" :: "r"(cpsr) : "memory");
    return 0;
}

static __attribute__((noinline)) void mlut_ei_state_read(u32 *out_active, u32 *out_ei, u32 *out_base) {
    u32 cpsr;
    __asm__ volatile("mrs %0, cpsr\ncpsid i" : "=r"(cpsr) :: "memory");
    const volatile cp_ei_state_t *st = MLUT_EI_STATE;
    *out_active = st->active;
    *out_ei     = st->ei;
    *out_base   = st->base_iso;
    __asm__ volatile("msr cpsr_c, %0" :: "r"(cpsr) : "memory");
}

static __attribute__((noinline)) void mlut_ei_state_write(u32 active, u32 ei, u32 base_iso) {
    u32 cpsr;
    __asm__ volatile("mrs %0, cpsr\ncpsid i" : "=r"(cpsr) :: "memory");
    volatile cp_ei_state_t *st = MLUT_EI_STATE;
    st->active   = active;
    st->ei       = ei;
    st->base_iso = base_iso;
    st->seq      = st->seq + 1u;
    dsb_sy();
    __asm__ volatile("msr cpsr_c, %0" :: "r"(cpsr) : "memory");
}

static u32 mlut_is_bake_out0(void) {
    const volatile u32 *g = (const volatile u32 *)CP_DESIRED_STATE_G;
    return (g[0xB98u / 4u] == 0u || (g[0x60u / 4u] & 1u) != 0u) ? 1u : 0u;
}

static __attribute__((noinline)) void mlut_apply_ei_to_active_chs(u32 ei, u32 base_iso) {
    u32 vef = *MLUT_VEF_MASK;
    u32 clk = *VFX_CLK_EN_REG;
    for (u32 ch = 0u; ch < 4u; ++ch) {
        if ((vef & ((1u << ch) | (1u << (ch + 16u)))) != 0u)
            continue; /* Never alter VEF playback channel */
        if (VFX_HANDLE_TBL[ch * 2u + 1u] == 0u)
            continue; /* Closed or closing in ddl_VfxClose (sub_4B57F0 clears state first) */
        if ((clk & (1u << (8u + ch))) == 0u)
            continue; /* Clock/reset deasserted in sub_49F588 prior to sub_491F40 clock gate */
        if ((VFX_SH1100_TBL[ch] & 0x00200000u) == 0u)
            continue; /* Unclocked MLUT channel */
        (void)mlut_ei_gain_ch(ch, ei, base_iso);
    }
}

static __attribute__((noinline)) void mlut_reapply_ei_for_cmd(u32 ch, u32 cb) {
    if (ch >= 7u)
        return;
    u32 is_vef = (cb == (u32)(uintptr_t)mlut_vef_done_cb ||
                  cb == MLUT_VEF_CB ||
                  (*MLUT_VEF_MASK & mlut_ch_mask[ch]) != 0u);
    if (is_vef) {
        (void)mlut_ei_gain_ch(ch, 800u, 800u);
        return;
    }
    u32 active = 0u, ei = 800u, base = 800u;
    mlut_ei_state_read(&active, &ei, &base);
    if (!active || mlut_is_bake_out0()) {
        ei = 800u;
        base = 800u;
    }
    (void)mlut_ei_gain_ch(ch, ei, base);
}

/* Task 160 wrapper around original sub_A64B04(msg): reapplies Cine EI gain on shooting
 * Look/Enable commands (cmd 0/2) and forces unity 1.0x on VEF playback BEFORE cb(0) fires. */
s32 k60_mlut_exec_cmd_hook(u32 *msg) {
    if (msg && (msg[0] == 0u || msg[0] == 2u))
        mlut_reapply_ei_for_cmd(msg[2], msg[3]);
    return ((fn_mlut_exec_cmd_t)0x00A64B05u)(msg);
}

/* 4. ddl_VfxSetMlutEiGain (0xA94A58) */
s32 k60_mlut_ei_gain(u32 ei, u32 base_iso, u32 *handle_ptr) {
    u32 ch = resolve_handle(handle_ptr);
    if (ch >= 7u)
        return 1;
    if ((*MLUT_VEF_MASK & mlut_ch_mask[ch]) != 0u)
        return mlut_ei_gain_ch(ch, 800u, 800u);
    u32 active = 0u, st_ei = 800u, st_base = 800u;
    mlut_ei_state_read(&active, &st_ei, &st_base);
    if (active && !mlut_is_bake_out0())
        return mlut_ei_gain_ch(ch, st_ei, st_base);
    return mlut_ei_gain_ch(ch, ei, base_iso);
}

static s32 mlut_user_lut_ch(u32 ch, u64 ap_phys, u32 size_bytes, u32 lookname, u32 cb) {
    u32 is_vef = (cb == MLUT_VEF_CB);
    u32 cfg = (size_bytes == MLUT_USER_BYTES + 124u);
    if (size_bytes != MLUT_USER_BYTES && (!is_vef || !cfg))
        return 1;
    u32 has_cfg = !is_vef || cfg;
    u32 cp_addr = ap_phys_to_cp(ap_phys, MLUT_USER_BYTES + (has_cfg ? 124u : 0u));
    if (!cp_addr || (cp_addr & 3u))
        return 1;
    u32 vef_bits = 0u;
    s32 gate = mlut_load_begin(ch, lookname, &cb, &vef_bits);
    if (gate != 0)
        return gate;
    s32 ok = (mlut_uipc_post(1u, 0u, ch, 0u, cp_addr, MLUT_USER_WORDS) == 0 &&
              mlut_uipc_post(0u, lookname, ch, 0u, 0u, 0u) == 0 &&
              mlut_uipc_post(has_cfg ? MLUT_CONFIG_ENABLE : 2u, 0u, ch, cb,
                             has_cfg ? (cp_addr + MLUT_USER_BYTES) : 0u,
                             has_cfg ? MLUT_CONFIG_WORDS : 0u) == 0);
    return mlut_load_finish(ch, vef_bits, ok);
}

/* A7C II sends a separate 124-byte DMA after the Look template. A7M4 lacks
 * that dispatcher case. Build the same single sequential register transfer
 * in Task 160, where the ROM DMA chain is serialized and waiting is legal.
 * Only the final enable owns the success callback. */
void k60_mlut_config_enable(u32 *msg) {
    /* The chain builder consumes only the three-word prefix of this single descriptor. */
    u32 descriptor[3] = {msg[5], 0x400u, MLUT_CONFIG_WORDS};
    u32 job[3] = {msg[2], 1u, (u32)descriptor};
    typedef void (*chain_build_t)(u32 *, u32);
    typedef s32 (*chain_run_t)(u32, u32);
    s32 rc = -13;
    if (msg[2] < 7u && msg[5] && !(msg[5] & 3u) && msg[6] == MLUT_CONFIG_WORDS) {
        ((chain_build_t)0x0049BE95u)(job, MLUT_DMA_CHAIN);
        rc = ((chain_run_t)0x00A64CA9u)(MLUT_DMA_CHAIN, 0u);
    }
    if (rc) {
        if (msg[3])
            ((void (*)(s32))msg[3])(rc);
        return;
    }
    mlut_reapply_ei_for_cmd(msg[2], msg[3]);
    msg[0] = 2u;
    ((fn_mlut_exec_cmd_t)0x00A64B05u)(msg);
}

/* 5. ddl_VfxSetMlutUserLut (0xA94A7E) */
s32 k60_mlut_user_lut(const u32 *lut_info, u32 lookname, u32 cb, u32 *handle_ptr) {
    u32 ch = resolve_handle(handle_ptr);
    if (!lut_info || ch >= 7u)
        return 1;
    u64 ap_phys = ((u64)lut_info[1] << 32) | (u64)lut_info[0];
    s32 rc = mlut_user_lut_ch(ch, ap_phys, lut_info[2], lookname, cb);
    MLUT_DIAG[4] = (lookname << 16) | (10u << 8) | ((u32)rc & 0xFFu);
    return rc;
}

static __attribute__((noinline)) u32 mlut_desired_lookname(u32 *out_eff_look) {
    const volatile u32 *g = (const volatile u32 *)CP_DESIRED_STATE_G;
    const volatile u32 *gb = g + (0xB94u / 4u);
    u32 g_look  = gb[0];
    u32 g_apply = gb[1];
    u32 eff_look = (g_look == 10u && g[0x70u / 4u] != MLUT_USER_BYTES) ? 0u : g_look;
    if (out_eff_look)
        *out_eff_look = eff_look;
    uint8_t dbg_ov = *MLUT_DBG_OVERRIDE;
    if (dbg_ov == 0xFFu)
        return 0u;
    if (dbg_ov != 0u)
        return (u32)dbg_ov;
    /* g_apply == 0: Bake LUT into ALL active outputs (PPLUT1..4: Rec out0 + Monitor out1..3).
     * g_apply == 1: Monitor-only LUT (Log Shooting ON + Display LUT ON: Rec out0 stays pure S-Log3, out1..3 LUT).
     * g_apply >= 2: All outputs bypassed (Display LUT OFF / Log Shooting OFF). */
    if (g_apply <= 1u && (g_look - 7u) <= 3u)
        return CP_GET_LOOKNAME(g_apply, eff_look, gb[3], gb[2], gb[4]);
    return 0u;
}

/* 6. ddl_VfxSetMlutOff (0xA94AA4) */
s32 k60_mlut_off(u32 *handle_ptr) {
    u32 ch = resolve_handle(handle_ptr);
    if (ch >= 7u)
        return 1;
    u32 m = mlut_ch_mask[ch];
    /* Do not kill MLUT clocks while shooting cp_DesiredFormatState_G actively wants Embed LUT ON,
     * or while VFX+0x10FC is still routing live pixels through MLUT (matches A7C2 0xBB30CE).
     * VEF playback channels always honor VefPathCmdSetLut OFF cleanly. */
    if ((*MLUT_VEF_MASK & m) == 0u && mlut_desired_lookname(0) != 0u)
        return 0;
    if (!vfx_all_10fc_bypassed(ch))
        return 8;
    if (vfx_all_bit21_set(ch))
        mlut_clkrst_stop(ch);
    vfx_set_sh1100_bit(ch, 28u, 1u);
    mlut_vef_mask_upd(0u, m | (m << 16));
    *MLUT_FW_STATE = 0u;
    return 0;
}

/* 7. Per-frame / mode-start VSYNC-synchronized hook in sub_A95144 right before sub_A93DEE(v13, ch).
 * Matches A7C II a7c2_StartVfx (0x4E7EDC) + sub_BB387E: NEVER route pixels through MLUT while
 * MLUT_DMA_PENDING != 0, VEF DMA busy != 0, or bit28 == 0 (or MLUT_FW_STATE != 2 in shooting mode). */
void k60_mlut_frame_apply(u32 *v13, u32 ch, const u32 *a1) {
    if (ch >= 4u || !v13 || !a1)
        return;

    u32 active_flag = 0u;
    u32 sh = VFX_SH1100_TBL[ch];
    u32 vef_w = *MLUT_VEF_MASK;
    u32 vef_mode = (vef_w >> ch) & 1u;
    if (*MLUT_DMA_PENDING != 0u || ((vef_w >> (ch + 16u)) & 1u) != 0u ||
        (sh & 0x10200000u) != 0x10200000u ||
        (!vef_mode && *MLUT_FW_STATE != 2u))
        goto out_bypass;

    u32 all_bypassed = vfx_all_10fc_bypassed(ch);

    u32 ready_on = 0u, g_apply = 2u;
    if (!vef_mode) {
        const volatile u32 *g = (const volatile u32 *)CP_DESIRED_STATE_G;
        const volatile u32 *gb = g + (0xB94u / 4u);
        u32 eff_look = 0u;
        u32 want_lookname = mlut_desired_lookname(&eff_look);
        g_apply = gb[1];
        ready_on = (want_lookname != 0u &&
                    *MLUT_FW_LOOK == want_lookname &&
                    (eff_look != 10u || *MLUT_FW_TAG == g[0x94u / 4u])) ? 1u : 0u;

        /* Per-frame drain guard: hold already-active MLUT across in-flight S-Log3 tail frames
         * when Direct Rec stops or Movie->Still switches, without affecting live Display LUT OFF. */
        u32 drain_hold = (!ready_on &&
                          want_lookname == 0u &&
                          *MLUT_FW_LOOK != 0u &&
                          !all_bypassed &&
                          *MLUT_DBG_OVERRIDE != 0xFFu &&
                          (gb[0] == 11u || g[0x200u / 4u] == 0u)) ? 1u : 0u;
        if (!ready_on && !drain_hold)
            goto out_bypass;
    }

    /* Per-output bypass routing (matches A7C II sub_BB516C):
     *   - shooting ready_on: g_apply==0 bakes ALL active outputs EXCEPT hard invariant:
     *     never clear v13[0] (Rec out0) while shooting MLUT_EI_STATE->active != 0!
     *   - VEF playback / drain_hold: follow per-frame a1[active_off[i] + 27] (out0 still guarded). */
    u32 ei_active = (!vef_mode && MLUT_EI_STATE->active != 0u) ? 1u : 0u;
    u32 any = 0u;
    for (u32 i = 0; i < 4u; ++i) {
        u32 off = 0x54u + i * 0x1Cu;
        if (a1[off] == 0u)
            continue;
        if (ready_on ? ((g_apply == 0u && !ei_active) || i >= 1u)
                     : ((i >= 1u || !ei_active) && a1[off + 27u] != 0u)) {
            v13[i] = 0u;
            any = 1u;
        }
    }
    if (!any)
        goto out_bypass;

    /* Matches A7C2 sub_BB39AA: if all 4 outputs currently bypassed in VFX+0x10FC, kick MLUT DATA clk/rst */
    if (all_bypassed) {
        mlut_clkrst_seq(ch, 3u, 0u);
        mlut_clkrst_start(ch);
    }

    /* Matches A7C2 sub_BB3A16: program MLUT tile W (+0x50) and H (+0x54) only when changed
     * (skips 2x per-frame MMIO write + readback + dsb sy in steady state). */
    u32 w = a1[0x20u / 4u] & 0x7FFFu;
    u32 h = a1[0x24u / 4u] & 0x7FFFu;
    if (w != 0u && h != 0u) {
        u32 wh = (h << 16) | w;
        if (all_bypassed || MLUT_WH_CACHE[ch] != wh) {
            mlut_wr(ch, 0x50u, w);
            mlut_wr(ch, 0x54u, h);
            MLUT_WH_CACHE[ch] = wh;
        }
    }
    active_flag = 0x80000000u;

out_bypass:
    if (!active_flag)
        MLUT_WH_CACHE[ch] = 0u;
    MLUT_DIAG[6] = ((MLUT_DIAG[6] + 1u) & 0x7FFFFFFFu) | active_flag;
}

/* 8b. Preserve bit21 & bit28 in sub_A97E8E before sub_A939E0(a1 + 0x264, ch). */
void k60_mlut_preserve_bits_sub(u32 *s612, u32 ch) {
    if (ch < 4u && s612) {
        u32 sh = VFX_SH1100_TBL[ch];
        s612[0x54u / 4u] = (sh >> 21) & 1u;
        s612[0x68u / 4u] = (sh >> 28) & 1u;
    }
}

/* 8. Preserve bit21 & bit28 in sub_A97E74 before sub_A929FE(a1, a2). */
void k60_mlut_preserve_bits(u32 *a1, u32 ch) {
    if (a1)
        k60_mlut_preserve_bits_sub(a1 + (0x264u / 4u), ch);
}

/* 8c. Targeted VEF warm-off hook at 0x4B604E (BL sub_A94F5C): preserves already-enabled
 * MLUT clock/enable bits (bit21/bit28) without affecting the 3 cold-open callers of sub_A94F5C
 * (sub_4B4F74/5468/5578) which rely on bit21==0 to trigger mlut_clkrst_init. */
s32 k60_mlut_vef_off_hook(u32 ch) {
    u32 v3[28];
    for (u32 i = 0u; i < 27u; ++i)
        v3[i] = 0u;
    ((void (*)(u32 *))0x00A97D2Du)(v3);
    ((void (*)(u32, u32))0x00A93997u)(1u, ch);
    k60_mlut_preserve_bits_sub(v3, ch);
    return ((s32 (*)(u32 *, u32))0x00A939E1u)(v3, ch);
}

/* 9. AP->CP Custom LUT UIPC receiver on Task 160 (0x02AE085A / remote 0x92AE085A), magic 0x4C555431 ('LUT1').
 * Updates cp_DesiredFormatState_G atomically under mutex 30; Sony's native VSYNC pipeline
 * (sub_7D50DA -> sub_A1FD38 -> sub_458AD0 -> sub_4B58E0/sub_A95144) handles all MLUT DMA & switching cleanly. */
void k60_mlut_uipc_ctl(const u32 *msg) {
    if (!msg)
        return;
    u32 op = msg[1];
    MLUT_DIAG[5] = (op << 24) | ((MLUT_DIAG[5] + 1u) & 0xFFFFFFu);
    if (op >= 1u && op <= 3u) {
        if (CP_LOCK_MTX(CP_DESIRED_MTX_ID) != 0)
            return;
        volatile u32 *g = (volatile u32 *)CP_DESIRED_STATE_G;
        volatile u32 *gb = g + (0xB94u / 4u);
        if (op == 1u) {
            /* SetLutParam: msg[2..13] = raw AP a1[0..11] */
            u32 sel      = msg[2];
            u32 exist    = msg[3];
            u32 pp       = msg[5];
            u32 log_mode = msg[6];
            u32 en       = msg[11];

            /* Verified official A7M4 SelectLUT_opt UXC strings (0x3FD6170):
             *   sel==0 (0x0200A388): "S-Log3"    -> 9 (THRU lookname 1/9) in Cine EI (log_mode>=2) so EIGAIN runs
             *                                       when Display LUT=ON, or 11 (bypass) in Flexible ISO / OFF.
             *   sel==1 (0x0200A4E1): "s709"      -> 7  (SL3SG3C/SG3_TO_S709, lookname 3/11)
             *   sel==2 (0x0200AA85): "709(800%)" -> 8  (SL3SG3C/SG3_TO_709800, lookname 2/10)
             *   sel>=3 (0x0200AA08): "User1..16" -> 10 (User 17^3 L3D) if exist==1 else 11 (S-Log3) */
            static const uint8_t sel_to_look[3] = { 11u, 7u, 8u };
            u32 look = (sel < 3u) ? (u32)sel_to_look[sel] : ((exist == 1u) ? 10u : 11u);
            if (look == 11u && log_mode >= 2u && en)
                look = 9u;

            if (!en || (!log_mode && (pp - 12u) > 3u && (msg[12] || (msg[13] - 6u) > 15u)))
                look = 11u;
            /* Safety net: leaving Cine EI (log_mode < 2 or disabled) neutralizes EI gain to unity 1.0x
             * BEFORE updating DesiredState_G / out0 mlut_en (prevents any VSYNC bake window). */
            if ((!en || log_mode < 2u) && MLUT_EI_STATE->active) {
                mlut_apply_ei_to_active_chs(800u, 800u);
                mlut_ei_state_write(0u, 800u, 800u);
            }
            /* Verified A7M4 enum polarity (sub_35143C8 / sub_458D68 CP_GET_LOOKNAME):
             *   arg3 (0xB9C, a4): User LUT input gamut (a1[6]==1 -> SG3.Cine, 0 -> SG3) for PPLUT bake
             *   arg2 (0xBA0, a3): Recording Color Gamut (a1[7]==0 -> SG3.Cine, 1 -> SG3) for s709/709(800%)/Display User LUT
             *   arg5 (0xBA4, a5): 0=Rec.709 output */
            gb[0] = look;
            gb[2] = (msg[8] == 1u);
            gb[3] = (msg[9] == 0u);
            gb[4] = 0u;
            /* Program DesiredState_G+0x60..0x63 (out0..out3 mlut_en) so cp_BuildSelectedSourceChannelGeometry
             * (0x446D7C) keeps Main Rec (out0=0) and Monitor (out1..3=1) unmerged even in FHD 1080p! */
            u32 m60 = 0u;
            if (en) {
                if (log_mode)
                    m60 = 0x01010100u; /* Log Shooting: out0=S-Log3 Rec, out1..3=Monitor */
                else if ((pp - 12u) < 4u)
                    m60 = 0x01010101u; /* PPLUT1..4: bake all outputs */
            }
            g[0x60u / 4u] = m60;
        } else if (op == 2u) {
            /* SetDisplayLut / ApplyLut: msg[2] = apply_mode (0=Bake ALL, 1=Monitor-only, 2=All bypass).
             * Entering PPLUT bake mode (mode==0) MUST restore hardware unity 1.0x & clear active BEFORE
             * exposing out0 (gb[1]=0, g[0x60/4]=0x01010101) so EIGAIN can never bake into Rec out0. */
            u32 mode = msg[2];
            if (mode == 0u && MLUT_EI_STATE->active) {
                mlut_apply_ei_to_active_chs(800u, 800u);
                mlut_ei_state_write(0u, 800u, 800u);
            }
            gb[1] = mode;
            if (mode <= 1u)
                g[0x60u / 4u] = 0x01010101u - mode;
            else if (g[0x60u / 4u] == 0x01010101u)
                g[0x60u / 4u] = 0u;
        } else if (op == 3u) {
            /* SetUserLut: msg[2]=ap_phys_lo, msg[3]=ap_phys_hi, msg[4]=size_bytes (0xBB80 or 0) */
            g[0x68u / 4u] = msg[2];
            g[0x6Cu / 4u] = msg[3];
            g[0x70u / 4u] = msg[4];
            dsb_sy();
            g[0x94u / 4u] = g[0x94u / 4u] + 1u;
        }
        dsb_sy();
        (void)CP_UNLOCK_MTX(CP_DESIRED_MTX_ID);
    } else if (op == A7M4_MLUT_OP_SET_EI_GAIN) {
        /* SetEiGain: msg[2]=active (0/1), msg[3]=ei (160..51200), msg[4]=base_iso (800 or 3200).
         * Never activate non-unity EIGAIN while Rec out0 is in bake mode (gb[1]==0 || g[0x60]&1). */
        u32 active   = msg[2];
        u32 ei       = msg[3];
        u32 base_iso = msg[4];
        if (active && ei > 0u && (base_iso == 800u || base_iso == 3200u) && !mlut_is_bake_out0()) {
            mlut_ei_state_write(1u, ei, base_iso);
            mlut_apply_ei_to_active_chs(ei, base_iso);
        } else {
            mlut_apply_ei_to_active_chs(800u, 800u);
            mlut_ei_state_write(0u, 800u, 800u);
        }
    }
}
