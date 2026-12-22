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
__attribute__((used)) const uint32_t k58_tune[8] = {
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

static __attribute__((noinline,section(".text.rc_prepare")))
void k58_build_zaf_sgc(uint32_t *w, uint32_t z, uint32_t e, uint32_t h, uint32_t s35_a) {
    /* Clone 624 B from stock 0x0880 (0xC12A40, s35_a==0) or 0x0821 (0xC127D0, s35_a!=0)
     * ZafSgcTable and patch exact (Z, E, H, A) words verified against 0x0880, 0x0821 & 0xA000. */
    copy(w, (const void *)(s35_a ? 0xc127d0u : 0xc12a40u), 624u);
    uint32_t w0 = s35_a ? 0x09e0u : 0x0dc0u;
    uint32_t w14 = s35_a ? 0x09e0u : 0x0dbcu;
    uint32_t vb = s35_a ? 316u : 440u;
    uint32_t z3 = z + 3u, z23 = z + 23u;
    uint32_t vb_z3 = z3 | (vb << 16);
    uint32_t z23_635 = z23 | (635u << 16);
    w[0x004u / 4u] = (w0 + 8u) | ((z + 4u) << 16);
    w[0x00cu / 4u] = w0 | (z << 16);
    w[0x014u / 4u] = w14 | (z << 16);
    w[0x034u / 4u] = e | (w0 << 16);
    w[0x038u / 4u] = z | ((s35_a ? 496u : 2u) << 16);
    w[0x03cu / 4u] = e | (w14 << 16);
    w[0x040u / 4u] = z;
    w[0x0a4u / 4u] = z + 25u;
    w[0x0b4u / 4u] = (s35_a ? s35_a : 3240u) + z + 102u;
    w[0x0c8u / 4u] = 24u | ((z + 85u) << 16);
    if (!s35_a) {
        /* E3 N635/Z73 session 154304. Keep FF vertical halves. */
        w[0x088u / 4u] = 640u;
        w[0x08cu / 4u] = 635u | (635u << 16);
        w[0x128u / 4u] = 23u | (635u << 16);
        w[0x13cu / 4u] = (h * 11u) / 2u;
    }
    w[0x114u / 4u] = (z + 24u) | (644u << 16);
    w[0x120u / 4u] = w[0x130u / 4u] = z23_635;
    w[0x140u / 4u] = 1u | (z23 << 16);
    w[0x168u / 4u] = z23;
    w[0x170u / 4u] = z3 | ((vb + 12u) << 16);
    w[0x180u / 4u] = w[0x188u / 4u] = w[0x1e4u / 4u] = vb_z3;
    w[0x18cu / 4u] = z3 | ((vb + 2u) << 16);
    w[0x1c0u / 4u] = w[0x1ccu / 4u] = 4u | (z3 << 16);
    w[0x1dcu / 4u] = (z + 5u) | ((vb + 7u) << 16);
}

static __attribute__((noinline)) void k58_clone_row(struct k58_catalog *out, uint32_t dst_idx, uint32_t src_idx) {
    for (uint32_t i = 0; i < sizeof(k58_fields); ++i) {
        uint8_t *table = (uint8_t *)(uintptr_t)out->view[k58_fields[i]];
        uint32_t stride = k58_strides[i];
        copy(table + dst_idx * stride, table + src_idx * stride, stride);
    }
}

struct k82x_spec {
    uint16_t w, h, y_orig, e;
};

static const struct k82x_spec k82x_specs[3] = {
    /* [0]=0x0882 (5760x3240), [1]=0x0822 (5024x3350, 1.395x), [2]=0x0823 (4672x3114, 1.50x) */
    {5760u, 3240u, 0u, 0u},
    {5024u, 3350u, 660u, 14u},
    {4672u, 3114u, 778u, 16u},
};

static __attribute__((noinline, section(".text.k58_hooks")))
void k82x_apply_row(struct k58_catalog *out, uint32_t k, const struct k82x_spec *s) {
    /* Clone S35 3:2 row (k=0 -> 0x0822 idx31, k=1 -> 0x0823 idx32) from stock row 23 (0x0821),
     * deriving pad/x_orig/z/r19/drv8 & building ZafSgcTable + IPL0_2 in one loop body. */
    uint32_t idx = K822_INDEX + k;
    uint32_t pad = (5048u - s->w) >> 1;
    uint32_t x_orig = 980u + pad;
    uint32_t r10 = 49u - s->e;
    uint32_t z = 2u * r10 - 1u;
    k58_clone_row(out, idx, 23u);
    uint16_t *f5 = (uint16_t *)(uintptr_t)(out->view[5] + idx * 20u);
    f5[2] = (uint16_t)x_orig;
    f5[3] = s->y_orig;
    f5[9] = s->e;
    uint16_t *f8 = (uint16_t *)(uintptr_t)(out->view[8] + idx * 14u);
    f8[3] = (uint16_t)x_orig;
    f8[4] = s->y_orig;
    f8[6] = (uint16_t)(s->e * 48u + 19u);
    uint16_t *primary = (uint16_t *)(uintptr_t)(out->view[13] + idx * 38u);
    primary[2] = (uint16_t)pad;
    primary[4] = s->w;
    primary[6] = (uint16_t)pad;
    primary[13] = s->h;
    uint16_t *secondary = (uint16_t *)(uintptr_t)(out->view[14] + idx * 38u);
    secondary[13] = (uint16_t)z;
    uint16_t *derived = (uint16_t *)(uintptr_t)(out->view[17] + idx * 18u);
    derived[4] = (uint16_t)(r10 + 10u);
    derived[8] = (uint16_t)(1356u + ((s->h - 2628u) >> 1));
    struct k82x_aux *aux = &out->s35[k];
    k58_build_zaf_sgc(aux->zaf_sgc, z, s->e, 356u, s->h);
    copy(aux->ipl0_2, (const void *)0xbf50b4u, sizeof(aux->ipl0_2));
    aux->ipl0_2[0] = ((uint32_t)s->y_orig << 16) | 0x0101u;
}
/* The published table is immutable until reboot. Do not rewrite a buffer
 * for which an asynchronous CamCore consumer may already hold a pointer. */
static __attribute__((noinline,section(".text.rc_prepare")))
uint32_t k58_init_zaf_sgc(struct k58_catalog *out, uint32_t h, uint32_t z,
                        uint32_t e, uint32_t enabled) {
    if (__atomic_load_n(&out->zaf_sgc_valid, __ATOMIC_ACQUIRE))
        return !enabled || out->zaf_sgc_key[0]!=h || out->zaf_sgc_key[1]!=z || out->zaf_sgc_key[2]!=e ? 9u : 0u;
    if (!enabled) return 0u;
    k58_build_zaf_sgc(out->zaf_sgc_table,z,e,h,0u);
    out->zaf_sgc_key[0]=h; out->zaf_sgc_key[1]=z; out->zaf_sgc_key[2]=e;
    __atomic_store_n(&out->zaf_sgc_valid,1u,__ATOMIC_RELEASE);
    return 0u;
}


static __attribute__((noinline, section(".text.k58_hooks"))) int k58_tune_valid(
        const volatile uint32_t *tune, uint32_t left) {
    uint32_t h = tune[0], v = tune[1];
    return left <= 1248u && !(left & 3u) &&
           h >= 300u && h <= 2000u && v >= 2000u && v <= 12000u;
}

static __attribute__((section(".text.k58_hooks"))) uint32_t k58_apply_row30(struct k58_catalog *out, uint32_t left) {
    const volatile uint32_t *tune = k58_tune;
    if (!k58_tune_valid(tune, left)) return 1;
    uint32_t timing[6];
    timing[0] = timing[3] = tune[0];
    timing[1] = timing[4] = tune[1];
    timing[2] = timing[5] = tune[2];
    uint32_t flags = tune[4];
    uint32_t r10 = k58_zaf_r10(tune[7]);
    uint32_t e = (tune[7] >> 16) & 0xffu;
    if (!e) e = 49u - r10;
    if (k58_init_zaf_sgc(out,timing[0],2u*r10-1u,e,!(flags&8u))) return 9u;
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
    copy((void *)(uintptr_t)(out->view[12] + K58_INDEX * 24), timing, sizeof(timing));
    copy((void *)(uintptr_t)(out->view[11] + K58_INDEX * 24), timing, sizeof(timing));
    return 0;
}

__attribute__((noinline, section(".text.k58_hooks"))) uint32_t k58_catalog_build(struct k58_catalog *out, const uint32_t *stock,
                            uint32_t left) {
    /* Validate the complete pointer layout before dereferencing stock tables. */
    static const uint32_t expected[18] = {
        0xc995a4, 30, 0xc98330, 0, 0x1fd1224, 0xc983a8,
        0xd95aa8, 0xc99230, 0xd96394, 0xc98600, 0xc98948,
        0xc98ab0, 0xc98d80, 0xd95aac, 0xd95f20, 0xc99050,
        0xc99578, 0xd96538
    };
    if (!out || !stock || ((uintptr_t)out & 3u) || !k58_tune_valid(k58_tune, left))
        return 1;
    for (uint32_t i = 0; i < 18; ++i)
        if (i == 3 ? stock[i] > 1 : stock[i] != expected[i]) return 2;
    const uint32_t *keys = (const uint32_t *)(uintptr_t)stock[2];
    if (keys[9] != 0x880 || keys[23] != 0x821) return 3;
    for (uint32_t i = 0; i < 30; ++i)
        if (keys[i] == K58_MODE || keys[i] == K822_MODE || keys[i] == K823_MODE) return 3;
    zero(out, sizeof(*out));
    copy(out->view, stock, sizeof(out->view));
    copy(out->keys, keys, 30 * sizeof(*keys));
    out->keys[K58_INDEX] = K58_MODE;
    out->keys[K822_INDEX] = K822_MODE;
    out->keys[K823_INDEX] = K823_MODE;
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
    for (uint32_t k = 0; k < 2u; ++k)
        k82x_apply_row(out, k, &k82x_specs[k + 1u]);
    out->view[2] = (uint32_t)(uintptr_t)out->keys;
    out->view[4] = (uint32_t)(uintptr_t)out->requests;
    out->view[1] = K58_COUNT;
    return 0;
}

static __attribute__((noinline, section(".text.k58_hooks"))) uint32_t k58_rebuild_request(struct k58_catalog *out, uint8_t *controller) {
    uint8_t auxiliary[K58_REQUEST_BYTES] __attribute__((aligned(4)));
    typedef uint32_t (*build)(void *, const void *, const void *, uint32_t, void *, void *);
    for (uint32_t k = 0; k < 3u; ++k) {
        uint32_t idx = K58_INDEX + k;
        uint32_t tslot = k ? (11u + (out->view[3] & 1u)) : 12u;
        zero(auxiliary, sizeof(auxiliary));
        ((build)0x348ea5u)(out->view, controller + 0x548,
            (const void *)(uintptr_t)(out->view[tslot] + idx * 24u), idx,
            out->requests[idx], auxiliary);
        const uint8_t *req = out->requests[idx];
        if (*(const uint32_t *)(req + 0x20) != out->keys[idx] ||
            *(const uint16_t *)(req + 0x50) != k82x_specs[k].w ||
            *(const uint16_t *)(req + 0x62) != k82x_specs[k].h)
            return 7;
    }
    return 0;
}

__attribute__((noinline, section(".text.k58_hooks"))) uint32_t k58_catalog_attach(struct k58_catalog *out) {
    uint8_t *controller = (uint8_t *)0x12ba16cu;
    uint32_t **slot = (uint32_t **)(controller + 0x684);
    if (*(uint32_t *)controller != 0xc98220u) return 5;
    uint32_t *stock = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    if (stock != (uint32_t *)(controller + 0x68c)) return 6;
    uint32_t rc = k58_catalog_build(out, stock, ((const volatile uint32_t *)k58_tune)[3]);
    if (rc) return rc;
    rc = k58_rebuild_request(out, controller);
    if (rc) return rc;
    /* Published once, storage belongs to the persistent pipeline allocation. */
    if (!__atomic_compare_exchange_n(slot, &stock, out->view, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE))
        return 8;
    return 0;
}

__attribute__((noinline, section(".text.k58_hooks"))) uint32_t k58_catalog_refresh(struct k58_catalog *out) {
    uint8_t *controller = (uint8_t *)0x12ba16cu;
    uint32_t **slot = (uint32_t **)(controller + 0x684);
    if (*(uint32_t *)controller != 0xc98220u) return 5;
    if (__atomic_load_n(slot, __ATOMIC_ACQUIRE) != out->view) return 6;
    uint32_t rc = k58_apply_row30(out, ((const volatile uint32_t *)k58_tune)[3]);
    if (rc) return rc;
    return k58_rebuild_request(out, controller);
}

__attribute__((section(".text.k58_hooks"))) uint32_t k58_stage_bytes(void *self, uint32_t index) {
    if (index < K58_INDEX) {
        ((void (*)(void *, uint32_t))0x89aa87u)(self, index);
        return 0;
    }
    if (index != K58_INDEX && index != K822_INDEX && index != K823_INDEX) return 1;
    static const uint8_t addresses[10] = {1, 4, 5, 6, 7, 8, 9, 14, 16, 25};
    uint8_t values[10];
    uint32_t col = 14u;
    if (index == K822_INDEX || index == K823_INDEX) {
        /* 0x0822 (5024x3350, 1.395x, Z=69/E=14) & 0x0823 (4672x3114, 1.50x, Z=65/E=16). */
        static const uint8_t k82x_vals[2][10] = {
            {0x15u, 1u, 5u, 0xe5u, 2u, 0x95u, 6u, 0x0eu, 0x23u, 0x2du},
            {0x15u, 1u, 5u, 0x5bu, 3u, 0x1fu, 6u, 0x10u, 0x21u, 0x2bu},
        };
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

static __attribute__((noinline, section(".text.k58_hooks")))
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

__attribute__((section(".text.k58_hooks"))) uint32_t k58_arfocus_window_impl(uint32_t a1) {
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
