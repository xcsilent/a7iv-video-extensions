/* Shared freestanding memory & MMIO primitives for CP firmware modules.
 * Out-of-line helpers live once in cp_pipeline.c to minimize .stream footprint. */
#ifndef A7M4_CP_MEM_UTILS_H
#define A7M4_CP_MEM_UTILS_H

#include <stdint.h>

static inline uint32_t cp_load32(uint32_t addr) {
    return *(const volatile uint32_t *)(uintptr_t)addr;
}

static inline uint32_t cp_word(const void *ptr) {
    return cp_load32((uint32_t)(uintptr_t)ptr);
}

void cp_copy(void *dst, const void *src, uint32_t n);
void cp_zero(void *dst, uint32_t n);
int  cp_equal(const void *a, const void *b, uint32_t n);

#endif /* A7M4_CP_MEM_UTILS_H */
