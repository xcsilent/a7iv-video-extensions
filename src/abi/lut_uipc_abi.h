/* Single source of truth for AP <-> CP VFX MLUT ('LUT1') UIPC ABI. */
#ifndef A7M4_LUT_UIPC_ABI_H
#define A7M4_LUT_UIPC_ABI_H

#define A7M4_MLUT_CP_LOCAL_QID    0x02AE085Au
#define A7M4_MLUT_AP_REMOTE_QID   0x92AE085Au
#define A7M4_MLUT_CTL_MAGIC       0x4C555431u /* 'LUT1' */
#define A7M4_MLUT_CONFIG_ENABLE   0x4C334443u /* 'L3DC' internal Task 160 DMA+enable */
#define A7M4_MLUT_MSG_BYTES       0x38u       /* 56 bytes (14 x u32) */

#define A7M4_MLUT_OP_SET_PARAM    1u
#define A7M4_MLUT_OP_APPLY_MODE   2u
#define A7M4_MLUT_OP_SET_USER_LUT 3u
/* op=4 SetEiGain payload: msg[2]=active (0/1), msg[3]=ei (160..51200), msg[4]=base_iso (800 or 3200) */
#define A7M4_MLUT_OP_SET_EI_GAIN  4u

#define A7M4_MLUT_USER_BYTES      0xBB80u     /* 48,000 B exact 17^3 L3D payload */
#define A7M4_MLUT_USER_WORDS      (A7M4_MLUT_USER_BYTES / 4u)
#define A7M4_MLUT_CONFIG_BYTES    124u
#define A7M4_MLUT_CONFIG_WORDS    (A7M4_MLUT_CONFIG_BYTES / 4u)

#endif /* A7M4_LUT_UIPC_ABI_H */
