/*
 * Native VFX MLUT (17x17x17 3D-LUT + Built-in Look + EI Gain) engine for ILCE-7M4.
 * Ported from A7C II (ILCE-7CM2 2.01) onto A7M4 6.02 ROM infrastructure.
 *
 * Freestanding Thumb-2 C: no .data, no .bss, no libgcc division helpers.
 * Runs in .stream (0x1564410+) via bridges in .text (0x10441e0+).
 */
#include <stdint.h>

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
#define CP_MLUT_DMA_CB     0x00458CFDu  /* sub_458CFC (Thumb): clears dma_pending; resets state=0 if err */
#define MLUT_CTL_MAGIC     0x4C555431u  /* 'LUT1' */

#define MLUT_TASK_ID       160
#define MLUT_DMAC_CH       5u
#define MLUT_DMAC_IRQ      0x17Fu
#define MLUT_UIPC_QID      0x02AE085Au  /* 44959834: exact Task 160 (sub_A64A70) queue ID */
#define MLUT_USER_BYTES    0xBB80u   /* 48000 B = 12000 u32 words */
#define MLUT_USER_WORDS    0x2EE0u   /* 12000 u32 words */
#define MLUT_CONFIG_WORDS  31u       /* second region of the native DMM 0x62A user LUT */
#define MLUT_CONFIG_ENABLE 0x4C334443u /* private Task 160 configuration + enable request */
#define MLUT_DMA_CHAIN     0x01FFCC44u /* Task 160 workspace used by sub_A64BA0 / A64C66 */
#define CP_DESIRED_STATE_G 0x010FE5D0u  /* cp_DesiredFormatState_G (copied to Snapshot_B every VSYNC) */
#define CP_DESIRED_MTX_ID  30
#define MLUT_FW_STATE      ((volatile u32 *)0x01451B0Cu)
#define MLUT_FW_LOOK       ((volatile u32 *)0x01451B10u)
#define MLUT_FW_TAG        ((volatile u32 *)0x01451B20u)
#define MLUT_DMA_PENDING   ((volatile uint8_t *)0x014F727Eu)
/* 7 owned zero-initialized CP RAM words at tail of our .stream reservation (0x1564410..0x1568000):
 * [0]=pre_cnt [1]=load_cnt [2]=alloc_rc [3]=send_rc [4]=load_info [5]=uipc_ctl [6]=frame_cnt */
#define MLUT_PRE_HANDLE    ((volatile u32 *)0x01567FC8u)
#define MLUT_DIAG          ((volatile u32 *)0x01567FD0u)

#define VFX_BASE_TBL       ((const u32 *)0x00D54FECu)
#define VFX_SH1100_TBL     ((volatile u32 *)0x01464600u)
#define VFX_HANDLE_TBL     ((const volatile u32 *)0x01464640u) /* 4 x {handle, type} */
#define VFX_SH_DUMMY       ((volatile u32 *)0x014645ECu)
#define MLUT_DUMMY_RB      ((volatile u32 *)0x0145C5C8u)
#define MLUT_LOOKS_TBL     ((volatile u32 *)0x01FFCC28u) /* updated by sub_A62EE4 ONLY on cmd=0 DMAC success */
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

static void mlut_wr(u32 ch, u32 off, u32 val) {
    volatile u32 *p = mlut_reg(ch, off);
    *p = val;
    *MLUT_DUMMY_RB = *p;
    dsb_sy();
}

static void mlut_or(u32 ch, u32 off, u32 mask) {
    volatile u32 *p = mlut_reg(ch, off);
    *p = *p | mask;
    *MLUT_DUMMY_RB = *p;
    dsb_sy();
}

static void mlut_clkrst_init(u32 ch) {
    /* Exact A7C2 0xB82948 order: +0x04, +0x0C, +0x08, +0x00; bit0 then bit16 */
    static const u32 offs[4] = { 0x04u, 0x0Cu, 0x08u, 0x00u };
    for (u32 i = 0; i < 4u; ++i) {
        volatile u32 *p = mlut_reg(ch, offs[i]);
        *p = *p | 1u;
        *p = *p | 0x10000u;
        *MLUT_DUMMY_RB = (*p >> 16) & 1u;
        dsb_sy();
    }
}

static void mlut_clkrst_start(u32 ch) {
    /* Exact A7C2 0xB829A8 order: +0x04, +0x0C, +0x08, +0x00 |= 1 */
    mlut_or(ch, 0x04u, 1u);
    mlut_or(ch, 0x0Cu, 1u);
    mlut_or(ch, 0x08u, 1u);
    mlut_or(ch, 0x00u, 1u);
}

static void mlut_clkrst_stop(u32 ch) {
    /* Exact A7C2 ddl_VfxSetMlutOff: 0xB78A0E (+0x04 |= 1), 0xB78A8C (+0x0C |= 1) */
    mlut_or(ch, 0x04u, 1u);
    mlut_or(ch, 0x0Cu, 1u);
}

static s32 ch_to_range(u32 ch, u32 *lo, u32 *hi) {
    if (ch <= 3u) { *lo = ch; *hi = ch; return 0; }
    if (ch == 4u) { *lo = 0u; *hi = 3u; return 0; }
    if (ch == 5u) { *lo = 0u; *hi = 1u; return 0; }
    if (ch == 6u) { *lo = 2u; *hi = 3u; return 0; }
    return 1;
}

static void vfx_set_sh1100_bit(u32 ch, u32 bit, u32 val) {
    u32 lo = 0, hi = 0;
    u32 mask = 1u << bit;
    if (ch_to_range(ch, &lo, &hi) != 0)
        return;
    for (u32 i = lo; i <= hi; ++i) {
        u32 cur = VFX_SH1100_TBL[i];
        u32 next = val ? (cur | mask) : (cur & ~mask);
        volatile u32 *reg = (volatile u32 *)(VFX_BASE_TBL[i] + 0x1100u);
        *reg = next;
        VFX_SH1100_TBL[i] = next;
        *VFX_SH_DUMMY = *reg;
        dsb_sy();
    }
    /* NOTE: VFX_SH1100_TBL at 0x01464600 has ONLY 4 entries (ch 0..3);
     * 0x01464610..0x0146461C is VFX_SH1120_TBL[0..3] (sub_A93E6C)! Never write ch >= 4. */
}

static u32 vfx_all_bit21_set(u32 ch) {
    u32 lo = 0, hi = 0;
    if (ch_to_range(ch, &lo, &hi) != 0)
        return 0u;
    for (u32 i = lo; i <= hi; ++i) {
        if (((VFX_SH1100_TBL[i] >> 21) & 1u) == 0u)
            return 0u;
    }
    return 1u;
}

static s32 resolve_handle(const u32 *handle_ptr, u32 *ch_out) {
    if (!handle_ptr)
        return 1;
    u32 handle = *handle_ptr;
    if (CP_VFX_HANDLE_CH(0, handle, ch_out) == 0)
        return 0;
    return CP_VFX_HANDLE_CH(1, handle, ch_out);
}

static void mlut_zero_subblock(u32 ch, u32 desc_id) {
    static const u32 zeros[4] = { 0u, 0u, 0u, 0u };
    for (u32 idx = 0; idx < 19u; ++idx) {
        const u32 *slot = (const u32 *)(MLUT_ON_DESC_TBL + idx * 0x90u);
        if (slot[0] == desc_id) {
            u32 desc[3];
            desc[0] = slot[1];            /* offs ptr */
            desc[1] = (u32)(uintptr_t)zeros; /* vals ptr = all zeros */
            desc[2] = slot[3];            /* count (<= 3 for ids 3,4,5,11,12,13) */
            if (desc[2] <= 4u)
                CP_MLUT_APPLY_DESC(ch, desc);
            return;
        }
    }
}

static s32 mlut_uipc_post(u32 w0, u32 w1, u32 w2, u32 w3, u32 w5, u32 w6, u32 l3d_on) {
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

static u32 ap_phys_to_cp(u64 ap_phys) {
    for (u32 i = 0; i < 4u; ++i) {
        u64 ab = CP_DDR_MAP_TBL[i].ap_base;
        u64 sz = CP_DDR_MAP_TBL[i].size;
        if (ap_phys >= ab && (ap_phys - ab) < sz) {
            return (u32)((ap_phys - ab) + CP_DDR_MAP_TBL[i].cp_base);
        }
    }
    /* Fallback: if caller already passed a 32-bit CP DRAM address */
    if (ap_phys >= 0x80000000ULL && ap_phys < 0xFE000000ULL)
        return (u32)ap_phys;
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
    *MLUT_PRE_HANDLE = 0u;
    /* A7M4 6.02 factory .data initializes 0x0143C9F5 to 0xFF (disabling sub_458D68 CP_GET_LOOKNAME);
     * clear to 0 at boot so native Log Shooting / PPLUT1..4 LUTs work automatically. */
    *MLUT_DBG_OVERRIDE = 0u;
    (void)CP_ACT_TSK(MLUT_TASK_ID);
    (void)CP_CLR_INT((s32)MLUT_DMAC_IRQ);
    (void)CP_ENA_INT(MLUT_DMAC_IRQ);
    (void)CP_DMAC_OPEN(MLUT_DMAC_CH);
}

static u32 vfx_all_10fc_bypassed(u32 ch) {
    u32 lo = 0, hi = 0;
    if (ch_to_range(ch, &lo, &hi) != 0)
        return 1u;
    for (u32 i = lo; i <= hi; ++i) {
        u32 mux = *(volatile u32 *)(VFX_BASE_TBL[i] + 0x10FCu);
        if ((mux & 0x3u) == 0u || (mux & 0x10u) == 0u ||
            (mux & 0x100u) == 0u || (mux & 0x1000u) == 0u)
            return 0u;
    }
    return 1u;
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
    /* Disable MLUT sub-blocks before new Look/LUT DMA (matches A7C2 0xBB2D74..0xBB2DA4) */
    mlut_zero_subblock(ch, 3u);
    mlut_zero_subblock(ch, 4u);
    mlut_zero_subblock(ch, 5u);
    mlut_zero_subblock(ch, 11u);
    mlut_zero_subblock(ch, 12u);
    mlut_zero_subblock(ch, 13u);
    return 0;
}

/* 2. ddl_VfxSetMlutPre (0xA94A0C) */
s32 k60_mlut_pre(u32 *handle_ptr) {
    u32 ch = 8u;
    if (resolve_handle(handle_ptr, &ch) != 0 || ch >= 7u)
        return 1;
    if (mlut_pre_ch(ch) != 0)
        return 1;
    *MLUT_PRE_HANDLE = *handle_ptr;
    return 0;
}

static s32 mlut_lookname_ch(u32 ch, u32 lookname, u32 cb) {
    if (ch >= 7u || lookname == 0u || lookname >= 30u)
        return 1;
    if (!vfx_all_bit21_set(ch))
        return 8;
    MLUT_DIAG[1] = MLUT_DIAG[1] + 1u;
    if (mlut_uipc_post(0u, lookname, ch, cb, 0u, 0u, 0u) != 0)
        return 1;
    vfx_set_sh1100_bit(ch, 28u, 1u);
    *MLUT_PRE_HANDLE = 0u;
    return 0;
}

/* 3. ddl_VfxSetMlutLookname (0xA94A32) */
s32 k60_mlut_lookname(u32 lookname, u32 cb, u32 *handle_ptr) {
    u32 ch = 8u;
    if (resolve_handle(handle_ptr, &ch) != 0 || ch >= 7u)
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
    /* Exact A7C2 0xB7D08E fixed-point gain calculation */
    u32 g = udiv32(ei << 9, base_iso) & 0xFFFFu;
    u32 shift = 0u;
    while (g >= 0x2000u) {
        g >>= 1;
        ++shift;
    }
    if (shift > 12u)
        shift = 12u;
    u32 s = (shift + 3u) & 0xFu;
    u32 s_pack = s | (s << 8) | (s << 16);
    u32 g13 = g & 0x1FFFu;

    mlut_wr(ch, 0x300u, 0u);
    mlut_wr(ch, 0x304u, s_pack);
    mlut_wr(ch, 0x308u, 0u);
    mlut_wr(ch, 0x30Cu, 0u);
    mlut_wr(ch, 0x310u, 0u);
    mlut_wr(ch, 0x314u, g13 | (g13 << 16));
    mlut_wr(ch, 0x318u, g13);
    mlut_wr(ch, 0x31Cu, 0u);
    mlut_wr(ch, 0x320u, 0u);
    mlut_wr(ch, 0x324u, 0u);
    mlut_wr(ch, 0x300u, 1u);
    return 0;
}

/* 4. ddl_VfxSetMlutEiGain (0xA94A58) */
s32 k60_mlut_ei_gain(u32 ei, u32 base_iso, u32 *handle_ptr) {
    u32 ch = 8u;
    if (resolve_handle(handle_ptr, &ch) != 0 || ch >= 7u)
        return 1;
    return mlut_ei_gain_ch(ch, ei, base_iso);
}

static s32 mlut_user_lut_ch(u32 ch, u64 ap_phys, u32 size_bytes, u32 lookname, u32 cb) {
    if (ch >= 7u || lookname == 0u || lookname >= 30u)
        return 1;
    if (!vfx_all_bit21_set(ch))
        return 8;
    MLUT_DIAG[1] = MLUT_DIAG[1] + 1u;
    u32 cp_addr = ap_phys_to_cp(ap_phys);

    if (size_bytes != MLUT_USER_BYTES || !cp_addr || (cp_addr & 3u) ||
        cp_addr > UINT32_MAX - MLUT_USER_BYTES - 124u ||
        ap_phys_to_cp(ap_phys + MLUT_USER_BYTES + 123u) != cp_addr + MLUT_USER_BYTES + 123u)
        return 1;
    if (mlut_uipc_post(1u, 0u, ch, 0u, cp_addr, MLUT_USER_WORDS, 0u) != 0)
        return 1;
    if (mlut_uipc_post(0u, lookname, ch, 0u, 0u, 0u, 0u) != 0)
        return 1;
    if (mlut_uipc_post(MLUT_CONFIG_ENABLE, 0u, ch, cb, cp_addr + MLUT_USER_BYTES,
                       MLUT_CONFIG_WORDS, 1u) != 0)
        return 1;

    vfx_set_sh1100_bit(ch, 28u, 1u);
    *MLUT_PRE_HANDLE = 0u;
    return 0;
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
    msg[0] = 2u;
    ((fn_mlut_exec_cmd_t)0x00A64B05u)(msg);
}

/* 5. ddl_VfxSetMlutUserLut (0xA94A7E) */
s32 k60_mlut_user_lut(const u32 *lut_info, u32 lookname, u32 cb, u32 *handle_ptr) {
    u32 ch = 8u;
    if (!lut_info || resolve_handle(handle_ptr, &ch) != 0 || ch >= 7u)
        return 1;
    u64 ap_phys = ((u64)lut_info[1] << 32) | (u64)lut_info[0];
    s32 rc = mlut_user_lut_ch(ch, ap_phys, lut_info[2], lookname, cb);
    MLUT_DIAG[4] = (lookname << 16) | (10u << 8) | ((u32)rc & 0xFFu);
    return rc;
}

static u32 mlut_desired_lookname(u32 *out_eff_look, u32 *out_size, u32 *out_tag, u64 *out_phys) {
    const volatile u32 *g = (const volatile u32 *)CP_DESIRED_STATE_G;
    u32 g_look  = g[0xB94u / 4u];
    u32 g_apply = g[0xB98u / 4u];
    u32 g_arg3  = g[0xB9Cu / 4u];
    u32 g_arg2  = g[0xBA0u / 4u];
    u32 g_arg5  = g[0xBA4u / 4u];
    u32 g_size  = g[0x70u / 4u];
    u32 g_tag   = g[0x94u / 4u];
    u32 eff_look = (g_look == 10u && g_size != MLUT_USER_BYTES) ? 0u : g_look;
    if (out_eff_look) *out_eff_look = eff_look;
    if (out_size)     *out_size = g_size;
    if (out_tag)      *out_tag = g_tag;
    if (out_phys)     *out_phys = ((u64)g[0x6Cu / 4u] << 32) | (u64)g[0x68u / 4u];
    uint8_t dbg_ov = *MLUT_DBG_OVERRIDE;
    if (dbg_ov == 0xFFu)
        return 0u;
    if (dbg_ov != 0u)
        return (u32)dbg_ov;
    /* g_apply == 0: Bake LUT into ALL active outputs (PPLUT1..4: Rec out0 + Monitor out1..3).
     * g_apply == 1: Monitor-only LUT (Log Shooting ON + Display LUT ON: Rec out0 stays pure S-Log3, out1..3 LUT).
     * g_apply >= 2: All outputs bypassed (Display LUT OFF / Log Shooting OFF). */
    if (g_apply <= 1u && (g_look == 7u || g_look == 8u || g_look == 9u || g_look == 10u))
        return CP_GET_LOOKNAME(g_apply, eff_look, g_arg2, g_arg3, g_arg5);
    return 0u;
}

/* 6. ddl_VfxSetMlutOff (0xA94AA4) */
s32 k60_mlut_off(u32 *handle_ptr) {
    u32 ch = 8u;
    if (resolve_handle(handle_ptr, &ch) != 0 || ch >= 7u)
        return 1;
    /* Do not kill MLUT clocks while cp_DesiredFormatState_G actively wants Embed LUT ON,
     * or while VFX+0x10FC is still routing live pixels through MLUT (matches A7C2 0xBB30CE). */
    if (mlut_desired_lookname(0, 0, 0, 0) != 0u)
        return 0;
    if (!vfx_all_10fc_bypassed(ch))
        return 8;
    mlut_clkrst_stop(ch);
    vfx_set_sh1100_bit(ch, 28u, 1u);
    *MLUT_PRE_HANDLE = 0u;
    *MLUT_FW_STATE = 0u;
    return 0;
}

/* 7. Per-frame / mode-start VSYNC-synchronized hook in sub_A95144 right before sub_A93DEE(v13, ch).
 * Matches A7C II a7c2_StartVfx (0x4E7EDC) + sub_BB387E: NEVER route pixels through MLUT while
 * MLUT_FW_STATE != 2 or MLUT_DMA_PENDING != 0 or bit28 == 0 (eliminates switching flicker/bad blocks). */
void k60_mlut_frame_apply(u32 *v13, u32 ch, const u32 *a1) {
    if (ch >= 4u || !v13 || !a1)
        return;

    const volatile u32 *g = (const volatile u32 *)CP_DESIRED_STATE_G;
    u32 eff_look = 0u, g_size = 0u, g_tag = 0u;
    u32 want_lookname = mlut_desired_lookname(&eff_look, &g_size, &g_tag, 0);

    u32 sh = VFX_SH1100_TBL[ch];
    u32 hw_ready = (*MLUT_FW_STATE == 2u &&
                    *MLUT_DMA_PENDING == 0u &&
                    ((sh >> 21) & 1u) != 0u &&
                    ((sh >> 28) & 1u) != 0u) ? 1u : 0u;
    if (!hw_ready) {
        MLUT_DIAG[6] = (MLUT_DIAG[6] + 1u) & 0x7FFFFFFFu;
        return;
    }

    u32 cur_mux = *(volatile u32 *)(VFX_BASE_TBL[ch] + 0x10FCu);
    u32 all_bypassed = ((cur_mux & 0x3u) != 0u && (cur_mux & 0x10u) != 0u &&
                        (cur_mux & 0x100u) != 0u && (cur_mux & 0x1000u) != 0u) ? 1u : 0u;

    u32 ready_on = (want_lookname != 0u &&
                    *MLUT_FW_LOOK == want_lookname &&
                    (eff_look != 10u || *MLUT_FW_TAG == g_tag)) ? 1u : 0u;

    /* Per-frame drain guard: when Direct Rec stop / Movie->Still / Log OFF sends 0x4063
     * (pp_enable=0 at G+0x200) + LUT1 op=2/op=1 (look=11), in-flight S-Log3 frames still
     * carry per-frame a9[0..3] at a1[active_off[i] + 27] (sub_A1FD38 -> sub_4B58E0).
     * Hold the already-active MLUT across those draining S-Log3 frames until a9[0..3]==0,
     * without affecting live Movie Display LUT OFF toggle (pp_enable==1 && look!=11). */
    u32 drain_hold = (!ready_on &&
                      want_lookname == 0u &&
                      *MLUT_FW_LOOK != 0u &&
                      !all_bypassed &&
                      *MLUT_DBG_OVERRIDE != 0xFFu &&
                      (g[0xB94u / 4u] == 11u || g[0x200u / 4u] == 0u)) ? 1u : 0u;

    if (!ready_on && !drain_hold) {
        MLUT_DIAG[6] = (MLUT_DIAG[6] + 1u) & 0x7FFFFFFFu;
        return;
    }

    /* Per-output bypass routing (matches A7C II sub_BB516C):
     *   - ready_on: g_apply==0 bakes ALL active outputs; g_apply==1 clears bypass ONLY on Monitor (i>=1).
     *   - drain_hold: follow per-frame a9[i] (a1[active_off[i] + 27]) from this frame's prepared slot. */
    static const u32 active_off[4] = { 0x150u / 4u, 0x1C0u / 4u, 0x230u / 4u, 0x2A0u / 4u };
    u32 g_apply = g[0xB98u / 4u];
    u32 any = 0u;
    for (u32 i = 0; i < 4u; ++i) {
        if (a1[active_off[i]] == 0u)
            continue;
        if (ready_on ? (g_apply == 0u || i >= 1u) : (a1[active_off[i] + 27u] != 0u)) {
            v13[i] = 0u;
            any = 1u;
        }
    }
    if (!any) {
        MLUT_DIAG[6] = (MLUT_DIAG[6] + 1u) & 0x7FFFFFFFu;
        return;
    }

    /* Matches A7C2 sub_BB39AA: if all 4 outputs currently bypassed in VFX+0x10FC, kick MLUT DATA clk/rst */
    if (all_bypassed) {
        mlut_or(ch, 0x04u, 1u);
        mlut_or(ch, 0x0Cu, 1u);
        mlut_or(ch, 0x08u, 1u);
        mlut_clkrst_start(ch);
    }

    /* Matches A7C2 sub_BB3A16: program MLUT tile W (+0x50) and H (+0x54) */
    u32 w = a1[0x20u / 4u] & 0x7FFFu;
    u32 h = a1[0x24u / 4u] & 0x7FFFu;
    if (w != 0u && h != 0u) {
        mlut_wr(ch, 0x50u, w);
        mlut_wr(ch, 0x54u, h);
    }
    MLUT_DIAG[6] = ((MLUT_DIAG[6] + 1u) & 0x7FFFFFFFu) | 0x80000000u;
}

/* 8. Preserve bit21 & bit28 in sub_A97E74 before sub_A929FE(a1, a2). */
void k60_mlut_preserve_bits(u32 *a1, u32 ch) {
    if (ch < 4u && a1) {
        u32 sh = VFX_SH1100_TBL[ch];
        a1[0x2B8u / 4u] = (sh >> 21) & 1u;
        a1[0x2CCu / 4u] = (sh >> 28) & 1u;
    }
}

/* 8b. Preserve bit21 & bit28 in sub_A97E8E before sub_A939E0(a1 + 0x264, ch). */
void k60_mlut_preserve_bits_sub(u32 *s612, u32 ch) {
    if (ch < 4u && s612) {
        u32 sh = VFX_SH1100_TBL[ch];
        s612[0x54u / 4u] = (sh >> 21) & 1u;
        s612[0x68u / 4u] = (sh >> 28) & 1u;
    }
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
        if (op == 1u) {
            /* SetLutParam: msg[2..13] = raw AP a1[0..11] */
            u32 sel      = msg[2];
            u32 exist    = msg[3];
            u32 pp       = msg[5];
            u32 log_mode = msg[6];
            u32 u_gamut  = msg[8]; /* a1[6]: User LUT input gamut (1=SG3.Cine, 0=SG3) */
            u32 r_gamut  = msg[9]; /* a1[7]: Recording Color Gamut (0=SG3.Cine, 1=SG3) */
            u32 en       = msg[11];
            u32 is_pp    = msg[12];
            u32 smode    = msg[13];

            /* Verified official A7M4 SelectLUT_opt UXC strings (0x3FD6170):
             *   sel==0 (0x0200A388): "S-Log3"    -> 11 (bypass, pure flat S-Log3!)
             *   sel==1 (0x0200A4E1): "s709"      -> 7  (SL3SG3C/SG3_TO_S709, lookname 3/11)
             *   sel==2 (0x0200AA85): "709(800%)" -> 8  (SL3SG3C/SG3_TO_709800, lookname 2/10)
             *   sel>=3 (0x0200AA08): "User1..16" -> 10 (User 17^3 L3D) if exist==1 else 11 (S-Log3) */
            u32 look;
            if (sel == 0u)      look = 11u;
            else if (sel == 1u) look = 7u;
            else if (sel == 2u) look = 8u;
            else                look = (exist == 1u) ? 10u : 11u;

            if (en == 0u) {
                look = 11u;
            } else if (log_mode == 0u && (pp - 12u) > 3u) {
                if (is_pp != 0u || (smode - 6u) > 15u)
                    look = 11u;
            }
            /* Verified A7M4 enum polarity (sub_35143C8 / sub_458D68 CP_GET_LOOKNAME):
             *   arg3 (0xB9C, a4): User LUT input gamut (a1[6]==1 -> SG3.Cine, 0 -> SG3) for PPLUT bake
             *   arg2 (0xBA0, a3): Recording Color Gamut (a1[7]==0 -> SG3.Cine, 1 -> SG3) for s709/709(800%)/Display User LUT
             *   arg5 (0xBA4, a5): 0=Rec.709 output */
            u32 user_cine = (u_gamut == 1u) ? 1u : 0u;
            u32 rec_cine  = (r_gamut == 0u) ? 1u : 0u;

            g[0xB94u / 4u] = look;
            g[0xB9Cu / 4u] = user_cine;
            g[0xBA0u / 4u] = rec_cine;
            g[0xBA4u / 4u] = 0u;
            /* Program DesiredState_G+0x60..0x63 (out0..out3 mlut_en) so cp_BuildSelectedSourceChannelGeometry
             * (0x446D7C) keeps Main Rec (out0=0) and Monitor (out1..3=1) unmerged even in FHD 1080p! */
            if (en != 0u && log_mode == 0u && (pp - 12u) < 4u)
                g[0x60u / 4u] = 0x01010101u; /* PPLUT1..4: bake all outputs */
            else if (en != 0u && log_mode != 0u)
                g[0x60u / 4u] = 0x01010100u; /* Log Shooting: out0=S-Log3 Rec, out1..3=Monitor */
            else
                g[0x60u / 4u] = 0x00000000u;
        } else if (op == 2u) {
            /* SetDisplayLut / ApplyLut: msg[2] = apply_mode (0=Bake ALL, 1=Monitor-only, 2=All bypass) */
            u32 mode = msg[2];
            g[0xB98u / 4u] = mode;
            if (mode == 0u)
                g[0x60u / 4u] = 0x01010101u;
            else if (mode == 1u)
                g[0x60u / 4u] = 0x01010100u;
            else if (g[0x60u / 4u] == 0x01010101u)
                g[0x60u / 4u] = 0x00000000u;
        } else if (op == 3u) {
            /* SetUserLut: msg[2]=ap_phys_lo, msg[3]=ap_phys_hi, msg[4]=size_bytes (0xBB80 or 0) */
            g[0x68u / 4u] = msg[2];
            g[0x6Cu / 4u] = msg[3];
            g[0x70u / 4u] = msg[4];
            g[0x94u / 4u] = g[0x94u / 4u] + 1u;
        }
        dsb_sy();
        (void)CP_UNLOCK_MTX(CP_DESIRED_MTX_ID);
    }
}
