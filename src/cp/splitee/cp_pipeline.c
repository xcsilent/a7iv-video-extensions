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
    u32 build_lock, preflight_seq;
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
#elif defined(K60_PIN_TRACE)
/* A live allocation keeps its DMM slot through REC stop. Separate sequence
 * stamps let the writer, HFR clone and sender run in either order. */
struct pin_trace {
    u32 filter_seq, path, transfer_seq;
    u32 share_seq, share_rc;
    u32 send_seq, send_rc, outer, pin_state;
};
_Static_assert(sizeof(struct pin_trace) == PIN_TRACE_STRIDE && PIN_TRACE_SLOTS == 1024, "Pin trace layout");
#define HS4K_TRACE_EXTRA (sizeof(struct pin_trace) * PIN_TRACE_SLOTS)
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
static __attribute__((noinline)) u32 claim(u32 *p) { return (u32)cas32(p, 0u, 1u); }
static __attribute__((noinline)) u32 mode_epoch(struct hs4k_state *s) {
    return __atomic_load_n(&s->diag.mode_epoch, __ATOMIC_ACQUIRE);
}
static __attribute__((noinline)) void preflight_seq_begin(struct hs4k_state *s) {
    u32 seq = __atomic_load_n(&s->preflight_seq, __ATOMIC_RELAXED);
    __atomic_store_n(&s->preflight_seq, (seq + 1u) | 1u, __ATOMIC_RELEASE);
    __asm__ volatile("dmb sy" ::: "memory");
}
static __attribute__((noinline)) void preflight_seq_end(struct hs4k_state *s) {
    __asm__ volatile("dmb sy" ::: "memory");
    u32 seq = __atomic_load_n(&s->preflight_seq, __ATOMIC_RELAXED);
    __atomic_store_n(&s->preflight_seq, (seq + 1u) & ~1u, __ATOMIC_RELEASE);
}
static __attribute__((noinline)) void fail(struct hs4k_state *s, u32 error) {
    (void)cas32(&s->diag.first_error, 0u, error);
}
static __attribute__((noinline)) int any_slot_ready(const struct hs4k_state *s) {
    for (u32 i = 0; i < 12u; ++i)
        if (__atomic_load_n(&s->slots[i].ready, __ATOMIC_ACQUIRE)) return 1;
    return 0;
}
u32 k60_stream_execute(u8 *);
void *k60_stream_prepare(void *, u32);

static __attribute__((noinline)) u32 profile_wh(u32 token) {
    static const u32 wh[] = {
        0x08700f00u, /* 2 (0xA6): 3840x2160 (0x5002) */
        0x09000d80u, /* 3 (0xA7): 3456x2304 (0x5002 OG) */
        0x04380780u, /* 4 (0xA8): 1920x1080 (0x5002 HD) */
        0x08700f00u, /* 5 (0xA9): 3840x2160 (0x0882 PAL50) */
        0x04380780u, /* 6 (0xAA): 1920x1080 (0x0882 PAL50 HD) */
        0x0a000f00u, /* 7 (0xAB): 3840x2560 (0x0822 PAL50 S35 4K 3:2 1.395x) */
        0x09000d80u, /* 8 (0xA5): 3456x2304 (0x0823 PAL50/NTSC60 S35 3.5K 3:2 1.50x) */
        0x07000c80u, /* 9 (0xAC): 3200x1792 (0x5220 PAL100 2x2 1.095x) */
        0x08700f00u, /* 10 (0xAD): 3840x2160 (0x0882 NTSC 47.952p) */
        0x04380780u, /* 11 (0xAE): 1920x1080 (0x0882 NTSC 47.952p HD) */
        0x07000c80u, /* 12 (0xAF): 3200x1792 (0x5220 NTSC 95.904p 2x2 1.095x) */
        0x0a000f00u, /* 13 (0xB0): 3840x2560 (0x0822 NTSC 47.952p S35 4K 3:2 1.395x) */
    };
    u32 code = token & 15u;
    return code >= 2u && code < 2u + sizeof(wh)/sizeof(wh[0]) ? wh[code - 2u] : 0u;
}

static int k60_is_og_wh(u32 wh) {
    return wh == 0x09000d80u || wh == 0x0a000f00u;
}

static int k60_is_og_token(u32 token) {
    u32 code = token & 15u;
    return code == 3u || (code - 7u) <= 1u || code == 13u;
}

__attribute__((noinline)) u32 k60_selected_src(u32 c) {
    return c + (load(c + 0x77cu) ? 0x20u : 0x6a8u);
}

static __attribute__((noinline)) int k60_plan_bound(u32 p) {
    return k60_stream_mode(load(p)) &&
           load(p + 0x2cu) == (u32)(uintptr_t)k60_stream_execute &&
           load(p + 0x44u) == (u32)(uintptr_t)k60_stream_prepare;
}

/* Separate working_token (format_token for 0x11D09E8) vs active_token (0x11D06A0 / 0x11D0D28 /
 * mode_plan) so draining slots never cross-read a newly selected profile before commit. */
u32 k60_profile_plan_wh(const void *plan) {
    struct hs4k_state *s = state();
    u32 p = (u32)(uintptr_t)plan;
    if (!s || !s->format_plan ||
        (p != s->format_plan && p != 0x11d06a0u && p != 0x11d0d28u &&
         p != (u32)(uintptr_t)s->mode_plan) ||
        !k60_plan_bound(p))
        return 0;
    u32 tok = (p == s->format_plan)
                  ? __atomic_load_n(&s->format_token, __ATOMIC_ACQUIRE)
                  : (__atomic_load_n(&s->active_token, __ATOMIC_ACQUIRE)
                         ? __atomic_load_n(&s->active_token, __ATOMIC_ACQUIRE)
                         : __atomic_load_n(&s->format_token, __ATOMIC_ACQUIRE));
    return profile_wh(tok);
}

u32 k60_profile_output_wh(const void *plan, u32 offset, const u8 *table) {
    u32 wh = k60_profile_plan_wh(plan);
    return wh ? wh : word(table + offset);
}

u32 k60_calcrc_aspect(const u32 *v7) {
    return k60_is_og_wh(k60_profile_plan_wh(v7)) ? 2u : v7[31];
}
__attribute__((noinline)) int k60_slot_index(u32 o) {
    for (u32 i = 0; i < 12u; ++i)
        if (o == 0x143f724u + i * 0x1608u) return (int)i;
    return -1;
}
#define slot_index k60_slot_index

__attribute__((noinline)) int k60_s2_private_span(const void *p, u32 n) {
    uintptr_t base = (uintptr_t)state(), a = (uintptr_t)p, offset = a - base;
    return base && !(a & 3u) && offset <= sizeof(struct hs4k_state) &&
           n <= sizeof(struct hs4k_state) - offset;
}

static __attribute__((noinline)) struct hs4k_state *initialize(int attach_catalog, u32 ntsc_slow) {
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
#ifdef K60_PIN_TRACE
    zero(s + 1, HS4K_TRACE_EXTRA);
#endif
    s->diag.magic = HS4K_DIAG_MAGIC;
    s->diag.abi = K60_RT_ABI;
    s->diag.build = K60_RT_BUILD;
    s->diag.state_bytes = sizeof(*s);
    s->k58_error = attach_catalog ? k58_catalog_attach(&s->k58_catalog, ntsc_slow) : 1u;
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
                 message[8] == FULL_FORMAT_SIZE && !z &&
                 message[18] == FULL_FORMAT_YUV &&
                 ((message[9] <= 1u &&
                   ((tag >= 0xa5u && tag <= 0xa8u) ||
                    (message[9] == 1u &&
                     ((tag >= 0xa9u && tag <= 0xabu) ||
                      tag == 0xadu || tag == 0xaeu || tag == 0xb0u)))) ||
                  (message[9] == 6u && tag == 0xacu));
    u32 code = !tagged ? 0u
             : (tag == 0xacu) ? 9u
             : (tag == 0xa5u) ? 8u
             : (tag == 0xadu) ? 10u
             : (tag == 0xaeu) ? 11u
             : (tag == 0xb0u) ? 13u
             : (tag - 0xa4u);
    volatile u32 *g_freq = (volatile u32 *)0x010fe5fcu; /* cp_DesiredFormatState_G.internal_frequency */
    if (code == 10u || code == 11u || code == 13u) {
        /* Drive native 47.952 Hz MTG handoff (cp_ResolveSysVMode->2, Lens/PDAF
         * sub_38C25C, sub_42F000->sub_5E5EAC(3,3), sub_A1BA84, CheckCompletion). */
        *g_freq = 3u;
    } else if (*g_freq == 3u && message[9] <= 1u) {
        *g_freq = message[10] ? 1u : 0u;
    }
    __atomic_store_n(&k60_full_format_desired,
                     (pending & ~15u) | code, __ATOMIC_RELEASE);
}

static u32 full_format_selected(void) {
    u32 snapshot = __atomic_load_n(&k60_full_format_snapshot, __ATOMIC_ACQUIRE);
    return profile_wh(snapshot) &&
           snapshot == __atomic_load_n(&k60_full_format_desired, __ATOMIC_ACQUIRE) ? snapshot : 0u;
}

static __attribute__((noinline)) u32 qualified_ctx(void *c, u32 f5, u32 f6, u32 variant) {
    const u32 b = 0x11cf8b8u;
    if ((uintptr_t)c != 0x11de450u || f5 || f6)
        return 0;
    const volatile u32 *cp = (const volatile u32 *)c;
    const volatile u32 *bp = (const volatile u32 *)(uintptr_t)b;
    if (cp[0] != b || cp[3] != b + 0xdc8u || cp[4] != b + 0x2520u || cp[23] != b + 0x4c70u)
        return 0;
    u32 kind = (bp[0x19f4u / 4u] >> 18) & 31u;
    if ((kind != 7u && kind != 8u) || bp[0x11a4u / 4u] != FULL_FORMAT_SIZE ||
        bp[0x1214u / 4u] || *(volatile u8 *)0x143c8abu == 1u ||
        *(volatile u8 *)(b + 0x4cb1u) || *(volatile uint16_t *)0x143ca32u)
        return 0;
    u32 token = full_format_selected();
    if (!token && bp[0x1198u / 4u] == 5u) {
        /* Stock A7IV ROM has no (size=3 4K, rate=5 100p) mode (GetInfo.cpp:2003 -> 0x0AE0).
         * On WBI warm resume CP restores (size=3, rate=5) ~340ms before AP sends 0x4000 (0xAC),
         * and mid-switch desired/snapshot may briefly diverge. Route directly to 0x5220. */
        token = 9u;
    }
    if (!token)
        return 0;
    if ((token & 15u) == 9u) {
        /* 3.2K 100p (0x5220) is strictly Full Frame PAL100; allow transient S35 (variant==1 /
         * bp[0x254] / bp[0x2554]==2) while 0x71 catches up after 0x0821 -> 0x5220 switch. */
        return (bp[0x1198u / 4u] == 5u && variant <= 1u) ? token : 0u;
    }
    u32 want_freq = ((token & 15u) == 10u || (token & 15u) == 11u || (token & 15u) == 13u) ? 3u : 0u;
    return !variant && !bp[0x254u / 4u] && bp[0x1198u / 4u] == want_freq && bp[0x2554u / 4u] != 2u
           ? token : 0u;
}

static __attribute__((noinline)) u32 build_plan(u32 code, u32 f5, u32 f6, u32 variant, void *out) {
    static const uint16_t code_modes[9] = {
        K58_MODE, K58_MODE, K822_MODE, K823_MODE, K5220_MODE,
        K58_MODE, K58_MODE, K5220_MODE, K822_MODE
    };
    u32 selected_mode = (code >= 5u && code < 14u) ? (u32)code_modes[code - 5u] : 0x5002u;
    u32 exec = (selected_mode == K5220_MODE) ? 0x4331c5u : 0x4394a9u;
    u32 meta = (selected_mode == K5220_MODE) ? 4u : 3u;
    if (selected_mode == K5220_MODE) variant = 0u;
    return ((u32 (*)(u32, u32, u32, u32, u32, u32, u32, void *))0xa1c917u)(
        selected_mode, f5, f6, exec, variant, meta, 1, out);
}

u32   k60_stream_clear(void *);

u32 k60_full_output_selector(const u8 *source) {
    const u32 selector = word(source + 0x74u);
    if (k60_plan_bound((u32)(uintptr_t)source))
        return 3u; /* Stock UHD 4K geometry and DMM bank. */
    return selector;
}

u32 k60_stream_select(void *c, u32 a1, u32 a2, u32 f5, u32 f6, u32 variant,
                      u32 policy, u32 a7, u32 auxiliary, u32 option, void *out) {
    typedef u32 (*dispatch)(void *, u32, u32, u32, u32, u32, u32, u32, u32, u32, void *);
    struct hs4k_state *s = state();
    u32 epoch = 0, result;

    if ((uintptr_t)c != 0x11de450u || (uintptr_t)out != 0x11d09e8u) {
        /* Stack-output mode-plan probe (e.g. 20ms streaming loop SP+0xF8): build a
         * read-only plan via 0xa1c917 without mutating state or vtable hooks, so
         * native 0x42feb4 does not spam FATAL! GetInfo.cpp:2003/1151/1891. */
        if ((uintptr_t)c == 0x11de450u && out && s) {
            u32 token = qualified_ctx(c, f5, f6, variant);
            u32 code = token & 15u;
            if (token && (code < 5u || !s->k58_error))
                return build_plan(code, f5, f6, variant, out);
        }
        return ((dispatch)0x42feb5u)(c, a1, a2, f5, f6, variant, policy, a7, auxiliary, option, out);
    }
    u32 token = qualified_ctx(c, f5, f6, variant);
    u32 init_code = token & 15u;
    u32 ntsc_slow = (init_code == 10u || init_code == 11u || init_code == 13u);
    if (!s && token) {
        s = initialize(1, ntsc_slow);
        if (!s) return 0x8000880au;
    }
    /* Select / RcPrep / Channels execute serially on Task 135; publish updates via
     * lock-free seqlock (preflight_seq) so Prepare/Clear on Task 148 & ExTasks never block. */
    if (s) preflight_seq_begin(s);
    if (token && s) {
        u32 code = token & 15u;
        if (code >= 5u) {
            u32 err = 0u;
            if (s->k58_error)
                s->k58_error = k58_catalog_attach(&s->k58_catalog, ntsc_slow);
            if (s->k58_error) {
                err = 0x88580000u | s->k58_error;
            } else if (!any_slot_ready(s)) {
                u32 krc = k58_catalog_refresh(&s->k58_catalog, ntsc_slow);
                if (krc) err = 0x88580100u | krc;
            } else if (code != 8u && code != 9u) {
                u32 row_k = (code == 7u || code == 13u) ? 1u : 0u;
                u32 krc = k58_catalog_select_timing(&s->k58_catalog, row_k, ntsc_slow);
                if (krc) err = 0x88580200u | krc;
            }
            if (err) {
                fail(s, err);
                result = 0x8000880au;
                goto unlock;
            }
        }
        result = build_plan(code, f5, f6, variant, out);
        u32 *ow = (u32 *)out;
        if (k60_stream_mode(ow[0])) {
            int reuse_same = any_slot_ready(s) && (mode_epoch(s) & 1u) &&
                             (s->format_token & 15u) == code &&
                             (s->active_token & 15u) == code;
            s->format_plan = (u32)(uintptr_t)out;
            __atomic_store_n(&s->format_token, token, __ATOMIC_RELEASE);
            if (!any_slot_ready(s))
                __atomic_store_n(&s->active_token, token, __ATOMIC_RELEASE);
            if (!reuse_same)
                s->diag.q_epoch = s->diag.channel_epoch = 0;
            __atomic_fetch_add(&s->diag.selected, 1u, __ATOMIC_RELAXED);
            ow[0x44u / 4u] = (u32)(uintptr_t)k60_stream_prepare;
            ow[0x58u / 4u] = (u32)(uintptr_t)k60_stream_clear;
            ow[0x2cu / 4u] = (u32)(uintptr_t)k60_stream_execute;
            if (!reuse_same) {
                epoch = (mode_epoch(s) & ~1u) + 2u;
                __atomic_store_n(&s->diag.mode_epoch, (epoch ? epoch : 2u) | 1u, __ATOMIC_RELEASE);
            }
        }
        goto unlock;
    }

    if (s && !any_slot_ready(s)) {
        __atomic_store_n(&s->active_token, 0u, __ATOMIC_RELEASE);
        s->format_plan = 0u;
        __atomic_store_n(&s->format_token, 0u, __ATOMIC_RELEASE);
    }
    result = ((dispatch)0x42feb5u)(c, a1, a2, f5, f6, variant, policy, a7, auxiliary, option, out);
    if (s && !k60_plan_bound((u32)(uintptr_t)out) && (mode_epoch(s) & 1u)) {
        epoch = (mode_epoch(s) & ~1u) + 2u;
        __atomic_store_n(&s->diag.mode_epoch, epoch, __ATOMIC_RELEASE);
    }
unlock:
    if (s) preflight_seq_end(s);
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
    u32 src = k60_selected_src(c);
    u32 want_meta = (load(src) == K5220_MODE) ? 4u : 3u;
    return k60_plan_bound(src) && load(src + 0xcu) == want_meta &&
           load(src + 0x14u) == 2u && load(src + 0x18u) == 2u && !load(src + 0x1cu);
}

u32 k60_rc_prepare_bound(const void *bundle, void *q) {
    struct hs4k_state *s = state();
    if (!s) return 0x80008802u;
    u32 c = load((u32)(uintptr_t)bundle + 12);
    u32 src = k60_selected_src(c);
    u32 epoch = mode_epoch(s);
    if (!(epoch & 1u)) return 0x80008802u;
    preflight_seq_begin(s);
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
        preflight_seq_end(s);
        return 0x80008802u;
    }
    s->source = src;
    copy(s->mode_plan, (const void *)(uintptr_t)src, 104);
    copy(s->mode_plan + 26, (const void *)(uintptr_t)(src + 0xf0u), 348);
    if (load(src) == K5220_MODE)
        copy((void *)0x011cf578u, q, 80u);
    __atomic_store_n(&s->active_token, s->format_token, __ATOMIC_RELEASE);
    __atomic_store_n(&s->diag.first_error, 0u, __ATOMIC_RELEASE);
    s->diag.q_epoch = epoch;
    preflight_seq_end(s);
    return 0;
bad:
    rc = 0x80008802u;
failed:
    preflight_seq_end(s);
    fail(s, rc);
    return rc;
}

u32 k60_preflight_channels(void *bundle, void *channels) {
    struct hs4k_state *s = state();
    int target = s && k60_rc_prepare_target(bundle);
    u32 epoch = target ? mode_epoch(s) : 0;
    int active_ep = (epoch & 1u) != 0u;
    /* Unify 3.5K OG multi-output sub-pins (Pin 1..3: Proxy + LCD/EVF/HDMI)
     * from 1920x1080 (16:9) -> 1728x1152 (3:2, exact 1/2 of 3456x2304, 64px aligned)
     * before channel deduplication, then restore PinManager RAM immediately. */
    u32 og_pin_mask = 0u;
    u32 k32_p3_saved[3] = {0u, 0u, 0u};
    u32 k32_p3_ov = 0u;
    u32 c_pre = 0u;
    u32 og_wh = active_ep ? profile_wh(s->format_token) : 0u;
    if (k60_is_og_wh(og_wh) || og_wh == 0x07000c80u) {
        c_pre = load((u32)(uintptr_t)bundle + 12);
        /* Use only the channel list for the RC geometry accepted in this epoch. */
        if ((uintptr_t)channels == c_pre + 0xb34u && s->diag.q_epoch == epoch &&
            load(c_pre + 0xb2cu) == og_wh) {
            if (k60_is_og_wh(og_wh)) {
                for (u32 i = 0; i < 3u; ++i) {
                    volatile u32 *p = (volatile u32 *)(uintptr_t)(c_pre + 0xbf0u + 16u * i);
                    if (p[0] == 1u && p[1] == 1920u && p[2] == 1080u) {
                        p[1] = 1728u;
                        p[2] = 1152u;
                        og_pin_mask |= (1u << i);
                    }
                }
            } else {
                /* 3.2K 100p (0x5220): when Pin 3 (Proxy/UVC) is inactive (en==0 & pin_st[3]==0),
                 * override Pin 3 to 1920x1080 before 0x446D7C deduplication so it merges into Pin 1
                 * (0 buffers) or uses abundant unit 661 instead of consuming 7.00 MiB unit 1274
                 * buffers & 700 MB/s DDR bandwidth away from Main Pin 0. */
                volatile u32 *p3 = (volatile u32 *)(uintptr_t)(c_pre + 0xc10u);
                if (p3[0] == 0u && load(0x1451710u + 12u) == 0u) {
                    k32_p3_saved[0] = p3[0];
                    k32_p3_saved[1] = p3[1];
                    k32_p3_saved[2] = p3[2];
                    p3[0] = 1u;
                    p3[1] = 1920u;
                    p3[2] = 1080u;
                    k32_p3_ov = 1u;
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
    if (k32_p3_ov) {
        volatile u32 *p3 = (volatile u32 *)(uintptr_t)(c_pre + 0xc10u);
        p3[0] = k32_p3_saved[0];
        p3[1] = k32_p3_saved[1];
        p3[2] = k32_p3_saved[2];
    }
    if (!active_ep) return rc;
    u32 c = load((u32)(uintptr_t)bundle + 12);
    u32 src = k60_selected_src(c);
    if (mode_epoch(s) != epoch || s->diag.q_epoch != epoch || s->source != src ||
        (uintptr_t)channels != c + 0xb34u || !*(const u8 *)channels) {
        return rc;
    }
    preflight_seq_begin(s);
    copy(s->mode_geometry, (const void *)(uintptr_t)(c + 0xae4u), 80);
    copy(s->mode_geometry + 20, channels, 128);
    if (load(src) == K5220_MODE)
        copy((void *)0x011cf838u, channels, 128u);
    s->diag.channel_epoch = epoch;
    __atomic_store_n(&s->active_token, s->format_token, __ATOMIC_RELEASE);
    preflight_seq_end(s);
    return rc;
}

/* ---------------------------------------------------------------------------
 * 3. Request prepare, active SplitEE binding, execute & clear
 * --------------------------------------------------------------------------- */
void *k60_stream_prepare(void *owner, u32 arg) {
    struct hs4k_state *s = state();
    u32 o = (u32)(uintptr_t)owner;
    int index = slot_index(o);
    if (s && index >= 0 && __atomic_load_n(&s->slots[index].ready, __ATOMIC_ACQUIRE)) {
        fail(s, 0x8000880au);
        return (void *)(uintptr_t)(o + 0x460u);
    }
    /* Always execute native 0x4311F1 unconditionally (never skip due to Task 135 concurrency). */
    void *r = ((void *(*)(void *, u32))0x4311f1u)(owner, arg);
    if (!s) return r;
    u32 seq0 = __atomic_load_n(&s->preflight_seq, __ATOMIC_ACQUIRE);
    if (seq0 & 1u) return r;
    u32 epoch = mode_epoch(s);
    u32 mode = load(o + 0x4b8u);
    if (!k60_s2_live_slot(owner) || !k60_stream_mode(mode) ||
        index < 0 || !(epoch & 1u) ||
        s->diag.q_epoch != epoch || s->diag.channel_epoch != epoch)
        return r;
    struct hs4k_slot *slot = s->slots + index;
    zero(slot, sizeof(*slot));
    u32 policy = load(o + 0x8f4u);
    u32 auxiliary = *(const u8 *)(uintptr_t)(o + 0x1226u);
    u32 want_meta = (mode == K5220_MODE) ? 4u : 3u;
    u32 want_isp  = (mode == K5220_MODE) ? 4u : 2u;
    u32 guard = 0u;
    if (load(o + 0x11a0u) != want_meta) guard |= 2u;
    if (load(o + 0x1204u) != 2u || load(o + 0x1208u) != want_isp) guard |= 4u;
    if (*(const u8 *)(uintptr_t)(o + 0x618u) || *(const u8 *)(uintptr_t)(o + 0x619u)) guard |= 8u;
    if (policy < 1u || policy > 3u) guard |= 16u;
    if (*(const u8 *)(uintptr_t)(o + 0x11f6u)) guard |= 32u;
    if (auxiliary > (mode == K5220_MODE ? 1u : 0u)) guard |= 64u;
    u32 bundle = auxiliary ? 0x11de518u : 0x11de450u;
    if (!load(bundle + 12u)) guard |= 128u;
    u32 c = 0x11cf8b8u + 0xdc8u;
    u32 src = k60_selected_src(c);
    u32 want_wh = k60_profile_plan_wh((const void *)(uintptr_t)src);
    u32 active_tok = __atomic_load_n(&s->active_token, __ATOMIC_ACQUIRE);
    if (!active_tok) active_tok = __atomic_load_n(&s->format_token, __ATOMIC_ACQUIRE);
    if (s->source != src) guard |= 256u;
    if (!equal(s->mode_plan, (const void *)(uintptr_t)src, 104u)) guard |= 512u;
    if (!equal(s->mode_plan + 26, (const void *)(uintptr_t)(o + 0x4bc), 348u)) guard |= 1024u;
    if (!equal(s->mode_plan + 26, (const void *)(uintptr_t)(src + 0xf0), 348u)) guard |= 2048u;
    if (!equal(s->mode_geometry, (const void *)(uintptr_t)(c + 0xae4), 80u)) guard |= 4096u;
    if (!equal(s->mode_geometry + 20, (const void *)(uintptr_t)(c + 0xb34), 128u)) guard |= 8192u;
    if (!k60_family_matches(&s->family, (const u8 *)owner + 0x4bc)) guard |= 16384u;
    if (load(o + 376u) != 729u || load(c + 0xb3cu) != want_wh ||
        load(c + 0xb48u) != 2u ||
        load(0x143c7c0u) != 729u)
        guard |= 32768u;

    __asm__ volatile("dmb sy" ::: "memory");
    if (__atomic_load_n(&s->preflight_seq, __ATOMIC_ACQUIRE) != seq0 || mode_epoch(s) != epoch)
        return r;
    if (guard) {
        fail(s, 0x88040000u | guard);
        return r;
    }
    (void)((u32 (*)(u32, u32, u32))0xa1fae1u)(bundle, 1u, o);
    if (mode == K5220_MODE) {
        /* Route ALL 729 pins (Pin 0 main + Pin 3 3200x1792) to unit 1274 (Group 0x2e, 7.00 MiB)
         * so Group 0x2d (unit 729) holds 0 par_0x39 slabs and Group 0x2e gets 2 slabs = 28 slots.
         * cp_CopyRcQAndChannelsToPrepared only rewrites units {661,1087,729}, so 1274 persists. */
        for (u32 k = 0; k < 4u; ++k) {
            u32 p = o + 112u * k;
            if (load(p + 376u) == 729u && load(p + 368u) <= 2u)
                *(u32 *)(uintptr_t)(p + 376u) = 1274u;
        }
    }
    slot->format_token = active_tok;
    slot->first = epoch;
    __atomic_store_n(&slot->ready, 1u, __ATOMIC_RELEASE);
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

static __attribute__((noinline)) const struct k60_split5002_family *family(const u8 *r) {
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
        if (load(o + 4)) {
            fail(s, 0x80009201u);
            return 0x80009201u;
        }
        /* Lock-free clear: NEVER contend on Task 135 preflight state (0xA1CF2A ignores
         * return value and immediately returns pool slot; skipping 0x431159 leaks DMM
         * descriptors and permanently poisons slots[i].ready). */
        __atomic_store_n(&s->slots[i].ready, 0u, __ATOMIC_RELEASE);
        u32 r = ((u32 (*)(void *))0x431159u)(owner);
        zero(s->slots + i, sizeof(s->slots[i]));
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
    u32 r = (load(o + 0x4b8u) == K5220_MODE)
                ? ((u32 (*)(void *))0x4331c5u)(w)
                : ((u32 (*)(void *))0x4394a9u)(w);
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

static u32 pfr_fnv_word(u32 h, u32 v) {
    return (h ^ v) * 0x01000193u;
}

/* SplitEE Layer 2 (0x6CDFC0 normal / 0x246C48 rect) inherits m_lastPfrKey (+0x2A4)
 * from 0x6C9382 but never checks it (unlike Single-EE 0x6C9708), because stock
 * SplitEE modes 0x0880/0x0821 share identical 1084x609 PFR geometry. Custom SplitEE
 * formats have distinct PFR dimensions, so reusing stale PFR slots across mode
 * switches causes a 1-frame left-half or full-screen stride-sheared flash. */
void *k60_splitee_pfr_guard(void *parent, u32 cfg_state) {
    void *ret = ((void *(*)(void *, u32))0x6c943bu)(parent, cfg_state);
    u32 p = (u32)(uintptr_t)parent;
    if (!k60_s2_ctrl_ok(p, 0xbf2784u))
        return ret;
    u32 child = load(p + 0x2ccu);
    if (child == p || !k60_s2_ctrl_ok(child, 0xbf2838u))
        return ret;
    u32 cfg0 = p + 0x6a8u, cfg1 = child + 0x6a8u;
    u32 g0 = load(cfg0) ? (cfg0 + 0x894u) : load(cfg0 + 4u);
    u32 g1 = load(cfg1) ? (cfg1 + 0x894u) : load(cfg1 + 4u);
    if (g0 < 0x108000u || (g0 & 3u) || g0 > 0x10000000u ||
        g1 < 0x108000u || (g1 & 3u) || g1 > 0x10000000u)
        return ret;
    struct hs4k_state *s = state();
    u32 sig = pfr_fnv_word(0x811c9dc5u, s ? mode_epoch(s) : 0u);
    for (u32 i = 0u; i < 6u; ++i) {
        sig = pfr_fnv_word(sig, load(g0 + 424u + 4u * i));
        sig = pfr_fnv_word(sig, load(g1 + 424u + 4u * i));
    }
    if (sig == 0xffffffffu) sig = 0xfffffffeu;
    if (load(p + 0x2a4u) != sig) {
        *(volatile u32 *)(uintptr_t)(p + 0x2a4u) = sig;
        *(volatile u8  *)(uintptr_t)(p + 0x205u) = 0u;
        *(volatile u8  *)(uintptr_t)(p + 0x29du) = 0u;
        *(volatile u32 *)(uintptr_t)(p + 0x2acu) = 0u;
        *(volatile u32 *)(uintptr_t)(p + 0x2b0u) = 0u;
    }
    return ret;
}

/* Official sub_A24BC2 / sub_A248F6 acquire child GRP03_DST (sync=7, rid 14..17)
 * or MBL (sync=9, rid 20/27/34/41) BEFORE parent DST_MOV_ESRAM (sync=8, rid 57)
 * or MBL_MOV_ESRAM (sync=10, rid 58). On an ISP stream/core_pref change within
 * <5 VSYNCs (e.g. 50p/60p stream 5 core=4 -> 3.2K 100p 0x5220 stream 7 core=6),
 * sync=8/10 sees the stale core_pref on rid 57/58 and calls sub_42DBE4(0x39/0x3A),
 * which frees the just-acquired child DST/MBL resources right out from under the
 * active frame while still returning 1 -> ev=37 sends unwritten YC buffers ->
 * cp_TestPreparedCamResourceGate aborts ISP/L2 -> 1-frame stale-DDR Type A flash.
 * Pre-releasing stale-core rid 57/58 before sync=7/9 preserves exact native safety
 * checks (sub_A1AB20 + sub_A1ABDA) and prevents child self-eviction. */
u32 k60_acquire_esram_guard(u32 stream_id, u32 sync_id, u32 frame, u32 subframe,
                            u32 rel_begin, u32 begin_sub, u32 rel_end, u32 end_sub,
                            u8 *bitmap, u32 *handle_out, const u32 *port_in) {
    if ((stream_id == 1u || stream_id == 5u || stream_id == 7u) &&
        (sync_id == 7u || sync_id == 9u)) {
        u32 rid = (sync_id == 7u) ? 57u : 58u;
        u32 want_core = load(0x00b94a20u + 4u * (stream_id - 1u));
        u32 entry = 0x0143cfecu + (rid << 6);
        u32 cur_core = load(entry + 56u);
        if (*(const volatile u8 *)(uintptr_t)(entry + 5u) != 0u &&
            cur_core != 0xffffffffu && cur_core != want_core) {
            u32 v12 = subframe | (frame << 8);
            u32 v14 = v12 + (rel_begin << 8) + begin_sub - 252u;
            do {
                v14 += 252u;
            } while ((v14 & 0xfcu) > 3u);
            if (((u32 (*)(u32, u32, u32))0xa1ab21u)(rid, v12, v14) != 0u ||
                ((u32 (*)(u32, u32, u32))0xa1abdbu)(rid, frame, subframe) != 0u)
                return 0u;
            ((void (*)(u32, u32))0x42dbe5u)(rid, 0u);
        }
    }
    return ((u32 (*)(u32, u32, u32, u32, u32, u32, u32, u32, u8 *, u32 *, const u32 *))0x3eb7f5u)(
        stream_id, sync_id, frame, subframe, rel_begin, begin_sub,
        rel_end, end_sub, bitmap, handle_out, port_in);
}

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
#ifdef K60_PIN_TRACE
/* Read the allocation sequence before the native call can release the slot.
 * Ignore unbound, stale-generation and unrelated handles. No DMM writes. */
static __attribute__((noinline)) struct pin_trace *pin_slot(u32 handle, u32 unit, u32 *seq) {
    struct hs4k_state *s = state();
    u32 table = load(0x1472abcu), idx = handle & 1023u;
    if (!s || idx >= DMM_VALID_SLOTS || (handle >> 15) != 1u || (table & 3u) ||
        table < 0x108000u || table > 0x0fff0000u) return 0;
    u32 p = table + 64u * idx;
    /* Match the native checks at B00028..B0007E, including the entire
     * generation byte and the reserved handle index. RDV can retain seq. */
    u32 gen = (handle >> 10) & 31u, serial = load(p + 4u);
    if ((unit != 1274u && unit != 729u) || unit != load(p) ||
        (load(p + 8u) >> 24) != gen || (load(p + 12u) & 0xffffu) - 1u > 2u ||
        serial != load(p + 4u)) return 0;
    *seq = (serial << 5) | gen;
    return (struct pin_trace *)(s + 1) + idx;
}

u32 k60_trace_hfr_share(u32 desc, u32 action, u32 subsystem) {
    u32 seq;
    struct pin_trace *t = pin_slot(load(desc), load(desc + 8u), &seq);
    u32 rc = ((u32 (*)(u32,u32,u32))0xa32839u)(desc, action, subsystem);
    if (t) {
        t->share_rc = rc;
        __atomic_store_n(&t->share_seq, seq, __ATOMIC_RELEASE);
    }
    return rc;
}

u32 k60_trace_pin_send(u32 index, u32 desc, u32 flags) {
    u32 seq;
    struct pin_trace *t = index ? 0 : pin_slot(load(0x11de7d4u), load(0x11de7d0u), &seq);
    u32 outer = load(desc), pin = load(0x14270ecu + 0x28u);
    u32 rc = ((u32 (*)(u32,u32,u32))0x3eb4a5u)(index, desc, flags);
    if (t) {
        t->outer = outer;
        t->pin_state = pin;
        t->send_rc = rc;
        __atomic_store_n(&t->send_seq, seq, __ATOMIC_RELEASE);
    }
    return rc;
}
#endif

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

static int k60_pin_published(u32 pin) {
    u32 metadata = 0x11de7d0u + 72u * pin;
    return load(0x1451710u + 4u * pin) == 2u &&
           load(metadata) != 0u &&
           load(metadata + 4u) != 0xffffffffu &&
           *(const volatile u8 *)(uintptr_t)(metadata + 28u) == 1u;
}

u32 k60_metadata_filter(u32 o, u32 caller, u32 kind, const u32 *args) {
    struct hs4k_state *s = state();
    u32 mode = load(o + 0x4b8u);
    u32 want_meta = (mode == K5220_MODE) ? 4u : 3u;
    u32 want_isp  = (mode == K5220_MODE) ? 4u : 2u;
    if ((caller != 0x43a735u && caller != 0x4341adu && caller != 0x44414fu) || !s || kind > 2u ||
        !k60_s2_native_span((void *)(uintptr_t)o, 0x1608) ||
        !k60_stream_mode(mode) || load(o + 0x11a0) != want_meta ||
        load(o + 0x1204) != 2 || load(o + 0x1208) != want_isp ||
        !k60_family_matches(&s->family, (const u8 *)(uintptr_t)(o + 0x4bc)))
        return 0;

    int slot_id = slot_index(o);
    if (slot_id < 0 || !__atomic_load_n(&s->slots[slot_id].ready, __ATOMIC_ACQUIRE))
        return 0;
    if (kind == 2u)
        return 1;
    u32 sp = (u32)(uintptr_t)args + 56u;
    u32 index = args[0];
    u32 config = args[2];
    if (kind == 0u) *(u8 *)(uintptr_t)(sp + 39u) = 0;
    if (config != sp + 40u || (kind == 0u && args[3] != sp + 39u))
        return 1;

    u32 desc = load(config + 20u);
    u32 mapped = index < 4u ? load(o + 0x320u + 4u * index) : 4u;
    if (index >= 4u || mapped >= 4u || desc != o + 0x180u + 112u * mapped ||
        (sp & 7u) || sp < 0x2c00000u || sp > 0x2d00000u - 0x150u)
        return 1;
    if (index == 0u)
        __atomic_fetch_add(&s->diag.main_seen, 1u, __ATOMIC_RELAXED);
    else if (kind != 1u)
        return 1;

    u32 d0 = load(desc), d16 = load(desc + 16u), pwh = load(config + 0x44u);
    u32 bundle_ok = (args[1] == 0x11de450u) ||
                    (mode == K5220_MODE && args[1] == 0x11de518u);
    if (!bundle_ok || d0 == 0xffffffffu ||
        (load(desc + 4u) & 0xffffu) != 1u || (!d16 && !load(desc + 20u)) ||
        (d16 & 7u) || !load(config + 0x84u) || pwh != load(config + 0x4cu))
        return 1;

    u32 unit = load(desc + 8u), cap = load(desc + 24u);
    u32 comp = load(config + 0x54u), bitdepth = load(config + 0x58u);
    if (index == 0u) {
        /* Pin 0: 4K/OG/S35 uses unit 729 (13,271,040 B); 3.2K 100p uses unit 1274 (14 x 7.00 MiB) */
        u32 want_wh = profile_wh(s->slots[slot_id].format_token);
        u32 want_unit = (mode == K5220_MODE) ? 1274u : 729u;
        u32 want_cap  = (mode == K5220_MODE) ? 0x700000u : 13271040u;
        if (mapped == 0u && unit == want_unit && cap == want_cap &&
            pwh == want_wh && comp == 2u && bitdepth == 1u) {
            __atomic_fetch_add(&s->diag.main_eligible, 1u, __ATOMIC_RELAXED);
#ifdef K60_PIN_TRACE
            u32 seq;
            struct pin_trace *t = pin_slot(d0, unit, &seq);
            if (t) {
                t->path = caller | (kind << 24) | ((load(0x1451710u) & 3u) << 25) |
                          ((load(o + 0x8f4u) & 3u) << 27) | ((args[1] == 0x11de518u) << 29);
                __atomic_store_n(&t->filter_seq, seq, __ATOMIC_RELEASE);
            }
#endif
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
#ifdef K60_PIN_TRACE
        u32 seq;
        struct pin_trace *t = pin_slot(reference[0], reference[2], &seq);
#endif
        result = ((u32 (*)(u32, u32, const u32 *, u8 *))0x13ca79u)(0u, context, config, &transferred);
#ifdef K60_PIN_TRACE
        if (transferred && t) __atomic_store_n(&t->transfer_seq, seq, __ATOMIC_RELEASE);
#endif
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

static int k60_ssyc_is_35k_og(u32 h) {
    if (!h || (h & 3u)) return 0;
    if (load(h) != 0x43595353u) return 0; /* "SSYC" */
    u32 count = load(h + 0x0cu);
    if (count < 1u || count > 64u) return 0;
    u32 e = load(h + 0x10u);
    for (u32 i = 0; i < count; ++i) {
        if ((e & 3u) || e < 0x20u || e > 0x10000u - 0x18u) return 0;
        u32 ep = h + e;
        if (load(ep) != 0x59525445u) return 0; /* "ETRY" */
        if (load(ep + 4u) == 0u) {
            /* Sony ETRY layout (cp_Vdf_UpsertEtry 0x5E936E):
             * +0x04 type, +0x08 version (0), +0x0C poff, +0x10 aligned plen (0x60), +0x14 next. */
            u32 poff = load(ep + 0x0cu), plen = load(ep + 0x10u);
            if (plen < 0x48u || poff > 0x10000u || plen > 0x10000u - poff) return 0;
            u32 bw = *(const volatile uint16_t *)(uintptr_t)(h + poff + 0x2eu);
            u32 bh = *(const volatile uint16_t *)(uintptr_t)(h + poff + 0x30u);
            u32 vw = *(const volatile uint16_t *)(uintptr_t)(h + poff + 0x36u);
            u32 vh = *(const volatile uint16_t *)(uintptr_t)(h + poff + 0x38u);
            return k60_is_og_32_wh(bw, bh) || k60_is_og_32_wh(vw, vh);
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
            /* Cold-boot direct Playback of OG: allocate hs4k_state without heavy k58 catalog scan
             * on the VDF task; k60_stream_select lazily attaches k58_catalog on Task 135. */
            s = initialize(0, 0u);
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
    u32 tok = __atomic_load_n(&s->active_token, __ATOMIC_ACQUIRE);
    if (!tok) tok = __atomic_load_n(&s->format_token, __ATOMIC_ACQUIRE);
    return k60_is_og_token(tok) ? (tok & 15u) : 0u;
}

static int k60_is_35k_og_active(void) { return k60_og_active_code() != 0u; }

/* Pure-CP LCD 3:2 / 16:9 auto-aspect hook at 0x631A90 (post BL 0x63214E).
 * Method A refresh: writes 0x150AB78 and sets u8[S+0xF6]=1 so native 0x631ADE->0x1E9AB4
 * bypasses its equal-cache shortcut and dispatches LCD aspect refresh immediately. */
void k60_lcd_aspect_update(u32 h, u32 dev, const u32 *sub_acc) {
    if (dev != 1u) return;
    struct hs4k_state *s = state();
    u32 bb = load(0x00f580f8u) - 1u;
    u8 *state_obj = (sub_acc && !((u32)(uintptr_t)sub_acc & 3u))
                    ? (u8 *)(uintptr_t)sub_acc[2] : 0;
    int already_32_img = state_obj && !((u32)(uintptr_t)state_obj & 3u) &&
                         load((u32)(uintptr_t)state_obj + 0xb0u) == 1u;
    int ssyc_og = k60_ssyc_is_35k_og(h);
    int owned = s && __atomic_load_n(&s->lcd_owned, __ATOMIC_ACQUIRE) == 1u;
    int want_32 = (bb < 2u)
                  ? (!already_32_img && ssyc_og && (k60_is_35k_og_active() || owned))
                  : (bb < 4u && !already_32_img && ssyc_og);

    if (cp_lcd_apply_aspect(&s, want_32, 1) && state_obj)
        state_obj[0xf6u] = 1u;
}

/* 0x449902 (BL cp_AreModePlansEquivalentForReuse): force full mode rebuild when
 * switching between 0x5002 Extended Format profiles (4K Full / 3.5K OG / 3.5K HD). */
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
    u32 bb = load(0x00f580f8u) - 1u;
    if (bb > 3u) return rc;
    int is_lv = (bb < 2u);

    struct hs4k_state *s = state();
    int lv_og = is_lv && k60_is_35k_og_active();
    u8 *state_obj = (u8 *)(uintptr_t)load((u32)(uintptr_t)vdf_ctx + 8u);
    const volatile u32 *so = (const volatile u32 *)(void *)state_obj;
    int valid_so = state_obj && !((u32)(uintptr_t)state_obj & 3u);
    u32 img_asp = valid_so ? so[0xb0u / 4u] : 0u;
    int auto_lay = valid_so && img_asp == 2u &&
                   so[0xc4u / 4u] == 1u && !so[0xd4u / 4u] &&
                   state_obj[0xf5u] == 1u;

    int changed = 0;
    u32 temp_b0 = 0u;
    int is_og_wh = k60_is_og_32_wh(v18[4], v18[5]) || k60_is_og_32_wh(v18[8], v18[9]);
    if (dev == 2u) {
        u32 *r54 = (u32 *)(void *)&v18[54];
        int is_r16 = (r54[0] == (120u << 16) && r54[1] == ((720u << 16) | 1280u));
        int is_r32 = (r54[0] == (53u << 16) && r54[1] == ((854u << 16) | 1280u));
        int want_evf_32 = is_lv && is_og_wh && (lv_og || is_r32);
        if (auto_lay) {
            if (want_evf_32 && is_r16) {
                changed = 1;
                temp_b0 = 1u;
            } else if (!want_evf_32 && is_r32) {
                changed = 1;
            }
        } else if (want_evf_32 && is_r16) {
            /* Exact sub_1E4DA0(0, 1280x960, 0, 1, 3) output: (0, 53, 1280, 854). */
            r54[0] = (53u << 16);
            r54[1] = (854u << 16) | 1280u;
            return rc;
        }
    } else {
        int owned = s && __atomic_load_n(&s->lcd_owned, __ATOMIC_ACQUIRE) == 1u;
        int want_32 = is_lv
                      ? (img_asp != 1u && is_og_wh && (lv_og || owned))
                      : (is_og_wh && img_asp != 1u);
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

static u32 k60_zpd_og_select(u32 tidx, const u32 *t1, const u32 *t3) {
    u32 code = k60_og_active_code(); /* 0, 3, 7, or 8 */
    return (tidx == 1u && code == 3u) ? (u32)(uintptr_t)t1 :
           (tidx == 3u && code >= 7u) ? (u32)(uintptr_t)t3 : 0u;
}

u32 k60_zpd_grid_desc_impl(u32 tidx, u32 entry) {
    return (entry == 1u) ? k60_zpd_og_select(tidx, k60_zpd_t1_e1_og, k60_zpd_t3_e1_og) : 0u;
}

u32 k60_zpd_area_desc_impl(u32 tidx, u32 id48) {
    return (id48 == 0u) ? k60_zpd_og_select(tidx, k60_zpd_t1_a0_og, k60_zpd_t3_a0_og) : 0u;
}

/* 0x44159A / 0x441AFC (StaIDT, R9=o) & 0xA23D3E (sub_A23C66, R5=o):
 * override *(o + 0x458) from 0 (16:9) to 2 (3:2) ONLY for IDT / SubOut2 AFMAP_FOPD
 * / AF-window consumers, keeping Sdev/PRC (UpdateFdtFlow/EndExp/sub_442D30) on 0
 * (640x360 -> 160x90) so ARFOCUS sub_38A27C's hardcoded 160x90 check passes. */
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
                          (mode_key == 0x5220u) ? 12u :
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
static __attribute__((noinline))
const struct k82x_aux *k58_s35_aux(struct hs4k_state *s, u32 mode) {
    if (!s || s->k58_error) return 0;
    if (mode == K5220_MODE) return &s->k58_catalog.s35[2];
    if ((mode & ~1u) == K822_MODE) return &s->k58_catalog.s35[mode & 1u];
    return 0;
}

const void *k822_ipl0_2_ptr(u32 mode) {
    const struct k82x_aux *a = k58_s35_aux(state(), mode);
    return a ? (const void *)a->ipl0_2
             : (const void *)(uintptr_t)((mode & ~1u) == K822_MODE ? 0xbf50b4u : 0xc023a4u);
}

const void *k58_zaf_sgc_table_ptr(u32 mode) {
    struct hs4k_state *s = state();
    if (s && !s->k58_error) {
        if (mode == K822_MODE && (s->k58_catalog.ntsc_mask & 2u))
            return s->k58_catalog.zaf_sgc_0822_ntsc;
    }
    const struct k82x_aux *a = k58_s35_aux(s, mode);
    if (a) return a->zaf_sgc;
    if (!s || s->k58_error ||
        !__atomic_load_n(&s->k58_catalog.zaf_sgc_valid, __ATOMIC_ACQUIRE))
        return 0;
    return s->k58_catalog.zaf_sgc_table;
}
