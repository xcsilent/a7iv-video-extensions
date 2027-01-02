/* Private catalog extension for the 5760x3240 PAL50 development candidate.
 * Stock entries 0..29 remain byte-for-byte identical. Only attach publishes
 * the initialized private catalog; register tables in ROM remain unchanged. */
#include "cp_hs58k_catalog.h"
#include "cp_mem_utils.h"
#include <stddef.h>

/* Runtime-tunable SGC (H, V, cnq), crop/flags & register overrides in .stream RAM:
 * [0]=H, [1]=V, [2]=cnq, [3]=left (0..1248, step 4),
 * [4]=flags: bit0=P5(11b) catalog meta, bit1=2V, bit2=stage P2(col6), bit3=ZAF off(r04=0,r05=1),
 * [5]=r06_07 override (0->0x030f=783), [6]=r08_09 override (0->0x065e=1630),
 * [7]=packed regs: b0=r01 (0->0x03), b1=r10 ZAF step (0->19 => 37 ZAF lines, r19=r10+10),
 *     b2=r0E ZAF start (0->49-r10=30).
 * Default: 1V 50p H=420, V=3428, cnq=0, left=448 (c1_end=6259), r01=0x03, 73 ZAF lines (E=12, 14 blank lines). */
__attribute__((used, section(".stream.tune"))) const uint32_t k58_tune[8] = {
    420u, 3428u, 0u, 448u, 1u, 783u, 1630u, 0x000c2503u
};

static uint32_t k58_zaf_r10(uint32_t packed) {
    uint32_t r10 = (packed >> 8) & 0xffu;
    if (!r10) r10 = 19u;
    if (r10 > 41u) r10 = 41u;
    return r10;
}

static const uint8_t k58_fields[11] = {5, 7, 8, 9, 10, 11, 12, 13, 14, 15, 17};
static const uint8_t k58_strides[11] = {20, 28, 14, 28, 12, 24, 24, 38, 38, 16, 18};

#define copy cp_copy
#define zero cp_zero

static __attribute__((noinline))
void k58_build_zaf_sgc(uint32_t *w, uint32_t z, uint32_t e, uint32_t h, uint32_t active_h, uint32_t kind) {
    /* Clone 624 B from stock ZafSgcTable:
     *   kind==0: 0x0880 (0xC12A40, 1x1 FF)
     *   kind==1: 0x0821 (0xC127D0, 1x1 S35)
     *   kind==2: 0x5002 (0xC14030, 2x2 FF 100p; verified byte-exact vs 0xC142A0). */
    static const struct {
        uint16_t src_off, w0, w14, vb, c_n, f38;
        uint8_t  z_off, c8_lo, c8_hi;
    } cfg[3] = {
        {0x0270u, 0x0dc0u, 0x0dbcu, 440u, 635u,   2u, 23u, 24u, 85u},
        {0x0000u, 0x09e0u, 0x09e0u, 316u, 635u, 496u, 23u, 24u, 85u},
        {0x1860u, 0x0dc0u, 0x0dbcu, 440u, 441u,   2u, 25u, 26u, 69u},
    };
    const typeof(cfg[0]) *c = &cfg[kind];
    copy(w, (const void *)(uintptr_t)(0xc127d0u + c->src_off), 624u);
    uint32_t w0 = c->w0, w14 = c->w14, vb = c->vb;
    uint32_t zb = z + c->z_off, c_n = c->c_n, z3 = z + 3u;
    uint32_t vb_z3 = z3 | (vb << 16);
    uint32_t zb_cn = zb | (c_n << 16);
    uint32_t *hi = w + 0x40u;
    w[1]  = (w0 + 8u) | ((z + 4u) << 16);
    w[3]  = w0 | (z << 16);
    w[5]  = w14 | (z << 16);
    w[13] = e | (w0 << 16);
    w[14] = z | ((uint32_t)c->f38 << 16);
    w[15] = e | (w14 << 16);
    w[16] = z;
    w[41] = zb + 2u;
    w[45] = active_h + z + 102u;
    w[50] = c->c8_lo | ((z + c->c8_hi) << 16);
    if (kind == 0u) {
        /* E3 N635/Z73 session 154304. Keep FF vertical halves. */
        w[34] = 640u;
        w[35] = 635u | (635u << 16);
        hi[10] = 23u | (635u << 16);
    }
    if (kind != 1u)
        hi[15] = (h * 11u) / 2u;
    hi[5]  = (zb + 1u) | ((c_n + 9u) << 16);
    hi[8]  = hi[12] = zb_cn;
    hi[16] = 1u | (zb << 16);
    hi[26] = zb;
    hi[28] = z3 | ((vb + 12u) << 16);
    hi[32] = hi[34] = hi[57] = vb_z3;
    hi[35] = z3 | ((vb + 2u) << 16);
    hi[48] = hi[51] = 4u | (z3 << 16);
    hi[55] = (z + 5u) | ((vb + 7u) << 16);
}

static __attribute__((noinline)) void k58_clone_row(struct k58_catalog *out, uint32_t dst_idx, uint32_t src_idx) {
    for (uint32_t i = 0; i < sizeof(k58_fields); ++i) {
        uint8_t *table = (uint8_t *)(uintptr_t)out->view[k58_fields[i]];
        uint32_t stride = k58_strides[i];
        copy(table + dst_idx * stride, table + src_idx * stride, stride);
    }
}

static __attribute__((noinline))
void k58_set_timing_slot(struct k58_catalog *out, uint32_t idx, uint32_t slot,
                         uint32_t h, uint32_t v, uint32_t cnq) {
    uint32_t timing[6];
    timing[0] = timing[3] = h;
    timing[1] = timing[4] = v;
    timing[2] = timing[5] = cnq;
    copy((void *)(uintptr_t)(out->view[slot] + idx * 24u), timing, sizeof(timing));
}

const struct k82x_spec k82x_specs[4] = {
    /* [0]=0x0882 (5760x3240), [1]=0x0822 (5024x3350, 1.395x),
     * [2]=0x0823 (4672x3114, 1.50x), [3]=0x5220 (3200x1792, 2x2 100p 1.095x) */
    {K58_MODE,   5760u, 3240u,   0u,    0u,  0u, 0u},
    {K822_MODE,  5024u, 3350u, 660u, 1717u, 14u, 0u},
    {K823_MODE,  4672u, 3114u, 778u, 1599u, 16u, 0u},
    {K5220_MODE, 3200u, 1792u, 268u,  951u, 11u, 1u},
};

static __attribute__((noinline))
void k82x_apply_row(struct k58_catalog *out, uint32_t k, const struct k82x_spec *s) {
    /* Clone row (k=0->0x0822 idx31, k=1->0x0823 idx32 from 0x0821;
     *            k=2->0x5220 idx33 from 0x5002 2x2 100p) and build ZafSgcTable + IPL0_2. */
    uint32_t idx = K822_INDEX + k;
    uint32_t r10 = 49u - s->e;
    uint32_t z = 2u * r10 - 1u;
    uint32_t is2 = s->is_2x2;
    k58_clone_row(out, idx, is2 ? 5u : 23u);
    /* Align view[9] RequestHeaderRows[idx].field_00 (sensor readout aspect: 0=16:9, 2=3:2)
     * with each custom mode's actual geometry (0x5220 is 16:9 cloned from 3:2 0x5002;
     * 0x0822/0x0823 are 3:2 cloned from 16:9 0x0821). Drives LDC 9x9 mesh & RC aspect. */
    *(uint32_t *)(uintptr_t)(out->view[9] + idx * 28u) = is2 ? 0u : 2u;
    uint32_t pad = is2 ? 158u : ((5048u - s->w) >> 1);
    uint32_t x_orig = is2 ? 152u : (980u + pad);
    uint16_t *f5 = (uint16_t *)(uintptr_t)(out->view[5] + idx * 20u);
    f5[2] = (uint16_t)x_orig;
    f5[3] = s->y_orig;
    f5[9] = s->e;
    uint16_t *f8 = (uint16_t *)(uintptr_t)(out->view[8] + idx * 14u);
    f8[3] = (uint16_t)(x_orig << is2);
    f8[4] = (uint16_t)((s->y_orig << is2) + is2);
    f8[6] = (uint16_t)(s->e * 48u + 19u);
    uint16_t *primary = (uint16_t *)(uintptr_t)(out->view[13] + idx * 38u);
    primary[2] = primary[6] = (uint16_t)pad;
    primary[4] = s->w;
    primary[13] = s->h;
    if (is2) {
        ((uint16_t *)(uintptr_t)(out->view[7] + idx * 28u))[5] = 2u; /* VdNum=2 for 2x HFR sub_4331C4 */
        primary[12] = primary[14] = 16u;
        k58_set_timing_slot(out, idx, 11u, 360u, 2000u, 0u);
        k58_set_timing_slot(out, idx, 12u, 360u, 2000u, 0u);
    } else if (k == 0u) {
        /* 0x0822 (5024x3350 S35 4K 3:2 1.395x):
         * view[11]: exact NTSC 47.952p (48000/1001) H=364, V=4125, cnq=0 (364*4125=1501500 @ 72 MHz).
         * view[12]: stock 0x0821 PAL 50p (356, 4040, 2909441) preserved from clone. */
        k58_set_timing_slot(out, idx, 11u, 364u, 4125u, 0u);
    }
    ((uint16_t *)(uintptr_t)(out->view[14] + idx * 38u))[13] = (uint16_t)z;
    uint16_t *derived = (uint16_t *)(uintptr_t)(out->view[17] + idx * 18u);
    derived[4] = (uint16_t)(r10 + 10u);
    derived[8] = s->drv8;
    struct k82x_aux *aux = &out->s35[k];
    k58_build_zaf_sgc(aux->zaf_sgc, z, s->e, is2 ? 360u : 356u, s->h, 1u + is2);
    if (k == 0u) {
        copy(out->zaf_sgc_0822_ntsc, aux->zaf_sgc, sizeof(out->zaf_sgc_0822_ntsc));
        out->zaf_sgc_0822_ntsc[0x4fu] = (364u * 11u) / 2u; /* 2002 for even H=364 */
    }
    copy(aux->ipl0_2, (const void *)(uintptr_t)(is2 ? 0xc023a4u : 0xbf50b4u), sizeof(aux->ipl0_2));
    aux->ipl0_2[0] = ((uint32_t)s->y_orig << 16) | 0x0101u;
}
/* The published table is immutable until reboot. Do not rewrite a buffer
 * for which an asynchronous CamCore consumer may already hold a pointer. */
static __attribute__((noinline))
uint32_t k58_init_zaf_sgc(struct k58_catalog *out, uint32_t h, uint32_t z,
                        uint32_t e, uint32_t enabled) {
    if (__atomic_load_n(&out->zaf_sgc_valid, __ATOMIC_ACQUIRE))
        return !enabled || out->zaf_sgc_key[0]!=h || out->zaf_sgc_key[1]!=z || out->zaf_sgc_key[2]!=e ? 9u : 0u;
    if (!enabled) return 0u;
    k58_build_zaf_sgc(out->zaf_sgc_table, z, e, h, 3240u, 0u);
    out->zaf_sgc_key[0]=h; out->zaf_sgc_key[1]=z; out->zaf_sgc_key[2]=e;
    __atomic_store_n(&out->zaf_sgc_valid,1u,__ATOMIC_RELEASE);
    return 0u;
}


static __attribute__((noinline)) int k58_tune_valid(
        const volatile uint32_t *tune, uint32_t left) {
    uint32_t h = tune[0], v = tune[1];
    return left <= 1248u && !(left & 3u) &&
           h >= 300u && h <= 2000u && v >= 2000u && v <= 12000u;
}

static uint32_t k58_apply_row30(struct k58_catalog *out, uint32_t left) {
    const volatile uint32_t *tune = k58_tune;
    if (!k58_tune_valid(tune, left)) return 1;
    uint32_t h = tune[0], v = tune[1], cnq = tune[2];
    uint32_t flags = tune[4];
    uint32_t r10 = k58_zaf_r10(tune[7]);
    uint32_t e = (tune[7] >> 16) & 0xffu;
    if (!e) e = 49u - r10;
    if (k58_init_zaf_sgc(out, h, 2u * r10 - 1u, e, !(flags & 8u))) return 9u;
    /* Re-clone row 30 from immutable stock row 9 inside out->tables so live
     * zero-reboot refreshes remain idempotent across arbitrary parameter changes. */
    k58_clone_row(out, K58_INDEX, 9u);
    uint16_t *header = (uint16_t *)(uintptr_t)(out->view[9] + K58_INDEX * 28);
    header[4] = (flags & 2u) ? 2u : 1u;
    uint32_t r06_07 = tune[5] ? tune[5] : 0x030fu;
    uint32_t y_orig = (r06_07 > 81u) ? (r06_07 - 81u) : 0u;
    uint16_t *f5 = (uint16_t *)(uintptr_t)(out->view[5] + K58_INDEX * 20);
    f5[2] = (uint16_t)left;
    f5[3] = (uint16_t)y_orig;
    uint16_t *f8 = (uint16_t *)(uintptr_t)(out->view[8] + K58_INDEX * 14);
    f8[3] = (uint16_t)left;
    f8[4] = (uint16_t)y_orig;
    f8[5] = 1u;
    uint16_t *primary = (uint16_t *)(uintptr_t)(out->view[13] + K58_INDEX * 38);
    primary[2] += left;
    primary[4] = 5760;
    primary[6] += 1248 - left;
    primary[13] = 3240;
    uint16_t *secondary = (uint16_t *)(uintptr_t)(out->view[14] + K58_INDEX * 38);
    uint16_t *derived = (uint16_t *)(uintptr_t)(out->view[17] + K58_INDEX * 18);
    if (flags & 8u) {
        secondary[13] = 0;
        derived[4] = 0;
        f5[9] = 0;
        f8[6] = 0;
    } else {
        secondary[13] = (uint16_t)(2u * r10 - 1u);
        derived[4] = (uint16_t)(r10 + 10u);
        f5[9] = (uint16_t)e;
        f8[6] = (uint16_t)(e * 48u + 19u);
    }
    derived[8] = 1660;
    if (flags & 1u) {
        header[5] = 0x010bu;
        uint8_t *f7 = (uint8_t *)(uintptr_t)(out->view[7] + K58_INDEX * 28);
        *(uint16_t *)(f7 + 4) = 402u;
        *(uint32_t *)(f7 + 12) = 0x41c00000u; /* 24.0f */
        derived[6] = 2500u;
    }
    /* view[11]: exact NTSC 47.952p (48000/1001) timing H=420, V=3575, cnq=0 (420*3575=1501500 @ 72 MHz).
     * Even H=420 shares the verified immutable ZafSgcTable (hi[15]=(420*11)/2=2310) with PAL 50p.
     * view[12]: PAL 50p timing (default H=420, V=3428, cnq=0). */
    k58_set_timing_slot(out, K58_INDEX, 11u, h, (h == 420u && v == 3428u && !cnq) ? 3575u : v, cnq);
    k58_set_timing_slot(out, K58_INDEX, 12u, h, v, cnq);
    return 0;
}

__attribute__((noinline)) uint32_t k58_catalog_build(struct k58_catalog *out, const uint32_t *stock,
                            uint32_t left) {
    /* Validate the complete 18-word stock pointer layout before dereferencing. */
    if (!out || !stock || ((uintptr_t)out & 3u) || !k58_tune_valid(k58_tune, left))
        return 1;
    if (stock[3] > 1u) return 2;
    uint32_t h = 0x811c9dc5u;
    for (uint32_t i = 0; i < 18u; ++i)
        if (i != 3u) h = (h ^ stock[i]) * 0x01000193u;
    if (h != 0x2bcadcb1u) return 2;
    const uint32_t *keys = (const uint32_t *)(uintptr_t)stock[2];
    if (keys[5] != 0x5002 || keys[9] != 0x880 || keys[23] != 0x821) return 3;
    for (uint32_t i = 0; i < 30; ++i)
        for (uint32_t k = 0; k < 4u; ++k)
            if (keys[i] == k82x_specs[k].mode) return 3;
    zero(out, sizeof(*out));
    copy(out->view, stock, sizeof(out->view));
    copy(out->keys, keys, 30 * sizeof(*keys));
    for (uint32_t k = 0; k < 4u; ++k)
        out->keys[K58_INDEX + k] = k82x_specs[k].mode;
    copy(out->requests, (const void *)(uintptr_t)stock[4], 30 * K58_REQUEST_BYTES);
    uint32_t used = 0;
    for (uint32_t i = 0; i < sizeof(k58_fields); ++i) {
        uint32_t field = k58_fields[i], stride = k58_strides[i];
        used = (used + 3u) & ~3u;
        uint8_t *table = out->tables + used;
        if (used + K58_COUNT * stride > sizeof(out->tables)) return 4;
        const uint8_t *source = (const uint8_t *)(uintptr_t)stock[field];
        copy(table, source, 30 * stride);
        out->view[field] = (uint32_t)(uintptr_t)table;
        used += K58_COUNT * stride;
    }
    if (k58_apply_row30(out, left)) return 1;
    for (uint32_t k = 0; k < 3u; ++k)
        k82x_apply_row(out, k, &k82x_specs[k + 1u]);
    out->view[2] = (uint32_t)(uintptr_t)out->keys;
    out->view[4] = (uint32_t)(uintptr_t)out->requests;
    out->view[1] = K58_COUNT;
    return 0;
}

static __attribute__((noinline)) uint32_t k58_rebuild_row(
        struct k58_catalog *out, uint8_t *controller, uint32_t k, uint32_t tslot) {
    uint8_t auxiliary[K58_REQUEST_BYTES] __attribute__((aligned(4)));
    typedef uint32_t (*build)(void *, const void *, const void *, uint32_t, void *, void *);
    uint32_t idx = K58_INDEX + k;
    zero(auxiliary, sizeof(auxiliary));
    ((build)0x348ea5u)(out->view, controller + 0x548,
        (const void *)(uintptr_t)(out->view[tslot] + idx * 24u), idx,
        out->requests[idx], auxiliary);
    const uint8_t *req = out->requests[idx];
    if (*(const uint32_t *)(req + 0x20) != out->keys[idx] ||
        *(const uint16_t *)(req + 0x50) != k82x_specs[k].w ||
        *(const uint16_t *)(req + 0x62) != k82x_specs[k].h)
        return 7;
    return 0;
}

static __attribute__((noinline)) uint32_t k58_rebuild_request(
        struct k58_catalog *out, uint8_t *controller, uint32_t ntsc_slow) {
    uint32_t flag = ntsc_slow ? 1u : 0u;
    for (uint32_t k = 0; k < 4u; ++k) {
        uint32_t tslot = (k == 2u) ? (11u + (out->view[3] & 1u))
                       : (k == 3u) ? 12u
                       : (flag ? 11u : 12u);
        uint32_t rc = k58_rebuild_row(out, controller, k, tslot);
        if (rc) return rc;
    }
    out->ntsc_mask = flag ? 3u : 0u;
    return 0;
}

__attribute__((noinline)) uint32_t k58_catalog_attach(struct k58_catalog *out, uint32_t ntsc_slow) {
    uint8_t *controller = (uint8_t *)0x12ba16cu;
    uint32_t **slot = (uint32_t **)(controller + 0x684);
    if (*(uint32_t *)controller != 0xc98220u) return 5;
    uint32_t *stock = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    if (stock != (uint32_t *)(controller + 0x68c)) return 6;
    uint32_t rc = k58_catalog_build(out, stock, ((const volatile uint32_t *)k58_tune)[3]);
    if (rc) return rc;
    rc = k58_rebuild_request(out, controller, ntsc_slow);
    if (rc) return rc;
    /* Published once, storage belongs to the persistent pipeline allocation. */
    if (!__atomic_compare_exchange_n(slot, &stock, out->view, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE))
        return 8;
    return 0;
}

__attribute__((noinline)) uint32_t k58_catalog_refresh(struct k58_catalog *out, uint32_t ntsc_slow) {
    uint8_t *controller = (uint8_t *)0x12ba16cu;
    uint32_t **slot = (uint32_t **)(controller + 0x684);
    if (*(uint32_t *)controller != 0xc98220u) return 5;
    if (__atomic_load_n(slot, __ATOMIC_ACQUIRE) != out->view) return 6;
    uint32_t rc = k58_apply_row30(out, ((const volatile uint32_t *)k58_tune)[3]);
    if (rc) return rc;
    return k58_rebuild_request(out, controller, ntsc_slow);
}

/* Safe even while another mode's slot is live (any_slot_ready!=0): both view[11]
 * (NTSC 47.952p) & view[12] (PAL 50p) are already immutable in tables;
 * rebuilds only requests[30 + row_k] so 0xA1C917 copies exact SGC timing on live switch. */
__attribute__((noinline)) uint32_t k58_catalog_select_timing(
        struct k58_catalog *out, uint32_t row_k, uint32_t ntsc_slow) {
    if (row_k != 0u && row_k != 1u) return 0u;
    uint32_t flag = ntsc_slow ? 1u : 0u;
    uint32_t bit = 1u << row_k;
    if (((out->ntsc_mask & bit) != 0u) == flag) return 0u;
    uint8_t *controller = (uint8_t *)0x12ba16cu;
    uint32_t **slot = (uint32_t **)(controller + 0x684);
    if (*(uint32_t *)controller != 0xc98220u) return 5;
    if (__atomic_load_n(slot, __ATOMIC_ACQUIRE) != out->view) return 6;
    uint32_t rc = k58_rebuild_row(out, controller, row_k, flag ? 11u : 12u);
    if (!rc) out->ntsc_mask = flag ? (out->ntsc_mask | bit) : (out->ntsc_mask & ~bit);
    return rc;
}

uint32_t k58_stage_bytes(void *self, uint32_t index) {
    if (index < K58_INDEX) {
        ((void (*)(void *, uint32_t))0x89aa87u)(self, index);
        return 0;
    }
    if (index >= K58_COUNT) return 1;
    static const uint8_t addresses[10] = {1, 4, 5, 6, 7, 8, 9, 14, 16, 25};
    uint8_t values[10];
    uint32_t col = 14u;
    if (index >= K822_INDEX) {
        /* 0x0822 (col14), 0x0823 (col14), 0x5220 (col2, 3200x1792 2x2 100p Z=75/E=11). */
        static const uint8_t k82x_vals[3][10] = {
            {0x15u, 1u, 5u, 0xe5u, 2u, 0x95u, 6u, 0x0eu, 0x23u, 0x2du},
            {0x15u, 1u, 5u, 0x5bu, 3u, 0x1fu, 6u, 0x10u, 0x21u, 0x2bu},
            {0x08u, 1u, 5u, 0x63u, 2u, 0x93u, 3u, 0x0bu, 0x26u, 0x30u},
        };
        if (index == K5220_INDEX) col = 2u;
        copy(values, k82x_vals[index - K822_INDEX], 10u);
    } else {
        const volatile uint32_t *tune = k58_tune;
        uint32_t flags = tune[4];
        col = (flags & 4u) ? 6u : 14u;
        uint32_t r06_07 = tune[5] ? tune[5] : 0x030fu;
        uint32_t r08_09 = tune[6] ? tune[6] : 0x065eu;
        uint32_t packed = tune[7];
        uint32_t r01 = (packed & 0xffu) ? (packed & 0xffu) : 0x03u;
        uint32_t zaf_r10 = k58_zaf_r10(packed);
        uint32_t zaf_r0e = (packed >> 16) & 0xffu;
        if (!zaf_r0e) zaf_r0e = (zaf_r10 < 49u) ? (49u - zaf_r10) : 8u;
        values[0] = (uint8_t)r01;
        values[3] = (uint8_t)(r06_07 & 0xffu);
        values[4] = (uint8_t)((r06_07 >> 8) & 0xffu);
        values[5] = (uint8_t)(r08_09 & 0xffu);
        values[6] = (uint8_t)((r08_09 >> 8) & 0xffu);
        if (flags & 8u) {
            values[1] = 0x00u; values[2] = 0x01u;
            values[7] = values[8] = values[9] = 0u;
        } else {
            values[1] = 0x01u; values[2] = 0x05u;
            values[7] = (uint8_t)zaf_r0e;
            values[8] = (uint8_t)zaf_r10;
            values[9] = (uint8_t)(zaf_r10 + 10u);
        }
    }
    for (uint32_t i = 0; i < 129; ++i) {
        const uint8_t *row = (const uint8_t *)(uintptr_t)(0xfb33ec + 24 * i);
        volatile uint8_t *dst = *(volatile uint8_t * const *)row;
        uint16_t address = *(const uint16_t *)(dst - 2);
        uint8_t value = row[4 + col];
        for (uint32_t j = 0; j < 10; ++j)
            if (address == addresses[j]) value = values[j];
        *dst = value;
    }
    return 0;
}

extern uint32_t k58_arfocus_orig_call(uint32_t a1);

static __attribute__((noinline))
int k58_inset_axis(uint32_t r0, uint32_t rw, uint32_t mul, uint32_t base, uint32_t step,
                   uint32_t start, uint32_t count, uint32_t *out_s, uint32_t *out_c) {
    uint32_t m = (rw * mul) >> 16;
    uint32_t lo = r0 + m, hi = r0 + rw - m;
    uint32_t a = start, b = start + count - 1u;
    while (a < b && base + a * step < lo) a++;
    while (b > a && base + b * step > hi) b--;
    if (b <= a) return 0;
    *out_s = a;
    *out_c = b - a + 1u;
    return 1;
}

uint32_t k58_arfocus_window_impl(uint32_t a1) {
    if (!a1 || *(const volatile uint32_t *)0x011d09e8u != 0x0882u)
        return k58_arfocus_orig_call(a1);
    uint32_t *obj = (uint32_t *)(uintptr_t)a1;
    uint32_t rw = obj[11], rh = obj[12], dx = obj[17], dy = obj[18], cc = obj[21], cr = obj[22];
    if (!rw || !rh || !dx || !dy || !cc || !cr)
        return k58_arfocus_orig_call(a1);
    uint32_t c0, cn, r0, rn;
    if (!k58_inset_axis(obj[9],  rw, 2458u, obj[15], dx, obj[19], cc, &c0, &cn) ||
        !k58_inset_axis(obj[10], rh, 2913u, obj[16], dy, obj[20], cr, &r0, &rn))
        return k58_arfocus_orig_call(a1);
    uint32_t saved[4];
    copy(saved, obj + 19, sizeof(saved));
    obj[19] = c0; obj[20] = r0; obj[21] = cn; obj[22] = rn;
    uint32_t ret = k58_arfocus_orig_call(a1);
    copy(obj + 19, saved, sizeof(saved));
    return ret;
}
