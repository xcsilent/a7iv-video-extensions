/* Single source of truth for Custom Creative Look (.clk v1) container,
 * AP plugin menu/string IDs, /cert/clk storage paths, and Phase-2 CP DRAM ABI.
 */
#ifndef A7IV_CLK_ABI_H
#define A7IV_CLK_ABI_H

#include <stdint.h>

/* ---------- 2,560-byte .clk v1 Binary Container (matches tools/clk/clk_format.py) ---------- */
#define A7IV_CLK_MAGIC              0x314B4C43u /* "CLK1" little-endian */
#define A7IV_CLK_VERSION            1u
#define A7IV_CLK_FILE_SIZE          2560u       /* 0xA00 = 5 * 512 B sectors */
#define A7IV_CLK_HW_PROFILE_A7IV    0x0704u     /* ILCE-7M4 / A7IV (BIONZ XR) */

#define A7IV_CLK_FLAG_DEVGMA        (1u << 0)
#define A7IV_CLK_FLAG_DEVLMX        (1u << 1)
#define A7IV_CLK_FLAG_DEVLUT        (1u << 2)
#define A7IV_CLK_FLAG_DEVLUT_SD     (1u << 3)
#define A7IV_CLK_FLAG_CC1           (1u << 4)   /* Enable 3x8 CC1 illuminant deltas */
#define A7IV_CLK_FLAG_LMX_3ILLUM    (1u << 5)   /* 1=independent B/A1/A2; 0=replicate bank 0 */
#define A7IV_CLK_FLAG_MONOCHROME    (1u << 6)   /* Clean BW/Sepia chroma suppression */
#define A7IV_CLK_FLAG_SLIDERS       (1u << 7)   /* Apply sliders[8] defaults per slider_mask */
#define A7IV_CLK_FLAGS_ALL_STILL    (A7IV_CLK_FLAG_DEVGMA | A7IV_CLK_FLAG_DEVLMX | A7IV_CLK_FLAG_DEVLUT)

#define A7IV_CLK_NAME_BYTES         24u
#define A7IV_CLK_SLIDER_COUNT       8u
#define A7IV_CLK_CC1_ILLUMS         3u
#define A7IV_CLK_CC1_COEFFS         24u   /* 3 illuminants (B, A1-B, A2-B) * 8 int16 */
#define A7IV_CLK_CC1_BYTES          48u
#define A7IV_CLK_DEVLMX_ILLUMS      3u
#define A7IV_CLK_DEVLMX_SECTORS     16u
#define A7IV_CLK_DEVLMX_COEFFS      288u  /* 3 illuminants * 16 sectors * 6 int16 Q10 */
#define A7IV_CLK_DEVLMX_BYTES       576u
#define A7IV_CLK_DEVGMA_BYTES       572u
#define A7IV_CLK_DEVLUT_NODES       405u  /* 5 * 9 * 9 */
#define A7IV_CLK_DEVLUT_BYTES       1215u /* int8[3][405] */

typedef struct __attribute__((packed)) {
    uint32_t magic;                                       /* +0x000: "CLK1" */
    uint16_t version;                                     /* +0x004: 1 */
    uint16_t flags;                                       /* +0x006: bit0=Gma..bit7=Sliders */
    char     name[A7IV_CLK_NAME_BYTES];                   /* +0x008: UTF-8 display name (NUL-padded) */
    uint16_t hw_profile;                                  /* +0x020: 0x0704 = A7IV */
    uint8_t  base_look_id;                                /* +0x022: fallback native Creative Look & EXIF baseline */
    uint8_t  gain_y;                                      /* +0x023: Q7 luma gain (128 = 1.0) */
    uint8_t  gain_c;                                      /* +0x024: Q7 chroma gain (128 = 1.0) */
    uint8_t  default_strength;                            /* +0x025: 0..100 (0 or 100 = full) */
    uint8_t  slider_mask;                                 /* +0x026: bit0..7 enable sliders[0..7] defaults */
    int8_t   sliders[A7IV_CLK_SLIDER_COUNT];              /* +0x027: Contrast..Clarity defaults */
    uint8_t  reserved[13];                                /* +0x02F: zero-padded */
    uint32_t crc32;                                       /* +0x03C: IEEE CRC-32 of [0..60) + [64..2560) */
    int16_t  cc1[A7IV_CLK_CC1_ILLUMS][8];                 /* +0x040: 3x8 int16 (B, A1-B, A2-B) = 48 B */
    int16_t  devlmx[A7IV_CLK_DEVLMX_ILLUMS][96];          /* +0x070: 3x16x6 int16 Q10 (B/A1/A2) = 576 B */
    uint8_t  devgma[A7IV_CLK_DEVGMA_BYTES];               /* +0x2B0: 129*u32 + 12*u8 shift + 44 B tail = 572 B */
    int8_t   devlut[3][A7IV_CLK_DEVLUT_NODES];            /* +0x4EC: planar dY/dCb/dCr [-64,+63] = 1215 B */
    uint8_t  pad[85];                                     /* +0x9AB: zero pad -> total 2560 B (0xA00) */
} a7iv_clk_recipe_v1_t;

_Static_assert(sizeof(a7iv_clk_recipe_v1_t) == A7IV_CLK_FILE_SIZE, "a7iv_clk_recipe_v1_t must be 2560 B");

/* ---------- Optional 1,312-byte Trailing Custom Icon Chunk ("CLKI" v1) ---------- */
#define A7IV_CLK_ICON_MAGIC            0x494B4C43u /* "CLKI" little-endian */
#define A7IV_CLK_ICON_VERSION          1u
#define A7IV_CLK_ICON_FMT_IDX4_DUAL    0u          /* 4-bit 16-color dual RGBA4444 palette */
#define A7IV_CLK_ICON_W                70u
#define A7IV_CLK_ICON_H                35u
#define A7IV_CLK_ICON_STRIDE           80u         /* 16-px aligned GRM Bitmap width */
#define A7IV_CLK_ICON_XOFF             5u          /* Centered: (80 - 70) / 2 */
#define A7IV_CLK_ICON_PIXEL_BYTES      ((A7IV_CLK_ICON_W * A7IV_CLK_ICON_H) / 2u) /* 1,225 B */
#define A7IV_CLK_ICON_PAYLOAD_BYTES    1296u       /* 32 + 32 + 1225 + 7 */
#define A7IV_CLK_ICON_CHUNK_SIZE       1312u       /* 0x520 (16 B header + 1,296 B payload) */
#define A7IV_CLK_FILE_WITH_ICON_SIZE   (A7IV_CLK_FILE_SIZE + A7IV_CLK_ICON_CHUNK_SIZE) /* 3,872 B */
#define A7IV_CLK_FILE_MAX_SIZE         A7IV_CLK_FILE_WITH_ICON_SIZE

/* Stock Creative Look ST icon ResIDs (row[0] of 0x03FDE270, 70x35 RGBA4444) */
#define A7IV_CLK_STOCK_ST_ICON_NORM    0x02000713u
#define A7IV_CLK_STOCK_ST_ICON_SEL     0x0200093Bu

typedef struct __attribute__((packed)) {
    uint32_t magic;                                    /* +0x000: "CLKI" */
    uint8_t  version;                                  /* +0x004: 1 */
    uint8_t  format;                                   /* +0x005: 0 (4-bit dual RGBA4444) */
    uint8_t  width;                                    /* +0x006: 70 */
    uint8_t  height;                                   /* +0x007: 35 */
    uint32_t payload_bytes;                            /* +0x008: 1296 */
    uint32_t crc32;                                    /* +0x00C: IEEE CRC-32 of [0..12) + [16..1312) */
    uint16_t pal_norm[16];                             /* +0x010: Normal RGBA4444 palette (idx 0 = 0x0000) */
    uint16_t pal_sel[16];                              /* +0x030: Selected RGBA4444 palette (idx 0 = 0x0000) */
    uint8_t  pixels[A7IV_CLK_ICON_PIXEL_BYTES];        /* +0x050: high nibble=even x, low nibble=odd x */
    uint8_t  pad[7];                                   /* +0x519: zero pad to 16-byte alignment */
} a7iv_clk_icon_chunk_v1_t;

_Static_assert(sizeof(a7iv_clk_icon_chunk_v1_t) == A7IV_CLK_ICON_CHUNK_SIZE, "a7iv_clk_icon_chunk_v1_t must be 1312 B");

/* ---------- Phase-2 CP DRAM 3-Bank Ring Control Block (allocated outside .stream) ---------- */
#define A7IV_CLK_CP_CTL_MAGIC       0x434C4B42u /* "CLKB" */
#define A7IV_CLK_CP_BANKS           3u          /* 3-bank ring prevents back-to-back OP_CHUNK tearing */
#define A7IV_CLK_GMA_SLOTS          8u          /* Per-TCB lock-free DevGma shadow pool */

typedef struct {
    uint32_t owner_tcb;                        /* 0=free, nonzero=owning task TCB VA (or core fallback) */
    uint32_t cache_seq;                        /* Last seq materialized (0=invalid) */
    uint32_t cache_orig;                       /* Last orig_tbl VA materialized */
    uint32_t cache_col;                        /* Last col materialized */
    uint8_t  shadow[A7IV_CLK_DEVGMA_BYTES];    /* 572 B DevGma shadow */
} a7iv_clk_gma_slot_t;

_Static_assert(sizeof(a7iv_clk_gma_slot_t) == 16u + A7IV_CLK_DEVGMA_BYTES, "gma slot size");

/* cp_diag_flags bitmask (SHM +0x1C) */
#define A7IV_CLK_DIAG_SLOT3_GATED   (1u << 0)   /* *(u8*)0x0122A57A == 0 observed (Slot 3 bypassed) */
#define A7IV_CLK_DIAG_GMA_SHIFT_MM  (1u << 1)   /* orig_tbl shift[12] != recipe shift[12] (bypassed) */
#define A7IV_CLK_DIAG_GMA_COL05     (1u << 2)   /* col < 6 (white_x=32768) resampled path executed */
#define A7IV_CLK_DIAG_SEQ_TORN      (1u << 3)   /* reader observed odd/changing seq and deferred */

typedef struct {
    uint32_t magic;            /* +0x00: "CLKB" */
    uint32_t version;          /* +0x04: 1 */
    uint32_t active;           /* +0x08: 0=off (stock Creative Look), 1=custom .clk active */
    uint32_t active_bank;      /* +0x0C: 0..2 active ring bank index */
    uint32_t seq;              /* +0x10: odd/even seqlock (even=stable, odd=commit/off in progress) */
    uint32_t active_crc32;     /* +0x14: crc32 of currently active recipe */
    uint32_t cp_applied_seq;   /* +0x18: written by CP after latching recipe into Slot 3 */
    uint32_t cp_diag_flags;    /* +0x1C: CP diagnostic status bitmask (A7IV_CLK_DIAG_*) */
    a7iv_clk_recipe_v1_t bank[A7IV_CLK_CP_BANKS]; /* +0x20: 3 x 2,560 B = 7,680 B ring buffers */
    /* CP-private reader caches & scratch (zeroed on init, owned by CC/CamDev reader tasks) */
    uint32_t lv_inval_seq;     /* Last seq that triggered LiveView cc_state[36]=0xFF */
    uint32_t slot3_rw;         /* Lock-free Slot 3 rw state: bit31=writer, bits[15:0]=readers */
    a7iv_clk_gma_slot_t gma_slots[A7IV_CLK_GMA_SLOTS]; /* 8 x 588 B per-TCB DevGma shadow pool */
    int8_t   devlut_stage[A7IV_CLK_DEVLUT_BYTES];      /* 1,215 B clamped pre-commit scratch */
    uint8_t  pad_tail[1];                              /* 4-byte struct size alignment */
} a7iv_clk_cp_shm_t;

_Static_assert(sizeof(a7iv_clk_cp_shm_t) ==
               0x20u + A7IV_CLK_CP_BANKS * A7IV_CLK_FILE_SIZE + 8u +
               A7IV_CLK_GMA_SLOTS * sizeof(a7iv_clk_gma_slot_t) +
               A7IV_CLK_DEVLUT_BYTES + 1u,
               "CP shm layout");

/* ---------- Phase-2 AP -> CP Chunked UIPC Protocol (over Task 160 / 0x92AE085A) ---------- */
#define A7IV_CLK_UIPC_MAGIC         A7IV_CLK_MAGIC /* 0x314B4C43u "CLK1" */
#define A7IV_CLK_UIPC_OP_OFF        0u             /* Deactivate custom .clk (restore stock) */
#define A7IV_CLK_UIPC_OP_CHUNK      1u             /* msg[2]=off, msg[3]=len(<=40), msg[4..13]=data */
#define A7IV_CLK_UIPC_OP_COMMIT     2u             /* msg[2]=crc32, msg[3]=flags -> flip active_bank */
#define A7IV_CLK_UIPC_CHUNK_BYTES   40u            /* 64 * 40 B = 2560 B exact */

/* AP OSAL UIPC function offsets inside appFw.so (verified 6.02, matches build_ap.py) */
#define A7IV_AP_OSAL_VALLOC_MSG_VA  0x01718130u
#define A7IV_AP_OSAL_SND_MSG_VA     0x017169C0u
#define A7IV_AP_OSAL_FREE_MSG_VA    0x01718450u

/* ---------- AP Plugin Storage & Menu ID Allocation ---------- */
#define A7IV_CLK_MAX_LOOKS          47u   /* Screen 217 max 48 rows: row[0]=hidden "--", row[1..47]=looks */
#define A7IV_CLK_MAX_CARD_FILES     45u   /* Screen 749 import list: row[0]=hidden, row[1]=All, row[2]=Sync, row[3..47]=files */

#define A7IV_CLK_STORE_DIR          "/cert/clk"
#define A7IV_CLK_STATE_PATH         "/cert/clk/active.state"
#define A7IV_CLK_SLOTS_CONF_PATH    "/cert/clk/slots.conf"
#define A7IV_CLK_CARD_REL_DIR       "PRIVATE/SONY/PRO/CLK"

#define A7IV_CLK_LOADER_PATH_LOG    "/log/liba7iv_loader.so"
#define A7IV_CLK_LOADER_PATH_USR    "/usr/lib/liba7iv_loader.so"
#define A7IV_CLK_PLUGIN_PATH_LOG    "/log/libclk.so"
#define A7IV_CLK_PLUGIN_PATH_USR    "/usr/lib/libclk.so"
#define A7IV_CLK_STATUS_PATH        "/tmp_wbshd/clk_status"
#define A7IV_CLK_STATUS_TMP         "/tmp_wbshd/clk_status.tmp"

/* Stock AP menu IDs in Exposure/Color -> Color/Tone (grp_id = 21) */
#define A7IV_CLK_STOCK_CL_RAW_PAGE  498u  /* 0x1F2 */
#define A7IV_CLK_STOCK_CL_UI_ID     486u
#define A7IV_CLK_STOCK_CL_PAGE_VA   0x05923B08u
#define A7IV_CLK_STOCK_CL_ROWS_VA   0x03FDE270u
#define A7IV_CLK_STOCK_CL_RESTR_VA  0x01C636C4u
#define A7IV_CLK_MAP_SEL_LOOK_VA    0x02E2FFDCu
#define A7IV_CLK_SLIDER_SLOT        0u    /* Reuses ST slot 0 (backed up & restored losslessly; FL2/FL3 slots 16/17 untouched) */
#define A7IV_CLK_CUSTOM_VAL_BASE    0x20u /* Custom row[k] value = 0x20 + (k - 1), mapped to slot 0 */

#define A7IV_CLK_STOCK_CL_ROWS        19u
#define A7IV_CLK_MERGED_STOCK_PREFIX  18u   /* row[0..17] = ST..SE + Custom Look 1..6 */
#define A7IV_CLK_MERGED_CUSTOM_OFF    A7IV_CLK_MERGED_STOCK_PREFIX /* custom .clk mirror rows at [18..64] */
#define A7IV_CLK_MERGED_OFF_IDX       (A7IV_CLK_MERGED_CUSTOM_OFF + A7IV_CLK_MAX_LOOKS) /* OFF at [65] */
#define A7IV_CLK_MERGED_ROWS_MAX      (A7IV_CLK_STOCK_CL_ROWS + A7IV_CLK_MAX_LOOKS)     /* 66 */
#define A7IV_CLK_ITEM_MERGED_BASE     5850u /* 5850..5896: mirror rows owned by parent=486 */

#define A7IV_CLK_SID_SLIDER           218u        /* scr7036_0030 (8-slider adjust) */
#define A7IV_CLK_SID_GUIDE            601u        /* In-Camera Guide overlay */
#define A7IV_CLK_SID_MAIN_MENU        726u        /* scr7001_1003 (Main1/Main2 + regular tabs) */
#define A7IV_CLK_SID_SUB_MENU         727u        /* scr7001_1004 (nested submenu) */
#define A7IV_CLK_GET_TOP_SCREEN_VA    0x01ED6CD8u /* uint32_t (*)(void *scr_mgr, uint32_t include_overlay) */
#define A7IV_CLK_SCR_MGR_OFF          0x180u      /* ScreenManager* inside Sony screen controllers */
#define A7IV_CLK_SCR_MGR_PREV_OFF     496u        /* *(u32*)(mgr + 496): previous/closed screen ID */
#define A7IV_CLK_MENU_TAB_IDX_VA      0x07FE6258u /* ext_menu_tab_idx (0..7) */
#define A7IV_CLK_MENU_TAB_TYPES_VA    0x07E59878u /* ext_menu_tab_types[8]: 1=Main1/2, 2=regular, 0=MyMenu */

/* New AP menu pages & UI IDs (disjoint from Extended Format 1589/1567 and RAW Rec 1591..1595 / 1568..1572) */
#define A7IV_CLK_PAGE_SELECT          1596u /* Screen 217 (scr7036_0029): Custom Creative Look */
#define A7IV_CLK_UI_SELECT            1573u
#define A7IV_CLK_ITEM_SELECT_BASE     5650u /* 5650..5697 (48 rows: 5650 hidden "--", 5651..5697 looks) */

#define A7IV_CLK_PAGE_MANAGE          1597u /* Screen 727 submenu: Manage Creative Look (2 items: Import, Delete) */
#define A7IV_CLK_UI_MANAGE            1574u

#define A7IV_CLK_PAGE_IMPORT_ENTRY    1598u /* Leaf entry inside Manage -> pushes Screen 727 Select Media (1602/1579) */
#define A7IV_CLK_UI_IMPORT_ENTRY      1575u

#define A7IV_CLK_PAGE_IMPORT_S1       1599u /* Screen 749 leaf inside Select Media: Slot 1 .clk list */
#define A7IV_CLK_UI_IMPORT_S1         1576u
#define A7IV_CLK_ITEM_IMPORT_S1_BASE  5710u /* 5710=hidden status, 5711=All, 5712=Sync, 5713..5731=files */

#define A7IV_CLK_PAGE_DELETE          1600u /* Screen 749 leaf inside Manage: Delete Creative Look from /cert/clk */
#define A7IV_CLK_UI_DELETE            1577u
#define A7IV_CLK_ITEM_DELETE_BASE     5760u /* 5760=hidden, 5761=Clear All, 5762..5808=imported looks */

#define A7IV_CLK_PAGE_IMPORT_S2       1601u /* Screen 749 leaf inside Select Media: Slot 2 .clk list */
#define A7IV_CLK_UI_IMPORT_S2         1578u
#define A7IV_CLK_ITEM_IMPORT_S2_BASE  5820u /* 5820=hidden status, 5821=All, 5822=Sync, 5823..5841=files */

#define A7IV_CLK_PAGE_MEDIA_SUB       1602u /* Screen 727 nested submenu: Select Media (Slot 1 / Slot 2) */
#define A7IV_CLK_UI_MEDIA_SUB         1579u

#define A7IV_CLK_PAGE_IMPORT          A7IV_CLK_PAGE_IMPORT_S1
#define A7IV_CLK_UI_IMPORT            A7IV_CLK_UI_IMPORT_S1
#define A7IV_CLK_ITEM_IMPORT_BASE     A7IV_CLK_ITEM_IMPORT_S1_BASE

/* Dynamic string ID range [0x0200FF80 .. 0x0200FFCF] (80 slots, disjoint from RAW 0xFFD0..0xFFEF & EXT 0xFFF1..0xFFFF) */
#define A7IV_CLK_STR_BASE             0x0200FF80u
#define A7IV_CLK_STR_COUNT            80u

#define A7IV_CLK_STR_SELECT_NONE      (A7IV_CLK_STR_BASE + 0u)
#define A7IV_CLK_STR_LOOK_BASE        (A7IV_CLK_STR_BASE + 1u)
#define A7IV_CLK_STR_TITLE_SELECT     (A7IV_CLK_STR_BASE + 48u)
#define A7IV_CLK_STR_TITLE_MANAGE     (A7IV_CLK_STR_BASE + 49u)
#define A7IV_CLK_STR_TITLE_MEDIA      (A7IV_CLK_STR_BASE + 50u)
#define A7IV_CLK_STR_TITLE_IMPORT     (A7IV_CLK_STR_BASE + 51u)
#define A7IV_CLK_STR_TITLE_DELETE     (A7IV_CLK_STR_BASE + 52u)
#define A7IV_CLK_STR_SLOT1            (A7IV_CLK_STR_BASE + 53u)
#define A7IV_CLK_STR_SLOT2            (A7IV_CLK_STR_BASE + 54u)
#define A7IV_CLK_STR_IMPORT_S1_ST     (A7IV_CLK_STR_BASE + 55u)
#define A7IV_CLK_STR_DELETE_STATUS    (A7IV_CLK_STR_BASE + 56u)
#define A7IV_CLK_STR_IMPORT_ALL       (A7IV_CLK_STR_BASE + 57u)
#define A7IV_CLK_STR_IMPORT_SYNC      (A7IV_CLK_STR_BASE + 58u)
#define A7IV_CLK_STR_DELETE_ALL       (A7IV_CLK_STR_BASE + 59u)
#define A7IV_CLK_STR_IMPORT_S2_ST     (A7IV_CLK_STR_BASE + 60u)
#define A7IV_CLK_STR_CARD_FILE_BASE   (A7IV_CLK_STR_BASE + 61u)
#define A7IV_CLK_MAX_CARD_UI_FILES    19u

/* ---------- Legacy A7M4_* aliases kept for unmodified existing business modules ---------- */
#define A7M4_CLK_MAGIC                A7IV_CLK_MAGIC
#define A7M4_CLK_VERSION              A7IV_CLK_VERSION
#define A7M4_CLK_FILE_SIZE            A7IV_CLK_FILE_SIZE
#define A7M4_CLK_HW_PROFILE_A7M4      A7IV_CLK_HW_PROFILE_A7IV
#define A7M4_CLK_FLAG_DEVGMA          A7IV_CLK_FLAG_DEVGMA
#define A7M4_CLK_FLAG_DEVLMX          A7IV_CLK_FLAG_DEVLMX
#define A7M4_CLK_FLAG_DEVLUT          A7IV_CLK_FLAG_DEVLUT
#define A7M4_CLK_FLAG_DEVLUT_SD       A7IV_CLK_FLAG_DEVLUT_SD
#define A7M4_CLK_FLAG_CC1             A7IV_CLK_FLAG_CC1
#define A7M4_CLK_FLAG_LMX_3ILLUM      A7IV_CLK_FLAG_LMX_3ILLUM
#define A7M4_CLK_FLAG_MONOCHROME      A7IV_CLK_FLAG_MONOCHROME
#define A7M4_CLK_FLAG_SLIDERS         A7IV_CLK_FLAG_SLIDERS
#define A7M4_CLK_FLAGS_ALL_STILL      A7IV_CLK_FLAGS_ALL_STILL
#define A7M4_CLK_NAME_BYTES           A7IV_CLK_NAME_BYTES
#define A7M4_CLK_SLIDER_COUNT         A7IV_CLK_SLIDER_COUNT
#define A7M4_CLK_CC1_ILLUMS           A7IV_CLK_CC1_ILLUMS
#define A7M4_CLK_CC1_COEFFS           A7IV_CLK_CC1_COEFFS
#define A7M4_CLK_CC1_BYTES            A7IV_CLK_CC1_BYTES
#define A7M4_CLK_DEVLMX_ILLUMS        A7IV_CLK_DEVLMX_ILLUMS
#define A7M4_CLK_DEVLMX_SECTORS       A7IV_CLK_DEVLMX_SECTORS
#define A7M4_CLK_DEVLMX_COEFFS        A7IV_CLK_DEVLMX_COEFFS
#define A7M4_CLK_DEVLMX_BYTES         A7IV_CLK_DEVLMX_BYTES
#define A7M4_CLK_DEVGMA_BYTES         A7IV_CLK_DEVGMA_BYTES
#define A7M4_CLK_DEVLUT_NODES         A7IV_CLK_DEVLUT_NODES
#define A7M4_CLK_DEVLUT_BYTES         A7IV_CLK_DEVLUT_BYTES
#define A7M4_CLK_ICON_MAGIC           A7IV_CLK_ICON_MAGIC
#define A7M4_CLK_ICON_VERSION         A7IV_CLK_ICON_VERSION
#define A7M4_CLK_ICON_FMT_IDX4_DUAL   A7IV_CLK_ICON_FMT_IDX4_DUAL
#define A7M4_CLK_ICON_W               A7IV_CLK_ICON_W
#define A7M4_CLK_ICON_H               A7IV_CLK_ICON_H
#define A7M4_CLK_ICON_STRIDE          A7IV_CLK_ICON_STRIDE
#define A7M4_CLK_ICON_XOFF            A7IV_CLK_ICON_XOFF
#define A7M4_CLK_ICON_PIXEL_BYTES     A7IV_CLK_ICON_PIXEL_BYTES
#define A7M4_CLK_ICON_PAYLOAD_BYTES   A7IV_CLK_ICON_PAYLOAD_BYTES
#define A7M4_CLK_ICON_CHUNK_SIZE      A7IV_CLK_ICON_CHUNK_SIZE
#define A7M4_CLK_FILE_WITH_ICON_SIZE  A7IV_CLK_FILE_WITH_ICON_SIZE
#define A7M4_CLK_FILE_MAX_SIZE        A7IV_CLK_FILE_MAX_SIZE
#define A7M4_CLK_STOCK_ST_ICON_NORM   A7IV_CLK_STOCK_ST_ICON_NORM
#define A7M4_CLK_STOCK_ST_ICON_SEL    A7IV_CLK_STOCK_ST_ICON_SEL
#define A7M4_CLK_CP_CTL_MAGIC         A7IV_CLK_CP_CTL_MAGIC
#define A7M4_CLK_CP_BANKS             A7IV_CLK_CP_BANKS
#define A7M4_CLK_GMA_SLOTS            A7IV_CLK_GMA_SLOTS
#define A7M4_CLK_DIAG_SLOT3_GATED     A7IV_CLK_DIAG_SLOT3_GATED
#define A7M4_CLK_DIAG_GMA_SHIFT_MM    A7IV_CLK_DIAG_GMA_SHIFT_MM
#define A7M4_CLK_DIAG_GMA_COL05       A7IV_CLK_DIAG_GMA_COL05
#define A7M4_CLK_DIAG_SEQ_TORN        A7IV_CLK_DIAG_SEQ_TORN
#define A7M4_CLK_UIPC_MAGIC           A7IV_CLK_UIPC_MAGIC
#define A7M4_CLK_UIPC_OP_OFF          A7IV_CLK_UIPC_OP_OFF
#define A7M4_CLK_UIPC_OP_CHUNK        A7IV_CLK_UIPC_OP_CHUNK
#define A7M4_CLK_UIPC_OP_COMMIT       A7IV_CLK_UIPC_OP_COMMIT
#define A7M4_CLK_UIPC_CHUNK_BYTES     A7IV_CLK_UIPC_CHUNK_BYTES
#define A7M4_AP_OSAL_VALLOC_MSG_VA    A7IV_AP_OSAL_VALLOC_MSG_VA
#define A7M4_AP_OSAL_SND_MSG_VA       A7IV_AP_OSAL_SND_MSG_VA
#define A7M4_AP_OSAL_FREE_MSG_VA      A7IV_AP_OSAL_FREE_MSG_VA
#define A7M4_CLK_MAX_LOOKS            A7IV_CLK_MAX_LOOKS
#define A7M4_CLK_MAX_CARD_FILES       A7IV_CLK_MAX_CARD_FILES
#define A7M4_CLK_STORE_DIR            A7IV_CLK_STORE_DIR
#define A7M4_CLK_STATE_PATH           A7IV_CLK_STATE_PATH
#define A7M4_CLK_SLOTS_CONF_PATH      A7IV_CLK_SLOTS_CONF_PATH
#define A7M4_CLK_CARD_REL_DIR         A7IV_CLK_CARD_REL_DIR
#define A7M4_CLK_LOADER_PATH_LOG      A7IV_CLK_LOADER_PATH_LOG
#define A7M4_CLK_LOADER_PATH_USR      A7IV_CLK_LOADER_PATH_USR
#define A7M4_CLK_PLUGIN_PATH_LOG      A7IV_CLK_PLUGIN_PATH_LOG
#define A7M4_CLK_PLUGIN_PATH_USR      A7IV_CLK_PLUGIN_PATH_USR
#define A7M4_CLK_STATUS_PATH          A7IV_CLK_STATUS_PATH
#define A7M4_CLK_STATUS_TMP           A7IV_CLK_STATUS_TMP
#define A7M4_CLK_STOCK_CL_RAW_PAGE    A7IV_CLK_STOCK_CL_RAW_PAGE
#define A7M4_CLK_STOCK_CL_UI_ID       A7IV_CLK_STOCK_CL_UI_ID
#define A7M4_CLK_STOCK_CL_PAGE_VA     A7IV_CLK_STOCK_CL_PAGE_VA
#define A7M4_CLK_STOCK_CL_ROWS_VA     A7IV_CLK_STOCK_CL_ROWS_VA
#define A7M4_CLK_STOCK_CL_RESTR_VA    A7IV_CLK_STOCK_CL_RESTR_VA
#define A7M4_CLK_MAP_SEL_LOOK_VA      A7IV_CLK_MAP_SEL_LOOK_VA
#define A7M4_CLK_SLIDER_SLOT          A7IV_CLK_SLIDER_SLOT
#define A7M4_CLK_CUSTOM_VAL_BASE      A7IV_CLK_CUSTOM_VAL_BASE
#define A7M4_CLK_STOCK_CL_ROWS        A7IV_CLK_STOCK_CL_ROWS
#define A7M4_CLK_MERGED_STOCK_PREFIX  A7IV_CLK_MERGED_STOCK_PREFIX
#define A7M4_CLK_MERGED_CUSTOM_OFF    A7IV_CLK_MERGED_CUSTOM_OFF
#define A7M4_CLK_MERGED_OFF_IDX       A7IV_CLK_MERGED_OFF_IDX
#define A7M4_CLK_MERGED_ROWS_MAX      A7IV_CLK_MERGED_ROWS_MAX
#define A7M4_CLK_ITEM_MERGED_BASE     A7IV_CLK_ITEM_MERGED_BASE
#define A7M4_CLK_SID_SLIDER           A7IV_CLK_SID_SLIDER
#define A7M4_CLK_SID_GUIDE            A7IV_CLK_SID_GUIDE
#define A7M4_CLK_SID_MAIN_MENU        A7IV_CLK_SID_MAIN_MENU
#define A7M4_CLK_SID_SUB_MENU         A7IV_CLK_SID_SUB_MENU
#define A7M4_CLK_GET_TOP_SCREEN_VA    A7IV_CLK_GET_TOP_SCREEN_VA
#define A7M4_CLK_SCR_MGR_OFF          A7IV_CLK_SCR_MGR_OFF
#define A7M4_CLK_SCR_MGR_PREV_OFF     A7IV_CLK_SCR_MGR_PREV_OFF
#define A7M4_CLK_MENU_TAB_IDX_VA      A7IV_CLK_MENU_TAB_IDX_VA
#define A7M4_CLK_MENU_TAB_TYPES_VA    A7IV_CLK_MENU_TAB_TYPES_VA
#define A7M4_CLK_PAGE_SELECT          A7IV_CLK_PAGE_SELECT
#define A7M4_CLK_UI_SELECT            A7IV_CLK_UI_SELECT
#define A7M4_CLK_ITEM_SELECT_BASE     A7IV_CLK_ITEM_SELECT_BASE
#define A7M4_CLK_PAGE_MANAGE          A7IV_CLK_PAGE_MANAGE
#define A7M4_CLK_UI_MANAGE            A7IV_CLK_UI_MANAGE
#define A7M4_CLK_PAGE_IMPORT_ENTRY    A7IV_CLK_PAGE_IMPORT_ENTRY
#define A7M4_CLK_UI_IMPORT_ENTRY      A7IV_CLK_UI_IMPORT_ENTRY
#define A7M4_CLK_PAGE_IMPORT_S1       A7IV_CLK_PAGE_IMPORT_S1
#define A7M4_CLK_UI_IMPORT_S1         A7IV_CLK_UI_IMPORT_S1
#define A7M4_CLK_ITEM_IMPORT_S1_BASE  A7IV_CLK_ITEM_IMPORT_S1_BASE
#define A7M4_CLK_PAGE_DELETE          A7IV_CLK_PAGE_DELETE
#define A7M4_CLK_UI_DELETE            A7IV_CLK_UI_DELETE
#define A7M4_CLK_ITEM_DELETE_BASE     A7IV_CLK_ITEM_DELETE_BASE
#define A7M4_CLK_PAGE_IMPORT_S2       A7IV_CLK_PAGE_IMPORT_S2
#define A7M4_CLK_UI_IMPORT_S2         A7IV_CLK_UI_IMPORT_S2
#define A7M4_CLK_ITEM_IMPORT_S2_BASE  A7IV_CLK_ITEM_IMPORT_S2_BASE
#define A7M4_CLK_PAGE_MEDIA_SUB       A7IV_CLK_PAGE_MEDIA_SUB
#define A7M4_CLK_UI_MEDIA_SUB         A7IV_CLK_UI_MEDIA_SUB
#define A7M4_CLK_PAGE_IMPORT          A7IV_CLK_PAGE_IMPORT
#define A7M4_CLK_UI_IMPORT            A7IV_CLK_UI_IMPORT
#define A7M4_CLK_ITEM_IMPORT_BASE     A7IV_CLK_ITEM_IMPORT_BASE
#define A7M4_CLK_STR_BASE             A7IV_CLK_STR_BASE
#define A7M4_CLK_STR_COUNT            A7IV_CLK_STR_COUNT
#define A7M4_CLK_STR_SELECT_NONE      A7IV_CLK_STR_SELECT_NONE
#define A7M4_CLK_STR_LOOK_BASE        A7IV_CLK_STR_LOOK_BASE
#define A7M4_CLK_STR_TITLE_SELECT     A7IV_CLK_STR_TITLE_SELECT
#define A7M4_CLK_STR_TITLE_MANAGE     A7IV_CLK_STR_TITLE_MANAGE
#define A7M4_CLK_STR_TITLE_MEDIA      A7IV_CLK_STR_TITLE_MEDIA
#define A7M4_CLK_STR_TITLE_IMPORT     A7IV_CLK_STR_TITLE_IMPORT
#define A7M4_CLK_STR_TITLE_DELETE     A7IV_CLK_STR_TITLE_DELETE
#define A7M4_CLK_STR_SLOT1            A7IV_CLK_STR_SLOT1
#define A7M4_CLK_STR_SLOT2            A7IV_CLK_STR_SLOT2
#define A7M4_CLK_STR_IMPORT_S1_ST     A7IV_CLK_STR_IMPORT_S1_ST
#define A7M4_CLK_STR_DELETE_STATUS    A7IV_CLK_STR_DELETE_STATUS
#define A7M4_CLK_STR_IMPORT_ALL       A7IV_CLK_STR_IMPORT_ALL
#define A7M4_CLK_STR_IMPORT_SYNC      A7IV_CLK_STR_IMPORT_SYNC
#define A7M4_CLK_STR_DELETE_ALL       A7IV_CLK_STR_DELETE_ALL
#define A7M4_CLK_STR_IMPORT_S2_ST     A7IV_CLK_STR_IMPORT_S2_ST
#define A7M4_CLK_STR_CARD_FILE_BASE   A7IV_CLK_STR_CARD_FILE_BASE
#define A7M4_CLK_MAX_CARD_UI_FILES    A7IV_CLK_MAX_CARD_UI_FILES

typedef a7iv_clk_recipe_v1_t          a7m4_clk_recipe_v1_t;
typedef a7iv_clk_icon_chunk_v1_t      a7m4_clk_icon_chunk_v1_t;
typedef a7iv_clk_gma_slot_t           a7m4_clk_gma_slot_t;
typedef a7iv_clk_cp_shm_t             a7m4_clk_cp_shm_t;

#endif /* A7IV_CLK_ABI_H */
