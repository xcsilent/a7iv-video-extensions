/*
 * ILCE-7M4 RAW Video Recorder — Timing, Serialization, SRAW Index & Ring Buffer Primitives.
 * Internal module included by raw_rec_plugin.c.
 */
#ifndef A7M4_RAW_REC_COMMON_H
#define A7M4_RAW_REC_COMMON_H

/* ---------- Common Timing, Serialization & Ring Primitives ---------- */
static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

/* Best-effort per-thread scheduling priority:
 *   - rt_prio > 0: tries low SCHED_RR priority (e.g. 2..3, far below Linux threadirqs SCHED_FIFO 50
 *     and watchdog, above SCHED_OTHER appFw UI/Wi-Fi) with automatic fallback to nice(fallback_nice).
 *   - rt_prio == 0: restores SCHED_OTHER + nice(fallback_nice). */
static int set_thread_prio(int rt_prio, int fallback_nice) {
    int rt_ok = 0;
#if defined(__linux__)
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    if (rt_prio > 0) {
        sp.sched_priority = rt_prio;
        if (pthread_setschedparam(pthread_self(), SCHED_RR, &sp) == 0) {
            rt_ok = 1;
        }
    } else {
        (void)pthread_setschedparam(pthread_self(), SCHED_OTHER, &sp);
    }
#else
    (void)rt_prio;
#endif
#ifdef SYS_gettid
    if (!rt_ok) {
        long tid = syscall(SYS_gettid);
        if (tid > 0L) (void)setpriority(PRIO_PROCESS, (id_t)tid, fallback_nice);
    }
#else
    (void)fallback_nice;
#endif
    return rt_ok;
}

/* Best-effort CPU affinity mask on quad-core CXD90057 Cortex-A53 (verified via /proc/interrupts):
 *   - CPU 0 (0x1): Sony system IRQs (hwtimer0, pcie_ep_int, liro-264, emmc, mmc2) & appFw
 *   - CPU 2 (0x4): Co-locate sd_writer_thread + xHCI USB IRQ 216 (yielded 519 MB/s concurrent!)
 *   - CPU 1|3 (0xA): Flexible 2-core pool for handle_rec + dmm_copy_thread (avoids CPU 0/2 while
 *     allowing immediate migration if a higher-prio Sony RT thread wakes on either CPU 1 or CPU 3).
 * Pass mask == 0 to restore all online CPUs. */
static void set_thread_cpu_mask(uint32_t mask) {
#if defined(__linux__)
    long ncpu = sysconf(_SC_NPROCESSORS_ONLN);
    if (ncpu < 4L) return;
    cpu_set_t cs;
    CPU_ZERO(&cs);
    if (mask == 0U) {
        for (int i = 0; i < (int)ncpu && i < CPU_SETSIZE; ++i) CPU_SET(i, &cs);
    } else {
        int any = 0;
        for (int i = 0; i < (int)ncpu && i < 32 && i < CPU_SETSIZE; ++i) {
            if (mask & (1U << i)) { CPU_SET(i, &cs); any = 1; }
        }
        if (!any) return;
    }
    (void)sched_setaffinity(0, sizeof(cs), &cs);
#else
    (void)mask;
#endif
}

static void set_pid_cpu_affinity(pid_t pid, uint32_t cpu_mask) {
#if defined(__linux__)
    if (pid <= 0) return;
    long ncpu = sysconf(_SC_NPROCESSORS_ONLN);
    if (ncpu < 4L) return;
    cpu_set_t cs;
    CPU_ZERO(&cs);
    if (cpu_mask == 0U) {
        for (int i = 0; i < (int)ncpu && i < CPU_SETSIZE; ++i) CPU_SET(i, &cs);
    } else {
        for (int i = 0; i < (int)ncpu && i < 32 && i < CPU_SETSIZE; ++i) {
            if (cpu_mask & (1U << i)) CPU_SET(i, &cs);
        }
    }
    (void)sched_setaffinity(pid, sizeof(cs), &cs);
#else
    (void)pid; (void)cpu_mask;
#endif
}

#if !RAWREC_ENABLE_INTERNAL_MEDIA
/* Locate a Linux kernel thread by /proc/<pid>/comm (e.g. "usb-storage") and optionally pin it
 * to `cpu_mask` + boost to SCHED_RR `rt_prio` (pass rt_prio==0 && cpu_mask==0 to restore). */
static pid_t find_kthread_by_comm(const char *target) {
#if defined(__linux__)
    DIR *dp = opendir("/proc");
    if (!dp) return -1;
    pid_t found = -1;
    struct dirent *de;
    while ((de = readdir(dp)) != NULL) {
        if (de->d_name[0] < '0' || de->d_name[0] > '9') continue;
        char path[64], comm[64];
        snprintf(path, sizeof(path), "/proc/%.16s/comm", de->d_name);
        int fd = open(path, O_RDONLY);
        if (fd < 0) continue;
        ssize_t n = read(fd, comm, sizeof(comm) - 1U);
        close(fd);
        if (n <= 0) continue;
        comm[n] = '\0';
        while (n > 0 && (comm[n - 1] == '\n' || comm[n - 1] == '\r')) comm[--n] = '\0';
        if (strcmp(comm, target) == 0) {
            int pval = 0;
            for (const char *q = de->d_name; *q >= '0' && *q <= '9'; ++q) {
                pval = pval * 10 + (*q - '0');
            }
            found = (pid_t)pval;
            break;
        }
    }
    closedir(dp);
    return found;
#else
    (void)target;
    return -1;
#endif
}

static int tune_pid_sched(pid_t pid, uint32_t cpu_mask, int rt_prio) {
#if defined(__linux__)
    if (pid <= 0) return 0;
    long ncpu = sysconf(_SC_NPROCESSORS_ONLN);
    if (ncpu >= 4L) {
        cpu_set_t cs;
        CPU_ZERO(&cs);
        if (cpu_mask == 0U) {
            for (int i = 0; i < (int)ncpu && i < CPU_SETSIZE; ++i) CPU_SET(i, &cs);
        } else {
            for (int i = 0; i < (int)ncpu && i < 32 && i < CPU_SETSIZE; ++i) {
                if (cpu_mask & (1U << i)) CPU_SET(i, &cs);
            }
        }
        (void)sched_setaffinity(pid, sizeof(cs), &cs);
    }
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    if (rt_prio > 0) {
        sp.sched_priority = rt_prio;
        return (sched_setscheduler(pid, SCHED_RR, &sp) == 0) ? 1 : 0;
    } else {
        (void)sched_setscheduler(pid, SCHED_OTHER, &sp);
        return 0;
    }
#else
    (void)pid; (void)cpu_mask; (void)rt_prio;
    return 0;
#endif
}

static void set_irq_affinity_mask(unsigned irq, const char *hex_mask, char *out_list, size_t out_sz) {
    if (out_list && out_sz > 0U) snprintf(out_list, out_sz, "na");
    char path[64];
    snprintf(path, sizeof(path), "/proc/irq/%u/smp_affinity", irq);
    int fd = open(path, O_WRONLY);
    if (fd >= 0) {
        (void)write(fd, hex_mask, strlen(hex_mask));
        close(fd);
    }
    if (out_list && out_sz > 0U) {
        snprintf(path, sizeof(path), "/proc/irq/%u/smp_affinity_list", irq);
        fd = open(path, O_RDONLY);
        if (fd >= 0) {
            ssize_t n = read(fd, out_list, out_sz - 1U);
            close(fd);
            if (n > 0) {
                out_list[n] = '\0';
                while (n > 0 && (out_list[n - 1] == '\n' || out_list[n - 1] == '\r' || out_list[n - 1] == ' ')) {
                    out_list[--n] = '\0';
                }
            }
        }
    }
}
#endif /* !RAWREC_ENABLE_INTERNAL_MEDIA */

/* Direct /dev/pcidma ioctl fast-path (verified from libsencore.so:sen_dma_transfer @ 0x13ee8..0x13f48):
 *   - Hardware Sensor/RDC RAW ring slots (0x05_xxxx_xxxx) are written directly by CP hardware DMA into
 *     uncached CP DDR, never by CP's CPU. Calling sen_dma_transfer() forces a synchronous OSAL IPC to CP
 *     (_Z20sen_control_cache_cpimj) to clean 8+ MiB of CP D-Cache + open/logrec/close on every call!
 *   - For direct CP DDR pixel slots outside CP DMM VA window [0xF000_0000, 0xFFFF_FFFF], issuing
 *     ioctl(pcidma_fd, 0x40185001, &req) on a persistent fd eliminates CP IPC + open/close overhead.
 *   - CP CPU-written structs (VFC, LMB IMU, MODE_PLAN, RING_SLOTS) continue using g_api.dma_transfer(). */
#define PCIDMA_IOCTL_XFER 0x40185001UL

typedef struct {
    uint8_t  byte0; /* 0 */
    uint8_t  chan;  /* 5 (sencore channel) */
    uint8_t  dir;   /* 0 = CP->AP, 1 = AP->CP */
    uint8_t  pad;   /* 0 */
    uint32_t len;
    uint64_t src;
    uint64_t dst;
} pcidma_req_t;

static int pcidma_addr_direct_ok(uint64_t cp_addr) {
    return (cp_addr < 0xF0000000ULL || cp_addr > 0xFFFFFFFFULL) ? 1 : 0;
}

static int fast_cp_ddr_read(int pcidma_fd, uint64_t cp_src, uint64_t ap_dst, uint32_t len) {
    if (pcidma_fd >= 0 && pcidma_addr_direct_ok(cp_src)) {
        pcidma_req_t req;
        req.byte0 = 0U;
        req.chan  = 5U;
        req.dir   = 0U;
        req.pad   = 0U;
        req.len   = len;
        req.src   = cp_src;
        req.dst   = ap_dst;
        if (ioctl(pcidma_fd, PCIDMA_IOCTL_XFER, &req) == 0) return 0;
    }
    return g_api.dma_transfer(0, cp_src, ap_dst, len);
}

static double now_sec(void) {
    return (double)now_ns() * 1e-9;
}

static uint64_t fnv1a_64(const unsigned char *p, size_t n) {
    uint64_t h = 14695981039346656037ULL;
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)p[i];
        h *= 1099511628211ULL;
    }
    return h;
}

static void put_u16_le(unsigned char *p, uint16_t v) {
    p[0] = (unsigned char)(v & 0xFFU);
    p[1] = (unsigned char)((v >> 8) & 0xFFU);
}

static void put_u32_le(unsigned char *p, uint32_t v) {
    p[0] = (unsigned char)(v & 0xFFU);
    p[1] = (unsigned char)((v >> 8) & 0xFFU);
    p[2] = (unsigned char)((v >> 16) & 0xFFU);
    p[3] = (unsigned char)((v >> 24) & 0xFFU);
}

static void put_u64_le(unsigned char *p, uint64_t v) {
    put_u32_le(p, (uint32_t)(v & 0xFFFFFFFFULL));
    put_u32_le(p + 4, (uint32_t)(v >> 32));
}

static void put_f32_le(unsigned char *p, float v) {
    uint32_t u = 0U;
    memcpy(&u, &v, sizeof(u));
    put_u32_le(p, u);
}

static uint32_t get_u32_le(const unsigned char *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint64_t get_u64_le(const unsigned char *p) {
    return (uint64_t)get_u32_le(p) | ((uint64_t)get_u32_le(p + 4) << 32);
}

static float get_f32_le(const unsigned char *p) {
    uint32_t u = get_u32_le(p);
    float v = 0.0f;
    memcpy(&v, &u, sizeof(v));
    return v;
}

static void *alloc_aligned_4k(size_t size) {
    void *p = NULL;
    if (posix_memalign(&p, 4096U, size) != 0) return NULL;
    return p;
}

/* True non-temporal AArch64 NEON streaming copy (ldnp + stnp):
 *   - ldnp avoids allocating 493 MB/s of source DMM pixels into shared L2 cache (keeps xHCI/PCIeDMAC hot)
 *   - stnp bypasses L1/L2 write-allocate on 64 MiB ring_mem
 *   - prfm pldl1strm feeds L1 streaming buffer ahead of ldnp on Cortex-A53 */
static void fast_stream_copy(unsigned char *dst, const unsigned char *src, size_t len) {
#if defined(__aarch64__)
    if (len < 256U) {
        memcpy(dst, src, len);
        return;
    }
    size_t lead = (16U - ((uintptr_t)dst & 15U)) & 15U;
    if (lead) {
        memcpy(dst, src, lead);
        dst += lead;
        src += lead;
        len -= lead;
    }
    size_t blocks = len >> 6; /* 64 B per iteration */
    if (blocks) {
        unsigned char *d = dst;
        const unsigned char *s = src;
        __asm__ volatile(
            "1:\n\t"
            "prfm pldl1strm, [%[s], #512]\n\t"
            "ldnp q0, q1, [%[s]]\n\t"
            "ldnp q2, q3, [%[s], #32]\n\t"
            "add %[s], %[s], #64\n\t"
            "stnp q0, q1, [%[d]]\n\t"
            "stnp q2, q3, [%[d], #32]\n\t"
            "add %[d], %[d], #64\n\t"
            "subs %[n], %[n], #1\n\t"
            "b.ne 1b\n\t"
            "dsb ishst\n\t"
            : [d] "+r"(d), [s] "+r"(s), [n] "+r"(blocks)
            :
            : "v0", "v1", "v2", "v3", "cc", "memory");
        dst = d;
        src = s;
        len &= 63U;
    }
    if (len) memcpy(dst, src, len);
#else
    memcpy(dst, src, len);
#endif
}

static void ring_push_bytes(unsigned char *ring_mem, size_t ring_bytes,
                            uint64_t pos, const unsigned char *src, size_t len) {
    size_t off = (size_t)(pos % (uint64_t)ring_bytes);
    size_t first = ring_bytes - off;
    if (first >= len) {
        memcpy(ring_mem + off, src, len);
    } else {
        memcpy(ring_mem + off, src, first);
        memcpy(ring_mem, src + first, len - first);
    }
}

static void ring_push_bytes_stream(unsigned char *ring_mem, size_t ring_bytes,
                                   uint64_t pos, const unsigned char *src, size_t len) {
    size_t off = (size_t)(pos % (uint64_t)ring_bytes);
    size_t first = ring_bytes - off;
    if (first >= len) {
        fast_stream_copy(ring_mem + off, src, len);
    } else {
        fast_stream_copy(ring_mem + off, src, first);
        fast_stream_copy(ring_mem, src + first, len - first);
    }
}

static uint64_t ring_fnv1a_64(const unsigned char *ring_mem, size_t ring_bytes,
                              uint64_t pos, size_t len) {
    uint64_t h = 14695981039346656037ULL;
    size_t off = (size_t)(pos % (uint64_t)ring_bytes);
    size_t first = ring_bytes - off;
    if (first > len) first = len;
    const unsigned char *p = ring_mem + off;
    for (size_t i = 0U; i < first; ++i) {
        h ^= (uint64_t)p[i];
        h *= 1099511628211ULL;
    }
    if (len > first) {
        size_t rem = len - first;
        for (size_t i = 0U; i < rem; ++i) {
            h ^= (uint64_t)ring_mem[i];
            h *= 1099511628211ULL;
        }
    }
    return h;
}

static void ring_push_zeros(unsigned char *ring_mem, size_t ring_bytes,
                            uint64_t pos, size_t len) {
    size_t off = (size_t)(pos % (uint64_t)ring_bytes);
    size_t first = ring_bytes - off;
    if (first >= len) {
        memset(ring_mem + off, 0, len);
    } else {
        memset(ring_mem + off, 0, first);
        memset(ring_mem, 0, len - first);
    }
}

#endif /* A7M4_RAW_REC_COMMON_H */
