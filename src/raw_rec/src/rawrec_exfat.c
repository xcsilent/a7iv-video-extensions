#ifndef A7M4_RAW_REC_EXFAT_H
#define A7M4_RAW_REC_EXFAT_H

/*
 * Minimal, Spec-Compliant Userland exFAT O_DIRECT Sequential Writer
 * (Microsoft exFAT Specification 1.00).
 *
 * Designed for Sony ILCE-7M4 AP Linux (4.9.337-scel, 299 MiB RAM, no kernel exfat):
 *   - Opens the raw exFAT partition (/dev/sdXN or disk image) with O_RDWR | O_DIRECT
 *     so 4 MiB recording writes bypass Linux Page Cache completely (zero OOM risk,
 *     zero FUSE double-copy overhead, full 10 Gbps USB SuperSpeedPlus throughput).
 *   - Supports:
 *       * Mount & VBR validation (512..4096 B sectors, any power-of-2 cluster size)
 *       * Allocation Bitmap caching in RAM + dirty-page flush on close/remove
 *       * Auto-creating and scanning /A7IV_RAW/ subdirectory for Cxxxx.SRAW numbering
 *       * Zero-copy O_DIRECT streaming writes across contiguous cluster runs
 *       * In-place seek(0) overwrite for SRAW v3 / BWF WAV 4096 B final header patch
 *       * Full FAT chain + Bitmap + checksummed 0x85/0xC0/0xC1 directory entry commit
 *         followed by fdatasync() so unplugging after REC LED off is immediately safe
 *       * Clean file deletion (clearing InUse bit & freeing cluster chain in Bitmap)
 */

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define EXFAT_MAX_OPEN_FILES 4
#define EXFAT_STAGE_BYTES    65536U /* 64 KiB 4K-aligned bounce buffer */
#define EXFAT_MAX_BM_BYTES   (16U * 1024U * 1024U) /* Supports up to 16 TB @ 128 KiB clusters */
#define EXFAT_DIR_NAME       "A7IV_RAW"

typedef struct {
    uint32_t log_start;         /* Logical starting cluster index inside file (ascending) */
    uint32_t phys_first;        /* First physical cluster number (>= 2) */
    uint32_t count;             /* Contiguous cluster count in this extent */
} exfat_extent_t;

typedef struct {
    int             in_use;
    int             read_only;
    char            name[64];   /* Basename inside /A7IV_RAW (ASCII, <= 60 chars) */
    exfat_extent_t *extents;    /* Compact extent run-length table (O(1) RAM even on multi-TB clips) */
    uint32_t        num_extents;
    uint32_t        cap_extents;
    uint32_t        num_clusters;
    uint64_t        cur_pos;    /* Logical write cursor */
    uint64_t        file_size;  /* Exact logical DataLength / ValidDataLength */
    uint32_t        dos_ts;     /* DOS timestamp captured at open */
    /* Sector-aligned tail staging buffer for unaligned/partial-sector writes */
    unsigned char  *stage_buf;  /* 4K-aligned EXFAT_STAGE_BYTES */
    uint64_t        stage_base; /* Logical byte offset of stage_buf[0] (sector-aligned) */
    uint32_t        stage_len;  /* Valid bytes buffered in stage_buf */
} exfat_file_t;

typedef struct {
    int            mounted;
    int            mu_init;
    int            fd;
    int            used_direct;
    volatile int   io_aborted; /* 1 after fatal device write error (-EIO/-ENODEV): skip metadata commits */
    char           dev_path[64];
    pthread_mutex_t mu;

    /* VBR geometry */
    uint32_t sec_shift;
    uint32_t clu_shift;
    uint32_t sec_bytes;
    uint32_t clu_bytes;
    uint32_t fat_offset_sec;
    uint32_t fat_len_sec;
    uint32_t num_fats;
    uint32_t active_fat;
    uint32_t heap_offset_sec;
    uint32_t clu_count;
    uint32_t root_cluster;

    /* Root directory cluster chain (kept for cluster-spanning /A7IV_RAW entry updates) */
    uint32_t *root_clusters;
    uint32_t  root_num_clusters;
    uint32_t  root_cap_clusters;

    /* Allocation Bitmap (loaded in RAM; dirty tracked per 4 KiB page) */
    uint32_t      *bm_clusters;
    uint32_t       bm_num_clusters;
    uint64_t       bm_bytes;
    unsigned char *bm_data;
    unsigned char *bm_dirty_pages; /* 1 byte per 4 KiB page of bm_data */
    uint32_t       bm_num_pages;
    uint32_t       alloc_cursor;   /* Next cluster index (0 .. clu_count-1) to scan */

    /* /A7IV_RAW subdirectory cluster chain */
    uint32_t *dir_clusters;
    uint32_t  dir_num_clusters;
    uint32_t  dir_cap_clusters;
    uint32_t  dir_root_clu_idx;    /* Index in root_clusters[] of A7IV_RAW 0x85 entry */
    uint32_t  dir_root_entry_idx;  /* 32-byte slot index within root_clusters[dir_root_clu_idx] */
    uint8_t   dir_root_sec_count;  /* SecondaryCount of A7IV_RAW entry set (>= 2) */

    /* Reusable 4K-aligned metadata scratch buffer (64 KiB) */
    unsigned char *io_buf;
    uint32_t       io_buf_bytes;

    exfat_file_t   files[EXFAT_MAX_OPEN_FILES];
} exfat_vol_t;

/* ---------- Little-Endian & exFAT Spec Helpers ---------- */
static inline uint16_t ex_le16(const unsigned char *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}
static inline uint32_t ex_le32(const unsigned char *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static inline uint64_t ex_le64(const unsigned char *p) {
    return (uint64_t)ex_le32(p) | ((uint64_t)ex_le32(p + 4) << 32);
}
static inline void ex_put16(unsigned char *p, uint16_t v) {
    p[0] = (unsigned char)(v & 0xFFU);
    p[1] = (unsigned char)((v >> 8) & 0xFFU);
}
static inline void ex_put32(unsigned char *p, uint32_t v) {
    p[0] = (unsigned char)(v & 0xFFU);
    p[1] = (unsigned char)((v >> 8) & 0xFFU);
    p[2] = (unsigned char)((v >> 16) & 0xFFU);
    p[3] = (unsigned char)((v >> 24) & 0xFFU);
}
static inline void ex_put64(unsigned char *p, uint64_t v) {
    ex_put32(p, (uint32_t)(v & 0xFFFFFFFFULL));
    ex_put32(p + 4, (uint32_t)(v >> 32));
}

static void *exfat_alloc_aligned(size_t n) {
    void *p = NULL;
    size_t sz = (n + 4095U) & ~(size_t)4095U;
    if (sz == 0U) sz = 4096U;
    if (posix_memalign(&p, 4096U, sz) != 0) return NULL;
    memset(p, 0, sz);
    return p;
}

static inline char exfat_toupper_ascii(char c) {
    return (c >= 'a' && c <= 'z') ? (char)(c - 'a' + 'A') : c;
}

/* Microsoft exFAT Spec §7.6.4 NameHash (ASCII filenames match standard Up-case Table). */
static uint16_t exfat_name_hash(const char *name, size_t len) {
    uint16_t h = 0U;
    for (size_t i = 0U; i < len; ++i) {
        uint8_t b0 = (uint8_t)exfat_toupper_ascii(name[i]);
        uint8_t b1 = 0U;
        h = (uint16_t)(((h & 1U) ? 0x8000U : 0U) + (h >> 1) + (uint16_t)b0);
        h = (uint16_t)(((h & 1U) ? 0x8000U : 0U) + (h >> 1) + (uint16_t)b1);
    }
    return h;
}

/* Microsoft exFAT Spec §7.4.1 Directory Entry Set Checksum. */
static uint16_t exfat_entry_set_checksum(const unsigned char *entries, size_t nbytes) {
    uint16_t csum = 0U;
    for (size_t i = 0U; i < nbytes; ++i) {
        if (i == 2U || i == 3U) continue;
        csum = (uint16_t)(((csum & 1U) ? 0x8000U : 0U) + (csum >> 1) + (uint16_t)entries[i]);
    }
    return csum;
}

static uint32_t exfat_make_dos_ts(uint16_t year, uint8_t mon, uint8_t day,
                                  uint8_t hr, uint8_t min, uint8_t sec) {
    if (year < 1980U) year = 2026U;
    if (mon < 1U || mon > 12U) mon = 1U;
    if (day < 1U || day > 31U) day = 1U;
    if (hr > 23U) hr = 0U;
    if (min > 59U) min = 0U;
    if (sec > 59U) sec = 0U;
    return ((uint32_t)(year - 1980U) << 25) |
           ((uint32_t)mon << 21) |
           ((uint32_t)day << 16) |
           ((uint32_t)hr << 11) |
           ((uint32_t)min << 5) |
           ((uint32_t)(sec >> 1));
}

static inline uint64_t exfat_cluster_off(const exfat_vol_t *v, uint32_t clu) {
    return ((uint64_t)v->heap_offset_sec + ((uint64_t)(clu - 2U) << v->clu_shift)) * (uint64_t)v->sec_bytes;
}

static inline uint64_t exfat_fat_off(const exfat_vol_t *v, uint32_t fat_idx) {
    return ((uint64_t)v->fat_offset_sec + (uint64_t)fat_idx * (uint64_t)v->fat_len_sec) * (uint64_t)v->sec_bytes;
}

static int exfat_pread_aligned(const exfat_vol_t *v, void *buf, uint32_t len, uint64_t off) {
    unsigned char *p = (unsigned char *)buf;
    uint32_t done = 0U;
    while (done < len) {
        ssize_t r = pread(v->fd, p + done, len - done, (off_t)(off + done));
        if (r <= 0) {
            if (r < 0 && errno == EINTR) continue;
            return -1;
        }
        done += (uint32_t)r;
    }
    return 0;
}

static void exfat_mark_io_aborted(exfat_vol_t *v) {
    if (!v) return;
    __atomic_store_n(&v->io_aborted, 1, __ATOMIC_RELEASE);
}

static int exfat_pwrite_aligned(exfat_vol_t *v, const void *buf, uint32_t len, uint64_t off) {
    if (__atomic_load_n(&v->io_aborted, __ATOMIC_ACQUIRE)) return -1;
    const unsigned char *p = (const unsigned char *)buf;
    uint32_t done = 0U;
    while (done < len) {
        ssize_t w = pwrite(v->fd, p + done, len - done, (off_t)(off + done));
        if (w <= 0) {
            int e = (w < 0) ? errno : EIO;
            if (w < 0 && e == EINTR) continue;
            if (e == EIO || e == ENODEV || e == ENXIO || e == EROFS) {
                __atomic_store_n(&v->io_aborted, 1, __ATOMIC_RELEASE);
            }
            return -1;
        }
        done += (uint32_t)w;
    }
    return 0;
}

/* Read/write arbitrary byte range inside partition via 4K-aligned RMW (for FAT/Dir metadata). */
static int exfat_meta_read(exfat_vol_t *v, uint64_t off, void *dst, uint32_t len) {
    unsigned char *out = (unsigned char *)dst;
    uint32_t pos = 0U;
    uint32_t align = (v->sec_bytes > 4096U) ? v->sec_bytes : 4096U;
    while (pos < len) {
        uint64_t cur = off + pos;
        uint64_t base = cur & ~((uint64_t)align - 1ULL);
        uint32_t lead = (uint32_t)(cur - base);
        uint32_t take = len - pos;
        if (take > v->io_buf_bytes - lead) take = v->io_buf_bytes - lead;
        uint32_t rd_len = (lead + take + align - 1U) & ~(align - 1U);
        if (rd_len > v->io_buf_bytes) rd_len = v->io_buf_bytes;
        if (exfat_pread_aligned(v, v->io_buf, rd_len, base) != 0) return -1;
        memcpy(out + pos, v->io_buf + lead, take);
        pos += take;
    }
    return 0;
}

static int exfat_meta_write(exfat_vol_t *v, uint64_t off, const void *src, uint32_t len) {
    if (__atomic_load_n(&v->io_aborted, __ATOMIC_ACQUIRE)) return -1;
    const unsigned char *in = (const unsigned char *)src;
    uint32_t pos = 0U;
    uint32_t align = (v->sec_bytes > 4096U) ? v->sec_bytes : 4096U;
    while (pos < len) {
        uint64_t cur = off + pos;
        uint64_t base = cur & ~((uint64_t)align - 1ULL);
        uint32_t lead = (uint32_t)(cur - base);
        uint32_t take = len - pos;
        if (take > v->io_buf_bytes - lead) take = v->io_buf_bytes - lead;
        uint32_t wr_len = (lead + take + align - 1U) & ~(align - 1U);
        if (wr_len > v->io_buf_bytes) wr_len = v->io_buf_bytes;
        if (lead != 0U || (lead + take) != wr_len) {
            if (exfat_pread_aligned(v, v->io_buf, wr_len, base) != 0) return -1;
        }
        memcpy(v->io_buf + lead, in + pos, take);
        if (exfat_pwrite_aligned(v, v->io_buf, wr_len, base) != 0) return -1;
        pos += take;
    }
    return 0;
}

static int exfat_fat_get(exfat_vol_t *v, uint32_t clu, uint32_t *out_next) {
    if (clu < 2U || (uint64_t)clu >= (uint64_t)v->clu_count + 2ULL) return -1;
    unsigned char raw[4];
    uint64_t off = exfat_fat_off(v, v->active_fat) + (uint64_t)clu * 4ULL;
    if (exfat_meta_read(v, off, raw, 4U) != 0) return -1;
    *out_next = ex_le32(raw);
    return 0;
}

static int exfat_fat_set_one(exfat_vol_t *v, uint32_t clu, uint32_t val) {
    if (clu < 2U || (uint64_t)clu >= (uint64_t)v->clu_count + 2ULL) return -1;
    unsigned char raw[4];
    ex_put32(raw, val);
    /* Write only the active FAT (spec-compliant for both standard 1-FAT and TexFAT 2-FAT volumes). */
    uint64_t off = exfat_fat_off(v, v->active_fat) + (uint64_t)clu * 4ULL;
    return exfat_meta_write(v, off, raw, 4U);
}

/* Batch-commit a file's FAT chain from compact extent runs (flushed in 64 KiB aligned chunks). */
static int exfat_fat_commit_extents(exfat_vol_t *v, const exfat_extent_t *exts, uint32_t num_exts) {
    if (num_exts == 0U) return 0;
    unsigned char *tmp = (unsigned char *)malloc(16384U * 4U);
    if (!tmp) return -1;
    int rc = 0;
    for (uint32_t ei = 0U; ei < num_exts && rc == 0; ++ei) {
        uint32_t base_c = exts[ei].phys_first;
        uint32_t rem    = exts[ei].count;
        uint32_t next_ext_first = (ei + 1U < num_exts) ? exts[ei + 1U].phys_first : 0xFFFFFFFFU;
        uint32_t pos = 0U;
        while (pos < rem && rc == 0) {
            uint32_t run_len = rem - pos;
            if (run_len > 16384U) run_len = 16384U;
            uint32_t first_c = base_c + pos;
            for (uint32_t k = 0U; k < run_len; ++k) {
                uint32_t next_v = (pos + k + 1U < rem) ? (first_c + k + 1U) : next_ext_first;
                ex_put32(tmp + k * 4U, next_v);
            }
            uint32_t byte_len = run_len * 4U;
            uint64_t off = exfat_fat_off(v, v->active_fat) + (uint64_t)first_c * 4ULL;
            rc = exfat_meta_write(v, off, tmp, byte_len);
            pos += run_len;
        }
    }
    free(tmp);
    return rc;
}

/* ---------- Allocation Bitmap Management ---------- */
static inline int exfat_bm_is_used(const exfat_vol_t *v, uint32_t clu) {
    uint32_t idx = clu - 2U;
    return (v->bm_data[idx >> 3] >> (idx & 7U)) & 1U;
}

static inline void exfat_bm_mark(exfat_vol_t *v, uint32_t clu, int used) {
    uint32_t idx = clu - 2U;
    uint32_t byte_i = idx >> 3;
    uint8_t bit = (uint8_t)(1U << (idx & 7U));
    if (used) v->bm_data[byte_i] |= bit;
    else      v->bm_data[byte_i] &= (uint8_t)(~bit);
    uint32_t pg = byte_i >> 12;
    if (pg < v->bm_num_pages) v->bm_dirty_pages[pg] = 1U;
}

/* Allocate up to want_clusters contiguous free clusters (or at least 1). */
static uint32_t exfat_alloc_run_locked(exfat_vol_t *v, uint32_t want_clusters, uint32_t *out_first) {
    if (!v->bm_data || v->clu_count == 0U || want_clusters == 0U) return 0U;
    uint32_t start = v->alloc_cursor;
    if (start >= v->clu_count) start = 0U;

    for (int pass = 0; pass < 2; ++pass) {
        uint32_t lo = (pass == 0) ? start : 0U;
        uint32_t hi = (pass == 0) ? v->clu_count : start;
        uint32_t i = lo;
        while (i < hi) {
            /* Fast skip fully-allocated bytes */
            if ((i & 7U) == 0U && i + 8U <= hi && v->bm_data[i >> 3] == 0xFFU) {
                i += 8U;
                continue;
            }
            if (!exfat_bm_is_used(v, i + 2U)) {
                uint32_t run = 1U;
                while (run < want_clusters && (i + run) < hi && !exfat_bm_is_used(v, i + run + 2U)) {
                    ++run;
                }
                for (uint32_t k = 0U; k < run; ++k) {
                    exfat_bm_mark(v, i + k + 2U, 1);
                }
                v->alloc_cursor = (i + run) % v->clu_count;
                *out_first = i + 2U;
                return run;
            }
            ++i;
        }
    }
    return 0U;
}

/* Flush dirty Allocation Bitmap pages to disk.
 * When other open writable files exist (e.g. .SRAW still recording while .WAV closes),
 * mask out those other files' uncommitted in-flight cluster bits from the flushed page
 * so closing one file never leaks another uncommitted file's clusters to the on-disk bitmap. */
static int exfat_bm_flush_locked(exfat_vol_t *v, const exfat_file_t *committing_file) {
    if (!v->bm_data || !v->bm_dirty_pages || !v->bm_clusters) return 0;
    unsigned char pg_buf[4096];
    for (uint32_t pg = 0U; pg < v->bm_num_pages; ++pg) {
        if (!v->bm_dirty_pages[pg]) continue;
        uint64_t bm_off = (uint64_t)pg * 4096ULL;
        if (bm_off >= v->bm_bytes) {
            v->bm_dirty_pages[pg] = 0U;
            continue;
        }
        uint32_t rem = 4096U;
        if (bm_off + (uint64_t)rem > v->bm_bytes) {
            rem = (uint32_t)(v->bm_bytes - bm_off);
        }
        const unsigned char *src_pg = v->bm_data + bm_off;
        int has_other_uncommitted = 0;
        uint64_t pg_bit_lo = bm_off * 8ULL;
        uint64_t pg_bit_hi = pg_bit_lo + (uint64_t)rem * 8ULL;
        for (int fi = 0; fi < EXFAT_MAX_OPEN_FILES; ++fi) {
            const exfat_file_t *of = &v->files[fi];
            if (!of->in_use || of->read_only || of == committing_file || of->num_extents == 0U) continue;
            for (uint32_t ei = 0U; ei < of->num_extents; ++ei) {
                uint64_t elo = (uint64_t)(of->extents[ei].phys_first - 2U);
                uint64_t ehi = elo + (uint64_t)of->extents[ei].count;
                if (ehi <= pg_bit_lo || elo >= pg_bit_hi) continue;
                if (!has_other_uncommitted) {
                    memcpy(pg_buf, src_pg, rem);
                    src_pg = pg_buf;
                    has_other_uncommitted = 1;
                }
                uint64_t lo = (elo > pg_bit_lo) ? elo : pg_bit_lo;
                uint64_t hi = (ehi < pg_bit_hi) ? ehi : pg_bit_hi;
                for (uint64_t bit = lo; bit < hi; ++bit) {
                    uint64_t rel = bit - pg_bit_lo;
                    pg_buf[rel >> 3] &= (uint8_t)(~(1U << (rel & 7U)));
                }
            }
        }
        uint32_t pos = 0U;
        while (pos < rem) {
            uint64_t cur = bm_off + (uint64_t)pos;
            uint32_t c_idx = (uint32_t)(cur / (uint64_t)v->clu_bytes);
            uint32_t c_off = (uint32_t)(cur % (uint64_t)v->clu_bytes);
            if (c_idx >= v->bm_num_clusters) return -1;
            uint32_t take = rem - pos;
            if (take > v->clu_bytes - c_off) take = v->clu_bytes - c_off;
            uint64_t disk_off = exfat_cluster_off(v, v->bm_clusters[c_idx]) + (uint64_t)c_off;
            if (exfat_meta_write(v, disk_off, src_pg + pos, take) != 0) return -1;
            pos += take;
        }
        /* Keep page marked dirty if another open file still has uncommitted bits on it. */
        if (!has_other_uncommitted) {
            v->bm_dirty_pages[pg] = 0U;
        }
    }
    return 0;
}

static int exfat_zero_cluster(exfat_vol_t *v, uint32_t clu) {
    uint64_t base = exfat_cluster_off(v, clu);
    memset(v->io_buf, 0, v->io_buf_bytes);
    uint32_t align = (v->sec_bytes > 4096U) ? v->sec_bytes : 4096U;
    if (v->clu_bytes < align || (base & ((uint64_t)align - 1ULL)) != 0ULL) {
        unsigned char *z = (unsigned char *)calloc(1U, v->clu_bytes);
        if (!z) return -1;
        int rc = exfat_meta_write(v, base, z, v->clu_bytes);
        free(z);
        return rc;
    }
    uint32_t done = 0U;
    while (done < v->clu_bytes) {
        uint32_t chunk = v->clu_bytes - done;
        if (chunk > v->io_buf_bytes) chunk = v->io_buf_bytes;
        if (exfat_pwrite_aligned(v, v->io_buf, chunk, base + done) != 0) return -1;
        done += chunk;
    }
    return 0;
}

/* Follow a FAT cluster chain strictly (validates bounds, rejects bad clusters & cycles,
 * and requires >= expected clusters when byte_len > 0). */
static int exfat_load_chain(exfat_vol_t *v, uint32_t first_clu, int no_fat_chain,
                            uint64_t byte_len, uint32_t **out_arr, uint32_t *out_n) {
    *out_arr = NULL;
    *out_n = 0U;
    uint64_t max_clu = (uint64_t)v->clu_count + 2ULL;
    if (first_clu < 2U || (uint64_t)first_clu >= max_clu) return -1;

    uint64_t expected64 = (byte_len > 0ULL)
                              ? ((byte_len + (uint64_t)v->clu_bytes - 1ULL) / (uint64_t)v->clu_bytes)
                              : 0ULL;
    if (expected64 > (uint64_t)v->clu_count) return -1;
    uint32_t expected = (uint32_t)expected64;
    if (no_fat_chain) {
        if (expected == 0U || (uint64_t)first_clu + expected64 > max_clu) return -1;
        uint32_t *arr = (uint32_t *)malloc((size_t)expected * sizeof(uint32_t));
        if (!arr) return -1;
        for (uint32_t i = 0U; i < expected; ++i) arr[i] = first_clu + i;
        *out_arr = arr;
        *out_n = expected;
        return 0;
    }

    uint32_t cap = (expected > 8U) ? expected : 8U;
    uint32_t *arr = (uint32_t *)malloc((size_t)cap * sizeof(uint32_t));
    if (!arr) return -1;
    uint32_t n = 0U;
    uint32_t cur = first_clu;
    uint32_t limit = (expected > 0U) ? (expected + 64U) : 4096U;
    if (limit > v->clu_count) limit = v->clu_count;
    int reached_eoc = 0;
    while ((uint64_t)cur >= 2ULL && (uint64_t)cur < max_clu && n < limit) {
        if (n == cap) {
            uint32_t ncap = (cap <= (UINT32_MAX / 2U)) ? (cap * 2U) : (cap + 64U);
            uint32_t *na = (uint32_t *)realloc(arr, (size_t)ncap * sizeof(uint32_t));
            if (!na) { free(arr); return -1; }
            arr = na;
            cap = ncap;
        }
        arr[n++] = cur;
        uint32_t nxt = 0U;
        if (exfat_fat_get(v, cur, &nxt) != 0) { free(arr); return -1; }
        if (nxt >= 0xFFFFFFF8U) {
            reached_eoc = 1;
            break;
        }
        if (nxt == 0U) {
            /* Contiguous allocation fallback if FAT wasn't chained for Allocation Bitmap */
            if (expected > 0U && n < expected) {
                cur = cur + 1U;
                continue;
            }
            if (expected > 0U && n == expected) {
                reached_eoc = 1;
                break;
            }
            free(arr);
            return -1;
        }
        if (nxt == 0xFFFFFFF7U || nxt < 2U || (uint64_t)nxt >= max_clu) {
            free(arr);
            return -1;
        }
        cur = nxt;
    }
    if (!reached_eoc || n == 0U || (expected > 0U && n < expected)) {
        free(arr);
        return -1;
    }
    *out_arr = arr;
    *out_n = n;
    return 0;
}

/* ---------- Directory Scanning & Entry Set Building ---------- */
typedef struct {
    int      found;
    uint32_t dir_clu_idx;     /* Index in dir_clusters[] of 0x85 entry */
    uint32_t entry_idx;       /* 32-byte slot index within that cluster */
    uint8_t  sec_count;
    uint16_t attrs;
    uint8_t  stream_flags;
    uint32_t first_cluster;
    uint64_t data_len;
    char     name[256];
} exfat_dir_hit_t;

static int exfat_ascii_ieq(const char *a, const char *b) {
    while (*a && *b) {
        if (exfat_toupper_ascii(*a) != exfat_toupper_ascii(*b)) return 0;
        ++a;
        ++b;
    }
    return (*a == '\0' && *b == '\0') ? 1 : 0;
}

/* Build a complete 0x85 + 0xC0 + N*0xC1 directory entry set (returns total entries). */
static uint32_t exfat_build_entry_set(unsigned char *out_buf, size_t out_cap,
                                      const char *name, uint16_t attrs,
                                      uint32_t first_cluster, uint64_t data_len,
                                      uint32_t dos_ts) {
    size_t nlen = strlen(name);
    if (nlen == 0U || nlen > 60U) return 0U;
    uint32_t name_ents = (uint32_t)((nlen + 14U) / 15U);
    uint32_t total_ents = 2U + name_ents;
    size_t total_bytes = (size_t)total_ents * 32U;
    if (total_bytes > out_cap) return 0U;
    memset(out_buf, 0, total_bytes);

    /* Entry 0: 0x85 File Directory Entry */
    unsigned char *e0 = out_buf;
    e0[0] = 0x85U;
    e0[1] = (uint8_t)(1U + name_ents); /* SecondaryCount */
    ex_put16(e0 + 4, attrs);
    ex_put32(e0 + 8, dos_ts);
    ex_put32(e0 + 12, dos_ts);
    ex_put32(e0 + 16, dos_ts);

    /* Entry 1: 0xC0 Stream Extension */
    unsigned char *e1 = out_buf + 32U;
    e1[0] = 0xC0U;
    /* GeneralSecondaryFlags: AllocationPossible=1 (0x01), NoFatChain=0 (we always commit FAT chain) */
    e1[1] = 0x01U;
    e1[3] = (uint8_t)nlen;
    ex_put16(e1 + 4, exfat_name_hash(name, nlen));
    ex_put64(e1 + 8, data_len);
    ex_put32(e1 + 20, (data_len > 0ULL) ? first_cluster : 0U);
    ex_put64(e1 + 24, data_len);

    /* Entries 2..: 0xC1 File Name (15 UTF-16LE chars per entry) */
    for (uint32_t k = 0U; k < name_ents; ++k) {
        unsigned char *ek = out_buf + (size_t)(2U + k) * 32U;
        ek[0] = 0xC1U;
        ek[1] = 0x00U;
        for (uint32_t j = 0U; j < 15U; ++j) {
            size_t ci = (size_t)k * 15U + (size_t)j;
            if (ci < nlen) {
                ek[2U + j * 2U]     = (unsigned char)name[ci];
                ek[2U + j * 2U + 1U] = 0U;
            }
        }
    }

    uint16_t csum = exfat_entry_set_checksum(out_buf, total_bytes);
    ex_put16(e0 + 2, csum);
    return total_ents;
}

/* Scan a directory cluster chain (streams in 64 KiB chunks to bound AP RAM):
 *   - If target_name != NULL: locate that exact filename (case-insensitive)
 *   - If out_max_clip != NULL: also compute max numeric suffix of Cxxxx.SRAW files
 *   - If out_bm_* != NULL: also locate Root Directory 0x81 Allocation Bitmap entry */
static int exfat_scan_dir(exfat_vol_t *v, const uint32_t *clusters, uint32_t nclu,
                          const char *target_name, exfat_dir_hit_t *out_hit,
                          uint32_t *out_max_clip,
                          uint32_t *out_bm_clu, uint64_t *out_bm_len) {
    if (out_hit) memset(out_hit, 0, sizeof(*out_hit));
    if (out_max_clip) *out_max_clip = 0U;
    if (out_bm_clu) *out_bm_clu = 0U;
    if (out_bm_len) *out_bm_len = 0ULL;

    uint32_t chunk_cap = (v->clu_bytes < EXFAT_STAGE_BYTES) ? v->clu_bytes : EXFAT_STAGE_BYTES;
    unsigned char *cbuf = (unsigned char *)malloc(chunk_cap);
    if (!cbuf) return -1;

    /* State for multi-entry sets (even if spanning across cluster boundary) */
    int in_set = 0;
    uint8_t need_sec = 0U;
    uint8_t seen_sec = 0U;
    exfat_dir_hit_t cur;
    memset(&cur, 0, sizeof(cur));
    size_t name_pos = 0U;
    uint8_t expected_nlen = 0U;

    int done = 0;
    for (uint32_t ci = 0U; ci < nclu && !done; ++ci) {
        uint32_t clu_off = 0U;
        while (clu_off < v->clu_bytes && !done) {
            uint32_t take = v->clu_bytes - clu_off;
            if (take > chunk_cap) take = chunk_cap;
            if (exfat_meta_read(v, exfat_cluster_off(v, clusters[ci]) + (uint64_t)clu_off, cbuf, take) != 0) {
                free(cbuf);
                return -1;
            }
            uint32_t base_si = clu_off / 32U;
            uint32_t nslots = take / 32U;
            for (uint32_t li = 0U; li < nslots; ++li) {
                uint32_t si = base_si + li;
                const unsigned char *e = cbuf + (size_t)li * 32U;
                uint8_t et = e[0];
                if (et == 0x00U) {
                    done = 1;
                    break;
                }
                if (et == 0x81U && out_bm_clu && out_bm_len) {
                    if ((e[1] & 1U) == (uint8_t)v->active_fat) {
                        *out_bm_clu = ex_le32(e + 20);
                        *out_bm_len = ex_le64(e + 24);
                    }
                    in_set = 0;
                    continue;
                }
                if (et == 0x85U) {
                    in_set = 1;
                    need_sec = e[1];
                    seen_sec = 0U;
                    memset(&cur, 0, sizeof(cur));
                    cur.dir_clu_idx = ci;
                    cur.entry_idx   = si;
                    cur.sec_count   = need_sec;
                    cur.attrs       = ex_le16(e + 4);
                    name_pos        = 0U;
                    expected_nlen   = 0U;
                    continue;
                }
                if (in_set && et == 0xC0U && seen_sec == 0U) {
                    cur.stream_flags  = e[1];
                    expected_nlen     = e[3];
                    cur.first_cluster = ex_le32(e + 20);
                    cur.data_len      = ex_le64(e + 24);
                    seen_sec = 1U;
                    continue;
                }
                if (in_set && seen_sec >= 1U && (et == 0xC1U || et >= 0xE0U)) {
                    if (et == 0xC1U) {
                        for (uint32_t j = 0U; j < 15U && name_pos < expected_nlen && name_pos < 255U; ++j) {
                            uint16_t ch = ex_le16(e + 2U + j * 2U);
                            /* Map non-ASCII to 0x01 (invalid exFAT ASCII char) so it never collides with '_' */
                            cur.name[name_pos++] = (ch >= 0x20U && ch < 128U) ? (char)ch : '\x01';
                        }
                        cur.name[name_pos] = '\0';
                    }
                    seen_sec++;
                    if (seen_sec >= need_sec) {
                        in_set = 0;
                        if (target_name && out_hit && !out_hit->found && exfat_ascii_ieq(cur.name, target_name)) {
                            cur.found = 1;
                            *out_hit = cur;
                        }
                        if (out_max_clip && !(cur.attrs & 0x10U)) {
                            /* Match Cxxxx.SRAW (case-insensitive) */
                            size_t cl = strlen(cur.name);
                            if (cl >= 6U && exfat_toupper_ascii(cur.name[0]) == 'C' &&
                                exfat_ascii_ieq(cur.name + cl - 5U, ".SRAW")) {
                                uint32_t num = 0U;
                                int all_dig = 1;
                                for (size_t k = 1U; k < cl - 5U; ++k) {
                                    if (cur.name[k] < '0' || cur.name[k] > '9') { all_dig = 0; break; }
                                    num = num * 10U + (uint32_t)(cur.name[k] - '0');
                                }
                                if (all_dig && num > *out_max_clip && num < 999999U) {
                                    *out_max_clip = num;
                                }
                            }
                        }
                    }
                    continue;
                }
                in_set = 0;
            }
            clu_off += take;
        }
    }
    free(cbuf);
    return 0;
}

/* Update /A7IV_RAW entry set in Root Directory (supports cluster-spanning sets and sec_count > 2). */
static int exfat_update_subdir_root_entry(exfat_vol_t *v, uint64_t new_len) {
    if (!v->root_clusters || v->root_num_clusters == 0U || v->dir_root_sec_count < 2U) return -1;
    uint32_t total = 1U + (uint32_t)v->dir_root_sec_count;
    if (total > 256U) return -1;
    size_t set_bytes = (size_t)total * 32U;
    unsigned char *dir_set = (unsigned char *)malloc(set_bytes);
    if (!dir_set) return -1;

    uint32_t slots_per_clu = v->clu_bytes / 32U;
    uint32_t ci = v->dir_root_clu_idx;
    uint32_t si = v->dir_root_entry_idx;
    for (uint32_t k = 0U; k < total; ++k) {
        if (ci >= v->root_num_clusters) { free(dir_set); return -1; }
        uint64_t eoff = exfat_cluster_off(v, v->root_clusters[ci]) + (uint64_t)si * 32ULL;
        if (exfat_meta_read(v, eoff, dir_set + (size_t)k * 32U, 32U) != 0) {
            free(dir_set);
            return -1;
        }
        if (++si >= slots_per_clu) { si = 0U; ++ci; }
    }
    if (dir_set[0] != 0x85U || dir_set[1] != v->dir_root_sec_count || dir_set[32] != 0xC0U) {
        free(dir_set);
        return -1;
    }

    dir_set[33] = 0x01U; /* NoFatChain=0 (subdir is now FAT-chained) */
    ex_put64(dir_set + 32U + 8U, new_len);
    ex_put64(dir_set + 32U + 24U, new_len);
    uint16_t csum = exfat_entry_set_checksum(dir_set, set_bytes);
    ex_put16(dir_set + 2U, csum);

    ci = v->dir_root_clu_idx;
    si = v->dir_root_entry_idx;
    for (uint32_t k = 0U; k < total; ++k) {
        uint64_t eoff = exfat_cluster_off(v, v->root_clusters[ci]) + (uint64_t)si * 32ULL;
        if (exfat_meta_write(v, eoff, dir_set + (size_t)k * 32U, 32U) != 0) {
            free(dir_set);
            return -1;
        }
        if (++si >= slots_per_clu) { si = 0U; ++ci; }
    }
    free(dir_set);
    return 0;
}

/* Mark trailing slots [si .. slots_per_clu-1] in a directory cluster as deleted (0x05) so
 * no premature 0x00 EOD blocks entries in the next cluster. */
static int exfat_mark_dir_tail_deleted(exfat_vol_t *v, uint32_t clu, uint32_t si) {
    uint32_t slots_per_clu = v->clu_bytes / 32U;
    if (si >= slots_per_clu) return 0;
    uint32_t rem_slots = slots_per_clu - si;
    uint32_t batch = (rem_slots < 64U) ? rem_slots : 64U;
    unsigned char buf[64 * 32];
    memset(buf, 0, (size_t)batch * 32U);
    for (uint32_t k = 0U; k < batch; ++k) buf[(size_t)k * 32U] = 0x05U;
    uint32_t cur = si;
    while (cur < slots_per_clu) {
        uint32_t n = slots_per_clu - cur;
        if (n > batch) n = batch;
        if (exfat_meta_write(v, exfat_cluster_off(v, clu) + (uint64_t)cur * 32ULL, buf, n * 32U) != 0) {
            return -1;
        }
        cur += n;
    }
    return 0;
}

/* Insert an N-entry directory set into a directory cluster chain, extending the chain if needed. */
static int exfat_dir_insert_set(exfat_vol_t *v, uint32_t **clusters_p, uint32_t *nclu_p,
                                uint32_t *cap_p, int is_subdir,
                                const unsigned char *entry_set, uint32_t n_ents,
                                uint32_t *out_clu_idx, uint32_t *out_entry_idx) {
    uint32_t slots_per_clu = v->clu_bytes / 32U;
    if (n_ents == 0U || n_ents > slots_per_clu || n_ents > 16U) return -1;

    uint32_t chunk_cap = (v->clu_bytes < EXFAT_STAGE_BYTES) ? v->clu_bytes : EXFAT_STAGE_BYTES;
    unsigned char *cbuf = (unsigned char *)malloc(chunk_cap);
    if (!cbuf) return -1;

    int has_eod = 0;
    uint32_t eod_ci = 0U;
    uint32_t eod_si = 0U;

    /* Search for n_ents consecutive free (deleted < 0x80 or at EOD 0x00) slots within one cluster.
     * Per exFAT spec §6.2.1, never scan past a 0x00 EOD marker into undefined trailing slots/clusters. */
    for (uint32_t ci = 0U; ci < *nclu_p && !has_eod; ++ci) {
        uint32_t clu = (*clusters_p)[ci];
        uint32_t run_start = 0U;
        uint32_t run_len = 0U;
        uint32_t clu_off = 0U;
        while (clu_off < v->clu_bytes && !has_eod) {
            uint32_t take = v->clu_bytes - clu_off;
            if (take > chunk_cap) take = chunk_cap;
            if (exfat_meta_read(v, exfat_cluster_off(v, clu) + (uint64_t)clu_off, cbuf, take) != 0) {
                free(cbuf);
                return -1;
            }
            uint32_t base_si = clu_off / 32U;
            uint32_t nslots = take / 32U;
            for (uint32_t li = 0U; li < nslots; ++li) {
                uint32_t si = base_si + li;
                uint8_t et = cbuf[(size_t)li * 32U];
                if (et == 0x00U) {
                    /* End-of-directory reached: combine any contiguous deleted slots immediately before si */
                    uint32_t eff_start = (run_len > 0U) ? run_start : si;
                    if (slots_per_clu - eff_start >= n_ents) {
                        uint32_t boff = eff_start * 32U;
                        unsigned char wbuf[17 * 32];
                        memcpy(wbuf, entry_set, (size_t)n_ents * 32U);
                        uint32_t wslots = n_ents;
                        /* Explicitly place 0x00 EOD immediately after entry_set so stale entries
                         * beyond the old EOD can never be resurrected. */
                        if (eff_start + n_ents < slots_per_clu) {
                            memset(wbuf + (size_t)n_ents * 32U, 0, 32U);
                            wslots = n_ents + 1U;
                        }
                        int rc = exfat_meta_write(v, exfat_cluster_off(v, clu) + (uint64_t)boff, wbuf, wslots * 32U);
                        /* If entry_set filled the exact last slot of cluster ci and another cluster
                         * follows in the chain, place a 0x00 EOD sentinel at slot 0 of cluster ci+1
                         * so stale entries past the old EOD can never be resurrected. */
                        if (rc == 0 && eff_start + n_ents == slots_per_clu && (ci + 1U) < *nclu_p) {
                            unsigned char eod_slot[32];
                            memset(eod_slot, 0, sizeof(eod_slot));
                            rc = exfat_meta_write(v, exfat_cluster_off(v, (*clusters_p)[ci + 1U]), eod_slot, 32U);
                        }
                        free(cbuf);
                        if (rc != 0) return -1;
                        if (out_clu_idx)   *out_clu_idx   = ci;
                        if (out_entry_idx) *out_entry_idx = eff_start;
                        return 0;
                    }
                    /* Not enough tail slots in this cluster; stop scanning further clusters until
                     * the next cluster is cleanly zeroed/allocated below. */
                    has_eod = 1;
                    eod_ci = ci;
                    eod_si = si;
                    break;
                }
                if ((et & 0x80U) == 0U) {
                    if (run_len == 0U) run_start = si;
                    ++run_len;
                    if (run_len == n_ents) {
                        uint32_t boff = run_start * 32U;
                        int rc = exfat_meta_write(v, exfat_cluster_off(v, clu) + (uint64_t)boff, entry_set, n_ents * 32U);
                        free(cbuf);
                        if (rc != 0) return -1;
                        if (out_clu_idx)   *out_clu_idx   = ci;
                        if (out_entry_idx) *out_entry_idx = run_start;
                        return 0;
                    }
                } else {
                    run_len = 0U;
                }
            }
            clu_off += take;
        }
    }
    free(cbuf);

    /* If EOD stopped inside an earlier cluster that already has a following cluster in the chain,
     * zero that next cluster first (so stale entries beyond EOD are wiped), write entry_set,
     * and only then replace trailing 0x00 EOD slots in eod_ci with 0x05. */
    if (has_eod && eod_ci + 1U < *nclu_p) {
        uint32_t next_ci = eod_ci + 1U;
        uint32_t next_clu = (*clusters_p)[next_ci];
        if (exfat_zero_cluster(v, next_clu) != 0) return -1;
        if (exfat_meta_write(v, exfat_cluster_off(v, next_clu), entry_set, n_ents * 32U) != 0) return -1;
        (void)fdatasync(v->fd);
        if (exfat_mark_dir_tail_deleted(v, (*clusters_p)[eod_ci], eod_si) != 0) return -1;
        if (out_clu_idx)   *out_clu_idx   = next_ci;
        if (out_entry_idx) *out_entry_idx = 0U;
        return 0;
    }

    /* All existing directory clusters are full -> allocate 1 new zeroed cluster in crash-safe order:
     *   1. Alloc + zero new_clu + write entry_set (rest of cluster is 0x00 EOD)
     *   2. Flush Allocation Bitmap + fdatasync
     *   3. Commit FAT chain + fdatasync
     *   4. Clear any trailing 0x00 EOD in eod_ci to 0x05 + update Root Dir entry if is_subdir */
    uint32_t new_clu = 0U;
    if (exfat_alloc_run_locked(v, 1U, &new_clu) != 1U) return -1;
    if (exfat_zero_cluster(v, new_clu) != 0) {
        exfat_bm_mark(v, new_clu, 0);
        return -1;
    }
    if (*nclu_p == *cap_p) {
        uint32_t ncap = (*cap_p > 0U) ? (*cap_p * 2U) : 8U;
        uint32_t *na = (uint32_t *)realloc(*clusters_p, (size_t)ncap * sizeof(uint32_t));
        if (!na) {
            exfat_bm_mark(v, new_clu, 0);
            return -1;
        }
        *clusters_p = na;
        *cap_p = ncap;
    }
    if (exfat_meta_write(v, exfat_cluster_off(v, new_clu), entry_set, n_ents * 32U) != 0) {
        exfat_bm_mark(v, new_clu, 0);
        return -1;
    }
    if (exfat_bm_flush_locked(v, NULL) != 0) {
        exfat_bm_mark(v, new_clu, 0);
        return -1;
    }
    (void)fdatasync(v->fd);

    uint32_t new_ci = *nclu_p;
    (*clusters_p)[(*nclu_p)++] = new_clu;
    /* Write new_clu EOC first, then link preceding clusters so FAT never points to an unlinked tail */
    if (exfat_fat_set_one(v, new_clu, 0xFFFFFFFFU) != 0) {
        (*nclu_p)--;
        exfat_bm_mark(v, new_clu, 0);
        (void)exfat_bm_flush_locked(v, NULL);
        return -1;
    }
    for (uint32_t ci = 0U; ci + 1U < *nclu_p; ++ci) {
        if (exfat_fat_set_one(v, (*clusters_p)[ci], (*clusters_p)[ci + 1U]) != 0) {
            (*nclu_p)--;
            exfat_bm_mark(v, new_clu, 0);
            (void)exfat_bm_flush_locked(v, NULL);
            return -1;
        }
    }
    (void)fdatasync(v->fd);

    if (has_eod) {
        if (exfat_mark_dir_tail_deleted(v, (*clusters_p)[eod_ci], eod_si) != 0) return -1;
    }

    if (is_subdir) {
        uint64_t new_len = (uint64_t)(*nclu_p) * (uint64_t)v->clu_bytes;
        if (exfat_update_subdir_root_entry(v, new_len) != 0) return -1;
    }

    if (out_clu_idx)   *out_clu_idx   = new_ci;
    if (out_entry_idx) *out_entry_idx = 0U;
    return 0;
}

/* ---------- Mount / Unmount ---------- */
static void exfat_unmount(exfat_vol_t *v) {
    if (!v) return;
    for (int i = 0; i < EXFAT_MAX_OPEN_FILES; ++i) {
        if (v->files[i].extents) free(v->files[i].extents);
        if (v->files[i].stage_buf) free(v->files[i].stage_buf);
    }
    if (v->root_clusters)  free(v->root_clusters);
    if (v->bm_clusters)    free(v->bm_clusters);
    if (v->bm_data)        free(v->bm_data);
    if (v->bm_dirty_pages) free(v->bm_dirty_pages);
    if (v->dir_clusters)   free(v->dir_clusters);
    if (v->io_buf)         free(v->io_buf);
    if (v->fd >= 0)        close(v->fd);
    if (v->mu_init)        pthread_mutex_destroy(&v->mu);
    memset(v, 0, sizeof(*v));
    v->fd = -1;
}

static int exfat_mount(exfat_vol_t *v, const char *dev_path, uint32_t init_dos_ts) {
    memset(v, 0, sizeof(*v));
    v->fd = -1;
    if (pthread_mutex_init(&v->mu, NULL) != 0) return -1;
    v->mu_init = 1;
    snprintf(v->dev_path, sizeof(v->dev_path), "%.63s", dev_path);

    v->fd = open(dev_path, O_RDWR | O_DIRECT);
    v->used_direct = 1;
    if (v->fd < 0) {
        v->fd = open(dev_path, O_RDWR);
        v->used_direct = 0;
    }
    if (v->fd < 0) {
        exfat_unmount(v);
        return -1;
    }

    v->io_buf_bytes = EXFAT_STAGE_BYTES;
    v->io_buf = (unsigned char *)exfat_alloc_aligned(v->io_buf_bytes);
    if (!v->io_buf) { exfat_unmount(v); return -1; }

    if (exfat_pread_aligned(v, v->io_buf, 4096U, 0ULL) != 0) {
        exfat_unmount(v);
        return -1;
    }
    const unsigned char *vbr = v->io_buf;
    if (memcmp(vbr + 3, "EXFAT   ", 8) != 0 || vbr[510] != 0x55U || vbr[511] != 0xAAU) {
        exfat_unmount(v);
        return -1;
    }

    uint8_t sec_shift = vbr[108];
    uint8_t clu_shift = vbr[109];
    uint8_t num_fats  = vbr[110];
    if (sec_shift < 9U || sec_shift > 12U || clu_shift > (uint8_t)(25U - sec_shift) ||
        (num_fats != 1U && num_fats != 2U)) {
        exfat_unmount(v);
        return -1;
    }
    v->sec_shift       = sec_shift;
    v->clu_shift       = clu_shift;
    v->sec_bytes       = 1U << sec_shift;
    v->clu_bytes       = 1U << (sec_shift + clu_shift);
    v->fat_offset_sec  = ex_le32(vbr + 80);
    v->fat_len_sec     = ex_le32(vbr + 84);
    v->heap_offset_sec = ex_le32(vbr + 88);
    v->clu_count       = ex_le32(vbr + 92);
    v->root_cluster    = ex_le32(vbr + 96);
    v->num_fats        = num_fats;
    uint16_t vol_flags = ex_le16(vbr + 106);
    v->active_fat      = (num_fats == 2U && (vol_flags & 1U)) ? 1U : 0U;

    uint64_t vol_len_sec = ex_le64(vbr + 72);
    uint64_t fat_end_sec = (uint64_t)v->fat_offset_sec + (uint64_t)v->fat_len_sec * (uint64_t)v->num_fats;
    uint64_t fat_bytes   = (uint64_t)v->fat_len_sec * (uint64_t)v->sec_bytes;
    uint64_t need_fat_b  = ((uint64_t)v->clu_count + 2ULL) * 4ULL;
    uint64_t heap_end_sec = (uint64_t)v->heap_offset_sec + ((uint64_t)v->clu_count << v->clu_shift);
    if (v->fat_offset_sec < 24U || v->fat_len_sec == 0U ||
        (uint64_t)v->heap_offset_sec < fat_end_sec ||
        fat_bytes < need_fat_b ||
        v->clu_count < 16U || v->clu_count > 0xFFFFFFF5U ||
        (vol_len_sec > 0ULL && vol_len_sec < heap_end_sec) ||
        v->root_cluster < 2U || (uint64_t)v->root_cluster >= (uint64_t)v->clu_count + 2ULL) {
        exfat_unmount(v);
        return -1;
    }

    /* Load root directory cluster chain (kept on v for cluster-spanning subdir updates) */
    if (exfat_load_chain(v, v->root_cluster, 0, 0ULL, &v->root_clusters, &v->root_num_clusters) != 0) {
        exfat_unmount(v);
        return -1;
    }
    v->root_cap_clusters = v->root_num_clusters;

    /* Scan root directory for Allocation Bitmap (0x81) and /A7IV_RAW */
    exfat_dir_hit_t dir_hit;
    uint32_t bm_first = 0U;
    uint64_t bm_len   = 0ULL;
    if (exfat_scan_dir(v, v->root_clusters, v->root_num_clusters, EXFAT_DIR_NAME, &dir_hit, NULL, &bm_first, &bm_len) != 0 ||
        bm_first < 2U || bm_len == 0ULL || bm_len > EXFAT_MAX_BM_BYTES) {
        exfat_unmount(v);
        return -1;
    }

    uint64_t min_bm = ((uint64_t)v->clu_count + 7ULL) / 8ULL;
    if (bm_len < min_bm) {
        exfat_unmount(v);
        return -1;
    }
    v->bm_bytes = bm_len;
    if (exfat_load_chain(v, bm_first, 0, bm_len, &v->bm_clusters, &v->bm_num_clusters) != 0 ||
        (uint64_t)v->bm_num_clusters * (uint64_t)v->clu_bytes < bm_len) {
        exfat_unmount(v);
        return -1;
    }
    v->bm_data = (unsigned char *)calloc(1U, (size_t)bm_len);
    v->bm_num_pages = (uint32_t)((bm_len + 4095ULL) / 4096ULL);
    v->bm_dirty_pages = (unsigned char *)calloc(1U, v->bm_num_pages);
    if (!v->bm_data || !v->bm_dirty_pages) {
        exfat_unmount(v);
        return -1;
    }

    /* Read Allocation Bitmap into RAM */
    uint64_t bm_pos = 0ULL;
    for (uint32_t i = 0U; i < v->bm_num_clusters && bm_pos < bm_len; ++i) {
        uint64_t rem = bm_len - bm_pos;
        uint32_t take = (rem > (uint64_t)v->clu_bytes) ? v->clu_bytes : (uint32_t)rem;
        if (exfat_meta_read(v, exfat_cluster_off(v, v->bm_clusters[i]), v->bm_data + bm_pos, take) != 0) {
            exfat_unmount(v);
            return -1;
        }
        bm_pos += (uint64_t)take;
    }

    /* Open or create /A7IV_RAW subdirectory */
    if (dir_hit.found) {
        if (!(dir_hit.attrs & 0x10U) || dir_hit.first_cluster < 2U) {
            /* Refuse to create duplicate entry if a regular file or invalid dir named A7IV_RAW exists */
            exfat_unmount(v);
            return -1;
        }
        int nfc = (dir_hit.stream_flags & 0x02U) ? 1 : 0;
        if (exfat_load_chain(v, dir_hit.first_cluster, nfc, dir_hit.data_len,
                             &v->dir_clusters, &v->dir_num_clusters) != 0) {
            exfat_unmount(v);
            return -1;
        }
        v->dir_cap_clusters   = v->dir_num_clusters;
        v->dir_root_clu_idx   = dir_hit.dir_clu_idx;
        v->dir_root_entry_idx = dir_hit.entry_idx;
        v->dir_root_sec_count = dir_hit.sec_count;
    } else {
        uint32_t dclu = 0U;
        if (exfat_alloc_run_locked(v, 1U, &dclu) != 1U ||
            exfat_zero_cluster(v, dclu) != 0 ||
            exfat_fat_set_one(v, dclu, 0xFFFFFFFFU) != 0 ||
            exfat_bm_flush_locked(v, NULL) != 0) {
            exfat_unmount(v);
            return -1;
        }
        (void)fdatasync(v->fd);
        unsigned char dir_set[96];
        uint32_t nents = exfat_build_entry_set(dir_set, sizeof(dir_set), EXFAT_DIR_NAME,
                                               0x0010U, dclu, (uint64_t)v->clu_bytes, init_dos_ts);
        if (nents != 3U ||
            exfat_dir_insert_set(v, &v->root_clusters, &v->root_num_clusters, &v->root_cap_clusters, 0,
                                 dir_set, nents, &v->dir_root_clu_idx, &v->dir_root_entry_idx) != 0) {
            exfat_unmount(v);
            return -1;
        }
        v->dir_root_sec_count = 2U;
        (void)fdatasync(v->fd);
        v->dir_clusters = (uint32_t *)malloc(8U * sizeof(uint32_t));
        if (!v->dir_clusters) {
            exfat_unmount(v);
            return -1;
        }
        v->dir_clusters[0]  = dclu;
        v->dir_num_clusters = 1U;
        v->dir_cap_clusters = 8U;
    }

    v->mounted = 1;
    return 0;
}

static uint64_t exfat_count_free_bytes(exfat_vol_t *v) {
    if (!v) return 0ULL;
    pthread_mutex_lock(&v->mu);
    if (!v->mounted || !v->bm_data) {
        pthread_mutex_unlock(&v->mu);
        return 0ULL;
    }
    uint32_t free_clus = 0U;
    uint32_t full_bytes = v->clu_count >> 3;
    for (uint32_t b = 0U; b < full_bytes; ++b) {
        uint8_t x = (uint8_t)(~v->bm_data[b]);
        free_clus += (uint32_t)__builtin_popcount((unsigned int)x);
    }
    for (uint32_t i = full_bytes << 3; i < v->clu_count; ++i) {
        if (!exfat_bm_is_used(v, i + 2U)) ++free_clus;
    }
    uint64_t res = (uint64_t)free_clus * (uint64_t)v->clu_bytes;
    pthread_mutex_unlock(&v->mu);
    return res;
}

static const char *exfat_basename(const char *path) {
    if (!path) return "";
    const char *s = strrchr(path, '/');
    return s ? (s + 1) : path;
}

static uint32_t exfat_next_clip_num(exfat_vol_t *v) {
    if (!v || !v->mounted) return 1U;
    pthread_mutex_lock(&v->mu);
    uint32_t max_n = 0U;
    (void)exfat_scan_dir(v, v->dir_clusters, v->dir_num_clusters, NULL, NULL, &max_n, NULL, NULL);
    pthread_mutex_unlock(&v->mu);
    return (max_n < 999999U) ? (max_n + 1U) : 1U;
}

/* ---------- Remove File inside /A7IV_RAW ---------- */
static int exfat_remove(exfat_vol_t *v, const char *path) {
    if (!v || !v->mounted) return -1;
    if (__atomic_load_n(&v->io_aborted, __ATOMIC_ACQUIRE)) return -EIO;
    const char *base = exfat_basename(path);
    if (!base[0]) return -1;

    pthread_mutex_lock(&v->mu);
    for (int i = 0; i < EXFAT_MAX_OPEN_FILES; ++i) {
        if (v->files[i].in_use && exfat_ascii_ieq(v->files[i].name, base)) {
            pthread_mutex_unlock(&v->mu);
            return -EBUSY;
        }
    }

    exfat_dir_hit_t hit;
    if (exfat_scan_dir(v, v->dir_clusters, v->dir_num_clusters, base, &hit, NULL, NULL, NULL) != 0 || !hit.found) {
        pthread_mutex_unlock(&v->mu);
        return -ENOENT;
    }
    if (hit.attrs & 0x10U) {
        pthread_mutex_unlock(&v->mu);
        return -EISDIR;
    }

    /* Crash-safe order:
     *   1. Mark all (1 + sec_count) directory entries deleted (clear bit 7 InUse, never 0x00) + fdatasync
     *   2. Stream-walk cluster chain with O(1) RAM (no malloc) and clear Allocation Bitmap bits
     *   3. Flush Allocation Bitmap + fdatasync */
    uint32_t slots_per_clu = v->clu_bytes / 32U;
    uint32_t ci = hit.dir_clu_idx;
    uint32_t si = hit.entry_idx;
    uint32_t total = 1U + (uint32_t)hit.sec_count;
    for (uint32_t k = 0U; k < total; ++k) {
        if (ci >= v->dir_num_clusters) {
            pthread_mutex_unlock(&v->mu);
            return -EIO;
        }
        uint64_t eoff = exfat_cluster_off(v, v->dir_clusters[ci]) + (uint64_t)si * 32ULL;
        unsigned char b0 = 0U;
        if (exfat_meta_read(v, eoff, &b0, 1U) != 0) {
            pthread_mutex_unlock(&v->mu);
            return -EIO;
        }
        b0 &= 0x7FU;
        if (b0 == 0U) b0 = 0x05U;
        if (exfat_meta_write(v, eoff, &b0, 1U) != 0) {
            pthread_mutex_unlock(&v->mu);
            return -EIO;
        }
        if (++si >= slots_per_clu) {
            si = 0U;
            ++ci;
        }
    }
    (void)fdatasync(v->fd);

    int chain_rc = 0;
    if (hit.first_cluster >= 2U && hit.data_len > 0ULL) {
        uint64_t max_clu = (uint64_t)v->clu_count + 2ULL;
        uint64_t expected64 = (hit.data_len + (uint64_t)v->clu_bytes - 1ULL) / (uint64_t)v->clu_bytes;
        if (expected64 > (uint64_t)v->clu_count) {
            chain_rc = -EIO;
        } else if (hit.stream_flags & 0x02U) {
            if ((uint64_t)hit.first_cluster + expected64 > max_clu) {
                chain_rc = -EIO;
            } else {
                for (uint64_t i = 0ULL; i < expected64; ++i) {
                    exfat_bm_mark(v, hit.first_cluster + (uint32_t)i, 0);
                }
            }
        } else {
            uint32_t cur = hit.first_cluster;
            uint32_t limit = (uint32_t)expected64 + 64U;
            if (limit > v->clu_count) limit = v->clu_count;
            uint32_t walked = 0U;
            int hit_eoc = 0;
            while ((uint64_t)cur >= 2ULL && (uint64_t)cur < max_clu && walked < limit) {
                exfat_bm_mark(v, cur, 0);
                ++walked;
                uint32_t nxt = 0U;
                if (exfat_fat_get(v, cur, &nxt) != 0) { chain_rc = -EIO; break; }
                if (nxt >= 0xFFFFFFF8U) { hit_eoc = 1; break; }
                if (nxt == 0xFFFFFFF7U || nxt < 2U || (uint64_t)nxt >= max_clu) { chain_rc = -EIO; break; }
                cur = nxt;
            }
            if (!hit_eoc && walked == limit && chain_rc == 0) chain_rc = -EIO;
        }
    }

    int rc = exfat_bm_flush_locked(v, NULL);
    if (rc == 0) (void)fdatasync(v->fd);
    pthread_mutex_unlock(&v->mu);
    return (rc != 0) ? rc : chain_rc;
}

/* ---------- Streaming File Open / Write / Seek / Truncate / Close ---------- */
static int exfat_file_lookup_cluster(const exfat_file_t *f, uint32_t c_idx,
                                     uint32_t *out_phys, uint32_t *out_contig) {
    if (!f || f->num_extents == 0U || c_idx >= f->num_clusters) return -1;
    /* O(1) fast path for sequential tail writes */
    const exfat_extent_t *last = &f->extents[f->num_extents - 1U];
    if (c_idx >= last->log_start) {
        uint32_t delta = c_idx - last->log_start;
        if (delta < last->count) {
            if (out_phys)   *out_phys   = last->phys_first + delta;
            if (out_contig) *out_contig = last->count - delta;
            return 0;
        }
        return -1;
    }
    /* O(log E) binary search over ascending log_start extents */
    uint32_t lo = 0U, hi = f->num_extents - 1U;
    while (lo < hi) {
        uint32_t mid = lo + ((hi - lo) >> 1);
        const exfat_extent_t *e = &f->extents[mid];
        if (c_idx < e->log_start) {
            hi = mid;
        } else if (c_idx >= e->log_start + e->count) {
            lo = mid + 1U;
        } else {
            uint32_t delta = c_idx - e->log_start;
            if (out_phys)   *out_phys   = e->phys_first + delta;
            if (out_contig) *out_contig = e->count - delta;
            return 0;
        }
    }
    const exfat_extent_t *e = &f->extents[lo];
    if (c_idx >= e->log_start && c_idx < e->log_start + e->count) {
        uint32_t delta = c_idx - e->log_start;
        if (out_phys)   *out_phys   = e->phys_first + delta;
        if (out_contig) *out_contig = e->count - delta;
        return 0;
    }
    return -1;
}

static void exfat_file_trim_locked(exfat_vol_t *v, exfat_file_t *f, uint32_t target_clus) {
    while (f->num_clusters > target_clus && f->num_extents > 0U) {
        exfat_extent_t *e = &f->extents[f->num_extents - 1U];
        uint32_t excess = f->num_clusters - target_clus;
        uint32_t drop = (excess < e->count) ? excess : e->count;
        uint32_t start_c = e->phys_first + (e->count - drop);
        for (uint32_t k = 0U; k < drop; ++k) {
            exfat_bm_mark(v, start_c + k, 0);
        }
        e->count -= drop;
        f->num_clusters -= drop;
        if (e->count == 0U) {
            f->num_extents--;
        }
    }
}

static int exfat_file_ensure_clusters(exfat_vol_t *v, exfat_file_t *f, uint64_t target_end) {
    uint32_t need_clus = (uint32_t)((target_end + (uint64_t)v->clu_bytes - 1ULL) / (uint64_t)v->clu_bytes);
    if (need_clus <= f->num_clusters) return 0;

    pthread_mutex_lock(&v->mu);
    while (f->num_clusters < need_clus) {
        uint32_t want = need_clus - f->num_clusters;
        uint32_t first = 0U;
        uint32_t got = exfat_alloc_run_locked(v, want, &first);
        if (got == 0U) {
            pthread_mutex_unlock(&v->mu);
            return -ENOSPC;
        }
        /* Coalesce directly into previous extent when physically contiguous (O(1) RAM!) */
        if (f->num_extents > 0U) {
            exfat_extent_t *last = &f->extents[f->num_extents - 1U];
            if (last->phys_first + last->count == first) {
                last->count += got;
                f->num_clusters += got;
                continue;
            }
        }
        if (f->num_extents == f->cap_extents) {
            uint32_t ncap = (f->cap_extents > 0U) ? (f->cap_extents * 2U) : 16U;
            exfat_extent_t *na = (exfat_extent_t *)realloc(f->extents, (size_t)ncap * sizeof(exfat_extent_t));
            if (!na) {
                for (uint32_t k = 0U; k < got; ++k) exfat_bm_mark(v, first + k, 0);
                pthread_mutex_unlock(&v->mu);
                return -ENOMEM;
            }
            f->extents = na;
            f->cap_extents = ncap;
        }
        exfat_extent_t *ne = &f->extents[f->num_extents++];
        ne->log_start  = f->num_clusters;
        ne->phys_first = first;
        ne->count      = got;
        f->num_clusters += got;
    }
    pthread_mutex_unlock(&v->mu);
    return 0;
}

/* Write a sector-aligned buffer starting at sector-aligned logical offset `lpos`.
 * Zero-copy O_DIRECT whenever `src` is 4K-aligned; splits only at non-contiguous extent boundaries. */
static int exfat_file_pwrite_aligned_runs(exfat_vol_t *v, exfat_file_t *f,
                                          uint64_t lpos, const unsigned char *src, uint32_t len) {
    if (len == 0U) return 0;
    if (exfat_file_ensure_clusters(v, f, lpos + (uint64_t)len) != 0) return -1;

    uint32_t done = 0U;
    while (done < len) {
        uint64_t cur = lpos + (uint64_t)done;
        uint32_t c_idx = (uint32_t)(cur / (uint64_t)v->clu_bytes);
        uint32_t c_off = (uint32_t)(cur % (uint64_t)v->clu_bytes);
        uint32_t phys_c = 0U, contig = 0U;
        if (exfat_file_lookup_cluster(f, c_idx, &phys_c, &contig) != 0 || contig == 0U) return -1;

        uint64_t run_bytes = (uint64_t)contig * (uint64_t)v->clu_bytes - (uint64_t)c_off;
        uint32_t take = (run_bytes < (uint64_t)(len - done)) ? (uint32_t)run_bytes : (len - done);
        uint64_t disk_off = exfat_cluster_off(v, phys_c) + (uint64_t)c_off;

        if (((uintptr_t)(src + done) & 4095U) == 0U && (take & (v->sec_bytes - 1U)) == 0U) {
            if (exfat_pwrite_aligned(v, src + done, take, disk_off) != 0) return -1;
        } else {
            /* Unaligned source pointer fallback via 4K-aligned stage_buf (memmove safe if aliased) */
            uint32_t sub = 0U;
            while (sub < take) {
                uint32_t chunk = take - sub;
                if (chunk > EXFAT_STAGE_BYTES) chunk = EXFAT_STAGE_BYTES;
                memmove(f->stage_buf, src + done + sub, chunk);
                if (exfat_pwrite_aligned(v, f->stage_buf, chunk, disk_off + sub) != 0) return -1;
                sub += chunk;
            }
        }
        done += take;
    }
    return 0;
}

/* Read arbitrary byte range from an open file across cluster/extent boundaries (safe even when clu_bytes < 4096). */
static int exfat_file_pread_range(exfat_vol_t *v, const exfat_file_t *f, uint64_t lpos,
                                  unsigned char *dst, uint32_t len) {
    uint32_t done = 0U;
    while (done < len) {
        uint64_t cur = lpos + (uint64_t)done;
        uint32_t c_idx = (uint32_t)(cur / (uint64_t)v->clu_bytes);
        uint32_t c_off = (uint32_t)(cur % (uint64_t)v->clu_bytes);
        uint32_t phys_c = 0U, contig = 0U;
        if (exfat_file_lookup_cluster(f, c_idx, &phys_c, &contig) != 0 || contig == 0U) return -1;
        uint64_t run_bytes = (uint64_t)contig * (uint64_t)v->clu_bytes - (uint64_t)c_off;
        uint32_t take = (run_bytes < (uint64_t)(len - done)) ? (uint32_t)run_bytes : (len - done);
        uint64_t doff = exfat_cluster_off(v, phys_c) + (uint64_t)c_off;
        pthread_mutex_lock(&v->mu);
        int rc = exfat_meta_read(v, doff, dst + done, take);
        pthread_mutex_unlock(&v->mu);
        if (rc != 0) return -1;
        done += take;
    }
    return 0;
}

static int exfat_file_flush_stage(exfat_vol_t *v, exfat_file_t *f) {
    if (f->stage_len == 0U) return 0;
    uint32_t align = (v->sec_bytes > 4096U) ? v->sec_bytes : 4096U;
    uint32_t pad_len = (f->stage_len + align - 1U) & ~(align - 1U);
    if (pad_len > EXFAT_STAGE_BYTES) pad_len = EXFAT_STAGE_BYTES;
    if (pad_len > f->stage_len) {
        if (f->stage_base + (uint64_t)f->stage_len < f->file_size) {
            /* Overwriting earlier bytes inside an existing file: preserve untouched tail of last block */
            uint32_t last_blk_off = f->stage_len & ~(align - 1U);
            uint32_t valid_in_blk = f->stage_len - last_blk_off;
            uint64_t tail_lpos = f->stage_base + (uint64_t)last_blk_off;
            if (exfat_file_ensure_clusters(v, f, tail_lpos + (uint64_t)align) != 0) return -1;
            unsigned char *tmp = (unsigned char *)exfat_alloc_aligned(align);
            if (!tmp) return -1;
            int rrc = exfat_file_pread_range(v, f, tail_lpos, tmp, align);
            if (rrc == 0) {
                memcpy(f->stage_buf + f->stage_len, tmp + valid_in_blk, pad_len - f->stage_len);
            }
            free(tmp);
            if (rrc != 0) return -1;
        } else {
            memset(f->stage_buf + f->stage_len, 0, pad_len - f->stage_len);
        }
    }
    if (exfat_file_pwrite_aligned_runs(v, f, f->stage_base, f->stage_buf, pad_len) != 0) return -1;
    f->stage_len = 0U;
    return 0;
}

/* Pre-planned lock-free O_DIRECT write runs for pipelined writers. */
#define EXFAT_MAX_PLAN_RUNS 64U

typedef struct {
    uint64_t disk_off;
    uint32_t src_off;
    uint32_t len;
} exfat_io_run_t;

typedef struct {
    uint32_t       num_runs;
    uint32_t       total_len;
    exfat_io_run_t runs[EXFAT_MAX_PLAN_RUNS];
} exfat_io_plan_t;

static int exfat_plan_aligned_write(exfat_vol_t *v, uint64_t fd, uint32_t len, exfat_io_plan_t *out) {
    if (!v || !v->mounted || !out || fd == 0ULL || fd > (uint64_t)EXFAT_MAX_OPEN_FILES) return -EINVAL;
    exfat_file_t *f = &v->files[fd - 1ULL];
    if (!f->in_use || f->read_only) return -EINVAL;
    uint32_t align = (v->sec_bytes > 4096U) ? v->sec_bytes : 4096U;
    if (len == 0U || f->stage_len != 0U ||
        (f->cur_pos & ((uint64_t)align - 1ULL)) != 0ULL ||
        (len & (align - 1U)) != 0ULL) {
        return -EINVAL;
    }
    uint64_t lpos = f->cur_pos;
    if (exfat_file_ensure_clusters(v, f, lpos + (uint64_t)len) != 0) return -ENOSPC;

    out->num_runs  = 0U;
    out->total_len = len;
    uint32_t done = 0U;
    while (done < len) {
        if (out->num_runs >= EXFAT_MAX_PLAN_RUNS) return -E2BIG;
        uint64_t cur = lpos + (uint64_t)done;
        uint32_t c_idx = (uint32_t)(cur / (uint64_t)v->clu_bytes);
        uint32_t c_off = (uint32_t)(cur % (uint64_t)v->clu_bytes);
        uint32_t phys_c = 0U, contig = 0U;
        if (exfat_file_lookup_cluster(f, c_idx, &phys_c, &contig) != 0 || contig == 0U) return -EIO;

        uint64_t run_bytes = (uint64_t)contig * (uint64_t)v->clu_bytes - (uint64_t)c_off;
        uint32_t take = (run_bytes < (uint64_t)(len - done)) ? (uint32_t)run_bytes : (len - done);
        if ((take & (align - 1U)) != 0U) return -EINVAL;
        exfat_io_run_t *r = &out->runs[out->num_runs++];
        r->disk_off = exfat_cluster_off(v, phys_c) + (uint64_t)c_off;
        r->src_off  = done;
        r->len      = take;
        done += take;
    }

    f->cur_pos += (uint64_t)len;
    if (f->cur_pos > f->file_size) f->file_size = f->cur_pos;
    return 0;
}

static int exfat_exec_io_plan(exfat_vol_t *v, const exfat_io_plan_t *plan, const void *buf) {
    if (!v || !v->mounted || !plan || !buf) return -1;
    if (((uintptr_t)buf & 4095U) != 0U) return -1;
    const unsigned char *src = (const unsigned char *)buf;
    for (uint32_t i = 0U; i < plan->num_runs; ++i) {
        const exfat_io_run_t *r = &plan->runs[i];
        if (exfat_pwrite_aligned(v, src + r->src_off, r->len, r->disk_off) != 0) return -1;
    }
    return 0;
}

static int exfat_open(exfat_vol_t *v, const char *path, uint64_t *fd_out, int flags, uint32_t dos_ts) {
    if (!v || !v->mounted || !fd_out) return -1;
    const char *base = exfat_basename(path);
    if (!base[0] || strlen(base) > 60U) return -EINVAL;

    if (flags == 1) {
        /* Read-only existence probe */
        pthread_mutex_lock(&v->mu);
        exfat_dir_hit_t hit;
        int ok = (exfat_scan_dir(v, v->dir_clusters, v->dir_num_clusters, base, &hit, NULL, NULL, NULL) == 0 && hit.found);
        pthread_mutex_unlock(&v->mu);
        if (!ok) return -ENOENT;
        *fd_out = 0x1000ULL; /* Dummy read handle */
        return 0;
    }

    /* Delete any pre-existing file of same name before creating fresh */
    int rm_rc = exfat_remove(v, base);
    if (rm_rc != 0 && rm_rc != -ENOENT) return rm_rc;

    pthread_mutex_lock(&v->mu);
    for (int i = 0; i < EXFAT_MAX_OPEN_FILES; ++i) {
        if (v->files[i].in_use && exfat_ascii_ieq(v->files[i].name, base)) {
            pthread_mutex_unlock(&v->mu);
            return -EBUSY;
        }
    }
    int slot = -1;
    for (int i = 0; i < EXFAT_MAX_OPEN_FILES; ++i) {
        if (!v->files[i].in_use) { slot = i; break; }
    }
    if (slot < 0) {
        pthread_mutex_unlock(&v->mu);
        return -EMFILE;
    }
    exfat_file_t *f = &v->files[slot];
    memset(f, 0, sizeof(*f));
    f->stage_buf = (unsigned char *)exfat_alloc_aligned(EXFAT_STAGE_BYTES);
    if (!f->stage_buf) {
        pthread_mutex_unlock(&v->mu);
        return -ENOMEM;
    }
    f->in_use = 1;
    f->dos_ts = dos_ts;
    snprintf(f->name, sizeof(f->name), "%.60s", base);
    pthread_mutex_unlock(&v->mu);

    *fd_out = (uint64_t)(slot + 1);
    return 0;
}

static int exfat_write(exfat_vol_t *v, uint64_t fd, const void *buf, uint32_t len) {
    if (!v || !v->mounted || fd == 0ULL || fd > (uint64_t)EXFAT_MAX_OPEN_FILES) return -1;
    exfat_file_t *f = &v->files[fd - 1ULL];
    if (!f->in_use || f->read_only) return -1;
    if (len == 0U) return 0;

    const unsigned char *src = (const unsigned char *)buf;
    uint32_t align = (v->sec_bytes > 4096U) ? v->sec_bytes : 4096U;

    /* Zero-fill any sparse gap if caller seeked past EOF before writing */
    if (f->cur_pos > f->file_size) {
        if (exfat_file_flush_stage(v, f) != 0) return -1;
        uint64_t hole_target = f->cur_pos;
        f->cur_pos = f->file_size;
        static const unsigned char zeros[4096] = { 0 };
        while (f->cur_pos < hole_target) {
            uint64_t gap = hole_target - f->cur_pos;
            uint32_t zlen = (gap > sizeof(zeros)) ? (uint32_t)sizeof(zeros) : (uint32_t)gap;
            if (exfat_write(v, fd, zeros, zlen) < 0) return -1;
        }
    }

    /* Fast path: aligned cursor, no pending stage, 4K-aligned source & aligned length */
    if (f->stage_len == 0U && (f->cur_pos & ((uint64_t)align - 1ULL)) == 0ULL &&
        ((uintptr_t)src & 4095U) == 0U && (len & (align - 1U)) == 0U) {
        if (exfat_file_pwrite_aligned_runs(v, f, f->cur_pos, src, len) != 0) return -1;
        f->cur_pos += (uint64_t)len;
        if (f->cur_pos > f->file_size) f->file_size = f->cur_pos;
        return (int)len;
    }

    /* General path: accumulate into 64 KiB aligned stage buffer, flushing full aligned blocks */
    uint32_t done = 0U;
    while (done < len) {
        if (f->stage_len == 0U) {
            uint64_t base = f->cur_pos & ~((uint64_t)align - 1ULL);
            uint32_t lead = (uint32_t)(f->cur_pos - base);
            if (lead != 0U) {
                /* Read-modify-write partial head block across cluster boundaries */
                if (exfat_file_ensure_clusters(v, f, base + align) != 0) return -1;
                if (exfat_file_pread_range(v, f, base, f->stage_buf, align) != 0) return -1;
            }
            f->stage_base = base;
            f->stage_len  = lead;
        }

        /* If we are now at an aligned boundary with empty stage and large aligned remainder, go fast */
        if (f->stage_len == 0U && (f->cur_pos & ((uint64_t)align - 1ULL)) == 0ULL &&
            ((uintptr_t)(src + done) & 4095U) == 0U && (len - done) >= align) {
            uint32_t bulk = (len - done) & ~(align - 1U);
            if (exfat_file_pwrite_aligned_runs(v, f, f->cur_pos, src + done, bulk) != 0) return -1;
            done += bulk;
            f->cur_pos += (uint64_t)bulk;
            if (f->cur_pos > f->file_size) f->file_size = f->cur_pos;
            continue;
        }

        uint32_t prev_stage_len = f->stage_len;
        uint32_t space = EXFAT_STAGE_BYTES - prev_stage_len;
        uint32_t take = (len - done < space) ? (len - done) : space;
        memcpy(f->stage_buf + prev_stage_len, src + done, take);
        uint32_t new_stage_len = prev_stage_len + take;

        if (new_stage_len == EXFAT_STAGE_BYTES) {
            if (exfat_file_pwrite_aligned_runs(v, f, f->stage_base, f->stage_buf, EXFAT_STAGE_BYTES) != 0) {
                return -1;
            }
            f->stage_len = 0U;
        } else {
            f->stage_len = new_stage_len;
        }
        done += take;
        f->cur_pos += (uint64_t)take;
        if (f->cur_pos > f->file_size) f->file_size = f->cur_pos;
    }
    return (int)len;
}

static int exfat_seek(exfat_vol_t *v, uint64_t fd, int64_t offset, int32_t whence, uint64_t *out_pos) {
    if (!v || !v->mounted || fd == 0ULL || fd > (uint64_t)EXFAT_MAX_OPEN_FILES) return -1;
    exfat_file_t *f = &v->files[fd - 1ULL];
    if (!f->in_use) return -1;
    if (exfat_file_flush_stage(v, f) != 0) return -1;

    int64_t target = 0;
    if (whence == 0)      target = offset;
    else if (whence == 1) target = (int64_t)f->cur_pos + offset;
    else if (whence == 2) target = (int64_t)f->file_size + offset;
    else return -EINVAL;
    if (target < 0) return -EINVAL;

    f->cur_pos = (uint64_t)target;
    if (out_pos) *out_pos = f->cur_pos;
    return 0;
}

static int exfat_truncate(exfat_vol_t *v, uint64_t fd, uint64_t new_size) {
    if (!v || !v->mounted || fd == 0ULL || fd > (uint64_t)EXFAT_MAX_OPEN_FILES) return -EINVAL;
    exfat_file_t *f = &v->files[fd - 1ULL];
    if (!f->in_use || f->read_only) return -EINVAL;
    if (exfat_file_flush_stage(v, f) != 0) return -EIO;
    if (new_size > f->file_size) return -EINVAL;
    f->file_size = new_size;
    if (f->cur_pos > new_size) f->cur_pos = new_size;
    uint32_t used_clus = (new_size > 0ULL)
                             ? (uint32_t)((new_size + (uint64_t)v->clu_bytes - 1ULL) / (uint64_t)v->clu_bytes)
                             : 0U;
    pthread_mutex_lock(&v->mu);
    exfat_file_trim_locked(v, f, used_clus);
    pthread_mutex_unlock(&v->mu);
    return 0;
}

static int exfat_close(exfat_vol_t *v, uint64_t fd) {
    if (!v || !v->mounted) return -1;
    if (fd == 0x1000ULL) return 0; /* Dummy read-probe handle */
    if (fd == 0ULL || fd > (uint64_t)EXFAT_MAX_OPEN_FILES) return -1;

    exfat_file_t *f = &v->files[fd - 1ULL];
    if (!f->in_use) return -1;

    if (__atomic_load_n(&v->io_aborted, __ATOMIC_ACQUIRE)) {
        /* Device failed or was hot-unplugged: release memory only, NEVER write FAT/Bitmap/dir entries. */
        pthread_mutex_lock(&v->mu);
        exfat_file_trim_locked(v, f, 0U);
        if (f->extents) free(f->extents);
        if (f->stage_buf) free(f->stage_buf);
        memset(f, 0, sizeof(*f));
        pthread_mutex_unlock(&v->mu);
        return -EIO;
    }

    int err = exfat_file_flush_stage(v, f);

    pthread_mutex_lock(&v->mu);
    /* Trim any unused pre-allocated clusters beyond file_size */
    uint32_t used_clus = (f->file_size > 0ULL)
                             ? (uint32_t)((f->file_size + (uint64_t)v->clu_bytes - 1ULL) / (uint64_t)v->clu_bytes)
                             : 0U;
    exfat_file_trim_locked(v, f, used_clus);

    int bm_flushed = 0;
    if (err == 0 && used_clus > 0U) {
        err = exfat_fat_commit_extents(v, f->extents, f->num_extents);
    }
    if (err == 0) {
        err = exfat_bm_flush_locked(v, f);
        if (err == 0) bm_flushed = 1;
    }
    if (err == 0) {
        /* Barrier: ensure FAT chain + Allocation Bitmap are durable before inserting directory entry */
        (void)fdatasync(v->fd);
        unsigned char eset[256];
        uint32_t first_c = (used_clus > 0U && f->num_extents > 0U) ? f->extents[0].phys_first : 0U;
        uint32_t nents = exfat_build_entry_set(eset, sizeof(eset), f->name, 0x0020U,
                                               first_c, f->file_size, f->dos_ts);
        if (nents == 0U ||
            exfat_dir_insert_set(v, &v->dir_clusters, &v->dir_num_clusters, &v->dir_cap_clusters,
                                 1, eset, nents, NULL, NULL) != 0) {
            err = -1;
        }
    }
    if (err != 0) {
        /* Roll back ALL allocated clusters on any close error so zero clusters leak in bitmap,
         * unless io_aborted is set (device already dead/unplugged -> skip disk I/O and fdatasync). */
        exfat_file_trim_locked(v, f, 0U);
        if (bm_flushed && !__atomic_load_n(&v->io_aborted, __ATOMIC_ACQUIRE)) {
            (void)exfat_bm_flush_locked(v, f);
            (void)fdatasync(v->fd);
        }
    } else if (!__atomic_load_n(&v->io_aborted, __ATOMIC_ACQUIRE)) {
        (void)fdatasync(v->fd);
    }

    if (f->extents) free(f->extents);
    if (f->stage_buf) free(f->stage_buf);
    memset(f, 0, sizeof(*f));
    pthread_mutex_unlock(&v->mu);
    return err;
}

#endif /* A7M4_RAW_REC_EXFAT_H */
