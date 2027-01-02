/*
 * ILCE-7M4 SRAW v3 Metadata & O(1) Frame Index Module (P0 RTC/SMPTE + P1 Live appFw.so .bss + P2 Calib + A7M4INDX).
 * Internal module included by raw_rec_plugin.c (and host-side offline unit tests).
 */
#ifndef A7M4_RAW_REC_META_H
#define A7M4_RAW_REC_META_H

#define SRAW_VERSION           3U
#define SRAW_HDR_BYTES         4096U
#define SRAW_FRAME_HDR_BYTES   64U
#define SRAW_FRAME_MAGIC       0x334D5246U /* "FRM3" LE */
#define SRAW_INDX_HDR_BYTES    32U
#define SRAW_INDX_ENTRY_BYTES  16U
#define SRAW_INDX_INIT_CAP     4096U       /* 64 KiB initial index (grows dynamically up to 1M frames) */
#define SRAW_INDX_MAX_CAP      1048576U    /* ~4.8 hours @ 60p (16 MiB max) */

#define SRAW_FFLAG_SAME_SLOT   (1U << 0)
#define SRAW_FFLAG_P1_PRESENT  (1U << 1)
#define SRAW_FFLAG_GYRO_INLINE (1U << 2)
#define SRAW_FFLAG_SLOT_ID_BIT (1U << 3)

#define P1_FLAG_PRESENT       (1U << 0)
#define P1_FLAG_ISO_VALID     (1U << 1)
#define P1_FLAG_SHUTTER_VALID (1U << 2)
#define P1_FLAG_FNUM_VALID    (1U << 3)
#define P1_FLAG_FOCAL_VALID   (1U << 4)
#define P1_FLAG_EV_VALID      (1U << 5)
#define P1_FLAG_WB_VALID      (1U << 6)
#define P1_FLAG_LENS_VALID    (1U << 7)
#define P1_FLAG_ISO_AUTO      (1U << 8)

typedef struct {
    uint32_t flags;
    uint32_t iso;
    uint32_t shutter_num;
    uint32_t shutter_den;
    uint16_t fnumber_x100;
    uint16_t focal_mm_x10;
    int16_t  ev_x100;
    uint16_t wb_kelvin;
    int8_t   wb_ab;
    int8_t   wb_gm;
    uint8_t  wb_mode;
    uint8_t  exp_mode;
    uint8_t  iso_is_auto;
    uint8_t  lens_attached;
    uint32_t raw_focal_x10;
    uint32_t raw_focal_fb;
    char     lens_model[64];
} p1_meta_snap_t;

typedef struct {
    uint32_t hz_gyro;
    float    scale_gyro;
    float    scale_accel;
    float    accel_offset[3];
    int16_t  dly_gyro_us;
    uint16_t ts_res_us;
    uint32_t slot_count;
    uint32_t total_samples;
    uint32_t first_lmb_seq;
} p2_gyro_calib_t;

/* Growable in-RAM O(1) frame index builder (16 B/frame, serialized as A7M4INDX at EOF). */
typedef struct {
    unsigned char *entries; /* count * SRAW_INDX_ENTRY_BYTES */
    uint32_t count;
    uint32_t cap;
    int      oom;
} sraw_index_t;

static void sraw_index_init(sraw_index_t *idx) {
    memset(idx, 0, sizeof(*idx));
    idx->entries = (unsigned char *)malloc((size_t)SRAW_INDX_INIT_CAP * SRAW_INDX_ENTRY_BYTES);
    if (idx->entries) {
        idx->cap = SRAW_INDX_INIT_CAP;
    } else {
        idx->oom = 1;
    }
}

static void sraw_index_free(sraw_index_t *idx) {
    if (idx && idx->entries) {
        free(idx->entries);
        idx->entries = NULL;
    }
    if (idx) {
        idx->count = 0U;
        idx->cap = 0U;
    }
}

static void sraw_index_push(sraw_index_t *idx, uint64_t frame_offset, uint32_t payload_len,
                            uint16_t gyro_bytes, uint8_t gyro_slots, uint8_t flags) {
    if (!idx || idx->oom) return;
    if (idx->count >= idx->cap) {
        if (idx->cap >= SRAW_INDX_MAX_CAP) {
            idx->oom = 1;
            return;
        }
        uint32_t new_cap = idx->cap * 2U;
        if (new_cap > SRAW_INDX_MAX_CAP) new_cap = SRAW_INDX_MAX_CAP;
        unsigned char *p = (unsigned char *)realloc(idx->entries, (size_t)new_cap * SRAW_INDX_ENTRY_BYTES);
        if (!p) {
            idx->oom = 1;
            return;
        }
        idx->entries = p;
        idx->cap = new_cap;
    }
    unsigned char *e = idx->entries + (size_t)idx->count * SRAW_INDX_ENTRY_BYTES;
    put_u64_le(e + 0U, frame_offset);
    put_u32_le(e + 8U, payload_len);
    put_u16_le(e + 12U, gyro_bytes);
    e[14] = gyro_slots;
    e[15] = flags;
    idx->count++;
}

static uint32_t sraw_index_count_written(const sraw_index_t *idx, uint64_t bytes_written_to_disk) {
    if (!idx || !idx->entries || idx->count == 0U) return 0U;
    uint32_t n = idx->count;
    while (n > 0U) {
        const unsigned char *e = idx->entries + (size_t)(n - 1U) * SRAW_INDX_ENTRY_BYTES;
        uint64_t foff = (uint64_t)get_u32_le(e + 0U) | ((uint64_t)get_u32_le(e + 4U) << 32);
        uint32_t plen = get_u32_le(e + 8U);
        uint16_t gbytes = (uint16_t)e[12] | ((uint16_t)e[13] << 8);
        if (foff + (uint64_t)SRAW_FRAME_HDR_BYTES + (uint64_t)plen + (uint64_t)gbytes <= bytes_written_to_disk) {
            return n;
        }
        --n;
    }
    return 0U;
}

static void sraw_index_build_hdr(unsigned char hdr[SRAW_INDX_HDR_BYTES], uint32_t entry_count,
                                 const unsigned char *entries, const unsigned char *tail_gyro,
                                 uint32_t tail_gyro_bytes) {
    uint64_t h = 14695981039346656037ULL;
    size_t ent_bytes = (size_t)entry_count * SRAW_INDX_ENTRY_BYTES;
    for (size_t i = 0; i < ent_bytes; ++i) {
        h ^= (uint64_t)entries[i];
        h *= 1099511628211ULL;
    }
    for (size_t i = 0; i < (size_t)tail_gyro_bytes; ++i) {
        h ^= (uint64_t)tail_gyro[i];
        h *= 1099511628211ULL;
    }
    memset(hdr, 0, SRAW_INDX_HDR_BYTES);
    memcpy(hdr + 0U, "A7M4INDX", 8);
    put_u32_le(hdr + 8U, 1U);
    put_u32_le(hdr + 12U, entry_count);
    put_u32_le(hdr + 16U, SRAW_INDX_ENTRY_BYTES);
    put_u32_le(hdr + 20U, tail_gyro_bytes);
    put_u64_le(hdr + 24U, h);
}

/* Exact official 6.02 appFw.so LiveView HUD model .bss offsets (verified via IDA MCP):
 *   Aperture F*100   : 0x7FE7EC8 (sub_28F2184 -> translator_mp_aperture 0x243D6CC)
 *   Shutter num/den  : 0x7FE6700 (sub_28F1508 -> translator_mp_shutter_speed 0x243DAA8)
 *   ISO setting/auto : 0x7FEE2D8 / 0x802E828 (sub_28F6F00 / sub_290E9CC -> 0x244D5CC)
 *   Exposure mode    : 0x8002E68 (sub_2909CC8 -> translator_icon_exposure_mode 0x241E174)
 *   EV comp (5 vars) : 0x8078D60/0x80752D0/0x7FEE590/0x7FF3190/0x7FF3208 (0x24398E8)
 *   WB mode/CT/AB/GM : 0x7FEE998/0x7FF3BE8/0x81BE258/0x805A2C4/0x80038A8/0x8003E48/0x805A478
 *   Focal mm*10 / fb : 0x8030028 / 0x8030048 (sub_290FE40 / sub_290FE68 -> 0x2420D08)
 *   Lens flag / name : 0x7FD7C70 / 0x80C2428 (sub_28EB318 / sub_2928CE4 -> mpr_SetMovieRecParam) */
static uint32_t p1_iso_enum_to_value(uint32_t idx) {
    static const uint32_t k_iso_tbl[42] = {
        0U, 40U, 50U, 64U, 80U, 100U, 125U, 160U, 200U, 250U,
        320U, 400U, 500U, 640U, 800U, 1000U, 1250U, 1600U, 2000U, 2500U,
        3200U, 4000U, 5000U, 6400U, 8000U, 10000U, 12800U, 16000U, 20000U, 25600U,
        32000U, 40000U, 51200U, 64000U, 80000U, 102400U, 128000U, 160000U, 204800U, 256000U,
        320000U, 409600U
    };
    return (idx < 42U) ? k_iso_tbl[idx] : 0U;
}

static int16_t p1_ev_enum_to_x100(uint32_t idx) {
    static const int8_t k_ev_x10[41] = {
        -50, -47, -45, -43, -40, -37, -35, -33, -30, -27,
        -25, -23, -20, -17, -15, -13, -10,  -7,  -5,  -3,
          0,   3,   5,   7,  10,  13,  15,  17,  20,  23,
         25,  27,  30,  33,  35,  37,  40,  43,  45,  47,
         50
    };
    return (idx <= 40U) ? (int16_t)((int32_t)k_ev_x10[idx] * 10) : 0;
}

static int8_t p1_clamp_i8(int32_t v) {
    if (v > 127) return 127;
    if (v < -127) return -127;
    return (int8_t)v;
}

static void sample_p1_meta_from_appfw(p1_meta_snap_t *out, int read_lens_name) {
    memset(out, 0, sizeof(*out));
    if (!g_appfw_base) return;
    uintptr_t b = g_appfw_base;
    uint32_t flags = P1_FLAG_PRESENT;

    /* 1. Exposure mode */
    uint32_t exp_m = *(const volatile uint32_t *)(b + 0x8002E68U);
    out->exp_mode = (exp_m <= 255U) ? (uint8_t)exp_m : 0U;

    /* 2. Live ISO (manual setting or live Auto ISO readout) */
    uint32_t iso_set  = *(const volatile uint32_t *)(b + 0x7FEE2D8U);
    uint32_t iso_auto = *(const volatile uint32_t *)(b + 0x802E828U);
    uint32_t iso_val = 0U;
    if (iso_set == 0U) {
        out->iso_is_auto = 1U;
        flags |= P1_FLAG_ISO_AUTO;
        iso_val = p1_iso_enum_to_value(iso_auto);
    } else {
        out->iso_is_auto = 0U;
        iso_val = p1_iso_enum_to_value(iso_set);
    }
    if (iso_val > 0U) {
        out->iso = iso_val;
        flags |= P1_FLAG_ISO_VALID;
    }

    /* 3. Live Shutter Speed (exact rational num / den) */
    uint32_t ss_num = *(const volatile uint32_t *)(b + 0x7FE6700U);
    uint32_t ss_den = *(const volatile uint32_t *)(b + 0x7FE6704U);
    if (ss_num > 0U && ss_den > 0U && ss_num <= 1000000U && ss_den <= 1000000U) {
        out->shutter_num = ss_num;
        out->shutter_den = ss_den;
        flags |= P1_FLAG_SHUTTER_VALID;
    }

    /* 4. Live Aperture (F-number * 100, e.g. 280 = F2.8; 0 = "--") */
    uint16_t fnum = *(const volatile uint16_t *)(b + 0x7FE7EC8U);
    if (fnum > 0U && fnum <= 12800U) {
        out->fnumber_x100 = fnum;
        flags |= P1_FLAG_FNUM_VALID;
    }

    /* 5. Live Focal Length (mm * 10 from 0x8030028, fallback integer mm from 0x8030048) */
    uint32_t fl_x10 = *(const volatile uint32_t *)(b + 0x8030028U);
    uint32_t fl_fb  = *(const volatile uint32_t *)(b + 0x8030048U);
    out->raw_focal_x10 = fl_x10;
    out->raw_focal_fb  = fl_fb;
    uint32_t eff_fl_x10 = 0U;
    if (fl_x10 >= 10U && fl_x10 <= 60000U) {
        eff_fl_x10 = fl_x10;
    } else if (fl_fb >= 1U && fl_fb <= 6000U) {
        eff_fl_x10 = fl_fb * 10U;
    }
    if (eff_fl_x10 > 0U) {
        out->focal_mm_x10 = (uint16_t)(eff_fl_x10 > 65535U ? 65535U : eff_fl_x10);
        flags |= P1_FLAG_FOCAL_VALID;
    }

    /* 6. Exposure Compensation (exact translator_compensation_exposure 0x24398E8 logic) */
    uint32_t ev_flag52 = *(const volatile uint32_t *)(b + 0x8078D60U);
    uint32_t ev_flag26 = *(const volatile uint32_t *)(b + 0x80752D0U);
    uint32_t ev_idx;
    if (ev_flag52 != 0U) {
        ev_idx = (ev_flag26 == 1U)
                     ? *(const volatile uint32_t *)(b + 0x7FF3190U)
                     : *(const volatile uint32_t *)(b + 0x7FEE590U);
    } else {
        ev_idx = *(const volatile uint32_t *)(b + 0x7FF3208U);
    }
    if (ev_idx <= 40U) {
        out->ev_x100 = p1_ev_enum_to_x100(ev_idx);
        flags |= P1_FLAG_EV_VALID;
    }

    /* 7. White Balance (mode, Kelvin, A/B & G/M micro-shift) */
    uint32_t wb_m = *(const volatile uint32_t *)(b + 0x7FEE998U);
    if (wb_m <= 15U) {
        out->wb_mode = (uint8_t)wb_m;
        uint32_t kelvin = 0U;
        if (wb_m == 11U) {
            uint32_t ct_idx = *(const volatile uint32_t *)(b + 0x7FF3BE8U);
            int32_t ct_fine = *(const volatile int32_t *)(b + 0x81BE258U);
            if (ct_idx <= 74U) {
                int32_t k = 2500 + (int32_t)(ct_idx * 100U) + ct_fine;
                if (k >= 1000 && k <= 20000) kelvin = (uint32_t)k;
            }
        } else if (wb_m >= 13U && wb_m <= 15U) {
            uint32_t ck = *(const volatile uint32_t *)(b + 0x805A2C4U);
            if (ck >= 1000U && ck <= 20000U) kelvin = ck;
        }
        out->wb_kelvin = (uint16_t)kelvin;

        int32_t ab = 0, gm = 0;
        if (wb_m <= 11U) {
            ab = *(const volatile int32_t *)(b + 0x80038A8U + (uintptr_t)wb_m * 0x60U);
            gm = *(const volatile int32_t *)(b + 0x8003E48U + (uintptr_t)wb_m * 0x60U);
        } else if (wb_m >= 13U && wb_m <= 15U) {
            uint32_t ci = wb_m - 13U;
            ab = *(const volatile int32_t *)(b + 0x8003D28U + (uintptr_t)ci * 0x60U);
            gm = *(const volatile int32_t *)(b + 0x805A478U + (uintptr_t)ci * 0x20U);
        }
        out->wb_ab = p1_clamp_i8(ab);
        out->wb_gm = p1_clamp_i8(gm);
        flags |= P1_FLAG_WB_VALID;
    }

    /* 8. Lens Model Name (read on clip start & --ping, skipped in hot per-frame loop) */
    uint32_t lens_inf = *(const volatile uint32_t *)(b + 0x7FD7C70U);
    out->lens_attached = (lens_inf <= 255U) ? (uint8_t)lens_inf : 0U;
    if (read_lens_name && lens_inf != 0U && lens_inf <= 2U) {
        const volatile char *src = (const volatile char *)(b + 0x80C2428U);
        size_t i;
        for (i = 0U; i < 63U; ++i) {
            char ch = src[i];
            if (ch == '\0') break;
            if ((unsigned char)ch < 0x20U || (unsigned char)ch > 0x7EU) ch = ' ';
            out->lens_model[i] = ch;
        }
        out->lens_model[i] = '\0';
        while (i > 0U && out->lens_model[i - 1U] == ' ') {
            out->lens_model[--i] = '\0';
        }
        if (out->lens_model[0] != '\0') {
            flags |= P1_FLAG_LENS_VALID;
        }
    }

    out->flags = flags;
}

/* Pack 64-byte SRAW v3 per-frame header ("FRM3" magic + P0 timing + inline gyro size + P1 live metadata). */
static void pack_sraw_frame_hdr_v3_64(unsigned char mhdr[SRAW_FRAME_HDR_BYTES],
                                      uint32_t seq, uint32_t payload_len,
                                      uint16_t gyro_bytes, uint8_t gyro_slots, uint8_t flags,
                                      uint64_t ts_ns, uint64_t hash64,
                                      const p1_meta_snap_t *p1, uint32_t lmb_seq) {
    memset(mhdr, 0, SRAW_FRAME_HDR_BYTES);
    put_u32_le(mhdr + 0,  SRAW_FRAME_MAGIC);
    put_u32_le(mhdr + 4,  seq);
    put_u32_le(mhdr + 8,  payload_len);
    put_u16_le(mhdr + 12, gyro_bytes);
    mhdr[14] = gyro_slots;
    mhdr[15] = flags;
    put_u64_le(mhdr + 16, ts_ns);
    put_u64_le(mhdr + 24, hash64);
    if (p1) {
        put_u32_le(mhdr + 32, p1->iso);
        put_u32_le(mhdr + 36, p1->shutter_num);
        put_u32_le(mhdr + 40, p1->shutter_den);
        put_u16_le(mhdr + 44, p1->fnumber_x100);
        put_u16_le(mhdr + 46, p1->focal_mm_x10);
        put_u16_le(mhdr + 48, (uint16_t)p1->ev_x100);
        put_u16_le(mhdr + 50, p1->wb_kelvin);
        mhdr[52] = (unsigned char)p1->wb_ab;
        mhdr[53] = (unsigned char)p1->wb_gm;
        mhdr[54] = p1->wb_mode;
        mhdr[55] = p1->exp_mode;
        put_u32_le(mhdr + 56, p1->flags);
    }
    put_u32_le(mhdr + 60, lmb_seq);
}

/* Map CP SysV VFC period_us (0x01220824, table unk_BB54F8) to exact rational VFC rate (num/den). */
static int vfc_period_us_to_rational(uint32_t period_us, uint32_t *out_num, uint32_t *out_den) {
    static const struct { uint32_t us; uint32_t num; uint32_t den; } tbl[] = {
        { 8333U,  120000U, 1000U },
        { 8341U,  120000U, 1001U },
        { 10000U, 100000U, 1000U },
        { 10416U,  96000U, 1000U },
        { 10427U,  96000U, 1001U },
        { 16666U,  60000U, 1000U },
        { 16683U,  60000U, 1001U },
        { 20000U,  50000U, 1000U },
        { 20833U,  48000U, 1000U },
        { 20854U,  48000U, 1001U },
    };
    for (size_t i = 0; i < sizeof(tbl) / sizeof(tbl[0]); ++i) {
        int32_t d = (int32_t)period_us - (int32_t)tbl[i].us;
        if (d >= -4 && d <= 4) {
            *out_num = tbl[i].num;
            *out_den = tbl[i].den;
            return 1;
        }
    }
    return 0;
}

static void compute_exact_video_fps_rational(double target_fps, uint32_t vfc_period_us,
                                             uint32_t *out_num, uint32_t *out_den) {
    uint32_t vnum = 0U, vden = 1000U;
    int have_vfc = vfc_period_us_to_rational(vfc_period_us, &vnum, &vden);
    uint32_t nom = (target_fps > 1.0) ? (uint32_t)(target_fps + 0.5) : 25U;
    uint32_t den = 1000U;
    if (nom == 24U || nom == 30U || nom == 60U || nom == 120U) {
        den = have_vfc ? vden : 1001U;
    }
    *out_num = nom * 1000U;
    *out_den = den;
}

static int32_t vfc24_signed_diff(uint32_t a, uint32_t b) {
    uint32_t d = (a - b) & 0xFFFFFFU;
    if (d >= 0x800000U) return (int32_t)d - 0x1000000;
    return (int32_t)d;
}

static int32_t compute_vfc_sync_frames(uint32_t video_vfc, uint32_t audio_vfc, uint32_t audio_sub_960k,
                                       uint32_t vfc_num, uint32_t vfc_den) {
    if (vfc_num == 0U || vfc_den == 0U) return 0;
    int64_t dvfc = (int64_t)vfc24_signed_diff(video_vfc, audio_vfc);
    int64_t num = dvfc * 48000LL * (int64_t)vfc_den;
    int64_t vfc_samples = (num >= 0) ? ((num + (int64_t)(vfc_num / 2U)) / (int64_t)vfc_num)
                                     : -((-num + (int64_t)(vfc_num / 2U)) / (int64_t)vfc_num);
    int64_t sub_samples = (int64_t)(((uint64_t)audio_sub_960k + 10ULL) / 20ULL);
    int64_t frames = vfc_samples - sub_samples;
    if (frames > 48000) frames = 48000;
    if (frames < -48000) frames = -48000;
    return (int32_t)frames;
}

static uint64_t compute_target_wav_pcm_bytes(uint64_t frames_written, uint32_t fps_num, uint32_t fps_den) {
    if (frames_written == 0ULL || fps_num == 0U || fps_den == 0U) return 0ULL;
    uint64_t samples = (frames_written * 48000ULL * (uint64_t)fps_den + (uint64_t)(fps_num / 2U)) / (uint64_t)fps_num;
    return samples * 4ULL;
}

/* Exact Gregorian civil date (YYYY-MM-DD) -> days since 1970-01-01 (Howard Hinnant algorithm). */
static inline int64_t sraw_days_from_civil(int32_t y, uint32_t m, uint32_t d) {
    y -= (m <= 2U) ? 1 : 0;
    int32_t era = (y >= 0 ? y : y - 399) / 400;
    uint32_t yoe = (uint32_t)(y - era * 400);
    uint32_t doy = (153U * (m + (m > 2U ? (uint32_t)-3 : 9U)) + 2U) / 5U + d - 1U;
    uint32_t doe = yoe * 365U + yoe / 4U - yoe / 100U + doy;
    return (int64_t)era * 146097LL + (int64_t)doe - 719468LL;
}

static void compute_tod_smpte_tc_ex(uint32_t fps_num, uint32_t fps_den,
                                    uint32_t *out_tc_bcd, uint64_t *out_bext_time_ref,
                                    char out_datetime[24], uint64_t *out_utc_ns) {
    struct timespec rt;
    clock_gettime(CLOCK_REALTIME, &rt);
    uint32_t year = 2026U, mon = 1U, day = 1U, hh = 0U, mm = 0U, ss = 0U;
    uint32_t msec = (uint32_t)(rt.tv_nsec / 1000000L);
    int16_t tz_offset_min = 0;
    int used_rtc = 0;

    if (g_api.get_ltm) {
        sony_localtime_t lt;
        memset(&lt, 0, sizeof(lt));
        if (g_api.get_ltm(&lt) == 0 &&
            lt.year >= 2000U && lt.year <= 2099U &&
            lt.month >= 1U && lt.month <= 12U &&
            lt.day >= 1U && lt.day <= 31U &&
            lt.hour < 24U && lt.minute < 60U && lt.second < 60U) {
            year = lt.year; mon = lt.month; day = lt.day;
            hh = lt.hour; mm = lt.minute; ss = lt.second;
            if (lt.msec < 1000U) msec = lt.msec;
            tz_offset_min = lt.tz_offset_min;
            used_rtc = 1;
        }
    }
    if (!used_rtc) {
        struct tm tm_now;
        memset(&tm_now, 0, sizeof(tm_now));
        if (localtime_r(&rt.tv_sec, &tm_now) != NULL) {
            year = (uint32_t)((tm_now.tm_year + 1900) % 10000);
            mon  = (uint32_t)((tm_now.tm_mon + 1) % 100);
            day  = (uint32_t)(tm_now.tm_mday % 100);
            hh   = (uint32_t)(tm_now.tm_hour % 24);
            mm   = (uint32_t)(tm_now.tm_min % 60);
            ss   = (uint32_t)(tm_now.tm_sec % 60);
        }
    }
    if (out_utc_ns) {
        if (used_rtc) {
            /* Verified against libmpr.so mpr::time::ConvLTMtoUTC (0x2CB8B0):
             * tz_offset_min already includes zone+DST minutes (e.g. +480 for UTC+8); UTC = local - tz_offset_min*60. */
            int64_t days = sraw_days_from_civil((int32_t)year, mon, day);
            int64_t local_sec = days * 86400LL + (int64_t)hh * 3600LL + (int64_t)mm * 60LL + (int64_t)ss;
            int64_t tz_sec = (tz_offset_min >= -720 && tz_offset_min <= 840)
                                 ? ((int64_t)tz_offset_min * 60LL)
                                 : 0LL;
            int64_t utc_sec = local_sec - tz_sec;
            *out_utc_ns = (utc_sec > 0LL)
                              ? ((uint64_t)utc_sec * 1000000000ULL + (uint64_t)msec * 1000000ULL)
                              : 0ULL;
        } else {
            *out_utc_ns = (rt.tv_sec > 0)
                              ? ((uint64_t)rt.tv_sec * 1000000000ULL + (uint64_t)rt.tv_nsec)
                              : 0ULL;
        }
    }

    uint32_t raw_tb = (fps_num > 0U && fps_den > 0U) ? (uint32_t)((fps_num + fps_den / 2U) / fps_den) : 25U;
    if (raw_tb < 1U) raw_tb = 25U;
    int halved_tb = (raw_tb >= 100U) ? 1 : 0;
    uint32_t tb = halved_tb ? (raw_tb / 2U) : raw_tb;
    uint32_t ff = (msec * tb) / 1000U;
    if (ff >= tb) ff = tb - 1U;

    uint8_t b0 = (uint8_t)(((ff / 10U) << 4) | (ff % 10U));
    uint8_t b1 = (uint8_t)(((ss / 10U) << 4) | (ss % 10U));
    uint8_t b2 = (uint8_t)(((mm / 10U) << 4) | (mm % 10U));
    uint8_t b3 = (uint8_t)(((hh / 10U) << 4) | (hh % 10U));
    if (out_tc_bcd) {
        *out_tc_bcd = (uint32_t)b0 | ((uint32_t)b1 << 8) | ((uint32_t)b2 << 16) | ((uint32_t)b3 << 24);
    }
    uint64_t total_frames = ((uint64_t)hh * 3600ULL + (uint64_t)mm * 60ULL + (uint64_t)ss) * (uint64_t)tb + (uint64_t)ff;
    uint64_t tref = 0ULL;
    if (fps_num > 0U && fps_den > 0U) {
        uint64_t eff_num = halved_tb ? (fps_num / 2U) : fps_num;
        tref = (total_frames * 48000ULL * (uint64_t)fps_den + (uint64_t)(eff_num / 2U)) / (uint64_t)eff_num;
    }
    if (out_bext_time_ref) *out_bext_time_ref = tref;
    if (out_datetime) {
        snprintf(out_datetime, 24U, "%04u-%02u-%02u %02u:%02u:%02u",
                 (unsigned)(year % 10000U), (unsigned)(mon % 100U), (unsigned)(day % 100U),
                 (unsigned)hh, (unsigned)mm, (unsigned)ss);
    }
}

static inline void compute_tod_smpte_tc(uint32_t fps_num, uint32_t fps_den,
                                        uint32_t *out_tc_bcd, uint64_t *out_bext_time_ref,
                                        char out_datetime[24]) {
    compute_tod_smpte_tc_ex(fps_num, fps_den, out_tc_bcd, out_bext_time_ref, out_datetime, NULL);
}

/* Build 4096-byte 4 KiB-aligned A7M4SRAW v3 file header:
 *   0..63   : Core geometry & rate
 *   64..271 : P0 clip metadata + EOF A7M4INDX index_offset (+264)
 *   272..363: P1 clip exposure/lens/WB metadata
 *   364..415: P2 clip gyro calibration + clip_uid (+364) + ring_drops (+412)
 *   416..4095: zero-reserved */
static void build_sraw_header_v3_4096(
    unsigned char hdr[SRAW_HDR_BYTES],
    uint32_t mode_key, uint32_t width, uint32_t height, uint32_t active_w, uint32_t active_h,
    uint32_t frame_bytes, uint64_t total_frames, uint32_t raw_fmt,
    uint32_t fps_num, uint32_t fps_den, uint32_t vfc_period_us,
    uint32_t start_vfc, uint8_t sync_flags, int32_t sync_adjust_frames,
    uint32_t start_tc_bcd, uint64_t bext_time_ref,
    int has_audio, uint32_t card_slot, int is_sd,
    const char *clip_name, const char *wav_name, const char *datetime_str,
    const p1_meta_snap_t *p1_clip, uint64_t index_offset,
    uint64_t clip_uid, const p2_gyro_calib_t *p2_calib, uint32_t ring_drops)
{
    uint32_t eff_fmt = raw_fmt ? raw_fmt : 6U;
    uint32_t bit_depth = (eff_fmt == 6U) ? 12U : 16U;
    memset(hdr, 0, SRAW_HDR_BYTES);
    memcpy(hdr + 0, "A7M4SRAW", 8);
    put_u32_le(hdr + 8, SRAW_VERSION);
    put_u32_le(hdr + 12, mode_key);
    put_u32_le(hdr + 16, width);
    put_u32_le(hdr + 20, height);
    put_u32_le(hdr + 24, active_w ? active_w : width);
    put_u32_le(hdr + 28, active_h ? active_h : height);
    put_u64_le(hdr + 32, (uint64_t)frame_bytes);
    put_u64_le(hdr + 40, total_frames);
    put_u32_le(hdr + 48, eff_fmt);
    put_u32_le(hdr + 52, fps_num);
    put_u32_le(hdr + 56, fps_den);
    put_u32_le(hdr + 60, vfc_period_us);

    /* P0 Clip Metadata Block (64..271) */
    put_u32_le(hdr + 64, SRAW_HDR_BYTES);
    put_u32_le(hdr + 68, SRAW_FRAME_HDR_BYTES);
    put_u32_le(hdr + 72, 0U);                   /* cfa_pattern = 0 (RGGB) */
    put_u32_le(hdr + 76, 512U);                 /* black_level = 512 */
    put_u32_le(hdr + 80, 65535U);               /* white_level = 65535 */
    put_u32_le(hdr + 84, bit_depth);
    put_u32_le(hdr + 88, 1U | (1U << 1));       /* bit0=WB_PREMULTIPLIED, bits1..7=1 (ILCE-7M4 D65) */
    put_u32_le(hdr + 92, (start_vfc & 0xFFFFFFU) | ((uint32_t)sync_flags << 24));
    put_u32_le(hdr + 96, (uint32_t)sync_adjust_frames);
    put_u32_le(hdr + 100, start_tc_bcd);
    put_u64_le(hdr + 104, bext_time_ref);
    put_u32_le(hdr + 112, has_audio ? 48000U : 0U);
    hdr[116] = has_audio ? 2U : 0U; hdr[117] = 0U;
    hdr[118] = has_audio ? 16U : 0U; hdr[119] = 0U;
    uint32_t media_code = (is_sd == 1) ? 1U : ((is_sd == 0) ? 2U : ((is_sd == 2) ? 3U : 0U));
    put_u32_le(hdr + 120, (card_slot & 0xFFU) | (media_code << 8));
    put_u32_le(hdr + 124, p1_clip ? (uint32_t)p1_clip->wb_kelvin : 0U);
    memcpy(hdr + 128, "SONY", 5);
    memcpy(hdr + 144, "ILCE-7M4", 9);
    if (clip_name && clip_name[0]) snprintf((char *)(hdr + 176), 32U, "%.31s", clip_name);
    if (wav_name && wav_name[0])   snprintf((char *)(hdr + 208), 32U, "%.31s", wav_name);
    if (datetime_str && datetime_str[0]) snprintf((char *)(hdr + 240), 24U, "%.23s", datetime_str);
    put_u64_le(hdr + 264, index_offset);        /* EOF A7M4INDX byte offset (0 if unpatched/power-loss) */

    /* P1 Clip Metadata Extension (272..363) */
    if (p1_clip) {
        if (p1_clip->lens_model[0] != '\0') {
            snprintf((char *)(hdr + 272), 64U, "%.63s", p1_clip->lens_model);
        }
        put_u32_le(hdr + 336, p1_clip->flags);
        put_u32_le(hdr + 340, p1_clip->iso);
        put_u32_le(hdr + 344, p1_clip->shutter_num);
        put_u32_le(hdr + 348, p1_clip->shutter_den);
        put_u16_le(hdr + 352, p1_clip->fnumber_x100);
        put_u16_le(hdr + 354, p1_clip->focal_mm_x10);
        put_u16_le(hdr + 356, (uint16_t)p1_clip->ev_x100);
        hdr[358] = p1_clip->wb_mode;
        hdr[359] = p1_clip->exp_mode;
        hdr[360] = (unsigned char)p1_clip->wb_ab;
        hdr[361] = (unsigned char)p1_clip->wb_gm;
        hdr[362] = p1_clip->iso_is_auto;
        hdr[363] = p1_clip->lens_attached;
    }

    /* P2 Clip Gyro Calibration + Clip UID + Ring Drops (364..415) */
    put_u64_le(hdr + 364, clip_uid);
    if (p2_calib && p2_calib->slot_count > 0U) {
        put_u32_le(hdr + 372, p2_calib->hz_gyro);
        put_f32_le(hdr + 376, p2_calib->scale_gyro);
        put_f32_le(hdr + 380, p2_calib->scale_accel);
        put_f32_le(hdr + 384, p2_calib->accel_offset[0]);
        put_f32_le(hdr + 388, p2_calib->accel_offset[1]);
        put_f32_le(hdr + 392, p2_calib->accel_offset[2]);
        put_u16_le(hdr + 396, (uint16_t)p2_calib->dly_gyro_us);
        put_u16_le(hdr + 398, p2_calib->ts_res_us);
        put_u32_le(hdr + 400, p2_calib->slot_count);
        put_u32_le(hdr + 404, p2_calib->total_samples);
        put_u32_le(hdr + 408, p2_calib->first_lmb_seq);
    }
    put_u32_le(hdr + 412, ring_drops);
}

/* ---------- SRAW v3.1 Poison-Resistant STLV Stack-Only Writer (416..447 hdr, 512..4095 TLVs) ---------- */
#define SRAW_STLV_OFFSET       416U
#define SRAW_STLV_HDR_BYTES    32U
#define SRAW_STLV_DATA_OFFSET  512U
#define SRAW_STLV_MAX_PAYLOAD  (SRAW_HDR_BYTES - SRAW_STLV_DATA_OFFSET) /* 3584 B */
#define SRAW_STLV_MAGIC        0x564C5453U /* "STLV" LE */
#define SRAW_STLV_VERSION      1U

#define SRAW_STLV_STATE_DIRTY   0U
#define SRAW_STLV_STATE_SEALED  1U
#define SRAW_STLV_STATE_TRIMMED 2U

#define SRAW_STLV_SEQ_CONTIGUOUS  0U
#define SRAW_STLV_SEQ_HW_VFC_SKIP 1U

#define SRAW_TLV_FLAG_DROP_ON_TRIM (1U << 0)

#define SRAW_TLV_TAG_TCMX 0x0001U
#define SRAW_TLV_TAG_SQFR 0x0002U
#define SRAW_TLV_TAG_GEOM 0x0003U
#define SRAW_TLV_TAG_CLKA 0x0004U
#define SRAW_TLV_TAG_HLTH 0x0005U

typedef struct {
    unsigned char *hdr;
    uint32_t pos;      /* starts at SRAW_STLV_DATA_OFFSET (512, sector 1) */
    uint32_t end;      /* SRAW_HDR_BYTES (4096) */
} sraw_tlv_writer_t;

static inline uint64_t sraw_fnv1a_64_cont(uint64_t h, const unsigned char *p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)p[i];
        h *= 1099511628211ULL;
    }
    return h;
}

/* Exact base-header slices mutated by legacy v3.0 trim.rs::patch_sraw_header */
static inline uint64_t sraw_stlv_bound_hdr_hash64(const unsigned char hdr[SRAW_HDR_BYTES]) {
    uint64_t h = 14695981039346656037ULL;
    h = sraw_fnv1a_64_cont(h, hdr + 40U,  8U);  /* 40..48: num_frames */
    h = sraw_fnv1a_64_cont(h, hdr + 100U, 12U); /* 100..112: tc_packed + bext_time_ref */
    h = sraw_fnv1a_64_cont(h, hdr + 208U, 32U); /* 208..240: wav_name */
    h = sraw_fnv1a_64_cont(h, hdr + 264U, 8U);  /* 264..272: index_off */
    h = sraw_fnv1a_64_cont(h, hdr + 400U, 12U); /* 400..412: gyro_slots + gyro_samples + first_lmb_seq */
    return h;
}

static inline void sraw_stlv_init(sraw_tlv_writer_t *w, unsigned char hdr[SRAW_HDR_BYTES]) {
    memset(hdr + SRAW_STLV_OFFSET, 0, SRAW_HDR_BYTES - SRAW_STLV_OFFSET);
    w->hdr = hdr;
    w->pos = SRAW_STLV_DATA_OFFSET;
    w->end = SRAW_HDR_BYTES;
}

static inline int sraw_tlv_append(sraw_tlv_writer_t *w, uint32_t tag,
                                  const void *data, uint16_t len, uint16_t flags) {
    uint32_t padded = ((uint32_t)len + 7U) & ~7U;
    if (!w || !w->hdr || w->pos + 8U + padded > w->end) return -1;
    put_u32_le(w->hdr + w->pos + 0U, tag);
    put_u16_le(w->hdr + w->pos + 4U, len);
    put_u16_le(w->hdr + w->pos + 6U, flags);
    if (len > 0U && data) memcpy(w->hdr + w->pos + 8U, data, len);
    if (padded > len) memset(w->hdr + w->pos + 8U + len, 0, padded - len);
    w->pos += 8U + padded;
    return 0;
}

static inline uint32_t sraw_stlv_finalize(sraw_tlv_writer_t *w, uint8_t recording_state, uint8_t seq_mode) {
    if (!w || !w->hdr || w->pos < SRAW_STLV_DATA_OFFSET) return 0U;
    uint32_t payload_bytes = w->pos - SRAW_STLV_DATA_OFFSET;
    uint64_t bound_hash = sraw_stlv_bound_hdr_hash64(w->hdr);
    unsigned char *sh = w->hdr + SRAW_STLV_OFFSET;
    put_u32_le(sh + 0U, SRAW_STLV_MAGIC);
    put_u16_le(sh + 4U, SRAW_STLV_VERSION);
    sh[6] = recording_state;
    sh[7] = seq_mode;
    put_u32_le(sh + 8U, payload_bytes);
    put_u32_le(sh + 12U, 0U);
    put_u64_le(sh + 16U, bound_hash);
    uint64_t crc = sraw_fnv1a_64_cont(14695981039346656037ULL, sh, 24U);
    crc = sraw_fnv1a_64_cont(crc, w->hdr + SRAW_STLV_DATA_OFFSET, payload_bytes);
    put_u64_le(sh + 24U, crc);
    return payload_bytes;
}

/* Populate deterministic GEOM (0x0003) 28-byte payload from mode_key, FPS, active rect & gated gravity. */
static inline void sraw_pack_geom_tlv(unsigned char out28[28], uint32_t mode_key,
                               uint32_t fps_num, uint32_t fps_den,
                               uint32_t width, uint32_t height,
                               uint32_t active_w, uint32_t active_h,
                               uint16_t grav_samples, const float grav_xyz[3]) {
    memset(out28, 0, 28U);
    double fps = (fps_den > 0U) ? ((double)fps_num / (double)fps_den) : 0.0;
    int is_pal = (fps > 0.0) &&
                 ((fps > 24.5 && fps < 25.5) || (fps > 49.5 && fps < 50.5) || (fps > 99.5 && fps < 100.5));
    uint32_t readout_us = 0U;
    uint16_t cx = 0U, cy = 0U, sflags = 0U;
    switch (mode_key) {
        case 0x5002U: readout_us = is_pal ? 11563U : 11551U; cx = 6U;  cy = 4U;  break;
        case 0x5220U: readout_us = 8961U;                    cx = 6U;  cy = 16U; sflags |= 1U; break;
        case 0x0880U:
        case 0x0820U: readout_us = is_pal ? 26727U : 26734U; cx = 12U; cy = 8U;  break;
        case 0x08C0U: readout_us = is_pal ? 26727U : 26797U; cx = 12U; cy = 8U;  break;
        case 0x0821U: readout_us = is_pal ? 13012U : 12996U; cx = 12U; cy = 8U;  sflags |= 1U; break;
        case 0x0882U: readout_us = 18898U;                   cx = 12U; cy = 8U;  break;
        case 0x0822U: readout_us = is_pal ? 16586U : 16566U; cx = 12U; cy = 8U;  sflags |= 1U; break;
        case 0x0823U: readout_us = is_pal ? 15414U : 15398U; cx = 12U; cy = 8U;  sflags |= 1U; break;
        case 0x0AE0U: readout_us = is_pal ? 6504U  : 6523U;  break;
        case 0x0B20U: readout_us = 8910U;                    break;
        case 0x0BC0U: readout_us = is_pal ? 8910U  : 8934U;  break;
        default: break;
    }
    uint32_t eff_aw = (active_w > 0U && active_w <= width) ? active_w : width;
    uint32_t eff_ah = (active_h > 0U && active_h <= height) ? active_h : height;
    if ((uint32_t)cx + eff_aw > width)  cx = 0U;
    if ((uint32_t)cy + eff_ah > height) cy = 0U;
    if (width > eff_aw) sflags |= (1U << 1); /* bit1 = RIGHT_OVERSCAN_NOT_OB */

    put_u32_le(out28 + 0U,  readout_us);
    put_u16_le(out28 + 4U,  cx);
    put_u16_le(out28 + 6U,  cy);
    put_u16_le(out28 + 8U,  (uint16_t)(eff_aw & 0xFFFFU));
    put_u16_le(out28 + 10U, (uint16_t)(eff_ah & 0xFFFFU));
    put_u16_le(out28 + 12U, sflags);
    put_u16_le(out28 + 14U, grav_samples);
    if (grav_samples > 0U && grav_xyz) {
        put_f32_le(out28 + 16U, grav_xyz[0]);
        put_f32_le(out28 + 20U, grav_xyz[1]);
        put_f32_le(out28 + 24U, grav_xyz[2]);
    }
}

#endif /* A7M4_RAW_REC_META_H */
