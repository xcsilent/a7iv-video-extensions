/*
 * SplitEE 5002 dual-EE pair builder, controller binder, 4352x2904 intermediate
 * family recipe, and 3840x2160 UHD RC geometry projection for ILCE-7M4 6.02.
 */
#include "hs4k_splitee.h"
#include <stddef.h>

typedef uint32_t u32;
typedef uint8_t  u8;
#ifndef K60_INTERMEDIATE_WIDTH
#define K60_INTERMEDIATE_WIDTH 4352u
#endif
#ifndef K60_INTERMEDIATE_HEIGHT
#define K60_INTERMEDIATE_HEIGHT 2904u
#endif
_Static_assert((K60_INTERMEDIATE_WIDTH == 4352u && K60_INTERMEDIATE_HEIGHT == 2904u) ||
               (K60_INTERMEDIATE_WIDTH == 4032u && K60_INTERMEDIATE_HEIGHT == 2688u) ||
               (K60_INTERMEDIATE_WIDTH == 3840u && K60_INTERMEDIATE_HEIGHT == 2560u),
               "unsupported intermediate canvas");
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

static int span_any(const void *p, u32 n) {
    uintptr_t a = (uintptr_t)p;
    return a && !(a & 3u) && a <= UINT32_MAX - n;
}
static int separate(const void *a, u32 na, const void *b, u32 nb) {
    return (uintptr_t)a + na <= (uintptr_t)b || (uintptr_t)b + nb <= (uintptr_t)a;
}
static int equal(const u8 *a, const u8 *b, u32 n) {
    for (u32 i = 0; i < n; ++i)
        if (a[i] != b[i]) return 0;
    return 1;
}
static void copy(u8 *a, const u8 *b, u32 n) {
    for (u32 i = 0; i < n; ++i) a[i] = b[i];
}
static void zero(u8 *a, u32 n) {
    for (u32 i = 0; i < n; ++i) a[i] = 0;
}
static int request5002(const u8 *r) {
    return word(r + 0x20u) == 0x5002u && !r[0xa4u] && !r[0xa8u] && !r[0xa9u];
}
static int positive_float(const u8 *p) {
    u32 n = word(p);
    return !(n & 0x80000000u) && (n & 0x7fffffffu) && (n & 0x7f800000u) != 0x7f800000u;
}

uint32_t k60_split5002_build(struct k60_split5002_pair *p,
                             const struct k60_split5002_inputs *in) {
    if (!k60_s2_private_span(p, sizeof(*p)))
        return K60_SPLIT_INVALID;
    p->ready = 0;
    if (!k60_s2_private_span(in, sizeof(*in)) ||
        !separate(p, sizeof(*p), in, sizeof(*in)) ||
        !request5002(in->request))
        return K60_SPLIT_INVALID;
    if (!equal(in->source80, in->request + 0x48u, 38u) ||
        !equal(in->signal80, in->request + 0x6eu, 38u) ||
        in->source80[41] != 1u ||
        word(in->signal80 + 68u) != 2u || word(in->signal80 + 72u) ||
        half(in->signal80 + 80u) != 1u || half(in->signal80 + 90u) != 1u ||
        word(in->signal80 + 82u) || word(in->signal80 + 86u) ||
        !half(in->source80 + 52u) ||
        !positive_float(in->source80 + 56u) || !positive_float(in->source80 + 60u) ||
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
    static const u32 main_desc[2] = { 0xbf5ec8u, 0xbf6a80u };
    for (u32 i = 0; i < 2u; ++i) {
        if (!word(p->config[i] + 0xcu + 45u * 4u) ||
            word(p->config[i] + 0xcu + 130u * 4u) == UINT32_MAX)
            return K60_SPLIT_INVALID;
        /* Populate stock 0x0880 cam14/cam26 descriptor pointers (+0x250 = 0xBF6118 control36)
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
        !k60_s2_native_span(request, K60_SPLIT_REQUEST_SIZE) ||
        !separate(s, sizeof(*s), p, sizeof(*p)) ||
        !separate(s, sizeof(*s), parent, 0x11ccu) ||
        !separate(p, sizeof(*p), parent, 0x11ccu) ||
        !separate(request, K60_SPLIT_REQUEST_SIZE, s, sizeof(*s)) ||
        !separate(request, K60_SPLIT_REQUEST_SIZE, p, sizeof(*p)) ||
        !separate(request, K60_SPLIT_REQUEST_SIZE, parent, 0x11ccu))
        return K60_SPLIT_INVALID;
    for (u32 i = 0; i < sizeof(*s) / 4u; ++i)
        if (word((const u8 *)s + 4u * i))
            return K60_SPLIT_INVALID;
    if (p->ready != K60_SPLIT_PAIR_READY || !request5002(request))
        return K60_SPLIT_INVALID;
    __asm__ volatile("dmb ish" ::: "memory");
    if (!equal(request, p->request, K60_SPLIT_REQUEST_SIZE) ||
        word(parent) != 0xbf2784u || word(p->config[0]) != 1u ||
        word(p->config[1]) != 1u)
        return K60_SPLIT_INVALID;

    void *child = (void *)(uintptr_t)word((const u8 *)parent + 0x2ccu);
    if (!k60_s2_native_span(child, 0x11ccu) ||
        !separate(parent, 0x11ccu, child, 0x11ccu) ||
        !separate(s, sizeof(*s), child, 0x11ccu) ||
        !separate(p, sizeof(*p), child, 0x11ccu) ||
        !separate(request, K60_SPLIT_REQUEST_SIZE, child, 0x11ccu) ||
        word(child) != 0xbf2838u ||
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
    in->target[0] = K60_INTERMEDIATE_WIDTH;
    in->target[1] = K60_INTERMEDIATE_HEIGHT;

    u32 rc = k60_split5002_build(&f->pair, in);
    if (!rc && (f->aspect[0] != at(0x123dcf4u) || f->aspect[1] != at(0x123dcf8u)))
        rc = K60_SPLIT_INVALID;
    for (u32 side = 0; !rc && side < 2u; ++side) {
        const u8 *p = f->pair.config[side];
        if (!equal(p + 12, (const void *)0xc01cbcu, 68) ||
            !equal(p + 80, (const void *)0xc01d00u, 28) ||
            !equal(p + 108, (const void *)0xc01d1cu, 28) ||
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
           equal(f->pair.request + 0x20, r + 0x20, 4) &&
           equal(f->pair.request + 0x30, r + 0x30, 4) &&
           equal(f->pair.request + 0x48, r + 0x48, 76) &&
           f->pair.request[0xa4] == r[0xa4] &&
           equal(f->pair.request + 0xa8, r + 0xa8, 2);
}

void k60_family_geometry(const struct k60_split5002_family *f, u32 offset,
                         uint16_t *out, uint16_t *left, uint16_t *right) {
    typedef void (*project)(void *, const void *);
    typedef void (*merge)(void *, const void *, const void *, u32);
    uint16_t l[10], r[10];
    const u8 *a = f->pair.config[0] + 0x894 + offset;
    const u8 *b = f->pair.config[1] + 0x894 + offset;
    project p = (project)(offset == 0x128u ? 0x6c613fu : 0x6c6023u);
    p(l, a);
    p(r, b);
    if (left) copy((u8 *)left, (const u8 *)l, 20);
    if (right) copy((u8 *)right, (const u8 *)r, 20);
    ((merge)0x6c5f09u)(out, l, r, *(const uint16_t *)b);
}

int k60_split5002_same_recipe(const u8 *a, const u8 *b) {
    if (!span_any(a, K60_SPLIT_REQUEST_SIZE) || !span_any(b, K60_SPLIT_REQUEST_SIZE))
        return 0;
    return equal(a + 0x20, b + 0x20, 4) && equal(a + 0x30, b + 0x30, 4) &&
           equal(a + 0x48, b + 0x48, 76) && a[0xa4] == b[0xa4] &&
           equal(a + 0xa8, b + 0xa8, 2);
}

static void projected(const u8 *a, const u8 *b, u32 off, uintptr_t leaf, uint16_t *out) {
    typedef void (*project)(void *, const void *);
    typedef void (*merge)(void *, const void *, const void *, u32);
    uint16_t l[10], r[10];
    ((project)leaf)(l, a + off);
    ((project)leaf)(r, b + off);
    ((merge)0x6c5f09u)(out, l, r, *(const uint16_t *)(b + off));
}

static u32 rc_geometry_reuse(const struct k60_split5002_pair *p, const u8 *request,
                             const u8 *source, u8 *q) {
    if (!span_any(p, sizeof(*p)) || !span_any(source, 832) || !span_any(q, 80) ||
        !separate(p, sizeof(*p), source, 832) ||
        !separate(p, sizeof(*p), q, 80) ||
        !separate(source, 832, q, 80))
        return K60_SPLIT_INVALID;
    if (p->ready != K60_SPLIT_PAIR_READY || word(source) != 0x5002u ||
        source[5] || source[6] || word(source + 0x14) != 2 || word(source + 0x18) != 2 ||
        word(source + 0x1c) || word(source + 0x110) != 0x5002u ||
        !span_any(request, K60_SPLIT_REQUEST_SIZE) ||
        !equal(request, source + 0xf0, K60_SPLIT_REQUEST_SIZE) ||
        !k60_split5002_same_recipe(p->request, request) ||
        word(p->config[0]) != 1 || word(p->config[1]) != 1)
        return K60_SPLIT_INVALID;

    const u8 *a = p->config[0] + 0x894, *b = p->config[1] + 0x894;
    uint16_t values[26];
    projected(a, b, 0xa8, 0x6c6023u, values);
    projected(a, b, 0x128, 0x6c613fu, values + 10);
    values[20] = *(const uint16_t *)(b + 0x190) + *(const uint16_t *)(b + 0x1a4)
               - *(const uint16_t *)(a + 0x1a0);
    values[21] = *(const uint16_t *)(b + 0x1a6);
    values[22] = *(const uint16_t *)(a + 0x1a4);
    values[23] = *(const uint16_t *)(a + 0x1a6);
    values[24] = *(const uint16_t *)(b + 0x1a4);
    values[25] = *(const uint16_t *)(b + 0x1a6);
    if (!values[20] || !values[21] || !values[22] ||
        !values[23] || !values[24] || !values[25])
        return K60_SPLIT_INVALID;
    copy(q + 0x14, (const u8 *)values, sizeof(values));
    return 0;
}

uint32_t k60_split5002_prepare_rc_reuse(const struct k60_split5002_pair *p,
                                        const u8 *request, const u8 *source,
                                        const void *bundle, u8 *q) {
    typedef u32 (*native_q)(const void *, void *);
    if (!span_any(request, K60_SPLIT_REQUEST_SIZE) || !span_any(q, 80) ||
        !separate(request, K60_SPLIT_REQUEST_SIZE, q, 80) ||
        !span_any(bundle, 0x60) || !span_any(source, 832) || !span_any(p, sizeof(*p)) ||
        !separate(bundle, 0x60, q, 80) || !separate(source, 832, q, 80) ||
        !separate(p, sizeof(*p), q, 80))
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
#ifdef K60_FORMAT_PROFILES
    u32 want_wh = k60_profile_plan_wh(source);
    if (next[0] != 1u || !want_wh || word(next + 72) != want_wh ||
#else
    if (next[0] != 1u || !((target[0] == 3840u &&
        (target[1] == 2160u || target[1] == 2560u))
#ifdef K60_ENABLE_35K
        || (target[0] == 3456u && target[1] == 2304u)
#endif
        ) ||
#endif
        combined[0] < target[0] || combined[1] < target[1])
        return K60_SPLIT_INVALID;
    copy(q, next, sizeof(next));
    return 0;
}
