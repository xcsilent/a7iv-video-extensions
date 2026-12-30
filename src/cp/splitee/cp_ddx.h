/*
 * 0x5002 SplitEE static defect-pixel (DDX) mapping for ILCE-7M4 6.02 CP.
 *
 * Projects native idx0 factory (0x12762A4) & user (0x1278394) full-sensor
 * 7032x4688 defect tables into 2x2 phase-preserving SplitEE left/right tables
 * (2024x2344 @ x=0, 2148x2344 @ x=1368), cleans L1+L2 cache via 0x56DED8, and
 * supplies private descriptors at 0x7D9EA6 (BL sub_7D9472) while invalidating
 * on any native calibration reload / Pixel Mapping update (0x7DDA94, 0x7DA8B2).
 */
#ifndef HS4K_DDX_H
#define HS4K_DDX_H

#include <stddef.h>
#include <stdint.h>

#define K60_DDX_MAGIC        0x44525831u /* "DRX1" */
#define K60_DDX_FACTORY_OBJ  0x012762A4u
#define K60_DDX_USER_OBJ     0x01278394u

#define K60_DDX_STATE_UNINIT   0u
#define K60_DDX_STATE_BUILDING 1u
#define K60_DDX_STATE_READY    2u
#define K60_DDX_STATE_DISABLED 3u

struct k60_ddx_table {
    uint32_t ptr;
    uint32_t logical;
    uint32_t dma;
};

struct k60_ddx_desc {
    uint32_t key;
    uint32_t ptr[2];
    uint32_t len[2];
    uint16_t attr, x, y, w, h, rm;
};

struct k60_ddx_window {
    uint16_t h, w;
    int32_t y, x;
};

struct k60_ddx_context {
    uint32_t ready;
    uint32_t magic;
    struct k60_ddx_table table[2][2]; /* [side-1][0=factory, 1=user] */
};

struct k60_ddx_runtime {
    uint32_t build_state;  /* 0=uninit, 1=building, 2=ready, 3=disabled */
    uint32_t inval_epoch;  /* incremented on any 0x7DDA94 / 0x7DA8B2 invalidation */
    uint32_t select_hits;  /* number of 0x5002 SplitEE descriptor substitutions */
    uint32_t last_err;     /* 0=ok, nonzero=build/guard failure code */
    uint32_t raw_alloc;    /* permanent DMA-reachable allocation base (never freed once ready) */
    uint32_t dma_bytes;    /* total 16B-aligned DMA bytes across all 4 tables */
    uint32_t src_flen;     /* idx0 factory logical length snapshotted at build */
    uint32_t src_ulen;     /* idx0 user logical length snapshotted at build */
    struct k60_ddx_context ctx;
};

_Static_assert(sizeof(struct k60_ddx_desc) == 32u, "native DDX descriptor ABI");
_Static_assert(offsetof(struct k60_ddx_desc, x) == 22u, "native DDX attribute ABI");
_Static_assert(sizeof(struct k60_ddx_window) == 12u, "native DDX window ABI");
_Static_assert(sizeof(struct k60_ddx_runtime) == 88u, "DDX runtime diagnostics ABI");

struct k58_ddx_side {
    uint32_t build_state;  /* 0=uninit, 1=building, 2=ready, 3=disabled */
    uint32_t raw_alloc;
    uint32_t dma_bytes;
    struct k60_ddx_window win;
    struct k60_ddx_table table[2]; /* [0=factory, 1=user] */
};

struct k58_ddx_runtime {
    uint32_t inval_epoch;
    uint32_t select_hits;
    uint32_t last_err;
    uint32_t retired_alloc; /* Previous window DMA alloc deferred until next 0x7D9473 return */
    struct k58_ddx_side side[8]; /* [0..1]=0x0882, [2..3]=0x0822, [4..5]=0x0823, [6..7]=0x5220 */
};

_Static_assert(sizeof(struct k58_ddx_side) == 48u, "5.8K DDX side ABI");
_Static_assert(sizeof(struct k58_ddx_runtime) == 400u, "SplitEE DDX runtime ABI");

struct k58_ddx_runtime *k58_ddx_runtime_ptr(void);

/* Provided by hs4k_pipeline.c (returns &state()->ddx or NULL if unbound). */
struct k60_ddx_runtime *k60_ddx_runtime_ptr(void);

int k60_ddx_project(const uint32_t *src, uint32_t bytes, uint32_t side,
                    uint32_t *scratch, uint32_t scratch_words,
                    uint32_t *dst, uint32_t capacity, struct k60_ddx_table *meta);
int k60_ddx_select(struct k60_ddx_desc *d, const uint8_t *info,
                   const struct k60_ddx_window *w, const struct k60_ddx_context *ctx);
uint32_t k60_ddx_load_hook(uint32_t cache, uint32_t hw, struct k60_ddx_desc *d,
                           struct k60_ddx_window *w, const uint8_t *info);
void k60_ddx_invalidate_obj(uint32_t obj);

#endif
