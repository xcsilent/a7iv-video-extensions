/*
 * SplitEE 5002 dual-EE pair builder, controller binder, 4352x2904 intermediate
 * family recipe, and 3840x2160 UHD RC geometry projection for ILCE-7M4 6.02.
 */
#include "cp_splitee.h"
#include "cp_mem_utils.h"
#include <stddef.h>

typedef uint32_t u32;
typedef uint8_t  u8;
typedef u32 (*builder_fn)(void *, const void *, const void *, u32, u32,
                          const void *, const void *, const void *,
                          const void *, const void *, void *);

_Static_assert(sizeof(void *) == 4, "CP32 ABI");
_Static_assert(sizeof(struct k60_split5002_inputs) == 592, "inputs ABI");
_Static_assert(sizeof(struct k60_split5002_pair) == 6352, "pair ABI");
_Static_assert(sizeof(struct k60_split5002_scope) == 20, "scope ABI");

static u32 word(const void *p) { return *(volatile const u32 *)p; }
static unsigned half(const void *p) { return *(const volatile uint16_t *)p; }
static u32 at(u32 a) { return *(volatile const u32 *)(uintptr_t)a; }

__attribute__((noinline)) int k60_s2_native_span(const void *p, u32 n) {
    uintptr_t a = (uintptr_t)p;
    return !(a & 3u) && n <= 0x520000u && a >= 0x1046000u && a <= 0x15643fcu - n;
}

__attribute__((noinline)) int k60_s2_live_slot(const void *p) {
    for (u32 i = 0; i < 12u; ++i) {
        if ((uintptr_t)p == 0x143f724u + i * 0x1608u) {
            return *(volatile const u32 *)p == 0xd34cb4u &&
                   *(volatile const u32 *)((const u8 *)p + 4u) != 0u;
        }
    }
    return 0;
}

static __attribute__((noinline)) int span_any(const void *p, u32 n) {
    uintptr_t a = (uintptr_t)p;
    return a && !(a & 3u) && a <= UINT32_MAX - n;
}
static __attribute__((noinline)) int separate(const void *a, u32 na, const void *b, u32 nb) {
    return (uintptr_t)a + na <= (uintptr_t)b || (uintptr_t)b + nb <= (uintptr_t)a;
}
#define equal cp_equal
#define copy  cp_copy
#define zero  cp_zero
static int request5002(const u8 *r) {
    return k60_stream_mode(word(r + 0x20u)) && !r[0xa4u] && !r[0xa8u] && !r[0xa9u];
}
uint32_t k60_split5002_build(struct k60_split5002_pair *p,
                             const struct k60_split5002_inputs *in) {
    if (!k60_s2_private_span(p, sizeof(*p)))
        return K60_SPLIT_INVALID;
    p->ready = 0;
    if (!k60_s2_private_span(in, sizeof(*in)) || !request5002(in->request) ||
        !half(in->source80 + 52u) ||
        !half(in->parameters12 + 8u) || !half(in->parameters12 + 10u) ||
        !in->target[0] || !in->target[1])
        return K60_SPLIT_INVALID;

    static const u32 aux[2] = { 1u, 0u };
    zero(&p->config[0][0], 2u * K60_SPLIT_CONFIG_SIZE);
    u32 rc = ((builder_fn)(uintptr_t)0x6ccdbfu)(
        p->config[0], in->source80, in->signal80, 0u, 0u,
        in->control36, in->parameters12, aux,
        in->coefficients20, in->target, p->config[1]);
    if (rc)
        return rc;
    if (word(p->config[0]) != 1u || word(p->config[1]) != 1u)
        return K60_SPLIT_INVALID;
    static const u32 main_desc_880[2] = { 0xbf5ec8u, 0xbf6a80u };
    static const u32 main_desc_821[2] = { 0xbf4758u, 0xbf5310u };
    const u32 *main_desc = (word(in->request + 0x20u) == 0x822u) ? main_desc_821 : main_desc_880;
    for (u32 i = 0; i < 2u; ++i) {
        if (!word(p->config[i] + 0xcu + 45u * 4u) ||
            word(p->config[i] + 0xcu + 130u * 4u) == UINT32_MAX)
            return K60_SPLIT_INVALID;
        /* Populate stock cam14/cam26 descriptor pointers (+0x250 control36)
         * so dynamic Layer 2 rect reconfig (0x6CE7A2: breathing/zoom/Active SS) never derefs NULL. */
        copy(p->config[i] + 4u, (const u8 *)&main_desc[i], 4u);
    }
    copy(p->request, in->request, K60_SPLIT_REQUEST_SIZE);
    __asm__ volatile("dmb ish" ::: "memory");
    p->ready = K60_SPLIT_PAIR_READY;
    return 0;
}

uint32_t k60_split5002_bind(struct k60_split5002_scope *s,
                            const struct k60_split5002_pair *p,
                            void *parent, const u8 *request) {
    if (!k60_s2_private_span(s, sizeof(*s)) ||
        !k60_s2_private_span(p, sizeof(*p)) ||
        !k60_s2_native_span(parent, 0x11ccu) ||
        !k60_s2_native_span(request, K60_SPLIT_REQUEST_SIZE))
        return K60_SPLIT_INVALID;
    void *child = (void *)(uintptr_t)word((const u8 *)parent + 0x2ccu);
    if (!k60_s2_native_span(child, 0x11ccu) || !separate(parent, 0x11ccu, child, 0x11ccu))
        return K60_SPLIT_INVALID;
    for (u32 i = 0; i < sizeof(*s) / 4u; ++i)
        if (word((const u8 *)s + 4u * i))
            return K60_SPLIT_INVALID;
    if (p->ready != K60_SPLIT_PAIR_READY || !request5002(request))
        return K60_SPLIT_INVALID;
    __asm__ volatile("dmb ish" ::: "memory");
    if (!equal(request, p->request, K60_SPLIT_REQUEST_SIZE) ||
        word(parent) != 0xbf2784u || word(p->config[0]) != 1u ||
        word(p->config[1]) != 1u || word(child) != 0xbf2838u ||
        word((const u8 *)parent + 0x144u) != (u32)(uintptr_t)parent + 0x6a8u ||
        word((const u8 *)child + 0x144u) != (u32)(uintptr_t)child + 0x6a8u)
        return K60_SPLIT_INVALID;

    s->controller[0] = parent;
    s->controller[1] = child;
    s->configuration[0] = (u8 *)parent + 0x6a8u;
    s->configuration[1] = (u8 *)child + 0x6a8u;
    __asm__ volatile("dmb ish" ::: "memory");
    s->pair = p;
    return 0;
}

uint32_t k60_family_build(struct k60_split5002_family *f, const u8 *r) {
    typedef void (*defaults)(u32, void *, void *, void *, void *);
    struct k60_split5002_inputs *in = &f->input;
    if (__atomic_load_n(&f->publication, __ATOMIC_ACQUIRE) != 1u)
        return K60_SPLIT_INVALID;
    copy(in->request, r, 348);
    copy(in->source80, r + 0x48, 38);
    *(uint16_t *)(in->source80 + 52) = *(const uint16_t *)(r + 0x30);
    *(u32 *)(in->source80 + 56) = 0x42900000u;
    *(u32 *)(in->source80 + 60) = 0x43c60000u;
    in->source80[41] = 1;
    copy(in->signal80, r + 0x6e, 38);
    *(u32 *)(in->signal80 + 68) = 2;
    *(uint16_t *)(in->signal80 + 80) = 1;
    *(uint16_t *)(in->signal80 + 90) = 1;
    u32 aux[2] = { 0, 0 };
    ((defaults)0x6d89fbu)(0, in->control36, in->parameters12, aux, in->coefficients20);
    copy(in->control36, (const void *)0xbf6118u, 36); /* 880 cam14 descriptor+250 */
    f->aspect[0] = at(0x123dcf4u);
    f->aspect[1] = at(0x123dcf8u);
    u32 mode = word(r + 0x20u);
    in->target[0] = 4352u;
    in->target[1] = 2904u;
    if (mode == 0x882u) {
        /* One immutable 4K intermediate for both final encoder profiles. HD
         * uses the existing RC downsampler after the 5.76K -> 4K EE stage. */
        if (half(r+0x50) != 5760 || half(r+0x62) != 3240 ||
            word(r+0x24) < 300u || word(r+0x24) > 2000u || word(r+0x28) < 2000u || word(r+0x28) > 12000u)
            return K60_SPLIT_INVALID;
        in->target[0] = 3840;
        in->target[1] = 2160;
    } else if (mode == 0x822u) {
        /* 4672x3114 S35 3:2 -> 4336x2890 SplitEE intermediate (fits PFR 3.16 MB,
         * 1.13x EIS/distortion margin for 3840x2560, 4x4 sub_div matches stock 0x0821). */
        if (half(r+0x50) != 4672 || half(r+0x62) != 3114)
            return K60_SPLIT_INVALID;
        *(u32 *)(in->coefficients20 + 4u) = 0x00040004u;
        in->target[0] = 4336;
        in->target[1] = 2890;
    }

    u32 rc = k60_split5002_build(&f->pair, in);
    if (!rc && (f->aspect[0] != at(0x123dcf4u) || f->aspect[1] != at(0x123dcf8u)))
        rc = K60_SPLIT_INVALID;
    for (u32 side = 0; !rc && side < 2u; ++side) {
        const u8 *p = f->pair.config[side];
        if (mode == 0x882u || mode == 0x822u) {
            const uint16_t *g = (const uint16_t *)(p+0xa24);
            u32 gx = (mode == 0x882u) ? (side * 1920u) : (side ? 2176u : 0u);
            u32 gw = (mode == 0x882u) ? 1920u : (side ? 2160u : 2176u);
            u32 gh = (mode == 0x882u) ? 2160u : 2890u;
            if (g[0] != gx || g[1] || g[2] != gw || g[3] != gh)
                rc = K60_SPLIT_INVALID;
            continue;
        }
        if (!equal(p + 12, (const void *)0xc01cbcu, 124) ||
            *(const u32 *)(p + 0xc + 45 * 4) != at(0xc01a48u + 0x328u) ||
            *(const u32 *)(p + 0xc + 130 * 4) != at(0xc01a48u + 0x3b8u))
            rc = K60_SPLIT_INVALID;
    }
    if (rc) {
        f->pair.ready = 0;
        return rc;
    }
    __atomic_store_n(&f->publication, K60_FAMILY_READY, __ATOMIC_RELEASE);
    return 0;
}

int k60_family_matches(const struct k60_split5002_family *f, const u8 *r) {
    return f &&
           __atomic_load_n(&f->publication, __ATOMIC_ACQUIRE) == K60_FAMILY_READY &&
           equal(f->pair.request, r, K60_SPLIT_REQUEST_SIZE);
}

static __attribute__((noinline)) void k60_project_pair_geometry(
        const struct k60_split5002_pair *p, u32 offset,
        uint16_t *out, uint16_t *left, uint16_t *right) {
    typedef void (*project)(void *, const void *);
    typedef void (*merge)(void *, const void *, const void *, u32);
    uint16_t l[10], r[10];
    const u8 *a = p->config[0] + 0x894 + offset;
    const u8 *b = p->config[1] + 0x894 + offset;
    project fn = (project)(offset == 0x128u ? 0x6c613fu : 0x6c6023u);
    fn(l, a);
    fn(r, b);
    if (left) copy((u8 *)left, (const u8 *)l, 20);
    if (right) copy((u8 *)right, (const u8 *)r, 20);
    ((merge)0x6c5f09u)(out, l, r, *(const uint16_t *)b);
}

void k60_family_geometry(const struct k60_split5002_family *f, u32 offset,
                         uint16_t *out, uint16_t *left, uint16_t *right) {
    k60_project_pair_geometry(&f->pair, offset, out, left, right);
}

int k60_split5002_same_recipe(const u8 *a, const u8 *b) {
    if (!span_any(a, K60_SPLIT_REQUEST_SIZE) || !span_any(b, K60_SPLIT_REQUEST_SIZE))
        return 0;
    return equal(a, b, K60_SPLIT_REQUEST_SIZE);
}

static u32 rc_geometry_reuse(const struct k60_split5002_pair *p, const u8 *request,
                             const u8 *source, u8 *q) {
    if (!separate(p, sizeof(*p), source, 832) ||
        p->ready != K60_SPLIT_PAIR_READY || !k60_stream_mode(word(source)) ||
        source[5] || source[6] || word(source + 0x14) != 2 || word(source + 0x18) != 2 ||
        word(source + 0x1c) || word(source + 0x110) != word(source) ||
        !equal(request, source + 0xf0, K60_SPLIT_REQUEST_SIZE) ||
        !k60_split5002_same_recipe(p->request, request) ||
        word(p->config[0]) != 1 || word(p->config[1]) != 1)
        return K60_SPLIT_INVALID;

    const u8 *a = p->config[0] + 0x894, *b = p->config[1] + 0x894;
    uint16_t values[26];
    k60_project_pair_geometry(p, 0xa8u, values, 0, 0);
    k60_project_pair_geometry(p, 0x128u, values + 10, 0, 0);
    values[20] = *(const uint16_t *)(b + 0x190) + *(const uint16_t *)(b + 0x1a4)
               - *(const uint16_t *)(a + 0x1a0);
    values[21] = *(const uint16_t *)(b + 0x1a6);
    values[22] = *(const uint16_t *)(a + 0x1a4);
    values[23] = *(const uint16_t *)(a + 0x1a6);
    values[24] = *(const uint16_t *)(b + 0x1a4);
    values[25] = *(const uint16_t *)(b + 0x1a6);
    for (u32 i = 20u; i < 26u; ++i)
        if (!values[i]) return K60_SPLIT_INVALID;
    copy(q + 0x14, (const u8 *)values, sizeof(values));
    return 0;
}

__attribute__((noinline))
uint32_t k60_split5002_prepare_rc_reuse(const struct k60_split5002_pair *p,
                                        const u8 *request, const u8 *source,
                                        const void *bundle, u8 *q) {
    typedef u32 (*native_q)(const void *, void *);
    if (!span_any(request, K60_SPLIT_REQUEST_SIZE) || !span_any(q, 80) ||
        !span_any(bundle, 0x60) || !span_any(source, 832) || !span_any(p, sizeof(*p)))
        return K60_SPLIT_INVALID;

    const u8 *context = (const u8 *)(uintptr_t)word((const u8 *)bundle + 12);
    if (!span_any(context, 0xae8))
        return K60_SPLIT_INVALID;
    const u8 *selected = context + (word(context + 0x77c) ? 0x20 : 0x6a8);
    if (source != selected)
        return K60_SPLIT_INVALID;

    u8 geometry_q[80] __attribute__((aligned(4)));
    u32 rc = rc_geometry_reuse(p, request, source, geometry_q);
    if (rc)
        return rc;

    u8 next[80] __attribute__((aligned(4)));
    copy(next, q, sizeof(next));
    rc = ((native_q)0x4455a5u)(bundle, next);
    if (rc)
        return rc;
    copy(next + 0x14, geometry_q + 0x14, 52);

    const uint16_t *target = (const uint16_t *)(next + 72);
    const uint16_t *combined = (const uint16_t *)(next + 60);
    u32 want_wh = k60_profile_plan_wh(source);
    if (next[0] != 1u || !want_wh || word(next + 72) != want_wh ||
        combined[0] < target[0] || combined[1] < target[1])
        return K60_SPLIT_INVALID;
    copy(q, next, sizeof(next));
    return 0;
}
