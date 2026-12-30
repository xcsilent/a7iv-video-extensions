/*
 * AP -> CP Custom LUT UIPC sender & S-Log3 ISP synchronization bridge for ILCE-7M4 (appFw.so).
 *
 * 1. Replaces the 3 compiled-out no-op stubs (sub_35E7A68 SetLutParam, sub_35E7A70 ApplyLut,
 *    sub_35E7A78 SetUserLut) by sending 56-byte 'LUT1' UIPC messages to CP Task 160 (0x92AE085A).
 * 2. Synchronizes CP's ISP Picture Profile (0x4056), Creative Look (0x402F), DRO (0x4010),
 *    and S-Log3 Base ISO (0x4029 pp_min=20/ISO 800, pp_max=41/ISO 102400) across BOTH
 *    single-command updates AND bulk mode/playback-return sync (0x4063, 0x35ED960)
 *    using live AP model globals (zero stale-cache race across Photo <-> Movie/S&Q or Playback <-> Rec):
 *      - Active when 3 <= shoot_mode <= 6 (Movie / S&Q) AND (log_shooting != 0 || 12 <= pp <= 15).
 *      - Forces DRO = OFF (0x4010 = 0), Creative Look = OFF (0x402F = 0xFF) with zeroed sliders,
 *        Picture Profile = S-Log3 (gamma=12) + S-Gamut3.Cine(11)/S-Gamut3(10) + detail=-7 + knee_slope=+5,
 *        and ISO 0x4029 pp_min = 20 (ISO 800) / pp_max = 41 (ISO 102400) so CP EC sets Base ISO
 *        (dword_FAEA74 = 20) identically to factory PP8 instead of Base ISO 100 (+3.0 EV overexposure).
 *      - Leaves Photo mode (shoot_mode < 3) and normal Movie (Log Shooting OFF) untouched.
 *
 * Linked freestanding into verified 0-xref dead slots in model_user_lut_files.cpp / cine_ei:
 *   - 0x313A6FC..0x313A7F4 (0xF8 B): .text.lut_main  (send_lut_words, resolve_slot_gamut)
 *   - 0x313A620..0x313A670 (0x50 B): .text.lut_user  (ap_lut_set_user)
 *   - 0x313AA10..0x313AA74 (0x64 B): .text.lut_boot1 (restore_registered_user_lut, resolve_rec_gamut)
 *   - 0x313ADB0..0x313AE14 (0x64 B): .text.lut_boot2 (ap_dro_hook, send_apply_lut_cur)
 *   - 0x313B134..0x313B198 (0x64 B): .text.lut_boot3 (send_boot_lut)
 *   - 0x313BA84..0x313BAE8 (0x64 B): .text.lut_boot4 (iso_to_wire, send_boot_user_dmm)
 *   - 0x313AAEC..0x313AB30 (0x44 B): .text.lut_boot5 (resolve_live_sel)
 *   - 0x313AA84..0x313AAB0 (0x2C B): .text.lut_boot6 (resolve_live_ex)
 *   - 0x313AB3C..0x313ABA4 (0x68 B): .text.lut_iso3  (ensure_dmm62a, ap_iso_post_hook)
 *   - 0x313ABE8..0x313AC58 (0x70 B): .text.lut_iso   (ap_lut_apply, sync_ei_after_lut, sync_ei_after_param, ap_ei_set)
 *   - 0x313B1E8..0x313B254 (0x6C B): .text.lut_iso2  (fill_bulk_lut_a1)
 *   - 0x313B260..0x313B2C8 (0x68 B): .text.lut_iso4  (ap_iso_hook)
 *   - 0x313AE70..0x313AFDC (0x16C B):.text.lut_isp   (fill_pp_payload, send_u32_infra, send_log_isp_uipc, ensure_boot_user_lut)
 *   - 0x313AFE4..0x313B0C8 (0xE4 B): .text.lut_param (send_iso_uipc, is_log_isp_active)
 *   - 0x313B2D4..0x313B37C (0xA8 B): .text.lut_sync  (ap_bulk4063_hook)
 *   - 0x313B3CC..0x313B468 (0x9C B): .text.lut_hooks (ap_pp_hook, ap_cl_hook)
 *   - 0x313B83C..0x313B8BC (0x80 B): .text.lut_bulk  (ap_lut_set_param)
 *   - 0x3137FE0..0x313805C (0x7C B): .text.lut_live  (sync_log_isp)
 *   - 0x3158610..0x3158658 (0x48 B): .text.lut_disp  (resolve_live_apply_mode)
 *   - 0x315A9A4..0x315AC48 (0x2A4 B):.text.lut_pb    (ap_bulk4063_post_lut, ap_lut_mem_alloc, send_bb_lut, ap_bb_set_lut/gamut/lookname)
 *   - 0x3196A54..0x3196CE0 (0x28C B):.text.lut_ei    (resolve_cine_ei_state, patch_iso_slog3, sync_ei_uipc)
 *   - 0x3185F4C..0x3186144 (0x1F8 B):.text.lut_ei2 + .rodata.lut_ei2 (k_ei_index_to_val, fill_iso_payload, lock_base_iso_high)
 *   - 0x8F5FFD0..0x8F5FFE0 (16 B):   g_lut_isp_state ([0]=bb_gamut_init, [1]=last_ei_base_iso, [2]=sent_on, [3]=reserved)
 */
#include <stdint.h>
#include "lut_uipc_abi.h"

typedef uint32_t u32;
typedef uint64_t u64;
typedef int32_t  s32;

extern s32  osal_valloc_msg_wait(u32 qid, void **msg, u32 sz, u32 tmo) __attribute__((visibility("hidden")));
extern s32  osal_snd_msg(u32 qid, void *msg) __attribute__((visibility("hidden")));
extern s32  osal_free_msg(u32 qid, void *msg) __attribute__((visibility("hidden")));
extern u32  ap_next_seq_token(void) __attribute__((visibility("hidden")));
extern void ap_uipc_trace(u32 cmd_id, const void *payload, u64 sz) __attribute__((visibility("hidden")));
extern s32  ap_infra_exec_wait(u32 dest, const void *cmd, u64 cmd_sz, u32 api_id, void *reply, u64 reply_sz) __attribute__((visibility("hidden")));
extern void ap_iso4029_exec(const void *a1, u32 *a2) __attribute__((visibility("hidden")));
extern void ap_bulk4063_detail(const u32 *input, u32 *status) __attribute__((visibility("hidden")));
extern void ap_model_lock(void) __attribute__((visibility("hidden")));
extern void ap_model_unlock(void) __attribute__((visibility("hidden")));
extern u32  ap_dmm62a_open(void) __attribute__((visibility("hidden")));
extern u32  ap_send_lut_dmm(u32 sel, u32 exist, u32 *out_h, u32 *out_sz) __attribute__((visibility("hidden")));
extern void ap_bb_send_wait(u32 qid, const void *req, u32 req_sz, void *rep, u32 rep_sz) __attribute__((visibility("hidden")));
extern u32  ap_bb_map_status(u32 raw) __attribute__((visibility("hidden")));

extern volatile u32 dword_8A8B0FC __attribute__((visibility("hidden")));
extern volatile u32 dword_8A8B114 __attribute__((visibility("hidden")));
extern volatile u64 qword_8A8B100 __attribute__((visibility("hidden")));
/* Live AP model globals (verified from SetLut_ctor 0x3231984 / ISO ctor 0x3222FEC / getters) */
extern volatile u32 g_shoot_mode         __attribute__((visibility("hidden"))); /* 0x7FDB4B8: 0..2=Photo, 3=Movie, 4..6=S&Q */
extern volatile u32 g_direct_rec         __attribute__((visibility("hidden"))); /* 0x7FE28D8: 0=Direct Rec ON (from Photo), 1=OFF */
extern volatile u32 g_still_movie_switch __attribute__((visibility("hidden"))); /* 0x8002328: 0=Still dial, 1=Movie/S&Q dial */
extern volatile u32 g_log_shooting       __attribute__((visibility("hidden"))); /* 0x7FEC770: 0=OFF, 1=FlexISO, 2=Cine EI Quick, 3=Cine EI */
extern volatile u32 g_setting_gamut    __attribute__((visibility("hidden"))); /* 0x7FEC798: 0=SG3.Cine, 1=SG3, 2=sub */
extern volatile u32 g_setting_gamut2   __attribute__((visibility("hidden"))); /* 0x7FEC7A0: sub gamut when primary==2 */
extern volatile u32 g_apply_lut        __attribute__((visibility("hidden"))); /* 0x7FEC7D8: Apply LUT (PRMID 1441) */
extern volatile u32 g_display_lut      __attribute__((visibility("hidden"))); /* 0x7FF1908: Display LUT (PRMID 2068: 0=ON, 1=OFF) */
extern volatile u32 g_iso              __attribute__((visibility("hidden"))); /* 0x7FEE2D8: setting_iso_sensitivity_t (0..41) */
extern volatile u32 g_base_iso[3]      __attribute__((visibility("hidden"))); /* 0x7FEE3C0/+8: PRMID 1636 (0=Low, 1=High) */
extern volatile u32 g_base_iso_switch_ei[3] __attribute__((visibility("hidden"))); /* 0x7FEE3E8/+8: PRMID 1637 (8..13 -> 1000..3200 EI) */
extern volatile u32 g_ei_auto[3]         __attribute__((visibility("hidden"))); /* 0x7FEE420/+8: PRMID 1638 (1..19 -> 200..12800 EI) */
extern volatile u32 g_ei_low[3]          __attribute__((visibility("hidden"))); /* 0x7FEE458/+8: PRMID 1639 (1..13 -> 200..3200 EI) */
extern volatile u32 g_ei_high[3]         __attribute__((visibility("hidden"))); /* 0x7FEE490/+8: PRMID 1640 (7..19 -> 800..12800 EI) */
extern volatile u32 g_picture_prof       __attribute__((visibility("hidden"))); /* 0x7FEEAC8: 0=OFF, 1..11=PP, 12..15=PPLUT1..4 */
extern volatile u32 g_select_lut         __attribute__((visibility("hidden"))); /* 0x7FEEAF8: 0=S-Log3, 1=s709, 2=709(800%), 3..18=User1..16 */
extern volatile u32 g_iso_pp_min         __attribute__((visibility("hidden"))); /* 0x802E948: PP min ISO (sub_290EA6C) */
extern volatile u32 g_iso_pp_max         __attribute__((visibility("hidden"))); /* 0x802E990: PP max ISO (sub_290EA94) */
extern volatile u32 g_iso_min            __attribute__((visibility("hidden"))); /* 0x802ED68: Auto ISO min (0..41) */
extern volatile u32 g_iso_max            __attribute__((visibility("hidden"))); /* 0x802EE40: Auto ISO max (0..41) */
extern volatile u32 g_exist_user_lut[]   __attribute__((visibility("hidden"))); /* 0x806A250: u32[16] */
extern volatile u32 g_user_lut_gamut[]   __attribute__((visibility("hidden"))); /* 0x806C3E8: u32[16] (1=SG3.Cine, 0=SG3) */
extern volatile u32 g_base_iso_high[7]   __attribute__((visibility("hidden"))); /* 0x806CF10/18/28: PRMID 8074 (20=ISO 3200) */
extern volatile u32 g_pplut_link[]       __attribute__((visibility("hidden"))); /* 0x806CF78: 4 slots, stride 0x38 (14 u32) */
extern volatile u32 g_ev_auto[3]         __attribute__((visibility("hidden"))); /* 0x806D168/+8: PRMID 8085 setting_latitude_auto (0..12) */
extern volatile u32 g_ev_low[3]          __attribute__((visibility("hidden"))); /* 0x806D198/+8: PRMID 8086 setting_latitude_low  (0..12) */
extern volatile u32 g_ev_high[3]         __attribute__((visibility("hidden"))); /* 0x806D1C8/+8: PRMID 8087 setting_latitude_high (0..12) */
/* Owned 4 x u32 zero-initialized BSS at 0x8F5FFD0: [0]=bb_gamut_init, [1]=last_ei_base_iso, [2]=sent_on, [3]=reserved */
extern volatile u32 g_lut_isp_state[4] __attribute__((visibility("hidden")));

#define MLUT_REMOTE_QID A7M4_MLUT_AP_REMOTE_QID
#define MLUT_CTL_MAGIC  A7M4_MLUT_CTL_MAGIC
#define INFRA_CP_DEST   0x90030001u
#define INFRA_BB_QID    0x92840747u

__attribute__((section(".text.lut_main"), noinline))
static void send_lut_words(u32 op, const u32 *src, u32 count, u32 *a2) {
    void *buf = 0;
    if (src && osal_valloc_msg_wait(MLUT_REMOTE_QID, &buf, 0x38u, 1u) == 0 && buf) {
        volatile u32 *m = (volatile u32 *)buf;
        m[0] = MLUT_CTL_MAGIC;
        m[1] = op;
        for (u32 i = 0u; i < 12u; ++i)
            m[2u + i] = (i < count) ? src[i] : 0u;
        if (osal_snd_msg(MLUT_REMOTE_QID, buf) != 0)
            (void)osal_free_msg(MLUT_REMOTE_QID, buf);
    }
    if (a2)
        *a2 = 0u;
}

/* Forward declaration for live apply_mode resolver in .text.lut_disp */
static u32 resolve_live_apply_mode(void);

/* sub_35E7A60 (SetDisplayLut) & sub_35E7A70 (ApplyLut):
 * Sends live CP apply_mode to CP op=2:
 *   0 = PPLUT1..4 (bake LUT into Rec out0 + Monitor out1..3)
 *   1 = Log Shooting ON + Display LUT ON  (Rec out0 pure S-Log3, Monitor out1..3 LUT)
 *   2 = Display LUT OFF / Log Shooting OFF (Rec out0 + Monitor out1..3 pure S-Log3) */
__attribute__((section(".text.lut_iso")))
void ap_lut_apply(const u32 *a1, u32 *a2) {
    (void)a1;
    u32 mode = resolve_live_apply_mode();
    send_lut_words(2u, &mode, 1u, a2);
}

/* sub_35E7A78: SetUserLut(a1, a2) -> resolves DMM 0x62A CP phys + off, sends {lo, hi, sz} to CP op=3 */
__attribute__((section(".text.lut_user")))
void ap_lut_set_user(const u32 *a1, u32 *a2) {
    u64 tmp[2] = { 0ULL, 0ULL };
    if (a1 && a1[2]) {
        tmp[0] = qword_8A8B100 + (u64)a1[3];
        tmp[1] = (u64)a1[4];
    }
    send_lut_words(3u, (const u32 *)tmp, 3u, a2);
}

/* Fill exact Sony 48-byte 0x4056 set_param_picture_profile_msg payload (msg+8..msg+55).
 * Matches sub_35E2430 byte-for-byte: on=1 -> PP8/PP9 S-Log3 + S-Gamut3.Cine(11)/S-Gamut3(10);
 * on=0 -> exact PP OFF defaults. */
__attribute__((section(".text.lut_isp"), noinline))
static void fill_pp_payload(uint8_t *p, u32 on, u32 gamut_cine) {
    for (u32 i = 0u; i < 48u; ++i)
        p[i] = 0u;
    p[16] = 1u;  /* msg+24: black_gamma_range = Middle */
    p[20] = 4u;  /* msg+28: knee_max_point    = 100% */
    p[21] = 1u;  /* msg+29: knee_sensitivity  = Mid */
    p[22] = 8u;  /* msg+30: knee_point        = 95% */
    p[27] = 2u;  /* msg+35: detail_bw_balance = Type3 */
    p[28] = 7u;  /* msg+36: detail_limit      = 7 */
    if (on) {
        p[0]  = gamut_cine ? 11u : 10u; /* msg+8:  color_mode = S-Gamut3.Cine(11) / S-Gamut3(10) */
        p[18] = 12u;                    /* msg+26: gamma      = S-Log3(12) */
        p[23] = 5u;                     /* msg+31: knee_slope = +5 (matches factory PP8/PP9) */
        p[25] = 0xF9u;                  /* msg+33: detail     = -7 (Sony PP8/PP9 default) */
        p[46] = 1u;                     /* msg+54: pp_enable  = ON */
    }
}

/* Forward declarations for Cine EI state & ISO patch in .text.lut_ei */
static u32  resolve_cine_ei_state(u32 *out_ei, u32 *out_base_iso);
static void patch_iso_slog3(uint8_t *p);
static void lock_base_iso_high(void);
static void sync_ei_after_lut(void);
static void sync_ei_after_param(const u32 *a1, u32 n);

/* Exact equivalent of sub_35E2EB0 (iso_sensitivity_convert_to_iso_speed): 0->0, 1..41->v+6 */
__attribute__((section(".text.lut_boot4"), noinline))
static u32 iso_to_wire(u32 v) {
    return ((v - 1u) < 41u) ? (v + 6u) : 0u;
}

/* Matches sub_35F6678: when on==0 and a factory Picture Profile (PP1..11) is active,
 * preserve g_iso_pp_min/g_iso_pp_max (e.g. PP8 ISO 800 floor) instead of zeroing to ISO 100. */
__attribute__((section(".text.lut_ei2"), noinline))
static void fill_iso_payload(uint8_t *p, u32 on) {
    *(u64 *)p = 0ULL;
    p[0] = iso_to_wire(g_iso);
    p[1] = iso_to_wire(g_iso_min);
    p[2] = iso_to_wire(g_iso_max);
    if (on) {
        patch_iso_slog3(p);
    } else if (g_picture_prof != 0u) {
        p[3] = iso_to_wire(g_iso_pp_min);
        p[4] = iso_to_wire(g_iso_pp_max);
    }
}

__attribute__((section(".text.lut_param"), noinline))
static void send_iso_uipc(u32 tok, u32 on) {
    union {
        u32 w[4];
        uint8_t b[16];
    } iso;
    iso.w[0] = 0x40290005u;
    iso.w[1] = tok;
    fill_iso_payload(&iso.b[8], on);
    ap_uipc_trace(0x4029u, &iso.b[8], 8u);
    (void)ap_infra_exec_wait(INFRA_CP_DEST, iso.b, 16u, 0u, 0, 0u);
}

__attribute__((section(".text.lut_isp"), noinline))
static void send_u32_infra(u32 cmd_id, u32 tok, u32 val) {
    u32 msg[3];
    msg[0] = (cmd_id << 16) | 5u;
    msg[1] = tok;
    msg[2] = val;
    ap_uipc_trace(cmd_id, &msg[2], 4u);
    (void)ap_infra_exec_wait(INFRA_CP_DEST, msg, 12u, 0u, 0, 0u);
}

__attribute__((section(".text.lut_isp"), noinline))
static void send_log_isp_uipc(u32 on, u32 gamut_cine) {
    u32 tok = ap_next_seq_token();
    if (on) {
        send_u32_infra(0x4010u, tok, 0u);    /* DRO = OFF (prevents shadow lift washout on S-Log3!) */
        send_u32_infra(0x402Fu, tok, 0xFFu); /* Creative Look = OFF (lets PP color_mode select S-Gamut3) */
    }
    union {
        u32 w[14];
        uint8_t b[56];
    } pp;
    pp.w[0] = 0x40560005u;
    pp.w[1] = tok;
    fill_pp_payload(&pp.b[8], on, gamut_cine);
    ap_uipc_trace(0x4056u, &pp.b[8], 48u);
    (void)ap_infra_exec_wait(INFRA_CP_DEST, pp.b, 56u, 0u, 0, 0u);
    send_iso_uipc(tok, on);
}

/* Live stateless check from AP model globals: returns 1 iff Movie/S&Q dial (not Photo/Direct-Rec)
 * AND (Log Shooting ON || PPLUT1..4). Mirrors Sony sub_35143C8 (switch!=0 && direct_rec!=0). */
static u32 resolve_rec_gamut(void);
__attribute__((section(".text.lut_param"), noinline))
static u32 is_log_isp_active(u32 *out_cine) {
    if (!g_still_movie_switch || !g_direct_rec || (g_shoot_mode - 3u) > 3u)
        return 0u;
    u32 pp = g_picture_prof;
    u32 log = g_log_shooting;
    if (!log && (pp - 12u) >= 4u)
        return 0u;
    if (out_cine) {
        /* Both user bake templates take Cine input. Look 5 converts it to
         * SG3 before the cube; Look 8 uses the identity matrix. */
        *out_cine = !log || resolve_rec_gamut() == 0u;
    }
    return 1u;
}

__attribute__((section(".text.lut_disp"), noinline))
static u32 resolve_live_apply_mode(void) {
    if (!is_log_isp_active(0))
        return 2u;
    if (!g_log_shooting)
        return 0u; /* PPLUT1..4 -> bake Rec out0 + Monitor out1..3 */
    return g_display_lut ? 2u : 1u; /* Log Shooting ON: Display LUT ON(0)->1 (Monitor-only), OFF(1)->2 */
}

__attribute__((section(".text.lut_live"), noinline))
static u32 sync_log_isp(const u32 *a1) {
    u32 cine = 1u;
    if (is_log_isp_active(&cine)) {
        send_log_isp_uipc(1u, cine);
        g_lut_isp_state[2] = 1u;
        return 1u;
    } else if (g_lut_isp_state[2]) {
        g_lut_isp_state[2] = 0u;
        if (a1[3] == 0u)
            send_log_isp_uipc(0u, 0u);
    }
    return 0u;
}

/* Hook at 0x35F4A74 (BL sub_37279DC inside sub_35F4968 single 0x4056): enforce S-Log3 if live Log Shooting active */
__attribute__((section(".text.lut_hooks")))
void ap_pp_hook(u32 cmd_id, uint8_t *payload, u64 sz) {
    u32 cine = 1u;
    if (is_log_isp_active(&cine) && payload && payload[46] == 0u)
        fill_pp_payload(payload, 1u, cine);
    ap_uipc_trace(cmd_id, payload, sz);
}

/* Hook at 0x35F5560 (BL sub_37279DC inside sub_35F5508 single 0x402F): force Creative Look OFF if live Log Shooting active */
__attribute__((section(".text.lut_hooks")))
void ap_cl_hook(u32 cmd_id, uint8_t *payload, u64 sz) {
    if (is_log_isp_active(0) && payload)
        payload[0] = 0xFFu;
    ap_uipc_trace(cmd_id, payload, sz);
}

/* Hook at 0x35F7CBC (BL sub_37279DC inside sub_35F7C64 single 0x4010 DRO): force DRO OFF if live Log Shooting active */
__attribute__((section(".text.lut_boot2")))
void ap_dro_hook(u32 cmd_id, uint8_t *payload, u64 sz) {
    if (is_log_isp_active(0) && payload)
        payload[0] = 0u;
    ap_uipc_trace(cmd_id, payload, sz);
}

/* Hook at 0x35EEE70 (BL sub_37279DC inside 0x35ED960 bulk 0x4063 sync on Boot / Photo->Movie / Playback->Rec):
 * buf = &s[2], sz = 0x884. Enforces DRO=OFF, Creative Look=OFF (+ zero sliders), PP=S-Log3, and 0x4029 Base ISO 800/3200 atomically! */
__attribute__((section(".text.lut_sync")))
void ap_bulk4063_hook(u32 cmd_id, uint8_t *buf, u64 sz) {
    lock_base_iso_high();
    u32 cine = 1u;
    if (is_log_isp_active(&cine) && buf && sz >= 0x710u) {
        buf[0xB0]  = 0u;    /* 0x4010 DRO = OFF (&s[46]) */
        patch_iso_slog3(buf + 0x198u); /* 0x4029 ISO (&s[104..105]): pp_min=20 (ISO 800), pp_max=41 */
        uint8_t *cl = buf + 0x1C0u;
        cl[0]  = 0xFFu;     /* 0x402F Creative Look = OFF (&s[114]) */
        cl[12] = 0u;        /* 0x4030 Contrast = 0 (&s[117]) */
        cl[24] = 0u;        /* 0x4031 Saturation = 0 (&s[120]) */
        cl[36] = 0u;        /* 0x4032 Sharpness = 0 (&s[123]) */
        uint8_t *hi = buf + 0x6DCu;
        hi[0]  = 0u;        /* 0x40F3 Highlights = 0 (&s[441]) */
        hi[12] = 0u;        /* 0x40F4 Shadows = 0 (&s[444]) */
        hi[24] = 0u;        /* 0x40F5 Fade = 0 (&s[447]) */
        hi[48] = 0u;        /* 0x40F7 Clarity = 0 (&s[453]) */
        if (buf[0x2A4u + 46u] == 0u)
            fill_pp_payload(buf + 0x2A4u, 1u, cine); /* 0x4056 PP (&s[171]) */
        /* Pre-send apply_mode (op=2 -> DesiredState_G+0x60 out_mlut_en) BEFORE CP runs 0x4063/0x446D7C
         * so even FHD 1080p splits out0 (S-Log3 Rec) & out1 (Monitor LUT) on Cold Boot / Playback->Rec! */
        ap_lut_apply(0, 0);
    }
    ap_uipc_trace(cmd_id, buf, sz);
}

__attribute__((section(".text.lut_boot4"), noinline))
static void send_boot_user_dmm(u32 handle) {
    u64 tmp[2] = { 0u, 0u };
    if (handle && handle == dword_8A8B0FC) {
        tmp[0] = qword_8A8B100;
        if (tmp[0])
            tmp[1] = 0xBB80u;
    }
    send_lut_words(3u, (const u32 *)tmp, 3u, 0);
}

__attribute__((section(".text.lut_iso3"), noinline))
static void ensure_dmm62a(void) {
    if (!dword_8A8B0FC || !dword_8A8B114)
        (void)ap_dmm62a_open();
}

__attribute__((section(".text.lut_boot1"), noinline))
static void restore_registered_user_lut(u32 sel) {
    /* The bulk snapshot can predate DMM setup. Repopulate the shared buffer
     * for the live slot after the bulk reply, including its 124-byte config. */
    u32 h = 0, sz = 0;
    ensure_dmm62a();
    u32 ok = ap_send_lut_dmm(sel, 1u, &h, &sz);
    send_boot_user_dmm(ok && sz >= 48000u + 124u ? h : 0u);
}

__attribute__((section(".text.lut_isp"), noinline))
static void ensure_boot_user_lut(u32 sel, u32 ex) {
    if (sel > 2u && ex == 1u)
        restore_registered_user_lut(sel);
}

__attribute__((section(".text.lut_boot5"), noinline))
static u32 resolve_live_sel(void) {
    u32 pp = g_picture_prof;
    return (!g_log_shooting && pp - 12u < 4u) ? g_pplut_link[(pp - 12u) * 14u] : g_select_lut;
}

__attribute__((section(".text.lut_boot6"), noinline))
static u32 resolve_live_ex(u32 idx) {
    return (idx < 16u) ? g_exist_user_lut[idx] : 0u;
}

__attribute__((section(".text.lut_main"), noinline))
static u32 resolve_slot_gamut(u32 idx) {
    return resolve_live_ex(idx) == 1u ? g_user_lut_gamut[idx] : 1u;
}

__attribute__((section(".text.lut_boot1"), noinline))
static u32 resolve_rec_gamut(void) {
    u32 g = g_setting_gamut;
    return (g == 2u) ? g_setting_gamut2 : g;
}

__attribute__((section(".text.lut_iso2"), noinline))
static void fill_bulk_lut_a1(u32 *a1, u32 en) {
    u32 sel = resolve_live_sel();
    u32 idx = sel - 3u;
    u32 ex  = resolve_live_ex(idx);
    a1[0]  = sel;
    a1[1]  = ex;
    a1[2]  = 0u;
    a1[3]  = g_picture_prof;
    a1[4]  = g_log_shooting;
    a1[5]  = 0u;
    a1[6]  = resolve_slot_gamut(idx);
    a1[7]  = 0u;
    a1[8]  = 0u;
    a1[9]  = en;
    a1[10] = 0u;
    a1[11] = 0u;
}

__attribute__((section(".text.lut_boot2"), noinline))
static void send_apply_lut_cur(u32 en) {
    g_lut_isp_state[2] = en;
    ap_lut_apply(0, 0);
}

__attribute__((section(".text.lut_boot3"), noinline))
static void send_boot_lut(void) {
    u32 a1[12];
    u32 en = is_log_isp_active(0);
    fill_bulk_lut_a1(a1, en);
    a1[7] = resolve_rec_gamut(); /* exact SetLut_ctor polarity: 0=S-Gamut3.Cine, 1=S-Gamut3 */
    if (en)
        ensure_boot_user_lut(a1[0], a1[1]);
    send_apply_lut_cur(en);
    send_lut_words(1u, a1, 12u, 0);
    sync_ei_after_lut();
}

/* Hook at 0x359EFB4 (BL ap_Imaging_SetBulkSettings4063_Detail inside ap_Imaging_SetBulkSettings4063):
 * Runs on Cold Boot, Sleep-Wake, Photo<->Movie/S&Q, and Playback->Rec.
 * After the bulk reply, restore the live slot and replay LUT1 op=3/2/1. */
__attribute__((section(".text.lut_pb")))
void ap_bulk4063_post_lut(const u32 *input, u32 *status) {
    ap_bulk4063_detail(input, status);
    if (input)
        send_boot_lut();
}

/* sub_35E7A68: SetLutParam(a1, a2) -> syncs CP S-Log3 ISP (0x4010+0x402F+0x4056+0x4029),
 * live Display/PPLUT apply_mode (op=2), and sends 'LUT1' op=1. SetUserLut owns the DMM transfer. */
__attribute__((section(".text.lut_bulk")))
void ap_lut_set_param(const u32 *a1, u32 *a2) {
    u32 n = 12u;
    if (a1) {
        if (!sync_log_isp(a1))
            n = 9u; /* zero-pads en(a1[9])=0, is_pp=0, smode=0 in send_lut_words */
        ap_lut_apply(a1, 0);
    }
    send_lut_words(1u, a1, n, a2);
    sync_ei_after_param(a1, n);
}

/* Hook at 0x321C5A0 (sequence_lut_memory_alloc::run, sid=450):
 * Ensure DMM 0x62A is open on cold boot straight into Playback. */
__attribute__((section(".text.lut_pb")))
u32 ap_lut_mem_alloc(void) {
    ensure_dmm62a();
    return (dword_8A8B0FC && dword_8A8B114) ? 1u : 0u;
}

__attribute__((section(".text.lut_pb"), noinline))
static u32 send_bb_lut(u32 cmd_id, u32 req_sz, u32 w2, u32 w3, u32 w4, u32 *a2) {
    u32 req[5];
    u32 rep[3] = { 0u, 0u, 0u };
    req[0] = (cmd_id << 16) | 0x200Du;
    req[1] = 0x80010000u | req_sz;
    req[2] = w2;
    req[3] = w3;
    req[4] = w4;
    ap_bb_send_wait(INFRA_BB_QID, req, req_sz, rep, 12u);
    u32 st = ap_bb_map_status(rep[2]);
    if (a2)
        *a2 = st;
    return st;
}

/* Hook at 0x35BF0D4 (video_set_base_setting, API 51) -> A7M4 CP 0x200D/0x0162 (12 B SetLut).
 * Aligns with stock A7C II 0x34EBABC mapped to A7M4 mode_t (0x3489E00: 3=Rec Movie,
 * 4=Still Playback incl. MP4 preview, 5/6=Movie Playback) && system_mode in {11,12}. */
__attribute__((section(".text.lut_pb")))
void ap_bb_set_lut(const u32 *a1, u32 *a2) {
    u32 en = (a1 && a1[0] == 0u &&
              (a1[2] == 3u || ((a1[2] - 4u) <= 2u && (a1[3] - 11u) <= 1u))) ? 1u : 0u;
    (void)send_bb_lut(0x0162u, 12u, en ? 0x01010100u : 0u, 0u, 0u, a2);
}

/* Hook at 0x35BF0F4 (video_set_lookname_procam, API 55) -> A7M4 CP 0x200D/0x0166 (10 B SetInputGamut).
 * Aligns with stock A7C II 0x34EBC5C: a1[0]==0 -> SG3.Cine(1), a1[0]==1 -> SG3(0). */
__attribute__((section(".text.lut_pb")))
void ap_bb_set_gamut(const u32 *a1, u32 *a2) {
    if (!a1 || a1[0] > 1u) {
        if (a2)
            *a2 = 0u;
        return;
    }
    if (send_bb_lut(0x0166u, 10u, a1[0] ^ 1u, 0u, 0u, a2) == 0u)
        g_lut_isp_state[0] = 1u;
}

/* Hook at 0x35BF0E4 (video_set_disp_lut_procam, API 53) -> A7M4 CP 0x200D/0x0165 (20 B SetLookname).
 * Ensures CP AsyncData+1528 (InputGamut, boot=2) is initialized via 0x0166 before first 0x0165.
 * Distinguishes HQ User LUT (has 124B L3D_REG tail -> send sz=48124) from non-HQ SD-card 48000B
 * .cube (no 124B tail -> send sz=48000) while never reading uninitialized a1[4..6] when a1[2]!=0. */
__attribute__((section(".text.lut_pb")))
void ap_bb_set_lookname(const u32 *a1, u32 *a2) {
    if (!a1) {
        if (a2)
            *a2 = 0u;
        return;
    }
    if (!g_lut_isp_state[0] &&
        send_bb_lut(0x0166u, 10u, resolve_rec_gamut() == 0u ? 1u : 0u, 0u, 0u, 0) == 0u)
        g_lut_isp_state[0] = 1u;
    u32 cat_name = 0x0100u; /* cat=0, name=1 (S-Log3 THRU) */
    u32 handle = 0u, sz = 0u;
    u32 sel = a1[0];
    if (sel == 1u) {
        cat_name = 0x0300u; /* cat=0, name=3 (s709) */
    } else if (sel == 2u) {
        cat_name = 0x0200u; /* cat=0, name=2 (709-800%) */
    } else if (sel >= 3u && a1[1] != 0u) {
        u32 sz2 = a1[2];
        u32 is_hq = (sz2 == 48124u || sz2 == 48128u ||
                     (sz2 == 0u && a1[4] == 48000u && a1[5] == 48000u && a1[6] == 124u));
        if (is_hq || sz2 == 48000u) {
            cat_name = 0x0001u; /* cat=1 (User LUT), name=0 */
            handle = a1[1];
            sz = is_hq ? 48124u : 48000u;
        }
    }
    (void)send_bb_lut(0x0165u, 20u, cat_name, handle, sz, a2);
}

/* Model EI index (0..25) -> actual EI numeric value (verified from convert_model_exposure_index @ 0x2E8E9D4). */
static const uint16_t k_ei_index_to_val[26] __attribute__((section(".rodata.lut_ei2"))) = {
    160u,   200u,   250u,   320u,   400u,   500u,   640u,   800u,
    1000u,  1250u,  1600u,  2000u,  2500u,  3200u,  4000u,  5000u,
    6400u,  8000u,  10000u, 12800u, 16000u, 20000u, 25600u, 32000u,
    40000u, 51200u,
};

/* Live Cine EI / Cine EI Quick resolver from AP model globals.
 * Returns 1 iff Movie/S&Q dial (not Photo/Direct-Rec) AND g_log_shooting in {2=Quick, 3=Cine EI}. */
__attribute__((section(".text.lut_ei"), noinline))
static u32 resolve_cine_ei_state(u32 *out_ei, u32 *out_base_iso) {
    u32 log = g_log_shooting;
    if (!is_log_isp_active(0) || (log != 2u && log != 3u))
        return 0u;
    u32 idx, base_iso;
    if (log == 2u) {
        idx = g_ei_auto[0];
        u32 sw = g_base_iso_switch_ei[0];
        if (sw < 8u || sw > 13u)
            sw = 13u; /* default switch threshold: 3200 EI */
        base_iso = (idx >= sw) ? 3200u : 800u;
    } else {
        u32 high = (g_base_iso[0] == 1u) ? 1u : 0u;
        idx = high ? g_ei_high[0] : g_ei_low[0];
        base_iso = high ? 3200u : 800u;
    }
    if (idx >= 26u)
        idx = (base_iso == 3200u) ? 13u : 7u;
    if (out_ei)
        *out_ei = (u32)k_ei_index_to_val[idx];
    if (out_base_iso)
        *out_base_iso = base_iso;
    return 1u;
}

/* Patch 0x4029 ISO payload (6 bytes: [0]=iso, [1]=auto_min, [2]=auto_max, [3]=pp_min, [4]=pp_max, [5]=0).
 *   - Cine EI / Cine EI Quick: locks physical sensor ISO to Base ISO 800 (wire 20) or 3200 (wire 26).
 *   - Flexible ISO / PPLUT1..4: sets S-Log3 Base ISO floor pp_min=20 (ISO 800), pp_max=41 (ISO 102400). */
__attribute__((section(".text.lut_ei"), noinline))
static void patch_iso_slog3(uint8_t *p) {
    u32 base_iso = 800u;
    if (resolve_cine_ei_state(0, &base_iso)) {
        uint8_t bw = (base_iso == 3200u) ? 26u : 20u;
        p[0] = bw;
        p[1] = bw;
        p[2] = bw;
        p[3] = bw;
        p[4] = 41u;
        return;
    }
    if (p[1] && p[1] < 20u)
        p[1] = 20u; /* auto_min >= ISO 800 */
    if (p[2] && p[2] < 20u)
        p[2] = 20u; /* auto_max >= ISO 800 */
    p[3] = 20u;     /* pp_min = ISO 800 (CP Base ISO) */
    p[4] = 41u;     /* pp_max = ISO 102400 (matches factory PP8) */
}

/* Lock High Base ISO model value + shadow copies (PRMID 8074: 0x806CF10/18/28) to 20 (ISO 3200)
 * under Sony's reentrant model_lock (0x2EE71E8 / 0x2EE6EC4), clamp g_base_iso (PRMID 1636) to 0/1
 * so g_base_iso==2 never hits __noreturn sub_364BADC (0x1C0FC3C/0x1BAE630/0x1BE892C), clamp out-of-range
 * NVRAM SwitchEI / EI_Auto / EI_Low / EI_High values into the valid 800/3200 EI ranges, and keep
 * PRMID 8085/8086/8087 latitude offsets valid (fixes Cine EI Quick '-' & blank HUD). */
__attribute__((section(".text.lut_ei2"), noinline))
static void lock_base_iso_high(void) {
    ap_model_lock();
    g_base_iso_high[0] = 20u;
    g_base_iso_high[2] = 20u;
    g_base_iso_high[6] = 20u;
    if (g_base_iso[0] > 1u) {
        g_base_iso[0] = 0u;
        g_base_iso[2] = 0u;
    }
    u32 sw = g_base_iso_switch_ei[0];
    if (sw - 8u > 5u) {
        sw = 13u;
        g_base_iso_switch_ei[0] = 13u;
        g_base_iso_switch_ei[2] = 13u;
    }
    u32 ea = g_ei_auto[0];
    if (ea - 1u >= 19u) {
        ea = 7u;
        g_ei_auto[0] = 7u;
        g_ei_auto[2] = 7u;
    }
    u32 el = g_ei_low[0];
    if (el - 1u >= 13u) {
        el = 7u;
        g_ei_low[0] = 7u;
        g_ei_low[2] = 7u;
    }
    u32 eh = g_ei_high[0];
    if (eh - 7u >= 13u) {
        eh = 13u;
        g_ei_high[0] = 13u;
        g_ei_high[2] = 13u;
    }
    u32 eva = (ea < sw) ? (ea - 1u) : (ea - 7u);
    g_ev_auto[0] = eva;
    g_ev_auto[2] = eva;
    g_ev_low[0]  = el - 1u;
    g_ev_low[2]  = el - 1u;
    g_ev_high[0] = eh - 7u;
    g_ev_high[2] = eh - 7u;
    ap_model_unlock();
}

__attribute__((section(".text.lut_ei"), noinline))
static void sync_ei_uipc(u32 sync_iso, u32 *a2) {
    lock_base_iso_high();

    u32 ei = 800u, base_iso = 800u;
    u32 active = resolve_cine_ei_state(&ei, &base_iso);
    u32 prev = g_lut_isp_state[1];
    if (active) {
        g_lut_isp_state[1] = base_iso;
        if (sync_iso && prev != base_iso)
            send_iso_uipc(ap_next_seq_token(), 1u);
        u32 msg[3] = { 1u, ei, base_iso };
        send_lut_words(A7M4_MLUT_OP_SET_EI_GAIN, msg, 3u, a2);
    } else if (prev != 0u || a2 != 0) {
        g_lut_isp_state[1] = 0u;
        if (sync_iso && prev != 0u)
            send_iso_uipc(ap_next_seq_token(), is_log_isp_active(0));
        u32 msg[3] = { 0u, 800u, 800u };
        send_lut_words(A7M4_MLUT_OP_SET_EI_GAIN, msg, 3u, a2);
    }
}

__attribute__((section(".text.lut_iso"), noinline))
static void sync_ei_after_lut(void) {
    sync_ei_uipc(0u, 0);
}

__attribute__((section(".text.lut_iso"), noinline))
static void sync_ei_after_param(const u32 *a1, u32 n) {
    /* Exiting Cine EI to Log OFF while PP1..11 (a1[3]!=0) is saved skips send_log_isp_uipc(0,0);
     * pass sync_iso=1 so CP physical ISO unlocks from wire 20/26 back to user ISO + PP floor. */
    u32 unlock_iso = (n == 9u && a1 && a1[3] != 0u) ? 1u : 0u;
    sync_ei_uipc(unlock_iso, 0);
}

/* Hook at 0x35F66FC (BL sub_37279DC inside sub_35F6678 single 0x4029 ISO):
 * Clamp EI/BaseISO state and patch physical Base ISO wire (20/26) before 0x4029 executes. */
__attribute__((section(".text.lut_iso4")))
void ap_iso_hook(u32 cmd_id, uint8_t *payload, u64 sz) {
    if (is_log_isp_active(0)) {
        lock_base_iso_high();
        if (payload && sz >= 5u)
            patch_iso_slog3(payload);
    }
    ap_uipc_trace(cmd_id, payload, sz);
}

/* Hook at 0x35A0974 (BL sub_35F6678 inside sub_35A094C):
 * Push 'LUT1' op=4 EIGAIN strictly AFTER synchronous 0x4029 WaitReply completes so crossing the
 * Base 800<->3200 threshold never flashes monitor brightness ahead of sensor ISO switch. */
__attribute__((section(".text.lut_iso3")))
void ap_iso_post_hook(const void *a1, u32 *a2) {
    ap_iso4029_exec(a1, a2);
    if (is_log_isp_active(0) || g_lut_isp_state[1])
        sync_ei_after_lut();
}

/* Hook at 0x35E7C68 (ap_Stub_SetExposureIndex): drives physical Base ISO (800/3200) + CP MLUT EIGAIN. */
__attribute__((section(".text.lut_iso")))
void ap_ei_set(const u32 *a1, u32 *a2) {
    (void)a1;
    sync_ei_uipc(1u, a2);
}
