/*
 * Lean production 4K HS FULL (mode 0x5002, XAVC HS 4K tag 0xA6) CP pipeline
 * for Sony ILCE-7M4 (6.02).
 *
 * Replaces the legacy 64 KB startup-trace/observer/compare/rt_control stack
 * with pure functional 5002 routing + a compact 64-byte read-only diag header
 * at *k60_stream_bound (0x015643FC) for zero-flash tools/memdbg/ inspection.
 */
#include "cp_splitee.h"
#include "cp_ddx.h"
#include <stddef.h>
#include "cp_hs58k_catalog.h"
#include "cp_mem_utils.h"
#include "wire_format_abi.h"
#include "cp_diag_abi.h"
#ifdef K60_CP_EVENT_TRACE
#include "cp_event_trace.h"
#endif

typedef uint32_t u32;
typedef uint8_t  u8;

#define HS4K_DIAG_MAGIC A7M4_CP_DIAG_MAGIC

enum {
    FULL_FORMAT_SIZE = 3u,
    FULL_FORMAT_YUV  = 0u,
    FULL_FORMAT_TAG  = A7M4_WIRE_TAG_4K_FULL,
};

/* Compact 64-byte zero-flash diagnostics header at offset 0 of hs4k_state. */
struct hs4k_diag {
    u32 magic;          /* 0x00: 'HS4K' */
    u32 abi;            /* 0x04: K60_RT_ABI */
    u32 build;          /* 0x08: K60_RT_BUILD */
    u32 selected;       /* 0x0C: 0x5002 selections */
    u32 first_error;    /* 0x10: first error code (0 = clean) */
    u32 mode_epoch;     /* 0x14: odd = active 5002, even = exited */
    u32 q_epoch;        /* 0x18: last Q preflight epoch */
    u32 channel_epoch;  /* 0x1C: last channel preflight epoch */
    u32 main_seen;      /* 0x20: Pin 0 main record metadata seen */
    u32 main_eligible;  /* 0x24: Pin 0 main record passed checks */
    u32 main_submitted; /* 0x28: Pin 0 main record transferred to 0x13ca79 */
    u32 main_write_rc;  /* 0x2C: last main writer stage (1..4) */
    u32 preview_pins;   /* 0x30: Pin 1/2 LCD+EVF writer calls */
    u32 subout2_iso;    /* 0x34: SubOut2 FOPD isolations */
    u32 state_bytes;    /* 0x38: sizeof(struct hs4k_state) */
    u32 reserved;       /* 0x3C */
};
_Static_assert(sizeof(struct hs4k_diag) == 64u, "hs4k_diag must be 64 bytes");

struct hs4k_slot {
    u32 ready, work, bound, finished, first;
    struct k60_split5002_scope scope;
    u32 format_token;
};

struct hs4k_state {
    struct hs4k_diag diag;
    u32 build_lock, preflight_lock;
    u32 source;
    struct k60_split5002_family family;
    _Alignas(8) u32 stack[4096];
    u32 mode_plan[113];
    u32 mode_geometry[52];
    struct hs4k_slot slots[12];
    u32 active_token;
    u32 format_token, format_plan;
    u32 lcd_owned, lcd_prev_panel;
    u32 k58_error;
    struct k58_catalog k58_catalog;
    _Alignas(8) struct k58_ddx_runtime ddx_58k;
    _Alignas(8) struct k60_ddx_runtime ddx;
};
_Static_assert(offsetof(struct hs4k_state, family) == 76u, "read-only family probe ABI");
_Static_assert(sizeof(struct k60_split5002_family) == 6956u, "read-only family size");
_Static_assert(offsetof(struct k60_split5002_family, input.target) == 252u, "canvas probe ABI");
_Static_assert(offsetof(struct hs4k_state, active_token) == 24604u,
               "read-only active_token probe ABI");
_Static_assert(offsetof(struct hs4k_state, ddx) + sizeof(struct k60_ddx_runtime) == sizeof(struct hs4k_state),
               "ddx tail probe ABI");

#ifdef K60_CP_EVENT_TRACE
#define HS4K_TRACE_EXTRA (sizeof(struct cp_event_trace) + CP_TRACE_ALIGNMENT - 1U)

static struct cp_event_trace *trace_ring(struct hs4k_state *s) {
    uintptr_t base = (uintptr_t)s + sizeof(*s);
    return (struct cp_event_trace *)((base + CP_TRACE_ALIGNMENT - 1U) & ~(CP_TRACE_ALIGNMENT - 1U));
}

static uint64_t trace_ticks(void) {
    return ((uint64_t (*)(void))0xACDFEFu)();
}
#else
#define HS4K_TRACE_EXTRA 0U
#endif

/* Exactly 4 words (16 B) in native zero-initialized BSS reservation 0x15643FC..0x156440C. */
__attribute__((section(".bss.bound")))
struct hs4k_state *k60_stream_bound;
u32 k60_stream_init_taken;
u32 k60_full_format_desired;
u32 k60_full_format_snapshot;

extern void *k60_native_alloc(u32);
extern int   k60_native_free(void *);
extern u32   k60_stage2_family_on_stack(void *, const void *, void *);
extern void  k60_preview_master_timing(const u32 *);

__attribute__((noinline)) void cp_copy(void *dst, const void *src, u32 n) {
    for (u32 i = 0u; i < n; ++i) ((u8 *)dst)[i] = ((const u8 *)src)[i];
}
__attribute__((noinline)) void cp_zero(void *dst, u32 n) {
    for (u32 i = 0u; i < n; ++i) ((u8 *)dst)[i] = 0u;
}
__attribute__((noinline)) int cp_equal(const void *a, const void *b, u32 n) {
    for (u32 i = 0u; i < n; ++i)
        if (((const u8 *)a)[i] != ((const u8 *)b)[i]) return 0;
    return 1;
}
#define load  cp_load32
#define word  cp_word
#define copy  cp_copy
#define zero  cp_zero
#define equal cp_equal
static struct hs4k_state *state(void) {
    return __atomic_load_n(&k60_stream_bound, __ATOMIC_ACQUIRE);
}
struct k60_ddx_runtime *k60_ddx_runtime_ptr(void) {
    struct hs4k_state *s = state();
    return s ? &s->ddx : 0;
}
struct k58_ddx_runtime *k58_ddx_runtime_ptr(void) {
    struct hs4k_state *s = state();
    return s ? &s->ddx_58k : 0;
}
static __attribute__((noinline)) int cas32(u32 *p, u32 expected, u32 desired) {
    return __atomic_compare_exchange_n(p, &expected, desired, 0,
                                       __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
}
static u32 claim(u32 *p) { return (u32)cas32(p, 0u, 1u); }
static u32 mode_epoch(struct hs4k_state *s) {
    return __atomic_load_n(&s->diag.mode_epoch, __ATOMIC_ACQUIRE);
}
static void preflight_unlock(struct hs4k_state *s) {
    __atomic_store_n(&s->preflight_lock, 0u, __ATOMIC_RELEASE);
}
static void fail(struct hs4k_state *s, u32 error) {
    (void)cas32(&s->diag.first_error, 0u, error);
}
static int any_slot_ready(const struct hs4k_state *s) {
    for (u32 i = 0; i < 12u; ++i)
        if (__atomic_load_n(&s->slots[i].ready, __ATOMIC_ACQUIRE)) return 1;
    return 0;
}
u32 k60_stream_execute(u8 *);
void *k60_stream_prepare(void *, u32);

static u32 profile_wh(u32 token) {
    static const u32 wh[] = {
        0x08700f00u, /* 2 (0xA6): 3840x2160 (0x5002) */
        0x09000d80u, /* 3 (0xA7): 3456x2304 (0x5002 OG) */
        0x04380780u, /* 4 (0xA8): 1920x1080 (0x5002 HD) */
        0x08700f00u, /* 5 (0xA9): 3840x2160 (0x0882 PAL50) */
        0x04380780u, /* 6 (0xAA): 1920x1080 (0x0882 PAL50 HD) */
        0x0a000f00u, /* 7 (0xAB): 3840x2560 (0x0822 PAL50 S35 4K 3:2 1.395x) */
        0x09000d80u, /* 8 (0xA5): 3456x2304 (0x0823 PAL50/NTSC60 S35 3.5K 3:2 1.50x) */
    };
    u32 code = token & 15u;
    return code >= 2u && code < 2u + sizeof(wh)/sizeof(wh[0]) ? wh[code - 2u] : 0u;
}

static int k60_is_og_wh(u32 wh) {
    return wh == 0x09000d80u || wh == 0x0a000f00u;
}

static int k60_is_og_token(u32 token) {
    u32 code = token & 15u;
    return code == 3u || (code - 7u) <= 1u;
}

/* One active plan generation. Select cannot replace it until all slots drain.
 * Only the canonical output and native selected-plan copies may consume it. */
u32 k60_profile_plan_wh(const void *plan) {
    struct hs4k_state *s = state();
    u32 p = (u32)(uintptr_t)plan;
    if (!s || !s->format_plan ||
        (p != s->format_plan && p != 0x11d06a0u && p != 0x11d0d28u &&
         p != (u32)(uintptr_t)s->mode_plan) ||
        !k60_stream_mode(word(plan)) ||
        load(p + 0x2cu) != (u32)(uintptr_t)k60_stream_execute ||
        load(p + 0x44u) != (u32)(uintptr_t)k60_stream_prepare)
        return 0;
    return profile_wh(s->format_token);
}

u32 k60_profile_output_wh(const void *plan, u32 offset, const u8 *table) {
    u32 wh = k60_profile_plan_wh(plan);
    return wh ? wh : word(table + offset);
}

u32 k60_calcrc_aspect(const u32 *v7) {
    return k60_is_og_wh(k60_profile_plan_wh(v7)) ? 2u : v7[31];
}
static int slot_index(u32 o) {
    for (u32 i = 0; i < 12u; ++i)
        if (o == 0x143f724u + i * 0x1608u) return (int)i;
    return -1;
}

int k60_s2_private_span(const void *p, u32 n) {
    uintptr_t base = (uintptr_t)state(), a = (uintptr_t)p, offset = a - base;
    return base && !(a & 3u) && offset <= sizeof(struct hs4k_state) &&
           n <= sizeof(struct hs4k_state) - offset;
}

static __attribute__((noinline)) struct hs4k_state *initialize(void) {
    struct hs4k_state *s = state();
    if (s) return s;
    if (!cas32(&k60_stream_init_taken, 0u, 1u))
        return 0;
    s = k60_native_alloc(sizeof(*s) + HS4K_TRACE_EXTRA);
    if (!s) {
        __atomic_store_n(&k60_stream_init_taken, 0u, __ATOMIC_RELEASE);
        return 0;
    }
    if ((uintptr_t)s & 7u) {
        k60_native_free(s);
        __atomic_store_n(&k60_stream_init_taken, 0u, __ATOMIC_RELEASE);
        return 0;
    }
    zero(s, sizeof(*s));
    s->diag.magic = HS4K_DIAG_MAGIC;
    s->diag.abi = K60_RT_ABI;
    s->diag.build = K60_RT_BUILD;
    s->diag.state_bytes = sizeof(*s);
    s->k58_error = k58_catalog_attach(&s->k58_catalog);
#ifdef K60_CP_EVENT_TRACE
    uint64_t session = trace_ticks();
    (void)cp_event_trace_init(trace_ring(s), session ? session : 1u, 2u, 4u);
#endif
    __atomic_store_n(&k60_stream_bound, s, __ATOMIC_RELEASE);
    return s;
}

#ifdef K60_CP_EVENT_TRACE
/* Original completion worker owns gate 48 at both call sites. */
void k60_cp_trace_job(u32 job, u32 owner, u32 kind, int32_t status) {
    struct hs4k_state *s = state();
    if (!s || !(mode_epoch(s) & 1u) || owner != 0x011e6040u ||
        job < 0x01a6d678u || job >= 0x01a731f8u) return;
    u32 index = (job - 0x01a6d678u) / 0x1e8u;
    if (job != 0x01a6d678u + index * 0x1e8u) return;
    u32 generation = load(job + 0x1d8u);
    if (!generation || generation > 0x7fffffffu) return;
    struct trace_record event = {0, trace_ticks(), ((uint64_t)(index + 1u) << 32) | generation,
                                 kind, job, generation, status, status ? EVENT_TRACE_TRIGGER : 0, 0};
    cp_event_trace_record(trace_ring(s), &event);
}
#endif

/* ---------------------------------------------------------------------------
 * 1. Format selection (XAVC HS 4K FULL 0xA6 tag, NTSC 59.94p & PAL 50p)
 * --------------------------------------------------------------------------- */
void k60_full_format_commit(const u8 *message) {
    u32 pending = __atomic_load_n(&k60_full_format_desired, __ATOMIC_RELAXED);
    u32 z = message[2] | message[10];
    for (u32 i = 12u; i < 18u; ++i) z |= message[i];
    u32 tag = message[19];
    u32 tagged = message[0] == 5u && message[3] == 0x40u &&
                 message[8] == FULL_FORMAT_SIZE && message[9] <= 1u && !z &&
                 message[18] == FULL_FORMAT_YUV &&
                 ((tag >= 0xa5u && tag <= 0xa8u) ||
                  (message[9] == 1u && tag >= 0xa9u && tag <= 0xabu));
    u32 code = tagged ? (tag - 0xa4u) : 0u;
    if (code == 1u) code = 8u;
    __atomic_store_n(&k60_full_format_desired,
                     (pending & ~15u) | code, __ATOMIC_RELEASE);
}

static u32 full_format_selected(void) {
    u32 snapshot = __atomic_load_n(&k60_full_format_snapshot, __ATOMIC_ACQUIRE);
    return profile_wh(snapshot) &&
           snapshot == __atomic_load_n(&k60_full_format_desired, __ATOMIC_ACQUIRE) ? snapshot : 0u;
}

static __attribute__((noinline)) u32 qualified(void *c, void *out, u32 f5, u32 f6, u32 variant) {
    const u32 b = 0x11cf8b8u;
    u32 token = full_format_selected();
    if (!token || (uintptr_t)c != 0x11de450u || (uintptr_t)out != b + 0x1130u ||
        f5 || f6 || variant)
        return 0;
    const volatile u32 *cp = (const volatile u32 *)c;
    const volatile u32 *bp = (const volatile u32 *)(uintptr_t)b;
    if (cp[0] != b || cp[3] != b + 0xdc8u || cp[4] != b + 0x2520u || cp[23] != b + 0x4c70u)
        return 0;
    u32 kind = (bp[0x19f4u / 4u] >> 18) & 31u;
    return (kind == 7 || kind == 8) && !bp[0x254u / 4u] && !bp[0x1198u / 4u] &&
           bp[0x11a4u / 4u] == FULL_FORMAT_SIZE && !bp[0x1214u / 4u] &&
           *(volatile u8 *)0x143c8abu != 1 && bp[0x2554u / 4u] != 2 &&
           !*(volatile u8 *)(b + 0x4cb1u) && !*(volatile uint16_t *)0x143ca32u
           ? token : 0u;
}

u32   k60_stream_clear(void *);

u32 k60_full_output_selector(const u8 *source) {
    const u32 selector = word(source + 0x74u);
    if (k60_stream_mode(word(source)) &&
        word(source + 0x2cu) == (u32)(uintptr_t)k60_stream_execute &&
        word(source + 0x44u) == (u32)(uintptr_t)k60_stream_prepare)
        return 3u; /* Stock UHD 4K geometry and DMM bank. */
    return selector;
}

u32 k60_stream_select(void *c, u32 a1, u32 a2, u32 f5, u32 f6, u32 variant,
                      u32 policy, u32 a7, u32 auxiliary, u32 option, void *out) {
    typedef u32 (*dispatch)(void *, u32, u32, u32, u32, u32, u32, u32, u32, u32, void *);
    struct hs4k_state *s = state();
    u32 epoch = 0;

    if ((uintptr_t)c != 0x11de450u || (uintptr_t)out != 0x11d09e8u)
        return ((dispatch)0x42feb5u)(c, a1, a2, f5, f6, variant, policy, a7, auxiliary, option, out);
    u32 token = qualified(c, out, f5, f6, variant);
    if (!s && token) s = initialize();
    if (s && !claim(&s->preflight_lock)) return 0x8000880au;
    if (token && s) {
        u32 selected_mode = 0x5002u;
        u32 rc;
        u32 code = token & 15u;
        if (code >= 5u) {
            u32 err = 0u;
            if (s->k58_error)
                s->k58_error = k58_catalog_attach(&s->k58_catalog);
            if (s->k58_error) {
                err = 0x88580000u | s->k58_error;
            } else if (!any_slot_ready(s)) {
                u32 krc = k58_catalog_refresh(&s->k58_catalog);
                if (krc) err = 0x88580100u | krc;
            }
            if (err) {
                fail(s, err);
                rc = 0x8000880au;
                goto unlock;
            }
            selected_mode = (code == 8u) ? K823_MODE : (code == 7u) ? K822_MODE : K58_MODE;
        }
        rc = ((u32 (*)(u32, u32, u32, u32, u32, u32, u32, void *))0xa1c917u)(
            selected_mode, f5, f6, 0x4394a9u, variant, 3, 1, out);
        if (word(out) == selected_mode) {
            int reuse_same = any_slot_ready(s) && (mode_epoch(s) & 1u) &&
                             (s->format_token & 15u) == code &&
                             (s->active_token & 15u) == code;
            s->format_plan = (u32)(uintptr_t)out;
            s->format_token = token;
            if (!reuse_same)
                s->diag.q_epoch = s->diag.channel_epoch = 0;
            __atomic_fetch_add(&s->diag.selected, 1u, __ATOMIC_RELAXED);
            *(u32 *)((u8 *)out + 0x44) = (u32)(uintptr_t)k60_stream_prepare;
            *(u32 *)((u8 *)out + 0x58) = (u32)(uintptr_t)k60_stream_clear;
            *(u32 *)((u8 *)out + 0x2c) = (u32)(uintptr_t)k60_stream_execute;
            if (!reuse_same) {
                epoch = (mode_epoch(s) & ~1u) + 2u;
                __atomic_store_n(&s->diag.mode_epoch, (epoch ? epoch : 2u) | 1u, __ATOMIC_RELEASE);
            }
        }
    unlock:
        preflight_unlock(s);
        return rc;
    }

    if (s && !any_slot_ready(s)) s->active_token = s->format_plan = s->format_token = 0;
    u32 result = ((dispatch)0x42feb5u)(c, a1, a2, f5, f6, variant, policy, a7, auxiliary, option, out);
    if (s && (!k60_stream_mode(word(out)) || word(out + 0x44u) != (u32)(uintptr_t)k60_stream_prepare) &&
        (mode_epoch(s) & 1u)) {
        epoch = (mode_epoch(s) & ~1u) + 2u;
        __atomic_store_n(&s->diag.mode_epoch, epoch, __ATOMIC_RELEASE);
    }
    if (s) preflight_unlock(s);
    return result;
}

/* ---------------------------------------------------------------------------
 * 2. Family recipe build & RC Q/channels preflight
 * --------------------------------------------------------------------------- */
static struct k60_split5002_family *recipe(struct hs4k_state *s, const u8 *r) {
    if (k60_family_matches(&s->family, r) &&
        s->family.aspect[0] == load(0x123dcf4u) &&
        s->family.aspect[1] == load(0x123dcf8u))
        return &s->family;
    if (!claim(&s->build_lock))
        return 0;
    struct k60_split5002_family *f = 0;
    if (k60_family_matches(&s->family, r) &&
        s->family.aspect[0] == load(0x123dcf4u) &&
        s->family.aspect[1] == load(0x123dcf8u)) {
        f = &s->family;
    } else if (!s->family.publication || !any_slot_ready(s)) {
        f = &s->family;
        __atomic_store_n(&f->publication, 0u, __ATOMIC_RELEASE);
        zero(f, sizeof(*f));
        f->publication = 1;
        for (u32 j = 0; j < 4096u; ++j) s->stack[j] = 0x5354414bu;
        u32 rc = k60_stage2_family_on_stack(f, r, s->stack + 4096);
        u32 j = 0;
        while (j < 4096u && s->stack[j] == 0x5354414bu) ++j;
        if (rc || j < 16u) {
            f->publication = 0;
            f = 0;
            fail(s, rc ? rc : 0x80008801u);
        }
    }
    __atomic_store_n(&s->build_lock, 0u, __ATOMIC_RELEASE);
    return f;
}

u32 k60_rc_prepare_target(const void *bundle) {
    if ((uintptr_t)bundle != 0x11de450u) return 0;
    u32 c = load((u32)(uintptr_t)bundle + 12);
    if (c != 0x11cf8b8u + 0xdc8u) return 0;
    u32 src = c + (load(c + 0x77cu) ? 0x20u : 0x6a8u);
    return k60_stream_mode(load(src)) && load(src + 0xcu) == 3u &&
           load(src + 0x14u) == 2u && load(src + 0x18u) == 2u && !load(src + 0x1cu) &&
           load(src + 0x2cu) == (u32)(uintptr_t)k60_stream_execute &&
           load(src + 0x44u) == (u32)(uintptr_t)k60_stream_prepare;
}

__attribute__((section(".text.mode_preflight")))
u32 k60_rc_prepare_bound(const void *bundle, void *q) {
    struct hs4k_state *s = state();
    if (!s) return 0x80008802u;
    u32 c = load((u32)(uintptr_t)bundle + 12);
    u32 src = c + (load(c + 0x77cu) ? 0x20u : 0x6a8u);
    u32 epoch = mode_epoch(s);
    if (!(epoch & 1u) || !claim(&s->preflight_lock)) return 0x80008802u;
    s->diag.q_epoch = 0;
    s->diag.channel_epoch = 0;
    if ((uintptr_t)q != c + 0xae4u) goto bad;
    struct k60_split5002_family *f = recipe(s, (const u8 *)(uintptr_t)(src + 0xf0));
    if (!f) goto bad;
    u32 rc = k60_split5002_prepare_rc_reuse(
        &f->pair, (const u8 *)(uintptr_t)(src + 0xf0),
        (const u8 *)(uintptr_t)src, bundle, q);
    if (rc) goto failed;
    if (mode_epoch(s) != epoch) {
        preflight_unlock(s);
        return 0x80008802u;
    }
    s->source = src;
    copy(s->mode_plan, (const void *)(uintptr_t)src, 104);
    copy(s->mode_plan + 26, (const void *)(uintptr_t)(src + 0xf0u), 348);
    __atomic_store_n(&s->diag.first_error, 0u, __ATOMIC_RELEASE);
    s->diag.q_epoch = epoch;
    preflight_unlock(s);
    return 0;
bad:
    rc = 0x80008802u;
failed:
    preflight_unlock(s);
    fail(s, rc);
    return rc;
}

__attribute__((section(".text.mode_preflight")))
u32 k60_preflight_channels(void *bundle, void *channels) {
    struct hs4k_state *s = state();
    int target = s && k60_rc_prepare_target(bundle);
    u32 epoch = target ? mode_epoch(s) : 0;
    int locked = (epoch & 1u) && claim(&s->preflight_lock);
    /* Unify 3.5K OG multi-output sub-pins (Pin 1..3: Proxy + LCD/EVF/HDMI)
     * from 1920x1080 (16:9) -> 1728x1152 (3:2, exact 1/2 of 3456x2304, 64px aligned)
     * before channel deduplication, then restore PinManager RAM immediately. */
    u32 og_pin_mask = 0u;
    u32 c_pre = 0u;
    u32 og_wh = locked ? profile_wh(s->format_token) : 0u;
    if (k60_is_og_wh(og_wh)) {
        c_pre = load((u32)(uintptr_t)bundle + 12);
        /* Use only the channel list for the RC geometry accepted in this epoch. */
        if ((uintptr_t)channels == c_pre + 0xb34u && s->diag.q_epoch == epoch &&
            load(c_pre + 0xb2cu) == og_wh) {
            for (u32 i = 0; i < 3u; ++i) {
                volatile u32 *p = (volatile u32 *)(uintptr_t)(c_pre + 0xbf0u + 16u * i);
                if (p[0] == 1u && p[1] == 1920u && p[2] == 1080u) {
                    p[1] = 1728u;
                    p[2] = 1152u;
                    og_pin_mask |= (1u << i);
                }
            }
        }
    }
    u32 rc = ((u32 (*)(void *, void *))0x446d7du)(bundle, channels);
    if (og_pin_mask) {
        for (u32 i = 0; i < 3u; ++i) {
            if (og_pin_mask & (1u << i)) {
                volatile u32 *p = (volatile u32 *)(uintptr_t)(c_pre + 0xbf0u + 16u * i);
                p[1] = 1920u;
                p[2] = 1080u;
            }
        }
    }
    if (!locked) return rc;
    u32 c = load((u32)(uintptr_t)bundle + 12);
    u32 src = c + (load(c + 0x77cu) ? 0x20u : 0x6a8u);
    if (mode_epoch(s) != epoch || s->diag.q_epoch != epoch || s->source != src ||
        (uintptr_t)channels != c + 0xb34u || !*(const u8 *)channels) {
        preflight_unlock(s);
        return rc;
    }
    copy(s->mode_geometry, (const void *)(uintptr_t)(c + 0xae4u), 80);
    copy(s->mode_geometry + 20, channels, 128);
    s->diag.channel_epoch = epoch;
    s->active_token = s->format_token;
    preflight_unlock(s);
    return rc;
}

/* ---------------------------------------------------------------------------
 * 3. Request prepare, active SplitEE binding, execute & clear
 * --------------------------------------------------------------------------- */
void *k60_stream_prepare(void *owner, u32 arg) {
    struct hs4k_state *s = state();
    u32 o = (u32)(uintptr_t)owner;
    int index = slot_index(o);
    if (s && index >= 0 && s->slots[index].ready) {
        fail(s, 0x8000880au);
        return (void *)(uintptr_t)(o + 0x460u);
    }
    if (s && !claim(&s->preflight_lock)) return (void *)(uintptr_t)(o + 0x460u);
    void *r = ((void *(*)(void *, u32))0x4311f1u)(owner, arg);
    if (!s) return r;
    u32 epoch = mode_epoch(s);
    if (!k60_s2_live_slot(owner) || !k60_stream_mode(load(o + 0x4b8u)) ||
        index < 0 || !(epoch & 1u) ||
        s->diag.q_epoch != epoch || s->diag.channel_epoch != epoch)
        goto out;
    struct hs4k_slot *slot = s->slots + index;
    zero(slot, sizeof(*slot));
    u32 policy = load(o + 0x8f4u);
    u32 native_error = *(const u8 *)(uintptr_t)(o + 0x11f6u);
    u32 auxiliary = *(const u8 *)(uintptr_t)(o + 0x1226u);
    u32 guard = (load(o + 0x11a0u) != 3u ? 2u : 0u) |
                (load(o + 0x1204u) != 2u || load(o + 0x1208u) != 2u ? 4u : 0u) |
                (*(const u8 *)(uintptr_t)(o + 0x618u) || *(const u8 *)(uintptr_t)(o + 0x619u) ? 8u : 0u) |
                (policy < 1u || policy > 3u ? 16u : 0u) |
                (native_error ? 32u : 0u) |
                (auxiliary ? 64u : 0u);
    u32 c = 0x11cf8b8u + 0xdc8u;
    u32 src = c + (load(c + 0x77cu) ? 0x20u : 0x6a8u);
    u32 want_wh = k60_profile_plan_wh((const void *)(uintptr_t)src);
    const void *eq_a[5] = { s->mode_plan, s->mode_plan + 26, s->mode_plan + 26,
                            s->mode_geometry, s->mode_geometry + 20 };
    const u32   eq_b[5] = { src, o + 0x4bc, src + 0xf0, c + 0xae4, c + 0xb34 };
    const uint16_t eq_n[5] = { 104u, 348u, 348u, 80u, 128u };
    if (s->source != src) guard |= 256u;
    for (u32 i = 0; i < 5u; ++i)
        if (!equal(eq_a[i], (const void *)(uintptr_t)eq_b[i], eq_n[i]))
            guard |= (512u << i);
    if (!k60_family_matches(&s->family, (const u8 *)owner + 0x4bc)) guard |= 16384u;
    if (load(o + 376u) != 729u || load(c + 0xb3cu) != want_wh ||
        load(c + 0xb48u) != 2u ||
        load(0x143c7c0u) != 729u)
        guard |= 32768u;

    if (mode_epoch(s) != epoch) goto out;
    if (guard) {
        fail(s, 0x88040000u | guard);
        goto out;
    }
    (void)((u32 (*)(u32, u32, u32))0xa1fae1u)(0x11de450u, 1u, o);
    slot->format_token = s->format_token;
    slot->first = epoch;
    __atomic_store_n(&slot->ready, 1u, __ATOMIC_RELEASE);
out:
    preflight_unlock(s);
    return r;
}

u32 k60_terminal_active(u32 o) {
    struct hs4k_state *s = state();
    int index = slot_index(o);
    if (!s || index < 0 || !__atomic_load_n(&s->slots[index].ready, __ATOMIC_ACQUIRE)) return 0;
    struct hs4k_slot *slot = s->slots + index;
    u32 cpsr, error;
    __asm__ volatile("mrs %0,cpsr" : "=r"(cpsr));
    if ((cpsr & 31u) != 31u || ++slot->bound != 1 ||
        !k60_family_matches(&s->family, (const u8 *)(uintptr_t)(o + 0x4bc))) {
        error = 0x80008806u;
    } else {
        u32 parent = ((u32 (*)(u32, u32))0x6c4d6bu)(0x12341d8, load(o + 0x8ec));
        u32 core = load(o + 0x8e8);
        if (!k60_s2_native_span((void *)(uintptr_t)parent, 0x11ccu) ||
            load(o + 0x8e0) != parent ||
            !k60_s2_native_span((void *)(uintptr_t)core, 0x398u)) {
            error = 0x80008807u;
        } else if (!*(const u8 *)(uintptr_t)(core + 0x394u)) {
            error = 0x80008808u;
        } else {
            error = k60_split5002_bind(&slot->scope, &s->family.pair,
                                       (void *)(uintptr_t)parent,
                                       (const u8 *)(uintptr_t)(o + 0x4bc));
        }
    }
    if (error) fail(s, error);
    return error;
}

static const struct k60_split5002_family *family(const u8 *r) {
    struct hs4k_state *s = state();
    u32 o = (u32)(uintptr_t)r - 0x4bc;
    int index = slot_index(o);
    return s && index >= 0 && __atomic_load_n(&s->slots[index].ready, __ATOMIC_ACQUIRE) &&
           k60_s2_live_slot((void *)(uintptr_t)o) &&
           k60_stream_mode(load(o + 0x4b8)) &&
           k60_family_matches(&s->family, r) ? &s->family : 0;
}

u32 k60_stream_owns(u32 o) {
    return family((const u8 *)(uintptr_t)(o + 0x4bc)) != 0;
}

u32 k60_stream_clear(void *owner) {
    struct hs4k_state *s = state();
    u32 o = (u32)(uintptr_t)owner;
    int i = slot_index(o);
    if (s && i >= 0 && __atomic_load_n(&s->slots[i].ready, __ATOMIC_ACQUIRE)) {
        if (!claim(&s->preflight_lock)) return 0x80009201u;
        if (!__atomic_load_n(&s->slots[i].ready, __ATOMIC_ACQUIRE)) {
            preflight_unlock(s);
            return ((u32 (*)(void *))0x431159u)(owner);
        }
        if (load(o + 4)) {
            fail(s, 0x80009201u);
            preflight_unlock(s);
            return 0x80009201u;
        }
        __atomic_store_n(&s->slots[i].ready, 0u, __ATOMIC_RELEASE);
        u32 r = ((u32 (*)(void *))0x431159u)(owner);
        zero(s->slots + i, sizeof(s->slots[i]));
        if (!any_slot_ready(s) && !(mode_epoch(s) & 1u))
            s->active_token = s->format_plan = s->format_token = 0;
        preflight_unlock(s);
        return r;
    }
    return ((u32 (*)(void *))0x431159u)(owner);
}

u32 k60_stream_execute(u8 *w) {
    struct hs4k_state *s = state();
    u32 o = word(w), stage = w[39];
    int i = slot_index(o);
    if (!s || i < 0 || !k60_s2_live_slot((void *)(uintptr_t)o) || !k60_stream_mode(load(o + 0x4b8)))
        return 3;
    struct hs4k_slot *slot = s->slots + i;
    u32 err = 0u;
    if (!__atomic_load_n(&slot->ready, __ATOMIC_ACQUIRE)) {
        if (!stage) return 4;
        err = 0x80009202u;
    } else if (!slot->work) {
        if (stage) {
            err = 0x80009202u;
        } else if (slot->first != mode_epoch(s)) {
            slot->finished = 1;
            return 4;
        } else {
            slot->work = (u32)(uintptr_t)w;
        }
    } else if (slot->work != (u32)(uintptr_t)w) {
        err = 0x80009203u;
    }
    if (!err && (stage > 4 || slot->finished))
        err = 0x80009204u;
    if (err) {
        fail(s, err);
        return 3;
    }
    u32 r = ((u32 (*)(void *))0x4394a9u)(w);
    if (r == 4 || r == 5) slot->finished = 1;
    return r;
}

/* ---------------------------------------------------------------------------
 * 4. SplitEE controller query, cache keys, geometry & SubOut2/FOPD gate
 * --------------------------------------------------------------------------- */
static __attribute__((noinline)) int k60_s2_ctrl_ok(u32 c, u32 vt_expected) {
    if (!k60_s2_native_span((const void *)(uintptr_t)c, 0x11ccu) ||
        load(c + 0x144u) != c + 0x6a8u)
        return 0;
    u32 vt = load(c);
    return vt_expected ? (vt == vt_expected) : (vt == 0xbf2784u || vt == 0xbf2838u);
}

int k60_stream_query(void *ctl, const u8 *r, u32 mode) {
    if (!r || !k60_stream_mode(word(r + 0x20)))
        return ((int (*)(void *, const void *, u32))0x6c9145u)(ctl, r, mode);
    const struct k60_split5002_family *f = family(r);
    u32 c = (u32)(uintptr_t)ctl;
    if (!f || (mode != 14u && mode != 26u) ||
        !k60_s2_ctrl_ok(c, mode == 14u ? 0xbf2784u : 0xbf2838u))
        return 0;
    if (mode == 14u) {
        u32 child = load(c + 0x2ccu);
        if (child == c || !k60_s2_ctrl_ok(child, 0xbf2838u))
            return 0;
    }
    copy((u8 *)ctl + 0x6a8, f->pair.config[mode == 26u], K60_SPLIT_INLINE_SIZE);
    return 1;
}

u32 k60_preview_cache_key(const u8 *r, void *ctl) {
    const struct k60_split5002_family *f = family(r);
    if (f && k60_s2_ctrl_ok((u32)(uintptr_t)ctl, 0u))
        return (u32)(uintptr_t)f ^ word(r + 0x20);
    return word(r + 0x20);
}

const void *k60_preview_ipl0_source(const u8 *c, const u8 *r) {
    const struct k60_split5002_family *f = family(r);
    if (f && k60_s2_native_span(c, K60_SPLIT_INLINE_SIZE)) {
        u32 kind = word(c);
        if (kind == 1u || kind == 2u) {
            /* Match invariant prefix [4..0x5E0) (desc ptr + Layer0/IPL0/Layer1; L2 packers start at +0x5E0)
             * so kind=2 rect-reconfigured configs still use 5002 IPL0 instead of 0xBF5EC8's 0x0880 IPL0. */
            for (u32 i = 0; i < 2u; ++i)
                if (equal(c + 4u, f->pair.config[i] + 4u, 0x5dcu))
                    return f->pair.config[i] + 0x314u;
        }
    }
    return 0;
}

u32 k60_stream_prepare_geometry(const u8 *r, u32 split, u32 f0, u32 f1, u32 extra,
                                uint16_t *out, uint16_t *l, uint16_t *right, u32 *timing) {
    const struct k60_split5002_family *f = family(r);
    if (!f || f0 || f1)
        return ((u32 (*)(const void *, u32, u32, u32, u32, void *, void *, void *, void *))0x6c6227u)(
            r, split, f0, f1, extra, out, l, right, timing);
    uint16_t local[10];
    if (!out) out = local;
    k60_family_geometry(f, 0x48, out, l, right);
    *timing = ((u32 (*)(u32, u32, u32, u32, u32))0x6c9a81u)(
        out[4] >> 2, word(r + 0x30), load(0x123dcf0u), extra, 1);
    return 0;
}

u32 k60_preview_nrv_geometry(u32 mode, u32 split, u32 f0, u32 f1, uint16_t *out, const u8 *o) {
    const struct k60_split5002_family *f = family(o + 0x4bc);
    if (!f || !k60_stream_mode(mode) || f0 || f1)
        return ((u32 (*)(u32, u32, u32, u32, void *))0x6c618du)(mode, split, f0, f1, out);
    k60_family_geometry(f, 0x128, out, 0, 0);
    return 0;
}

__attribute__((section(".text.subout2_gate")))
u32 k60_stream_subout2(u32 o) {
    u32 yes = k60_stream_owns(o);
    struct hs4k_state *s = state();
    if (yes && s) {
        u32 parent = load(o + 0x15ccu), child = load(o + 0x15d0u);
        u32 isolate = parent != 2u || child != 3u;
        if (isolate)
            __atomic_fetch_add(&s->diag.subout2_iso, 1u, __ATOMIC_RELAXED);
        return isolate;
    }
    return yes;
}

/* ---------------------------------------------------------------------------
 * 5. Multi-output YC metadata filter & writers (Pin 0 record + Pin 1/2/3 out)
 * --------------------------------------------------------------------------- */
static int k60_yc_unit_allowed(u32 unit) {
    return unit == 661u || unit == 662u || unit == 729u ||
           unit == 1086u || unit == 1087u ||
           unit == 1219u || unit == 1220u || unit == 1274u;
}

/* Mirrors native CP 0x444814 YC frame-buffer size contract (64-px width align). */
static u32 k60_yc_required_bytes(u32 pw, u32 ph, u32 comp, u32 bitdepth) {
    u32 aw = (pw + 63u) & ~63u;
    u32 px = aw * ph;
    if (comp == 1u) return px;
    if (comp == 2u) return px + (px >> 2);
    if (comp == 3u) return px + (px >> 1);
    if (comp == 4u) return px << 1;
    return bitdepth ? (px + ((px * 3u) >> 1)) : (px << 1);
}

__attribute__((section(".text.vd_reference")))
static int k60_pin_published(u32 pin) {
    u32 metadata = 0x11de7d0u + 72u * pin;
    return load(0x1451710u + 4u * pin) == 2u &&
           load(metadata) != 0u &&
           load(metadata + 4u) != 0xffffffffu &&
           *(const volatile u8 *)(uintptr_t)(metadata + 28u) == 1u;
}

__attribute__((section(".text.vd_reference")))
u32 k60_metadata_filter(u32 o, u32 caller, u32 kind, const u32 *args) {
    struct hs4k_state *s = state();
    if ((caller != 0x43a735u && caller != 0x44414fu) || !s || kind > 2u ||
        !k60_s2_native_span((void *)(uintptr_t)o, 0x1608) ||
        !k60_stream_mode(load(o + 0x4b8)) || load(o + 0x11a0) != 3 ||
        load(o + 0x1204) != 2 || load(o + 0x1208) != 2 ||
        !k60_family_matches(&s->family, (const u8 *)(uintptr_t)(o + 0x4bc)))
        return 0;

    int slot_id = slot_index(o);
    if (slot_id < 0 || !__atomic_load_n(&s->slots[slot_id].ready, __ATOMIC_ACQUIRE))
        return 0;
    u32 sp = (u32)(uintptr_t)args + 56u;
    u32 index = kind == 2u ? 4u : args[0];
    u32 config = kind == 2u ? args[0] : args[2];
    if (kind == 0u) *(u8 *)(uintptr_t)(sp + 39u) = 0;
    if (config != sp + 40u || (kind == 0u && args[3] != sp + 39u))
        return 1;

    u32 desc = load(config + 20u);
    u32 mapped = index < 4u ? load(o + 0x320u + 4u * index) : 4u;
    if ((kind != 2u && (index >= 4u || mapped >= 4u || desc != o + 0x180u + 112u * mapped)) ||
        (kind == 2u && desc != o + 0x3d0u))
        return 1;

    /* Shared stack & descriptor safety checks for Pin 0 and Pin 1..3 YC outputs. */
    if (kind == 2u || (sp & 7u) || sp < 0x2c00000u || sp > 0x2d00000u - 0x150u)
        return 1;
    if (index == 0u)
        __atomic_fetch_add(&s->diag.main_seen, 1u, __ATOMIC_RELAXED);
    else if (kind != 1u || index > 3u)
        return 1;

    u32 d0 = load(desc), d16 = load(desc + 16u), pwh = load(config + 0x44u);
    if (args[1] != 0x11de450u || d0 == 0xffffffffu ||
        (load(desc + 4u) & 0xffffu) != 1u || (!d16 && !load(desc + 20u)) ||
        (d16 & 7u) || !load(config + 0x84u) || pwh != load(config + 0x4cu))
        return 1;

    u32 unit = load(desc + 8u), cap = load(desc + 24u);
    u32 comp = load(config + 0x54u), bitdepth = load(config + 0x58u);
    if (index == 0u) {
        /* Pin 0: Main 3840x2160 or Open Gate 3840x2560 recording output (unit 729, 13,271,040 B) */
        u32 want_wh = profile_wh(s->slots[slot_id].format_token);
        if (mapped == 0u && unit == 729u && cap == 13271040u &&
            pwh == want_wh && comp == 2u && bitdepth == 1u) {
            __atomic_fetch_add(&s->diag.main_eligible, 1u, __ATOMIC_RELAXED);
            return 2;
        }
    } else if (k60_yc_unit_allowed(unit)) {
        /* Pin 1/2/3: Multi-output YC sinks (LCD / EVF / HDMI / Proxy / USB UVC) across mapped 0..3 */
        u32 pw = pwh & 0xffffu, ph = pwh >> 16;
        if (comp <= 4u && bitdepth <= 1u &&
            pw > 0u && pw <= 3840u && ph > 0u && ph <= 2560u &&
            cap <= 33554432u &&
            cap >= k60_yc_required_bytes(pw, ph, comp, bitdepth))
            return 2;
    }

    return 1;
}

static u32 native_main_yc_writer(u32 context, u32 *config) {
    const u32 descriptor = config[5];
    const u32 row = 0x1451710u;
    if (!load(row)) return 0;

    struct hs4k_state *s = state();
    if (s) __atomic_store_n(&s->diag.main_write_rc, 1u, __ATOMIC_RELAXED);

    const u8 *source = (const u8 *)(uintptr_t)config[47];
    if (!k60_s2_native_span(source, 234u)) return 0;
    if (source[5] && source[7]) {
        const u32 timing = load(context + 0x40u);
        if (!k60_s2_native_span((const void *)(uintptr_t)load(context + 12u), 0xa4eu))
            return 0;
        if (timing != 0xfb4104u && timing != 0xfb431cu)
            return 0;
    }
    if (s) __atomic_store_n(&s->diag.main_write_rc, 2u, __ATOMIC_RELAXED);

    u32 reference[20];
    zero(reference, sizeof(reference));
    reference[0] = 0xffffffffu;
    if (((u32 (*)(void *, u32, u32, u32))0xa328c9u)(reference, descriptor, 1u, 5u))
        return 0;

    u8 transferred = 0;
    u32 result = 0;
    if (reference[0] != 0xffffffffu &&
        reference[1] == load(descriptor + 4u) &&
        reference[2] == load(descriptor + 8u) &&
        equal(reference + 4u, (const void *)(uintptr_t)(descriptor + 16u), 12u)) {
        const u32 auxiliary = config[35];
        config[5] = (u32)(uintptr_t)reference;
        config[35] = 0;
        transferred = 1;
        result = ((u32 (*)(u32, u32, const u32 *, u8 *))0x13ca79u)(0u, context, config, &transferred);
        config[35] = auxiliary;
        config[5] = descriptor;
    }
    if (!transferred)
        ((u32 (*)(void *, u32))0xa329a3u)(reference, 5u);
    if (s) {
        __atomic_store_n(&s->diag.main_write_rc, transferred ? 4u : 3u, __ATOMIC_RELAXED);
        if (transferred)
            __atomic_fetch_add(&s->diag.main_submitted, 1u, __ATOMIC_RELAXED);
    }
    return result;
}

__attribute__((section(".text.vd_reference")))
u32 k60_native_preview_yc_writer(u32 pin, u32 context, u32 *config) {
    if (pin == 0u)
        return native_main_yc_writer(context, config);
    if (pin >= 4u || !load(0x1451710u + 4u * pin))
        return 0;

    struct hs4k_state *s = state();
    if (s) __atomic_fetch_add(&s->diag.preview_pins, 1u, __ATOMIC_RELAXED);

    u8 copy_flag = 0;
    u32 rc = ((u32 (*)(u32, u32, const u32 *, u8 *))0x13ca79u)(pin, context, config, &copy_flag);
    for (u32 earlier = 0u; earlier < pin; ++earlier) {
        if (k60_pin_published(earlier))
            return rc;
    }
    if (k60_pin_published(pin))
        k60_preview_master_timing(config);
    return rc;
}

static __attribute__((noinline)) int k60_is_og_32_wh(u32 w, u32 h) {
    static const u32 wh32[4] = {
        (2304u << 16) | 3456u,
        (2560u << 16) | 3840u,
        (1152u << 16) | 1728u,
        (768u  << 16) | 1152u,
    };
    u32 pk = (h << 16) | w;
    for (u32 i = 0; i < 4u; ++i)
        if (pk == wh32[i]) return 1;
    return 0;
}

static int k60_ssyc_is_35k_og(u32 h, const u32 *d) {
    if (!h || (h & 3u) || !d || ((u32)(uintptr_t)d & 3u)) return 0;
    if (d[7] != 0u) return 0;
    u32 n = d[6] ? d[6] : 0x1000u;
    if (n < 0x20u || load(h) != 0x43595353u) return 0; /* "SSYC" */
    u32 count = load(h + 0x0cu);
    if (count < 1u || count > 64u) return 0;
    u32 e = load(h + 0x10u);
    for (u32 i = 0; i < count; ++i) {
        if ((e & 3u) || e > n - 0x18u) return 0;
        u32 ep = h + e;
        if (load(ep) != 0x59525445u) return 0; /* "ETRY" */
        if (load(ep + 4u) == 0u) {
            u32 plen = load(ep + 8u), poff = load(ep + 0x0cu);
            if (plen < 0x48u || poff > n || plen > n - poff) return 0;
            u32 vw = *(const volatile uint16_t *)(uintptr_t)(h + poff + 0x36u);
            u32 vh = *(const volatile uint16_t *)(uintptr_t)(h + poff + 0x38u);
            return k60_is_og_32_wh(vw, vh);
        }
        e = load(ep + 0x14u);
    }
    return 0;
}

/* Shared atomic LCD 3:2 / 16:9 panel aspect ownership helper.
 * Returns 1 if panel aspect changed (or was newly taken over when force_on_takeover!=0). */
static __attribute__((noinline)) int cp_lcd_apply_aspect(struct hs4k_state **sp,
                                                         int want_32,
                                                         int force_on_takeover) {
    struct hs4k_state *s = *sp;
    volatile u8 *panel = (volatile u8 *)0x0150ab78u;
    if (want_32) {
        if (!s) {
            s = initialize();
            *sp = s;
            if (!s) return 0;
        }
        int took_over = 0;
        if (cas32(&s->lcd_owned, 0u, 2u)) {
            u8 cur = *panel;
            s->lcd_prev_panel = (cur == 1u || cur == 3u) ? cur : 3u;
            __atomic_store_n(&s->lcd_owned, 1u, __ATOMIC_RELEASE);
            took_over = 1;
        }
        if (*panel != 1u || (force_on_takeover && took_over)) {
            *panel = 1u;
            return 1;
        }
        return 0;
    }
    if (s && cas32(&s->lcd_owned, 1u, 0u)) {
        u8 restore = (s->lcd_prev_panel == 1u || s->lcd_prev_panel == 3u)
                     ? (u8)s->lcd_prev_panel : 3u;
        *panel = restore;
        return 1;
    }
    return 0;
}

static __attribute__((noinline)) u32 k60_og_active_code(void) {
    struct hs4k_state *s = state();
    if (!s || !(mode_epoch(s) & 1u)) return 0u;
    u32 code = s->format_token & 15u;
    return (code == 3u || (code - 7u) <= 1u) ? code : 0u;
}

static int k60_is_35k_og_active(void) { return k60_og_active_code() != 0u; }

/* Pure-CP LCD 3:2 / 16:9 auto-aspect hook at 0x631A90 (post BL 0x63214E).
 * Method A refresh: writes 0x150AB78 and sets u8[S+0xF6]=1 so native 0x631ADE->0x1E9AB4
 * bypasses its equal-cache shortcut and dispatches LCD aspect refresh immediately. */
void k60_lcd_aspect_update(u32 h, const u32 *d, const u32 *sub_acc) {
    struct hs4k_state *s = state();
    u32 bb = load(0x00f580f8u);
    u8 *state_obj = (sub_acc && !((u32)(uintptr_t)sub_acc & 3u))
                    ? (u8 *)(uintptr_t)sub_acc[2] : 0;
    int already_32_img = state_obj && !((u32)(uintptr_t)state_obj & 3u) &&
                         load((u32)(uintptr_t)state_obj + 0xb0u) == 1u;
    int want_32 = 0;
    if (bb == 1u || bb == 2u) {
        want_32 = k60_is_35k_og_active();
    } else if (bb == 3u || bb == 4u) {
        want_32 = !already_32_img && k60_ssyc_is_35k_og(h, d);
    }

    if (cp_lcd_apply_aspect(&s, want_32, 1) && state_obj)
        state_obj[0xf6u] = 1u;
}

/* 0x449902 (BL cp_AreModePlansEquivalentForReuse): force full mode rebuild when
 * switching between 0x5002 Extended Format profiles (4K Full / 3.5K OG / 3.5K HD). */
__attribute__((section(".text.k58_hooks")))
u32 k60_mode_plans_equivalent_impl(const u8 *active, const u8 *working) {
    u32 eq = ((u32 (*)(const u8 *, const u8 *))0xa1e49bu)(active, working);
    if (eq && k60_stream_mode(word(active)) && word(working) == word(active)) {
        struct hs4k_state *s = state();
        if (s && s->format_token && (s->format_token & 15u) != (s->active_token & 15u))
            return 0u;
    }
    return eq;
}

/* 0x1E59A8 (BL sub_629A9A inside sub_1E5864): pure-CP LCD 3:2 / 16:9 auto-aspect
 * & self-healing layout refresh for both LiveView (bb=1/2) and Playback (bb=3/4).
 * Catches mode/rate switches where 0x631A90's F6 flag was consumed during LCD blackout. */
u32 k60_pb_lcd_aspect_impl(u32 dev, uint16_t *v18, u32 r2, u32 r3, void *vdf_ctx) {
    u32 rc = ((u32 (*)(u32, uint16_t *, u32, u32, void *))0x629a9bu)(dev, v18, r2, r3, vdf_ctx);
    if ((dev != 1u && dev != 2u) || !v18 || !vdf_ctx || ((u32)(uintptr_t)vdf_ctx & 3u)) return rc;
    u32 bb = load(0x00f580f8u);
    int is_lv = (bb == 1u || bb == 2u);
    int is_pb = (bb == 3u || bb == 4u);
    if (!is_lv && !is_pb) return rc;

    struct hs4k_state *s = state();
    int lv_og = is_lv && k60_is_35k_og_active();
    u8 *state_obj = (u8 *)(uintptr_t)load((u32)(uintptr_t)vdf_ctx + 8u);
    int valid_so = state_obj && !((u32)(uintptr_t)state_obj & 3u);
    u32 img_asp = valid_so ? load((u32)(uintptr_t)state_obj + 0xb0u) : 0u;
    int auto_lay = valid_so && img_asp == 2u &&
                   load((u32)(uintptr_t)state_obj + 0xc4u) == 1u &&
                   load((u32)(uintptr_t)state_obj + 0xd4u) == 0u &&
                   state_obj[0xf5u] == 1u;

    int changed = 0;
    u32 temp_b0 = 0u;
    if (dev == 2u) {
        int want_evf_32 = lv_og && (k60_is_og_32_wh(v18[4], v18[5]) || k60_is_og_32_wh(v18[8], v18[9]));
        u32 xy = *(const u32 *)(const void *)&v18[54];
        u32 wh = *(const u32 *)(const void *)&v18[56];
        int is_r16 = (xy == (120u << 16) && wh == ((720u << 16) | 1280u));
        int is_r32 = (xy == (53u << 16) && wh == ((854u << 16) | 1280u));
        if (auto_lay) {
            if (want_evf_32 && is_r16) {
                changed = 1;
                temp_b0 = 1u;
            } else if (!want_evf_32 && is_r32) {
                changed = 1;
            }
        } else if (want_evf_32 && is_r16) {
            /* Exact sub_1E4DA0(0, 1280x960, 0, 1, 3) output: (0, 53, 1280, 854). */
            *(u32 *)(void *)&v18[54] = (53u << 16);
            *(u32 *)(void *)&v18[56] = (854u << 16) | 1280u;
            return rc;
        }
    } else {
        int want_32 = is_lv ? lv_og
                            : ((k60_is_og_32_wh(v18[4], v18[5]) || k60_is_og_32_wh(v18[8], v18[9])) && img_asp != 1u);
        volatile u8 *panel = (volatile u8 *)0x0150ab78u;
        changed = cp_lcd_apply_aspect(&s, want_32, 0);
        if (want_32 && !s) return rc;
        if (!changed && is_lv && s && auto_lay &&
            v18[54] == 0u && v18[56] > 0u && v18[57] > 0u) {
            if ((want_32 && *panel == 1u && v18[55] > 0u) ||
                (!want_32 && *panel == 3u && v18[55] == 0u))
                changed = 1;
        }
    }

    if (changed) {
        u32 tmp = 0;
        if (temp_b0) *(volatile u32 *)(state_obj + 0xb0u) = 1u;
        ((int (*)(void *, u32, void *))0x62827fu)(&tmp, dev, vdf_ctx);
        if (temp_b0) *(volatile u32 *)(state_obj + 0xb0u) = 2u;
        u32 vt = word(vdf_ctx);
        u32 rect_fn = vt ? load(vt + 0x400u) : 0u;
        if (rect_fn) {
            const uint16_t *rect = ((const uint16_t *(*)(void *))(uintptr_t)rect_fn)(vdf_ctx);
            if (rect) copy(&v18[54], rect, 8u);
        }
    }
    return rc;
}

/* 0x129930: select a row for this widget invocation only. The ROM still
 * validates all four edges and reads the original shared message elsewhere. */
struct tracking_viewport {
    int32_t top, bottom, left, right;
    uint16_t width, height;
};

u32 k60_tracking_lcd_aspect_impl(u32 accessor, const struct tracking_viewport *view, u32 group) {
    u32 aspect = ((u32 (*)(u32))0x5b0a27u)(accessor);
    if (!view || accessor < 1240u || aspect != 4u ||
        view->left != 0 || view->right != (int32_t)view->width)
        return aspect;
    /* sub_5B2DEC gives the LCD bit priority (bit 0 = LCD, bit 1 = EVF). */
    u32 out = *(const volatile uint16_t *)(uintptr_t)(accessor - 1240u + 30u);
    int ok = (group == 1u && (out & 1u) &&
              view->width == 720u && view->height == 480u &&
              view->top == 0 && view->bottom == 480) ||
             (group == 2u && (out & 3u) == 2u &&
              view->width == 1280u && view->height == 960u &&
              view->top == 52 && view->bottom == 906);
    return (ok && k60_is_35k_og_active()) ? 3u : aspect;
}

/* Native Movie FF Table 1 e[1] (id48=0, 65 cols, dx=25) expanded vertically from
 * 27 rows @ y0=7 (y=472..4216) to 31 rows @ y0=1 (y=184..4504) during 3.5K OG.
 * Keeps full 65-col Movie ZPD path (id48=0) & ZUP Q24 ratios (146/65=2.25) while
 * fitting within all HW/ZUP capacities (2015<=2048 blocks, 2381<<3260 total). */
static const u32 k60_zpd_t1_e1_og[19] = {
    0u, 5u, 2u, 98u, 49u, (31u << 16) | 65u,
    80u, 1u, 25u, 3u,
    0u, 0u, 0u, 0u, 485u, 2376u, 16777811u, 65609u, 0u,
};
static const u32 k60_zpd_t1_a0_og[9] = {
    7360u, 4294u, 149120u, 100980u, (31u << 16) | 65u, 2015u, 2330u, 3366u, 0u,
};
/* Native Movie S35 Table 3 e[1] (id48=0, 65 cols, dx=17, dy=2) expanded vertically
 * from 27 rows @ y0=20 to 31 rows @ y0=16 (matching Still S35 3:2 Table 2 y=21124, h=67320). */
static const u32 k60_zpd_t3_e1_og[19] = {
    0u, 5u, 2u, 98u, 49u, (31u << 16) | 65u,
    336u, 16u, 17u, 2u,
    0u, 0u, 0u, 0u, 485u, 2376u, 16777811u, 65609u, 0u,
};
static const u32 k60_zpd_t3_a0_og[9] = {
    31232u, 21124u, 101376u, 67320u, (31u << 16) | 65u, 2015u, 1584u, 2244u, 0u,
};

__attribute__((section(".text.k58_hooks")))
u32 k60_zpd_hw_table_impl(u32 dst, u32 cap, const u32 *p_tidx) {
    if (cap < 0x900u) return 0u;
    u32 tidx = *p_tidx;
    u32 src = 0x00d40b68u + ((tidx <= 3u) ? tidx : 0u) * 0x900u;
    u32 rc = ((u32 (*)(u32, u32))0x00a3c9b5u)(dst, src);
    if (rc != 0u) {
        u32 code = k60_og_active_code(); /* 0, 3, 7, or 8 */
        if ((tidx == 1u && code == 3u) || (tidx == 3u && code >= 7u)) {
            *(volatile uint16_t *)(uintptr_t)(dst + 0x52u) = 31u;
            *(volatile uint16_t *)(uintptr_t)(dst + 0x54u) = (tidx == 1u) ? 0x0100u : 0x1000u;
        }
    }
    return rc;
}

__attribute__((section(".text.k58_hooks")))
static u32 k60_zpd_og_select(u32 tidx, const u32 *t1, const u32 *t3) {
    u32 code = k60_og_active_code(); /* 0, 3, 7, or 8 */
    return (tidx == 1u && code == 3u) ? (u32)(uintptr_t)t1 :
           (tidx == 3u && code >= 7u) ? (u32)(uintptr_t)t3 : 0u;
}

__attribute__((section(".text.k58_hooks")))
u32 k60_zpd_grid_desc_impl(u32 tidx, u32 entry) {
    return (entry == 1u) ? k60_zpd_og_select(tidx, k60_zpd_t1_e1_og, k60_zpd_t3_e1_og) : 0u;
}

__attribute__((section(".text.k58_hooks")))
u32 k60_zpd_area_desc_impl(u32 tidx, u32 id48) {
    return (id48 == 0u) ? k60_zpd_og_select(tidx, k60_zpd_t1_a0_og, k60_zpd_t3_a0_og) : 0u;
}

/* 0x44159A / 0x441AFC (StaIDT, R9=o) & 0xA23D3E (sub_A23C66, R5=o):
 * override *(o + 0x458) from 0 (16:9) to 2 (3:2) ONLY for IDT / SubOut2 AFMAP_FOPD
 * / AF-window consumers, keeping Sdev/PRC (UpdateFdtFlow/EndExp/sub_442D30) on 0
 * (640x360 -> 160x90) so ARFOCUS sub_38A27C's hardcoded 160x90 check passes. */
__attribute__((section(".text.k58_hooks")))
u32 k60_idt_aspect_impl(u32 o) {
    u32 asp = load(o + 0x458u);
    if (asp == 0u) {
        struct hs4k_state *s = state();
        if (s) {
            int idx = slot_index(o);
            if (idx >= 0 && __atomic_load_n(&s->slots[idx].ready, __ATOMIC_ACQUIRE))
                return k60_is_og_token(s->slots[idx].format_token) ? 2u : asp;
            u32 m = load(o + 0x4b8u);
            if ((mode_epoch(s) & 1u) && k60_is_og_token(s->format_token) &&
                (m == 0x5002u || (m & ~1u) == 0x0822u))
                return 2u;
        }
    }
    return asp;
}

/* 0xA23D3E (sub_A23C66, R5=o -> sub_762C04 -> sub_2AA0E4):
 * also pulses MEMORY[0x14B6CB0]=1 when aspect transitions 1<->2 (3:2 <-> 16:9)
 * so sub_2AA0E4 always refreshes sub_2AA558 (af_win_xywh) and AF HW windows
 * on the first frame even if AF params (sub_372C60) were not re-pushed. */
__attribute__((section(".text.k58_hooks")))
u32 k60_afwin_aspect_impl(u32 o) {
    u32 asp = k60_idt_aspect_impl(o);
    u32 new_a2 = (asp == 2u) ? 1u : (asp == 0u ? 2u : 0u);
    u32 old_a2 = load(0x0126be0cu);
    if ((old_a2 == 1u && new_a2 == 2u) || (old_a2 == 2u && new_a2 == 1u))
        *(volatile u8 *)0x014b6cb0u = 1u;
    return asp;
}

/* 0x8AA9EA (sub_8AA9EA, 36 AF callers): override *(c + 0x724) from 0 (16:9) to
 * 2 (3:2) during 3.5K OG without mutating *(c + 0x724) in RAM (preserves
 * sub_445154 aspect equality check against *(o + 0x458)). */
u32 k60_af_aspect_impl(void) {
    u32 base = load(0x01100df4u);
    u32 asp = load(base + 0x724u);
    if (asp == 0u && k60_is_35k_og_active())
        return 2u;
    return asp;
}

#ifdef K60_RAW_FMT_HOOK
/* Owned 12-byte zero-initialized control/status block at tail of .stream
 * (0x1564410..0x1568000, strictly above MLUT_DIAG 0x1567FD0..0x1567FEB):
 *   +0 (u8)  req            : 0=stock passthrough, or 6/13/14/15/16
 *   +1 (u8)  active         : last format written to *(prepared_o + 0x1470)
 *   +2 (u8)  clamped        : saturating count of rejected/clamped requests
 *   +3 (u8)  gen            : wrapping count of 0x43AF50 executions
 *   +4 (u32) last_mode_key  : *(prepared_o + 0x4B8)
 *   +8 (u32) last_cap_bytes : *(prepared_o + 0x1428)
 */
#define K60_RAW_FMT_CTL_VA A7M4_CP_RAWFMT_TAIL_VA

u32 k60_raw_fmt_select(u32 o, u32 stock_fmt) {
    volatile u8  *ctl_b = (volatile u8  *)(uintptr_t)K60_RAW_FMT_CTL_VA;
    volatile u32 *ctl_w = (volatile u32 *)(uintptr_t)K60_RAW_FMT_CTL_VA;
    u32 mode_key = load(o + 0x4b8u);
    u32 cap_bytes = load(o + 0x1428u);
    u8 req = ctl_b[0];
    u32 chosen = stock_fmt;

    if (req != 0u) {
        /* Universally accepted Layer 1 / TDL / CompDecomp video formats: 6, 13, 14, 15, 16.
         * Format 7 is silicon-locked to rdc_channel==2 and rejected by video TDL (0xF03F). */
        int valid = (req <= 16u) && ((0x1E040u >> req) & 1u);
        if (!valid) {
            if (ctl_b[2] < 0xFFu) ctl_b[2] = (u8)(ctl_b[2] + 1u);
        } else if (req >= 13u) {
            u32 cap_mb = cap_bytes >> 20;
            u32 need_mb = (mode_key == 0x0B20u) ? 6u :
                          (mode_key == 0x5002u) ? 16u :
                          (mode_key == 0x0821u) ? 24u :
                          (mode_key == 0x0822u) ? 33u :
                          (mode_key == 0x0823u) ? 28u :
                          (mode_key == 0x0882u) ? 36u : 54u;
            if (cap_mb < need_mb) {
                if (ctl_b[2] < 0xFFu) ctl_b[2] = (u8)(ctl_b[2] + 1u);
            } else {
                chosen = (u32)req;
            }
        } else {
            chosen = (u32)req;
        }
    }

    ctl_b[1] = (u8)chosen;
    ctl_b[3] = (u8)(ctl_b[3] + 1u);
    ctl_w[1] = mode_key;
    ctl_w[2] = cap_bytes;
    return chosen;
}
#endif
__attribute__((section(".text.rc_prepare")))
const void *k822_ipl0_2_ptr(u32 mode) {
    struct hs4k_state *s = state();
    return (s && !s->k58_error) ? (const void *)s->k58_catalog.s35[mode & 1u].ipl0_2
                                : (const void *)0xbf50b4u;
}

__attribute__((section(".text.rc_prepare")))
const void *k58_zaf_sgc_table_ptr(u32 mode) {
    struct hs4k_state *s = state();
    if (!s || s->k58_error)
        return 0;
    if ((mode & ~1u) == K822_MODE)
        return s->k58_catalog.s35[mode & 1u].zaf_sgc;
    if (!__atomic_load_n(&s->k58_catalog.zaf_sgc_valid, __ATOMIC_ACQUIRE))
        return 0;
    return s->k58_catalog.zaf_sgc_table;
}
