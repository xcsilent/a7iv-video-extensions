/*
 * 0x5002 SplitEE static defect-pixel (DDX) projector & CP runtime hooks.
 *
 * Pure freestanding Thumb-2 C: zero .bss, zero .data, O(1) stack heapsort.
 */
#include "cp_ddx.h"

typedef uint32_t u32;
typedef uint16_t u16;
typedef uint8_t  u8;

#define DDX_END             0x3ffeffe0u
#define DDX_MAX_TABLE_BYTES 0x30000u
#define DDX_MAX_POINTS      16384u
#define DDX_DMA_LO          0x01000000u
#define DDX_DMA_HI          0x80000000u

extern void *k60_native_alloc(u32);
extern int   k60_native_free(void *);

static u32 phase(u32 p) { return (p / 4u) * 2u + (p & 1u); }

static void swap_u32(u32 *a, u32 *b) {
    u32 t = *a;
    *a = *b;
    *b = t;
}

static void sift_down(u32 *a, u32 root, u32 n) {
    while (root < n / 2u) {
        u32 child = root * 2u + 1u;
        if (child + 1u < n && a[child] < a[child + 1u]) ++child;
        if (a[root] >= a[child]) break;
        swap_u32(a + root, a + child);
        root = child;
    }
}

static void heapsort_u32(u32 *a, u32 n) {
    for (u32 i = n / 2u; i; i--) sift_down(a, i - 1u, n);
    for (u32 i = n; i > 1u; i--) {
        swap_u32(a, a + i - 1u);
        sift_down(a, 0, i - 1u);
    }
}

static u32 dma_upper_bound(u32 points) {
    u32 logical = ((points + 1u) * 4u + 7u) & ~7u;
    return (logical + 15u) & ~15u;
}

static __attribute__((noinline)) int ddx_finalize_table(const u32 *src_words, u32 *dst,
                                                        u32 n, u32 cap,
                                                        struct k60_ddx_table *meta) {
    u32 logical = ((n + 1u) * 4u + 7u) & ~7u;
    u32 dma = (logical + 15u) & ~15u;
    if (dma > cap || dma > DDX_MAX_TABLE_BYTES) return -4;
    if (src_words) {
        for (u32 i = 0; i < n; i++) dst[i] = src_words[i];
    }
    for (u32 i = n; i < dma / 4u; i++) dst[i] = DDX_END;
    meta->ptr = (u32)(uintptr_t)dst;
    meta->logical = logical;
    meta->dma = dma;
    return 0;
}

static __attribute__((noinline)) int ddx_req_header_ok(const struct k60_ddx_desc *d,
                                                       const u8 *info) {
    u32 side = info[4];
    return !info[2] && !info[3] && (side == 1u || side == 2u) &&
           ((d->key >> 8) & 0xfffu) == 300u && (d->key >> 20) == 300u &&
           !d->len[0] && !d->len[1];
}

/* Unified DDX stream scanner (both 5002 2:1 subsampled and 0x0882/0x0822 1:1 crop):
 *   - w == NULL: 5002 mode. scratch == NULL counts L/R into *cnt_l / *cnt_r;
 *                scratch != NULL projects `side` (1=L, 2=R) into `scratch`.
 *   - w != NULL: 1:1 mode. dst == NULL counts matching words into *cnt_l;
 *                dst != NULL emits aligned DMA table into `dst` & fills `meta`. */
static __attribute__((noinline)) int ddx_scan_table(const u32 *src, u32 bytes, u32 side,
                                                    const struct k60_ddx_window *w,
                                                    u32 *buf, u32 cap,
                                                    struct k60_ddx_table *meta,
                                                    u32 *cnt_l, u32 *cnt_r) {
    if ((bytes & 7u) || bytes > DDX_MAX_TABLE_BYTES ||
        (bytes && (!src || ((uintptr_t)src & 3u))))
        return -1;
    if (w && buf && (((uintptr_t)buf & 15u) || !meta)) return -1;
    u32 cl = 0, cr = 0, previous = 0, have = 0, ended = (bytes == 0u);
    u32 x0 = w ? (u32)w->x : ((side == 1u) ? 0u : 1368u);
    u32 width = w ? w->w : ((side == 1u) ? 2024u : 2148u);
    u32 y0 = w ? (u32)w->y : 0u;
    u32 y1 = w ? (y0 + w->h) : 4688u;
    u32 bx0 = x0 >> 2, bx_end = (x0 + width + 3u) >> 2;
    u32 tail_mask = ((x0 + width) & 3u) ? ((1u << ((x0 + width) & 3u)) - 1u) : 15u;
    for (u32 i = 0; i < bytes / 4u; i++) {
        u32 v = src[i], block = v & 0xfffffff0u;
        if (v == DDX_END) { ended = 1u; continue; }
        if (ended || !(v & 15u) || (v & 0xc0000000u) || (have && block <= previous))
            return -2;
        previous = block;
        have = 1u;
        u32 y = (v >> 16) & 0x3fffu, bx = (v >> 4) & 0xfffu;
        if (y >= 4688u || bx * 4u >= 7032u) return -2;
        if (w) {
            if (y < y0 || y >= y1 || bx < bx0 || bx >= bx_end) continue;
            u32 mask = v & 15u;
            if (bx + 1u == bx_end) mask &= tail_mask;
            if (!mask) continue;
            if (cl >= DDX_MAX_POINTS) return -3;
            if (buf) {
                if ((cl + 1u) * 4u > cap) return -4;
                buf[cl] = ((y - y0) << 16) | ((bx - bx0) << 4) | mask;
            }
            cl++;
        } else {
            u32 py = buf ? phase(y) : 0u;
            for (u32 b = 0; b < 4u; b++) {
                if (!(v & (1u << b))) continue;
                u32 x = phase(bx * 4u + b);
                if (!buf) {
                    if (x < 2024u && ++cl > DDX_MAX_POINTS) return -3;
                    if (x >= 1368u && x < 1368u + 2148u && ++cr > DDX_MAX_POINTS) return -3;
                } else if (x >= x0 && x < x0 + width) {
                    u32 lx = x - x0;
                    if (cl >= cap) return -3;
                    buf[cl++] = (py << 16) | ((lx >> 2) << 4) | (1u << (lx & 3u));
                }
            }
        }
    }
    if (!ended) return -2;
    if (cnt_l) *cnt_l = cl;
    if (cnt_r) *cnt_r = cr;
    if (w && buf)
        return ddx_finalize_table(0, buf, cl, cap, meta);
    return 0;
}

static int ddx_count_sides(const u32 *src, u32 bytes, u32 *cnt_l, u32 *cnt_r) {
    *cnt_l = *cnt_r = 0;
    return ddx_scan_table(src, bytes, 0u, 0, 0, 0u, 0, cnt_l, cnt_r);
}

__attribute__((noinline, used))
int k60_ddx_project(const u32 *src, u32 bytes, u32 side, u32 *scratch,
                    u32 scratch_words, u32 *dst, u32 capacity,
                    struct k60_ddx_table *meta) {
    meta->ptr = meta->logical = meta->dma = 0;
    if ((side != 1u && side != 2u) || !scratch || !dst ||
        ((uintptr_t)scratch & 3u) || ((uintptr_t)dst & 15u))
        return -1;
    u32 count = 0;
    int rc = ddx_scan_table(src, bytes, side, 0, scratch, scratch_words, 0, &count, 0);
    if (rc != 0) return rc;
    heapsort_u32(scratch, count);
    u32 n = 0;
    for (u32 i = 0; i < count; i++) {
        if (n && (scratch[n - 1u] & ~15u) == (scratch[i] & ~15u))
            scratch[n - 1u] |= scratch[i] & 15u;
        else
            scratch[n++] = scratch[i];
    }
    return ddx_finalize_table(scratch, dst, n, capacity, meta);
}

static int request_matches_5002_splitee(const struct k60_ddx_desc *d,
                                        const u8 *info,
                                        const struct k60_ddx_window *w) {
    if (info[0] != 2u || info[1] != 0x50u || !ddx_req_header_ok(d, info)) return 0;
    u32 side = info[4];
    u32 x = (side == 1u) ? 0u : 1368u;
    u32 width = (side == 1u) ? 2024u : 2148u;
    return w->x == (int32_t)x && !w->y && w->w == width && w->h == 2344u;
}

static __attribute__((noinline)) void ddx_fill_desc(struct k60_ddx_desc *d, u32 idx,
                                                    const struct k60_ddx_table t[2],
                                                    u16 attr, u16 x, u16 y, u16 w, u16 h, u8 rm) {
    d->key = (idx << 20) | (idx << 8) | (d->key & 255u);
    d->ptr[0] = t[0].ptr;
    d->len[0] = t[0].logical;
    d->ptr[1] = t[1].ptr;
    d->len[1] = t[1].logical;
    d->attr = attr;
    d->x = x;
    d->y = y;
    d->w = w;
    d->h = h;
    d->rm = rm;
}

__attribute__((noinline, used))
int k60_ddx_select(struct k60_ddx_desc *d, const u8 *info,
                   const struct k60_ddx_window *w,
                   const struct k60_ddx_context *ctx) {
    if (!ctx || ctx->ready != 1u || ctx->magic != K60_DDX_MAGIC) return 0;
    if (!request_matches_5002_splitee(d, info, w)) return 0;
    u32 side = info[4];
    u32 x = (side == 1u) ? 0u : 1368u;
    u32 width = (side == 1u) ? 2024u : 2148u;
    const struct k60_ddx_table *t = ctx->table[side - 1u];
    u32 sum = 0;
    for (u32 i = 0; i < 2u; i++) {
        if (!t[i].ptr || (t[i].ptr & 15u) || !t[i].logical || (t[i].logical & 7u) ||
            t[i].logical > DDX_MAX_TABLE_BYTES ||
            t[i].dma != ((t[i].logical + 15u) & ~15u) ||
            t[i].ptr < DDX_DMA_LO || t[i].ptr > DDX_DMA_HI - t[i].dma)
            return 0;
        sum += t[i].dma;
    }
    if (sum > DDX_MAX_TABLE_BYTES) return 0;
    /* Reserved private key indices 25/26 (native numIndex <= 25 -> 0..24).
     * Low byte preserves native generation counter MEMORY[0x1494372]. */
    ddx_fill_desc(d, 24u + side, t, 0x10u, (u16)x, 0u, (u16)width, 2344u, 54u);
    return 1;
}

static __attribute__((noinline)) int object_ready(u32 a) {
    const volatile u32 *o = (const volatile u32 *)(uintptr_t)a;
    return o[0x20e8u / 4u] == 0u &&
           o[4] > 0u && o[4] <= 25u &&
           o[5] > 0u && o[5] <= 300u;
}

static int span_in_dma(u32 addr, u32 len) {
    return len <= 2u * DDX_MAX_TABLE_BYTES &&
           addr >= DDX_DMA_LO && addr <= DDX_DMA_HI - len;
}

static int spans_separate(u32 a, u32 na, u32 b, u32 nb) {
    return !na || !nb || a + na <= b || b + nb <= a;
}

/* Read native idx0 (ptr, logical_len) from factory/user DDX object. */
static __attribute__((noinline)) int read_idx0(u32 obj_addr, int allow_empty, u32 *out_ptr, u32 *out_len) {
    const volatile u32 *o = (const volatile u32 *)(uintptr_t)obj_addr;
    u32 ptr = o[2];              /* +0x008: base (idx0 uses base directly per 0x7DD994) */
    u32 off = o[2424u / 4u];     /* +0x978: dir[0].offset (must be 0 for idx0) */
    u32 len = o[2428u / 4u];     /* +0x97C: dir[0].length */
    if (off != 0u || (len & 7u) || len > DDX_MAX_TABLE_BYTES) return 0;
    if (len == 0u) {
        if (!allow_empty) return 0;
        *out_ptr = 0u;
        *out_len = 0u;
        return 1;
    }
    if ((ptr & 3u) || !span_in_dma(ptr, len)) return 0;
    *out_ptr = ptr;
    *out_len = len;
    return 1;
}

static __attribute__((noinline)) int ddx_objects_ready(void) {
    return object_ready(K60_DDX_FACTORY_OBJ) && object_ready(K60_DDX_USER_OBJ);
}

/* Read native idx0 (ptr, logical_len) from both factory & user DDX objects. */
static __attribute__((noinline)) int read_ddx_sources(u32 ptr[2], u32 len[2]) {
    if (!ddx_objects_ready())
        return 1;
    if (!read_idx0(K60_DDX_FACTORY_OBJ, 0, &ptr[0], &len[0]) ||
        !read_idx0(K60_DDX_USER_OBJ, 1, &ptr[1], &len[1]))
        return 2;
    return 0;
}

/* Shared aligned DMA allocation + source-overlap validation for 5002 & 58K DDX builders. */
static __attribute__((noinline)) u32 ddx_alloc_dma_buf(u32 total_cap, const u32 ptr[2],
                                                       const u32 len[2], void **raw_out,
                                                       u32 *aligned_out) {
    void *mem = k60_native_alloc(total_cap + 16u);
    if (!mem) return 5u;
    u32 base = ((u32)(uintptr_t)mem + 15u) & ~15u;
    if (!span_in_dma(base, total_cap) ||
        !spans_separate(base, total_cap, ptr[0], len[0]) ||
        !spans_separate(base, total_cap, ptr[1], len[1])) {
        k60_native_free(mem);
        return 6u;
    }
    *raw_out = mem;
    *aligned_out = base;
    return 0u;
}

/* Shared post-build source stability verification & L1+L2 D-cache clean (0x56DED8 ARM). */
static __attribute__((noinline)) int ddx_verify_and_flush(const u32 *inval_epoch_ptr,
                                                          u32 epoch0, const u32 ptr[2],
                                                          const u32 len[2], u32 out_base,
                                                          u32 total_dma) {
    u32 ptr2[2] = { 0, 0 }, len2[2] = { 0, 0 };
    if (__atomic_load_n(inval_epoch_ptr, __ATOMIC_ACQUIRE) != epoch0 ||
        read_ddx_sources(ptr2, len2) != 0 ||
        ptr2[0] != ptr[0] || len2[0] != len[0] || ptr2[1] != ptr[1] || len2[1] != len[1])
        return 0;
    ((void (*)(u32, u32))0x56ded8u)(out_base, total_dma);
    return 1;
}

/* Shared CAS(BUILDING->READY) commit or failure cleanup for both 5002 & 58K/822 DDX. */
static __attribute__((noinline)) void ddx_finish_build(u32 *state_ptr, u32 *raw_alloc,
                                                       u32 *dma_bytes, u32 *last_err,
                                                       void *scratch_mem, void *out_mem,
                                                       u32 total_dma, u32 err, u32 *ready_flag) {
    if (!err) {
        *raw_alloc = (u32)(uintptr_t)out_mem;
        *dma_bytes = total_dma;
        __asm__ volatile("dmb sy" ::: "memory");
        if (ready_flag) {
            *ready_flag = 1u;
            __asm__ volatile("dmb sy" ::: "memory");
        }
        u32 building = K60_DDX_STATE_BUILDING;
        if (__atomic_compare_exchange_n(state_ptr, &building, K60_DDX_STATE_READY, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            return;
        err = 7u;
        *raw_alloc = 0;
        *dma_bytes = 0;
    }
    if (scratch_mem) k60_native_free(scratch_mem);
    if (out_mem) k60_native_free(out_mem);
    if (ready_flag) *ready_flag = 0;
    *last_err = err;
    __atomic_store_n(state_ptr,
                     (err == 1u || err == 7u) ? K60_DDX_STATE_UNINIT : K60_DDX_STATE_DISABLED,
                     __ATOMIC_RELEASE);
}

/* Lazy one-shot cold-boot builder: projects factory/user idx0 into permanent
 * DMA-reachable CP heap, cleans L1+L2 D-cache via 0x56DED8, then publishes READY. */
static __attribute__((noinline)) void ddx_build_once(struct k60_ddx_runtime *rt) {
    u32 expected = K60_DDX_STATE_UNINIT;
    if (!__atomic_compare_exchange_n(&rt->build_state, &expected,
                                     K60_DDX_STATE_BUILDING, 0,
                                     __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return;

    u32 epoch0 = __atomic_load_n(&rt->inval_epoch, __ATOMIC_ACQUIRE);
    u32 err = 0, total_dma = 0;
    void *scratch_mem = 0;
    void *out_mem = 0;

    u32 ptr[2] = { 0, 0 }, len[2] = { 0, 0 };
    err = (u32)read_ddx_sources(ptr, len);
    if (err) goto done;
    u32 fptr = ptr[0], flen = len[0], uptr = ptr[1], ulen = len[1];

    u32 cnt[4] = { 0, 0, 0, 0 }, cap[2][2], max_pts = 0, total_cap = 0;
    if (ddx_count_sides((const u32 *)(uintptr_t)fptr, flen, &cnt[0], &cnt[2]) != 0 ||
        ddx_count_sides((const u32 *)(uintptr_t)uptr, ulen, &cnt[1], &cnt[3]) != 0) {
        err = 3u;
        goto done;
    }
    for (u32 i = 0; i < 4u; i++) {
        u32 c = dma_upper_bound(cnt[i]);
        cap[i >> 1][i & 1u] = c;
        total_cap += c;
        if (cnt[i] > max_pts) max_pts = cnt[i];
    }
    if (cap[0][0] + cap[0][1] > DDX_MAX_TABLE_BYTES ||
        cap[1][0] + cap[1][1] > DDX_MAX_TABLE_BYTES) {
        err = 4u;
        goto done;
    }
    u32 scratch_words = max_pts ? max_pts : 1u;

    scratch_mem = k60_native_alloc(scratch_words * 4u);
    if (!scratch_mem) { err = 5u; goto done; }
    u32 out_base = 0u;
    err = ddx_alloc_dma_buf(total_cap, ptr, len, &out_mem, &out_base);
    if (err) goto done;

    u32 cur = out_base;
    struct k60_ddx_table tmp[2][2];
    for (u32 s = 0; s < 2u; s++) {
        for (u32 k = 0; k < 2u; k++) {
            int rc = k60_ddx_project((const u32 *)(uintptr_t)ptr[k], len[k],
                                     s + 1u, (u32 *)scratch_mem, scratch_words,
                                     (u32 *)(uintptr_t)cur, cap[s][k], &tmp[s][k]);
            if (rc != 0) { err = 0x10u | (u32)(-rc); goto done; }
            cur += tmp[s][k].dma;
        }
    }
    total_dma = cur - out_base;
    k60_native_free(scratch_mem);
    scratch_mem = 0;

    if (!ddx_verify_and_flush(&rt->inval_epoch, epoch0, ptr, len, out_base, total_dma)) {
        err = 7u;
        goto done;
    }

    rt->src_flen = flen;
    rt->src_ulen = ulen;
    rt->last_err = 0;
    for (u32 s = 0; s < 2u; s++)
        for (u32 k = 0; k < 2u; k++)
            rt->ctx.table[s][k] = tmp[s][k];
    rt->ctx.magic = K60_DDX_MAGIC;
done:
    ddx_finish_build(&rt->build_state, &rt->raw_alloc, &rt->dma_bytes, &rt->last_err,
                     scratch_mem, out_mem, total_dma, err, &rt->ctx.ready);
}

/* 0x0882, 0x0822 & 0x0823 1:1 SplitEE DDX: exact window-local crop from native idx0 (7032x4688).
 * Matches Sony factory compiler output for 0x0880 (idx11/12) and 0x0821 (idx22/23)
 * byte-for-byte; private key indices 27/28 (0x0882), 29/30 (0x0822), 31/32 (0x0823), attr=0, rm=1. */
static int request_matches_0882_splitee(const struct k60_ddx_desc *d,
                                        const u8 *info,
                                        const struct k60_ddx_window *w) {
    if (!ddx_req_header_ok(d, info) || info[1] != 0x08u) return -1;
    u32 m = info[0];
    u32 slot_base = (m == 0x82u) ? 0u : (m == 0x22u) ? 2u : (m == 0x23u) ? 4u : 8u;
    if (slot_base > 4u || w->x < 0 || w->y < 0 || !w->w || !w->h || (w->x & 3) ||
        (u32)w->x + w->w > 7032u || (u32)w->y + w->h > 4688u)
        return -1;
    return (int)(slot_base + (info[4] - 1u));
}

static __attribute__((noinline)) void k58_ddx_build_side_once(struct k58_ddx_runtime *rt,
                                                  u32 side_idx,
                                                  const struct k60_ddx_window *w) {
    struct k58_ddx_side *s = &rt->side[side_idx];
    u32 expected = K60_DDX_STATE_UNINIT;
    if (!__atomic_compare_exchange_n(&s->build_state, &expected,
                                     K60_DDX_STATE_BUILDING, 0,
                                     __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return;

    u32 epoch0 = __atomic_load_n(&rt->inval_epoch, __ATOMIC_ACQUIRE);
    u32 err = 0, total_dma = 0;
    void *out_mem = 0;
    u32 ptr[2] = { 0, 0 }, len[2] = { 0, 0 }, cap[2] = { 0, 0 };
    err = (u32)read_ddx_sources(ptr, len);
    if (err) goto done;
    for (u32 k = 0; k < 2u; k++) {
        u32 n = 0;
        if (ddx_scan_table((const u32 *)(uintptr_t)ptr[k], len[k], 0u, w, 0, 0, 0, &n, 0) != 0) {
            err = 3u;
            goto done;
        }
        cap[k] = dma_upper_bound(n);
    }
    u32 total_cap = cap[0] + cap[1];
    if (total_cap > DDX_MAX_TABLE_BYTES) { err = 4u; goto done; }
    u32 out_base = 0u;
    err = ddx_alloc_dma_buf(total_cap, ptr, len, &out_mem, &out_base);
    if (err) goto done;
    struct k60_ddx_table tmp[2];
    u32 dst_cur = out_base;
    for (u32 k = 0; k < 2u; k++) {
        int rc = ddx_scan_table((const u32 *)(uintptr_t)ptr[k], len[k], 0u, w,
                                (u32 *)(uintptr_t)dst_cur, cap[k], &tmp[k], 0, 0);
        if (rc != 0) { err = 0x10u | (u32)(-rc); goto done; }
        dst_cur += tmp[k].dma;
    }
    total_dma = tmp[0].dma + tmp[1].dma;
    if (!ddx_verify_and_flush(&rt->inval_epoch, epoch0, ptr, len, out_base, total_dma)) {
        err = 7u;
        goto done;
    }
    s->win = *w;
    s->table[0] = tmp[0];
    s->table[1] = tmp[1];
done:
    ddx_finish_build(&s->build_state, &s->raw_alloc, &s->dma_bytes, &rt->last_err,
                     0, out_mem, total_dma, err, 0);
}

static __attribute__((noinline)) void k58_ddx_try_select(struct k60_ddx_desc *d, const u8 *info,
                                             const struct k60_ddx_window *w) {
    int slot = request_matches_0882_splitee(d, info, w);
    if (slot < 0)
        return;
    struct k58_ddx_runtime *rt = k58_ddx_runtime_ptr();
    if (!rt) return;
    u32 slot_idx = (u32)slot;
    struct k58_ddx_side *s = &rt->side[slot_idx];
    u32 st = __atomic_load_n(&s->build_state, __ATOMIC_ACQUIRE);
    if (st == K60_DDX_STATE_UNINIT) {
        k58_ddx_build_side_once(rt, slot_idx, w);
        st = __atomic_load_n(&s->build_state, __ATOMIC_ACQUIRE);
    }
    if (st != K60_DDX_STATE_READY) return;
    if (s->win.x != w->x || s->win.y != w->y || s->win.w != w->w || s->win.h != w->h)
        return;
    /* private key indices 27/28 (0x0882), 29/30 (0x0822), 31/32 (0x0823) */
    ddx_fill_desc(d, 27u + slot_idx, s->table, 0u, (u16)w->x, (u16)w->y, w->w, w->h, 1u);
    __atomic_fetch_add(&rt->select_hits, 1u, __ATOMIC_RELAXED);
}

u32 k60_ddx_load_hook(u32 cache, u32 hw, struct k60_ddx_desc *d,
                      struct k60_ddx_window *w, const u8 *info) {
    if (d && w && info && ddx_objects_ready()) {
        if (request_matches_5002_splitee(d, info, w)) {
            struct k60_ddx_runtime *rt = k60_ddx_runtime_ptr();
            if (rt) {
                u32 st = __atomic_load_n(&rt->build_state, __ATOMIC_ACQUIRE);
                if (st == K60_DDX_STATE_UNINIT) {
                    ddx_build_once(rt);
                    st = __atomic_load_n(&rt->build_state, __ATOMIC_ACQUIRE);
                }
                if (st == K60_DDX_STATE_READY &&
                    k60_ddx_select(d, info, w, &rt->ctx))
                    __atomic_fetch_add(&rt->select_hits, 1u, __ATOMIC_RELAXED);
            }
        } else {
            k58_ddx_try_select(d, info, w);
        }
    }
    return ((u32 (*)(u32, u32, struct k60_ddx_desc *, struct k60_ddx_window *))0x7d9473u)(
        cache, hw, d, w);
}

static __attribute__((noinline)) void ddx_lockout_if_active(u32 *sp) {
    u32 st = __atomic_load_n(sp, __ATOMIC_ACQUIRE);
    if (st == K60_DDX_STATE_READY || st == K60_DDX_STATE_BUILDING)
        __atomic_store_n(sp, K60_DDX_STATE_DISABLED, __ATOMIC_RELEASE);
}

void k60_ddx_invalidate_obj(u32 obj) {
    if (obj != K60_DDX_FACTORY_OBJ && obj != K60_DDX_USER_OBJ) return;
    struct k60_ddx_runtime *rt = k60_ddx_runtime_ptr();
    if (!rt) return;
    __atomic_fetch_add(&rt->inval_epoch, 1u, __ATOMIC_SEQ_CST);
    rt->ctx.ready = 0u;
    /* Lock out until cold reset if tables are already BUILDING or READY;
     * pre-build boot loads leave build_state==UNINIT so first 5002 still builds.
     * Never free rt->raw_alloc here to avoid racing in-flight DMA. */
    ddx_lockout_if_active(&rt->build_state);
    struct k58_ddx_runtime *rt58 = k58_ddx_runtime_ptr();
    if (rt58) {
        __atomic_fetch_add(&rt58->inval_epoch, 1u, __ATOMIC_SEQ_CST);
        for (u32 i = 0; i < 6u; i++)
            ddx_lockout_if_active(&rt58->side[i].build_state);
    }
    __asm__ volatile("dmb sy" ::: "memory");
}
