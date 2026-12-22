#ifndef HS4K_SPLITEE_H
#define HS4K_SPLITEE_H
#include <stdint.h>

static inline int k60_stream_mode(uint32_t mode) {
    return mode == 0x5002u || mode == 0x882u || (mode & ~1u) == 0x822u;
}

#define K60_SPLIT_CONFIG_SIZE   0xbb8u
#define K60_SPLIT_INLINE_SIZE   0xaf8u
#define K60_SPLIT_REQUEST_SIZE  348u
#define K60_SPLIT_PAIR_READY    0x53355031u
#define K60_FAMILY_READY        0x46355031u
#define K60_SPLIT_INVALID       0x80000001u
#define K60_SPLIT_SIGNAL_SIZE   92u  /* 80 + 12 (extended signal for 6F3D06) */

struct k60_split5002_inputs {
    uint8_t  source80[80];
    uint8_t  signal80[K60_SPLIT_SIGNAL_SIZE];
    uint8_t  control36[36];
    uint8_t  parameters12[12];
    uint8_t  coefficients20[20];
    uint16_t target[2];
    uint8_t  request[K60_SPLIT_REQUEST_SIZE];
};

struct k60_split5002_pair {
    uint32_t ready;
    uint8_t  request[K60_SPLIT_REQUEST_SIZE];
    uint8_t  config[2][K60_SPLIT_CONFIG_SIZE];
};

struct k60_split5002_scope {
    void *controller[2];
    uint8_t *configuration[2];
    const struct k60_split5002_pair *pair;
};

struct k60_split5002_family {
    uint32_t publication, aspect[2];
    struct k60_split5002_inputs input;
    struct k60_split5002_pair pair;
};

/* Memory range guards (CP native BSS vs private SOLID_HEAP state). */
int k60_s2_native_span(const void *p, uint32_t n);
int k60_s2_live_slot(const void *p);

uint32_t k60_profile_plan_wh(const void *plan);

int k60_s2_private_span(const void *p, uint32_t n);

/* SplitEE 5002 pair builder, binder, family recipe, and UHD RC geometry. */
uint32_t k60_split5002_build(struct k60_split5002_pair *p,
                             const struct k60_split5002_inputs *in);
uint32_t k60_split5002_bind(struct k60_split5002_scope *s,
                            const struct k60_split5002_pair *p,
                            void *parent, const uint8_t *request);
uint32_t k60_family_build(struct k60_split5002_family *f, const uint8_t *r);
int      k60_family_matches(const struct k60_split5002_family *f, const uint8_t *r);
void     k60_family_geometry(const struct k60_split5002_family *f, uint32_t offset,
                             uint16_t *out, uint16_t *left, uint16_t *right);
int      k60_split5002_same_recipe(const uint8_t *a, const uint8_t *b);
uint32_t k60_split5002_prepare_rc_reuse(const struct k60_split5002_pair *p,
                                        const uint8_t *current_request348,
                                        const uint8_t *selected_source832,
                                        const void *native_bundle,
                                        uint8_t *output_q80);

#endif
