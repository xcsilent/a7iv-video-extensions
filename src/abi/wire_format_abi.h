/* Single source of truth for AP <-> CP 0x4000 extended movie format wire ABI. */
#ifndef A7M4_WIRE_FORMAT_ABI_H
#define A7M4_WIRE_FORMAT_ABI_H

#define A7M4_CP_PROTOCOL_ABI      138u
#define A7M4_CP_PROTOCOL_BUILD    0x4B3236EFu
#define A7M4_CP_RAWFMT_BUILD      0x4B3236F0u
#define A7M4_CP_TRACE_ABI         139u
#define A7M4_CP_TRACE_BUILD       0x4B3236CEu

#define A7M4_WIRE_FULL_MAGIC      0x4C4C4655u /* "FULL" */
#define A7M4_WIRE_TAG_BASE        0xA5u       /* extended profile wire tag range: 0xA5..0xB0 */
#define A7M4_WIRE_TAG_35K_32_S35  0xA5u       /* 3456x2304, mode 0x0823 PAL50/NTSC60 S35 3:2 (1.50x) */
#define A7M4_WIRE_TAG_4K_FULL     0xA6u       /* 3840x2160, mode 0x5002 */
#define A7M4_WIRE_TAG_35K_OG      0xA7u       /* 3456x2304, mode 0x5002 (Full-Frame Open Gate) */
#define A7M4_WIRE_TAG_35K_HD      0xA8u       /* 1920x1080, mode 0x5002 */
#define A7M4_WIRE_TAG_58K_4K      0xA9u       /* 3840x2160, mode 0x0882 PAL50 */
#define A7M4_WIRE_TAG_58K_HD      0xAAu       /* 1920x1080, mode 0x0882 PAL50 */
#define A7M4_WIRE_TAG_S35_4K_32   0xABu       /* 3840x2560, mode 0x0822 PAL50 S35 4K 3:2 (1.395x) */
#define A7M4_WIRE_TAG_S35_4K_OG   A7M4_WIRE_TAG_S35_4K_32 /* legacy alias */
#define A7M4_WIRE_TAG_32K_100P    0xACu       /* 3200x1792, mode 0x5220 PAL100 2x2 (1.095x) */
#define A7M4_WIRE_TAG_58K_4K_NTSC   0xADu       /* 3840x2160, mode 0x0882 NTSC 47.952p (48000/1001) */
#define A7M4_WIRE_TAG_58K_HD_NTSC   0xAEu       /* 1920x1080, mode 0x0882 NTSC 47.952p (48000/1001) */
#define A7M4_WIRE_TAG_32K_96P_NTSC  0xAFu       /* 3200x1792, mode 0x5220 NTSC 95.904p (96000/1001) */
#define A7M4_WIRE_TAG_S35_4K_32_NTSC 0xB0u      /* 3840x2560, mode 0x0822 NTSC 47.952p S35 4K 3:2 (1.395x) */

#define A7M4_LIBMPR_OG_FLAG_VA       0x0045EE80ULL
#define A7M4_LIBMPR_PB_WH_VA         0x0045EE84ULL
#define A7M4_LIBMPR_NTSC_FPS_FLAG_VA 0x0045EE88ULL

#endif /* A7M4_WIRE_FORMAT_ABI_H */
