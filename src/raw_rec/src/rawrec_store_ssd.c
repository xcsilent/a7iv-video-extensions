#ifndef A7M4_RAW_REC_STORE_SSD_H
#define A7M4_RAW_REC_STORE_SSD_H

#if !RAWREC_ENABLE_INTERNAL_MEDIA

#include <ctype.h>
#include <limits.h>
#include <sys/ioctl.h>
#include "rawrec_exfat.c"

/*
 * External USB-C SSD Storage Backend (RAWREC_ENABLE_INTERNAL_MEDIA == 0).
 *
 * Strongly decoupled from RAW Rec mode and Sony's libUsbControl / libInfraFsys:
 *   - Sole master switch: Setup > USB > SSD External Rec (persisted in /log/rawrec_ssd.bin
 *     with IEEE CRC32; default OFF so camera USB-C stays 100% stock Sink/Peripheral).
 *   - Hardware bring-up (verified live on ILCE-7M4 4.9.337-scel):
 *       * Beets DRP/Host: ioctl(/dev/usb/buspwr, 0xF20D, 2); Sink: ioctl(..., 1)
 *       * CC1/CC2 10 Gbps polarity:
 *           CC1 -> /proc/udm/usb_portMonitor "3", /proc/udm/fusb orientation=1
 *           CC2 -> /proc/udm/usb_portMonitor "4", /proc/udm/fusb orientation=0
 *       * DWC3 Host activation (zero /dev/usb/otgcore exclusive-lock conflict):
 *           /sys/devices/platform/soc/f1080000.usbs/f10c0000.usb/power/control = "on"
 *           /proc/udm/fusb <- "drd_flip" when extcon drd=0
 *       * NEVER touches /proc/usb_otg (stock Sony kernel bug in usb_otgcore.c:proc_read).
 *   - Scans /dev/sd[a-h] + partitions 1..15 (GPT/MBR + superfloppy fallback), tunes
 *     max_sectors_kb up to 1024 KiB, and writes .SRAW/.WAV via rawrec_exfat.c O_DIRECT.
 *   - Supports g_ssd_mock_root for full offline host testing of persistence, CC1/CC2,
 *     hotplug, suspend/resume, and UI snapshots.
 */

#define USB_BUSPWR_IOCTL_SET_ROLE 0x0000F20DUL
#define USB_BUSPWR_ROLE_SINK      1UL
#define USB_BUSPWR_ROLE_DRP_HOST  2UL
#define SSD_CLIP_DIR              "/A7IV_RAW"
#define SSD_NAME_MAX_CHARS        24U

#ifndef SYSLOG_ACTION_READ_ALL
#define SYSLOG_ACTION_READ_ALL    3
#endif
#ifndef SYSLOG_ACTION_SIZE_BUFFER
#define SYSLOG_ACTION_SIZE_BUFFER 10
#endif

#define RAWREC_SSD_CFG_MAGIC      0x52535344U /* "RSSD" */
#define RAWREC_SSD_CFG_VERSION    1U
#define RAWREC_SSD_CFG_PATH       "/log/rawrec_ssd.bin"
#define RAWREC_SSD_CFG_TMP        "/log/rawrec_ssd.tmp"

typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t enabled;
    uint32_t reserved[12];
    uint32_t crc32;
} rawrec_ssd_cfg_t;

_Static_assert(sizeof(rawrec_ssd_cfg_t) == 64U, "rawrec_ssd_cfg_t size");

typedef struct {
    int valid;
    int vbus_port1;
    int drd_host;
    int orientation;
    int ss_operation;
} ssd_fusb_info_t;

static pthread_mutex_t    g_ssd_mu = PTHREAD_MUTEX_INITIALIZER;
static const char        *g_ssd_mock_root = NULL;
static uint64_t           g_ssd_mock_boot_extra_ms = 0ULL;

static int                g_ssd_enabled          = 0;
static volatile int       g_ssd_want_enabled     = 0;
static volatile int       g_ssd_toggle_pending   = 0;
static ssd_state_t        g_ssd_state            = SSD_ST_OFF;
static uint8_t            g_ssd_cc_lane          = 0U;
static int                g_ssd_host_active      = 0;
static int                g_ssd_last_port_rc     = 0;
static int                g_ssd_last_start_rc    = 0;
static int                g_ssd_last_stop_rc     = 0;
static int                g_ssd_uasp_kmod_rc     = -ENOENT;
static uint32_t           g_ssd_host_reheals     = 0U;
static uint32_t           g_ssd_suspend_cnt      = 0U;
static uint64_t           g_ssd_rearm_mono_ms    = 0ULL;
static uint64_t           g_ssd_cc_retry_mono_ms = 0ULL;
static uint64_t           g_ssd_suspend_mono_ms  = 0ULL;
static uint64_t           g_ssd_suspend_delta_ms = 0ULL;
static raw_store_status_t g_ssd_status;
static int                g_ssd_status_init      = 0;
static exfat_vol_t        g_ssd_exfat;

/* Lock-free UI snapshot (seqlock for display_name + atomics for scalar fields) */
static volatile int       g_ssd_ui_enabled       = 0;
static volatile int       g_ssd_ui_state         = SSD_ST_OFF;
static volatile int       g_ssd_ui_ready         = 0;
static volatile int       g_ssd_ui_can_write     = 0;
static volatile int       g_ssd_ui_usb_mbps      = 0;
static volatile uint32_t  g_ssd_ui_speed_x100    = 0U;
static volatile int       g_ssd_ui_bench_failed  = 0;
static volatile int       g_ssd_ui_bench_pending = 0;
static volatile uint32_t  g_ssd_ui_name_seq      = 0U;
static char               g_ssd_ui_name[32]      = "";

static uint64_t ssd_mono_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000ULL + (uint64_t)ts.tv_nsec / 1000000ULL;
}

static uint64_t ssd_boottime_ms(void) {
    if (g_ssd_mock_root) {
        return ssd_mono_ms() + g_ssd_mock_boot_extra_ms;
    }
    struct timespec ts;
#ifdef CLOCK_BOOTTIME
    if (clock_gettime(CLOCK_BOOTTIME, &ts) == 0) {
        return (uint64_t)ts.tv_sec * 1000ULL + (uint64_t)ts.tv_nsec / 1000000ULL;
    }
#endif
    return ssd_mono_ms();
}

static void ssd_sleep_ms(uint32_t ms) {
    if (ms == 0U) return;
    if (g_ssd_mock_root) ms = (ms > 5U) ? 2U : ms;
    struct timespec slp;
    slp.tv_sec  = (time_t)(ms / 1000U);
    slp.tv_nsec = (long)((ms % 1000U) * 1000000UL);
    nanosleep(&slp, NULL);
}

static void ssd_resolve_path(char *out, size_t out_sz, const char *abs_path) {
    if (g_ssd_mock_root && g_ssd_mock_root[0]) {
        snprintf(out, out_sz, "%s%s", g_ssd_mock_root, abs_path);
    } else {
        snprintf(out, out_sz, "%s", abs_path);
    }
}

static void ssd_sync_bridge_lock(int locked) {
    if (!g_appfw_base || !g_bridge_attached) return;
    a7m4_raw_plugin_bridge_t *bridge = (a7m4_raw_plugin_bridge_t *)(g_appfw_base + A7M4_AP_RAW_BRIDGE_OFFSET);
    __atomic_store_n(&bridge->usb_ssd_locked, locked ? 1U : 0U, __ATOMIC_RELEASE);
}

/* ---------- Persistent Config (/log/rawrec_ssd.bin, 64 B IEEE CRC32) ---------- */

static uint32_t ssd_crc32(const void *data, size_t len) {
    const uint8_t *p = (const uint8_t *)data;
    uint32_t crc = 0xFFFFFFFFU;
    for (size_t i = 0U; i < len; ++i) {
        crc ^= (uint32_t)p[i];
        for (int b = 0; b < 8; ++b) {
            uint32_t mask = (uint32_t)(-(int32_t)(crc & 1U));
            crc = (crc >> 1) ^ (0xEDB88320U & mask);
        }
    }
    return ~crc;
}

static void ssd_cfg_seal(rawrec_ssd_cfg_t *c) {
    c->magic   = RAWREC_SSD_CFG_MAGIC;
    c->version = RAWREC_SSD_CFG_VERSION;
    c->enabled = c->enabled ? 1U : 0U;
    memset(c->reserved, 0, sizeof(c->reserved));
    c->crc32 = ssd_crc32(c, sizeof(*c) - sizeof(c->crc32));
}

static int ssd_cfg_valid(const rawrec_ssd_cfg_t *c) {
    if (!c) return 0;
    if (c->magic != RAWREC_SSD_CFG_MAGIC || c->version != RAWREC_SSD_CFG_VERSION) return 0;
    if (c->enabled > 1U) return 0;
    return c->crc32 == ssd_crc32(c, sizeof(*c) - sizeof(c->crc32));
}

static int ssd_cfg_load(int *out_enabled) {
    if (out_enabled) *out_enabled = 0;
    char p[512];
    ssd_resolve_path(p, sizeof(p), RAWREC_SSD_CFG_PATH);
    int fd = open(p, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -errno;
    rawrec_ssd_cfg_t cfg;
    ssize_t n = read(fd, &cfg, sizeof(cfg));
    close(fd);
    if (n != (ssize_t)sizeof(cfg) || !ssd_cfg_valid(&cfg)) {
        return -EINVAL;
    }
    if (out_enabled) *out_enabled = cfg.enabled ? 1 : 0;
    return 0;
}

static int ssd_cfg_save(int enabled) {
    rawrec_ssd_cfg_t cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.enabled = enabled ? 1U : 0U;
    ssd_cfg_seal(&cfg);

    char p_tmp[512], p_dst[512];
    ssd_resolve_path(p_tmp, sizeof(p_tmp), RAWREC_SSD_CFG_TMP);
    ssd_resolve_path(p_dst, sizeof(p_dst), RAWREC_SSD_CFG_PATH);
    int fd = open(p_tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return -errno;
    ssize_t n = write(fd, &cfg, sizeof(cfg));
    int ok = (n == (ssize_t)sizeof(cfg));
    if (ok) (void)fsync(fd);
    if (close(fd) != 0) ok = 0;
    if (!ok) {
        unlink(p_tmp);
        return -EIO;
    }
    if (rename(p_tmp, p_dst) != 0) {
        int e = -errno;
        unlink(p_tmp);
        return e;
    }
    return 0;
}

/* ---------- Lock-free UI Snapshot ---------- */

static void ssd_publish_ui_snapshot_locked(void) {
    int rdy = (g_ssd_status_init && g_ssd_status.ready &&
               (g_ssd_state == SSD_ST_READY || g_ssd_state == SSD_ST_BENCHING)) ? 1 : 0;
    int can_wr = (rdy && g_ssd_status.can_write_files) ? 1 : 0;
    int mbps = rdy ? g_ssd_status.usb_speed_mbps : 0;
    uint32_t sx100 = 0U;
    if (rdy && g_ssd_status.speed_mbs > 0.0) {
        double v = g_ssd_status.speed_mbs * 100.0;
        sx100 = (v >= 4000000000.0) ? 4000000000U : (uint32_t)v;
    }

    uint32_t seq = __atomic_load_n(&g_ssd_ui_name_seq, __ATOMIC_RELAXED);
    __atomic_store_n(&g_ssd_ui_name_seq, seq + 1U, __ATOMIC_RELEASE);
    if (rdy && g_ssd_status.display_name[0] != '\0') {
        snprintf(g_ssd_ui_name, sizeof(g_ssd_ui_name), "%.31s", g_ssd_status.display_name);
    } else {
        g_ssd_ui_name[0] = '\0';
    }
    __atomic_store_n(&g_ssd_ui_name_seq, seq + 2U, __ATOMIC_RELEASE);

    /* Keep g_ssd_ui_enabled driven by g_ssd_want_enabled while toggle is pending so UI never flickers */
    int eff_en = __atomic_load_n(&g_ssd_toggle_pending, __ATOMIC_ACQUIRE)
                     ? __atomic_load_n(&g_ssd_want_enabled, __ATOMIC_ACQUIRE)
                     : g_ssd_enabled;
    __atomic_store_n(&g_ssd_ui_enabled, eff_en, __ATOMIC_RELAXED);
    __atomic_store_n(&g_ssd_ui_state, (int)g_ssd_state, __ATOMIC_RELAXED);
    __atomic_store_n(&g_ssd_ui_can_write, can_wr, __ATOMIC_RELAXED);
    __atomic_store_n(&g_ssd_ui_usb_mbps, mbps, __ATOMIC_RELAXED);
    __atomic_store_n(&g_ssd_ui_speed_x100, sx100, __ATOMIC_RELAXED);
    __atomic_store_n(&g_ssd_ui_bench_failed, rdy ? g_ssd_status.bench_failed : 0, __ATOMIC_RELAXED);
    __atomic_store_n(&g_ssd_ui_ready, rdy, __ATOMIC_RELEASE);
}

static void store_get_ssd_ui_snap(raw_ssd_ui_snap_t *out) {
    if (!out) return;
    memset(out, 0, sizeof(*out));
    out->ready         = __atomic_load_n(&g_ssd_ui_ready, __ATOMIC_ACQUIRE);
    out->enabled       = __atomic_load_n(&g_ssd_ui_enabled, __ATOMIC_ACQUIRE);
    out->state         = __atomic_load_n(&g_ssd_ui_state, __ATOMIC_ACQUIRE);
    out->can_write     = __atomic_load_n(&g_ssd_ui_can_write, __ATOMIC_RELAXED);
    out->usb_speed_mbps = __atomic_load_n(&g_ssd_ui_usb_mbps, __ATOMIC_RELAXED);
    out->speed_x100    = __atomic_load_n(&g_ssd_ui_speed_x100, __ATOMIC_RELAXED);
    out->bench_failed  = __atomic_load_n(&g_ssd_ui_bench_failed, __ATOMIC_RELAXED);
    out->bench_pending = __atomic_load_n(&g_ssd_ui_bench_pending, __ATOMIC_ACQUIRE);
    for (int tries = 0; tries < 8; ++tries) {
        uint32_t s1 = __atomic_load_n(&g_ssd_ui_name_seq, __ATOMIC_ACQUIRE);
        if (s1 & 1U) continue;
        memcpy(out->display_name, g_ssd_ui_name, sizeof(out->display_name));
        out->display_name[sizeof(out->display_name) - 1U] = '\0';
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        uint32_t s2 = __atomic_load_n(&g_ssd_ui_name_seq, __ATOMIC_RELAXED);
        if (s1 == s2) break;
    }
}

/* ---------- Hardware / Sysfs / ProcFS Primitives ---------- */

static int ssd_read_text_file(const char *abs_path, char *buf, size_t buf_sz) {
    if (!buf || buf_sz == 0U) return -EINVAL;
    buf[0] = '\0';
    char p[512];
    ssd_resolve_path(p, sizeof(p), abs_path);
    int fd = open(p, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -errno;
    ssize_t n = read(fd, buf, buf_sz - 1U);
    int err = (n < 0) ? -errno : 0;
    close(fd);
    if (n < 0) {
        buf[0] = '\0';
        return err;
    }
    buf[n] = '\0';
    return (int)n;
}

static int ssd_write_text_file(const char *abs_path, const char *text) {
    char p[512];
    ssd_resolve_path(p, sizeof(p), abs_path);
    int flags = O_WRONLY | O_CLOEXEC;
    if (g_ssd_mock_root) flags |= O_CREAT | O_TRUNC;
    int fd = open(p, flags, 0644);
    if (fd < 0) return -errno;
    size_t len = strlen(text);
    ssize_t n = write(fd, text, len);
    int err = (n < 0) ? -errno : (((size_t)n == len) ? 0 : -EIO);
    close(fd);
    return err;
}

static int ssd_read_sysfs_str(const char *abs_path, char *out, size_t out_sz) {
    int n = ssd_read_text_file(abs_path, out, out_sz);
    if (n <= 0) {
        if (out && out_sz > 0U) out[0] = '\0';
        return -1;
    }
    while (n > 0 && (out[n - 1] == '\n' || out[n - 1] == '\r' || out[n - 1] == ' ' || out[n - 1] == '\t')) {
        out[--n] = '\0';
    }
    return 0;
}

static uint64_t ssd_read_sysfs_u64(const char *abs_path) {
    char buf[64];
    if (ssd_read_sysfs_str(abs_path, buf, sizeof(buf)) != 0) return 0ULL;
    return parse_u64(buf, 10);
}

static int ssd_parse_int(const char *s) {
    if (!s) return 0;
    while (*s == ' ' || *s == '\t') ++s;
    int neg = 0;
    if (*s == '-') { neg = 1; ++s; }
    int v = (int)parse_u64(s, 10);
    return neg ? -v : v;
}

/* Parse /proc/udm/fusb (NEVER reads /proc/usb_otg!). */
static int ssd_read_fusb(ssd_fusb_info_t *fi) {
    memset(fi, 0, sizeof(*fi));
    char buf[2048];
    int n = ssd_read_text_file("/proc/udm/fusb", buf, sizeof(buf));
    if (n < 0) return n;

    const char *p;
    if ((p = strstr(buf, "readouts:")) != NULL) {
        const char *v1 = strstr(p, "vbus[USB_OTG_VBUS_PORT1]");
        if (v1) {
            const char *eq = strchr(v1, '=');
            if (eq) fi->vbus_port1 = ssd_parse_int(eq + 1);
        }
    } else if ((p = strstr(buf, "vbus[USB_OTG_VBUS_PORT1]")) != NULL) {
        const char *eq = strchr(p, '=');
        if (eq) fi->vbus_port1 = ssd_parse_int(eq + 1);
    }

    if ((p = strstr(buf, "extcon drd=")) != NULL) {
        fi->drd_host = ssd_parse_int(p + 11);
    }
    if ((p = strstr(buf, "extcon typec orientation=")) != NULL) {
        fi->orientation = ssd_parse_int(p + 25);
    }
    if ((p = strstr(buf, "extcon typec ss_operation=")) != NULL) {
        fi->ss_operation = ssd_parse_int(p + 26);
    }
    fi->valid = 1;
    return 0;
}

static int ssd_buspwr_set_role(unsigned long role) {
    if (g_ssd_mock_root) {
        char val[32];
        snprintf(val, sizeof(val), "%lu\n", role);
        return ssd_write_text_file("/mock/buspwr_role", val);
    }
    int fd = open("/dev/usb/buspwr", O_RDWR | O_CLOEXEC);
    if (fd < 0) return -errno;
    int rc = ioctl(fd, USB_BUSPWR_IOCTL_SET_ROLE, role);
    int err = (rc < 0) ? -errno : 0;
    close(fd);
    return err;
}

static int ssd_fusb_set_orientation(int want) {
    ssd_fusb_info_t fi;
    if (ssd_read_fusb(&fi) < 0) return -EIO;
    if (fi.orientation == want) return 0;
    if (g_ssd_mock_root) {
        char buf[512];
        snprintf(buf, sizeof(buf),
                 "readouts:\n  vbus[USB_OTG_VBUS_PORT1] =%d\n"
                 "extcon drd=%d(host=1)\n"
                 "extcon typec orientation=%d(flipped=1)\n"
                 "extcon typec ss_operation=%d(enable=1)\n",
                 fi.vbus_port1, fi.drd_host, want, fi.ss_operation);
        return ssd_write_text_file("/proc/udm/fusb", buf);
    }
    int rc = ssd_write_text_file("/proc/udm/fusb", "typec_flip\n");
    ssd_sleep_ms(150U);
    return rc;
}

static int ssd_fusb_set_drd(int want_host) {
    ssd_fusb_info_t fi;
    if (ssd_read_fusb(&fi) < 0) return -EIO;
    if (fi.drd_host == want_host) return 0;
    if (g_ssd_mock_root) {
        char buf[512];
        snprintf(buf, sizeof(buf),
                 "readouts:\n  vbus[USB_OTG_VBUS_PORT1] =%d\n"
                 "extcon drd=%d(host=1)\n"
                 "extcon typec orientation=%d(flipped=1)\n"
                 "extcon typec ss_operation=%d(enable=1)\n",
                 fi.vbus_port1, want_host, fi.orientation, fi.ss_operation);
        return ssd_write_text_file("/proc/udm/fusb", buf);
    }
    return ssd_write_text_file("/proc/udm/fusb", "drd_flip\n");
}

static int ssd_dwc3_set_power(const char *mode) {
    return ssd_write_text_file("/sys/devices/platform/soc/f1080000.usbs/f10c0000.usb/power/control", mode);
}

/* ---------- Automatic In-Process UASP .ko Loader (zero /usr modification) ---------- */
#if defined(__linux__) && defined(SYS_init_module) && defined(SYS_delete_module)
static int ssd_kmod_is_loaded(const char *mod_name) {
    int fd = open("/proc/modules", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    char buf[16384];
    size_t total = 0U;
    while (total + 1U < sizeof(buf)) {
        ssize_t n = read(fd, buf + total, sizeof(buf) - 1U - total);
        if (n <= 0) break;
        total += (size_t)n;
    }
    close(fd);
    buf[total] = '\0';

    size_t nlen = strlen(mod_name);
    const char *p = buf;
    while (*p) {
        if (strncmp(p, mod_name, nlen) == 0 && p[nlen] == ' ') return 1;
        const char *nl = strchr(p, '\n');
        if (!nl) break;
        p = nl + 1;
    }
    return 0;
}

static int ssd_insmod_file(const char *ko_path, const char *params) {
    int fd = open(ko_path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -errno;
    off_t end_off = lseek(fd, 0, SEEK_END);
    if (end_off <= 0 || end_off > (off_t)(2 * 1024 * 1024) || lseek(fd, 0, SEEK_SET) != 0) {
        int e = (end_off < 0) ? -errno : -EINVAL;
        close(fd);
        return e ? e : -EINVAL;
    }
    size_t sz = (size_t)end_off;
    unsigned char *buf = (unsigned char *)malloc(sz);
    if (!buf) {
        close(fd);
        return -ENOMEM;
    }
    size_t done = 0U;
    while (done < sz) {
        ssize_t r = read(fd, buf + done, sz - done);
        if (r <= 0) {
            if (r < 0 && errno == EINTR) continue;
            free(buf);
            close(fd);
            return -EIO;
        }
        done += (size_t)r;
    }
    close(fd);
    long rc = syscall(SYS_init_module, buf, (unsigned long)sz, params ? params : "");
    int err = (rc == 0) ? 0 : -errno;
    free(buf);
    return err;
}

static int ssd_ensure_uasp_kmods(void) {
    if (g_ssd_mock_root) return 0;
    if (ssd_kmod_is_loaded("uas")) {
        g_ssd_uasp_kmod_rc = 0;
        return 0;
    }
    static const char *const k_pairs[3][2] = {
        { "/log/uas.ko",      "/log/usb-storage.ko"      },
        { "/log/kmod/uas.ko", "/log/kmod/usb-storage.ko" },
        { "/usr/kmod/uas.ko", "/usr/kmod/usb-storage.ko" },
    };
    const char *uas_path = NULL;
    const char *us_path  = NULL;
    for (int i = 0; i < 3; ++i) {
        if (access(k_pairs[i][0], R_OK) == 0 && access(k_pairs[i][1], R_OK) == 0) {
            uas_path = k_pairs[i][0];
            us_path  = k_pairs[i][1];
            break;
        }
    }
    if (!uas_path || !us_path) {
        g_ssd_uasp_kmod_rc = -ENOENT;
        return -ENOENT;
    }

    if (!ssd_kmod_is_loaded("scsi_mod")) (void)ssd_insmod_file("/usr/kmod/scsi_mod.ko", "");
    if (!ssd_kmod_is_loaded("sd_mod"))   (void)ssd_insmod_file("/usr/kmod/sd_mod.ko", "");

    int using_usr_builtin = (strcmp(us_path, "/usr/kmod/usb-storage.ko") == 0);
    int us_loaded = ssd_kmod_is_loaded("usb_storage");
    /* When bundled directly into /usr/kmod/, Sony's boot loader already loaded the
     * UASP-enabled /usr/kmod/usb-storage.ko — skip rmmod to stay race-free even if a disk is attached. */
    if (!using_usr_builtin || !us_loaded) {
        if (us_loaded) {
            if (syscall(SYS_delete_module, "usb_storage", O_NONBLOCK) != 0) {
                g_ssd_uasp_kmod_rc = -errno;
                return g_ssd_uasp_kmod_rc;
            }
        }
        int rc = ssd_insmod_file(us_path, "");
        if (rc != 0 && rc != -EEXIST) {
            /* Fail-safe: restore stock usb-storage.ko so BOT always remains operational. */
            if (!using_usr_builtin) (void)ssd_insmod_file("/usr/kmod/usb-storage.ko", "");
            g_ssd_uasp_kmod_rc = rc;
            return rc;
        }
    }

    int rc = ssd_insmod_file(uas_path, "");
    if (rc == -EEXIST) {
        rc = 0;
    } else if (rc != 0 && !using_usr_builtin) {
        /* Fail-safe: unload CONFIG_USB_UAS=m override usb-storage.ko and restore stock
         * /usr/kmod/usb-storage.ko so BOT fallback stays functional if uas.ko failed to load. */
        (void)syscall(SYS_delete_module, "usb_storage", O_NONBLOCK);
        (void)ssd_insmod_file("/usr/kmod/usb-storage.ko", "");
    }
    g_ssd_uasp_kmod_rc = rc;
    return rc;
}
#else
static int ssd_ensure_uasp_kmods(void) { return 0; }
#endif

static int ssd_portmon_select_cc(uint8_t cc_lane) {
    if (cc_lane == 1U) return ssd_write_text_file("/proc/udm/usb_portMonitor", "3\n");
    if (cc_lane == 2U) return ssd_write_text_file("/proc/udm/usb_portMonitor", "4\n");
    return -EINVAL;
}

/* Query Beets CC lane (1=CC1, 2=CC2, 0=disconnected/unknown). */
static uint8_t ssd_beets_query_cc_lane(void) {
    if (g_ssd_mock_root) {
        char buf[128];
        if (ssd_read_text_file("/mock/beets_cc", buf, sizeof(buf)) < 0) return 0U;
        if (strstr(buf, "CC1")) return 1U;
        if (strstr(buf, "CC2")) return 2U;
        return 0U;
    }

    (void)ssd_write_text_file("/proc/udm/usb_beets", "3\n");
    ssd_sleep_ms(180U);

    long sz = syscall(SYS_syslog, SYSLOG_ACTION_SIZE_BUFFER, NULL, 0);
    if (sz <= 0 || sz > 2 * 1024 * 1024) sz = 256 * 1024;
    char *kbuf = (char *)malloc((size_t)sz + 1U);
    if (!kbuf) return 0U;
    long n = syscall(SYS_syslog, SYSLOG_ACTION_READ_ALL, kbuf, (int)sz);
    uint8_t lane = 0U;
    if (n > 0) {
        kbuf[n] = '\0';
        const char *last_conn = NULL;
        const char *last_disc = NULL;
        const char *p = kbuf;
        while ((p = strstr(p, "USB Beets IF Driver: Connected with CC")) != NULL) {
            last_conn = p;
            p += 38;
        }
        p = kbuf;
        while ((p = strstr(p, "USB Beets IF Driver: Disconnected")) != NULL) {
            last_disc = p;
            p += 33;
        }
        if (last_conn && (!last_disc || last_conn > last_disc)) {
            char ch = last_conn[38];
            if (ch == '1') lane = 1U;
            else if (ch == '2') lane = 2U;
        }
    }
    free(kbuf);
    return lane;
}

static void ssd_teardown_xhci(uint32_t drd_settle_ms) {
    ssd_fusb_info_t fi;
    int was_host = (ssd_read_fusb(&fi) == 0 && fi.drd_host != 0);
    g_ssd_last_stop_rc = ssd_fusb_set_drd(0);
    if (was_host && drd_settle_ms > 0U) {
        ssd_sleep_ms(drd_settle_ms);
    }
    (void)ssd_fusb_set_orientation(0);
    (void)ssd_dwc3_set_power("auto");
    g_ssd_host_active = 0;
}

/* ---------- SCSI Display Name & Device / exFAT Scanning ---------- */

static void ssd_trim_ascii(char *dst, size_t dst_sz, const char *src) {
    if (!dst || dst_sz == 0U) return;
    if (!src) { dst[0] = '\0'; return; }
    while (*src && isspace((unsigned char)*src)) ++src;
    size_t len = strlen(src);
    while (len > 0U && isspace((unsigned char)src[len - 1U])) --len;
    size_t w = 0U;
    for (size_t i = 0U; i < len && w + 1U < dst_sz; ++i) {
        unsigned char c = (unsigned char)src[i];
        if (c >= 0x20U && c <= 0x7EU) dst[w++] = (char)c;
    }
    dst[w] = '\0';
}

/* Format live SSD display name (<=24 chars, handling 8-byte SCSI vendor+model seam). */
static void ssd_format_short_name(const char *raw_vendor, const char *raw_model,
                                  const char *raw_product, char *out, size_t cap) {
    if (!out || cap == 0U) return;
    char v[32], m[48], prod[64], full[96];
    ssd_trim_ascii(v, sizeof(v), raw_vendor);
    ssd_trim_ascii(m, sizeof(m), raw_model);
    ssd_trim_ascii(prod, sizeof(prod), raw_product);

    size_t vlen = strlen(v);
    if (vlen > 0U && m[0] != '\0') {
        /* USB-NVMe bridges often split one model across 8-byte SCSI vendor + 16-byte model
         * (e.g. "WDC WDS5" + "00G2B0C-00PXH0"). Only insert a space if vendor < 8 chars. */
        if (vlen == 8U) {
            snprintf(full, sizeof(full), "%s%s", v, m);
        } else {
            snprintf(full, sizeof(full), "%s %s", v, m);
        }
    } else if (m[0] != '\0') {
        snprintf(full, sizeof(full), "%s", m);
    } else if (vlen > 0U) {
        snprintf(full, sizeof(full), "%s", v);
    } else if (prod[0] != '\0') {
        snprintf(full, sizeof(full), "%s", prod);
    } else {
        strcpy(full, "USB-C SSD");
    }

    size_t max_chars = SSD_NAME_MAX_CHARS;
    if (max_chars + 1U > cap) max_chars = cap - 1U;
    size_t flen = strlen(full);
    if (flen <= max_chars) {
        memcpy(out, full, flen + 1U);
    } else if (max_chars >= 4U) {
        size_t keep = max_chars - 3U;
        memcpy(out, full, keep);
        out[keep]      = '.';
        out[keep + 1U] = '.';
        out[keep + 2U] = '.';
        out[keep + 3U] = '\0';
    } else {
        out[0] = '\0';
    }
}

static void ssd_sanitize_token(char *s) {
    if (!s) return;
    size_t w = 0U;
    int prev_us = 0;
    for (size_t i = 0U; s[i] != '\0'; ++i) {
        unsigned char c = (unsigned char)s[i];
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
            (c >= '0' && c <= '9') || c == '-' || c == '.') {
            s[w++] = (char)c;
            prev_us = 0;
        } else if (!prev_us && w > 0U) {
            s[w++] = '_';
            prev_us = 1;
        }
    }
    while (w > 0U && s[w - 1U] == '_') --w;
    s[w] = '\0';
}

static int ssd_path_ends_with_driver(const char *path, const char *drv_name) {
    if (!path || !drv_name) return 0;
    const char *base = strrchr(path, '/');
    base = base ? (base + 1) : path;
    return (strcmp(base, drv_name) == 0) ? 1 : 0;
}

static int ssd_find_usb_info(const char *disk_name, char *out_product, size_t out_prod_sz, int *out_is_uasp) {
    if (out_product && out_prod_sz > 0U) out_product[0] = '\0';
    if (out_is_uasp) *out_is_uasp = 0;
    int found_speed = 0;
    int found_drv   = 0;

    /* 1. Prefer exact parent sysfs device walk on real kernel */
    if (!g_ssd_mock_root) {
        char dev_link[128], resolved[PATH_MAX];
        snprintf(dev_link, sizeof(dev_link), "/sys/block/%s/device", disk_name);
        if (realpath(dev_link, resolved)) {
            for (int depth = 0; depth < 8; ++depth) {
                if (strlen(resolved) + 16U < sizeof(resolved)) {
                    char path_buf[PATH_MAX];
                    if (!found_drv && out_is_uasp) {
                        snprintf(path_buf, sizeof(path_buf), "%s/driver", resolved);
                        char drv_target[256];
                        ssize_t rlen = readlink(path_buf, drv_target, sizeof(drv_target) - 1U);
                        if (rlen > 0) {
                            drv_target[rlen] = '\0';
                            if (ssd_path_ends_with_driver(drv_target, "uas")) {
                                *out_is_uasp = 1;
                                found_drv = 1;
                            } else if (ssd_path_ends_with_driver(drv_target, "usb-storage")) {
                                *out_is_uasp = 0;
                                found_drv = 1;
                            }
                        }
                    }
                    if (found_speed == 0) {
                        snprintf(path_buf, sizeof(path_buf), "%s/speed", resolved);
                        char sbuf[32];
                        if (ssd_read_sysfs_str(path_buf, sbuf, sizeof(sbuf)) == 0) {
                            int spd = (int)parse_u64(sbuf, 10);
                            if (spd > 0) {
                                found_speed = spd;
                                /* Disable USB runtime autosuspend on this SSD device */
                                snprintf(path_buf, sizeof(path_buf), "%s/power/control", resolved);
                                (void)ssd_write_text_file(path_buf, "on\n");
                            }
                        }
                    }
                    if (out_product && out_product[0] == '\0') {
                        snprintf(path_buf, sizeof(path_buf), "%s/product", resolved);
                        (void)ssd_read_sysfs_str(path_buf, out_product, out_prod_sz);
                    }
                    if (found_speed > 0 && (!out_is_uasp || found_drv) &&
                        (!out_product || out_product[0] != '\0')) break;
                }
                char *slash = strrchr(resolved, '/');
                if (!slash || slash == resolved) break;
                *slash = '\0';
            }
        }
    } else if (out_is_uasp) {
        char dpath[96], dbuf[128];
        snprintf(dpath, sizeof(dpath), "/sys/block/%s/device/driver", disk_name);
        if (ssd_read_sysfs_str(dpath, dbuf, sizeof(dbuf)) == 0 &&
            ssd_path_ends_with_driver(dbuf, "uas")) {
            *out_is_uasp = 1;
        }
    }

    /* 2. Fallback scan /sys/bus/usb/devices (skipping 1d6b root hubs; also powers mock-root) */
    if (found_speed == 0 || (out_product && out_product[0] == '\0')) {
        char udir[512];
        ssd_resolve_path(udir, sizeof(udir), "/sys/bus/usb/devices");
        DIR *dir = opendir(udir);
        if (dir) {
            struct dirent *de;
            while ((de = readdir(dir)) != NULL) {
                if (de->d_name[0] == '.') continue;
                char rel[320], buf[128];
                snprintf(rel, sizeof(rel), "/sys/bus/usb/devices/%.255s/idVendor", de->d_name);
                if (ssd_read_sysfs_str(rel, buf, sizeof(buf)) != 0) continue;
                uint64_t vid = parse_u64(buf, 16);
                if (vid == 0x1D6BULL || vid == 0ULL) continue;
                if (found_speed == 0) {
                    snprintf(rel, sizeof(rel), "/sys/bus/usb/devices/%.255s/speed", de->d_name);
                    if (ssd_read_sysfs_str(rel, buf, sizeof(buf)) == 0) {
                        int spd = (int)parse_u64(buf, 10);
                        if (spd > 0) found_speed = spd;
                    }
                }
                if (out_product && out_product[0] == '\0') {
                    snprintf(rel, sizeof(rel), "/sys/bus/usb/devices/%.255s/product", de->d_name);
                    (void)ssd_read_sysfs_str(rel, out_product, out_prod_sz);
                }
                if (found_speed > 0) break;
            }
            closedir(dir);
        }
    }
    return found_speed;
}

typedef struct {
    char     dev_node[32];
    char     fs_type[16];
    uint64_t size_bytes;
    uint32_t exfat_sec_bytes;
    uint32_t exfat_cluster_kb;
    uint32_t exfat_clusters;
} ssd_part_probe_t;

static int ssd_probe_one_partition(const char *abs_dev_path, uint64_t size_bytes, ssd_part_probe_t *out) {
    memset(out, 0, sizeof(*out));
    snprintf(out->dev_node, sizeof(out->dev_node), "%s", abs_dev_path);
    strcpy(out->fs_type, "UNKNOWN");
    out->size_bytes = size_bytes;

    char p[512];
    ssd_resolve_path(p, sizeof(p), abs_dev_path);
    int fd = open(p, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    unsigned char vbr[512];
    ssize_t n = pread(fd, vbr, sizeof(vbr), 0);
    close(fd);
    if (n != (ssize_t)sizeof(vbr)) return -1;

    if (memcmp(vbr + 3, "EXFAT   ", 8) == 0 && vbr[510] == 0x55U && vbr[511] == 0xAAU) {
        uint8_t sec_shift = vbr[108];
        uint8_t clu_shift = vbr[109];
        if (sec_shift >= 9U && sec_shift <= 12U && clu_shift <= 25U - sec_shift) {
            uint32_t sec_bytes = 1U << sec_shift;
            uint32_t clu_bytes = 1U << (sec_shift + clu_shift);
            uint32_t clu_count = get_u32_le(vbr + 92);
            strcpy(out->fs_type, "exFAT");
            out->exfat_sec_bytes  = sec_bytes;
            out->exfat_cluster_kb = clu_bytes / 1024U;
            out->exfat_clusters   = clu_count;
            return 0;
        }
    }
    if (memcmp(vbr + 82, "FAT32   ", 8) == 0 && vbr[510] == 0x55U && vbr[511] == 0xAAU) {
        strcpy(out->fs_type, "FAT32");
        return 0;
    }
    if (memcmp(vbr + 3, "NTFS    ", 8) == 0 && vbr[510] == 0x55U && vbr[511] == 0xAAU) {
        strcpy(out->fs_type, "NTFS");
        return 0;
    }
    if (memcmp(vbr + 54, "FAT16   ", 8) == 0 || memcmp(vbr + 54, "FAT12   ", 8) == 0) {
        strcpy(out->fs_type, "FAT");
        return 0;
    }
    return 0;
}

static void ssd_reset_status_locked(void) {
    memset(&g_ssd_status, 0, sizeof(g_ssd_status));
    g_ssd_status.backend_is_ssd = 1;
    g_ssd_status.ssd_enabled    = g_ssd_enabled;
    g_ssd_status.ssd_state      = (int)g_ssd_state;
    g_ssd_status.cc_lane        = g_ssd_cc_lane;
    g_ssd_status.host_active    = g_ssd_host_active;
    g_ssd_status.host_port_rc   = g_ssd_last_port_rc;
    g_ssd_status.host_start_rc  = g_ssd_last_start_rc;
    g_ssd_status.host_stop_rc   = g_ssd_last_stop_rc;
    g_ssd_status.host_reheals   = g_ssd_host_reheals;
    g_ssd_status.host_suspends  = g_ssd_suspend_cnt;
    g_ssd_status.uasp_kmod_rc   = g_ssd_uasp_kmod_rc;
    g_ssd_status.media_is_sd    = -1;
    g_ssd_status.speed_mbs      = -1.0;
    g_ssd_status.bench_failed   = 0;
    strcpy(g_ssd_status.media_label, "NONE");
    strcpy(g_ssd_status.dev_node, "none");
    strcpy(g_ssd_status.disk_node, "none");
    strcpy(g_ssd_status.fs_type, "NONE");
    strcpy(g_ssd_status.model, "none");
    g_ssd_status.display_name[0] = '\0';
    strcpy(g_ssd_status.clip_dir, SSD_CLIP_DIR);
    strcpy(g_ssd_status.drives_str, "NONE");
    g_ssd_status_init = 1;
    ssd_publish_ui_snapshot_locked();
}

static int ssd_scan_devices_locked(void) {
    char prev_disk[32], prev_model[48];
    uint64_t prev_disk_size = 0ULL;
    double prev_mbs = -1.0;
    int prev_bfail = 0;
    if (g_ssd_status_init && g_ssd_status.ready) {
        snprintf(prev_disk, sizeof(prev_disk), "%s", g_ssd_status.disk_node);
        snprintf(prev_model, sizeof(prev_model), "%s", g_ssd_status.model);
        prev_disk_size = g_ssd_status.disk_size_bytes;
        prev_mbs = g_ssd_status.speed_mbs;
        prev_bfail = g_ssd_status.bench_failed;
    } else {
        prev_disk[0] = '\0';
        prev_model[0] = '\0';
    }

    ssd_reset_status_locked();

    /* Scan ALL sd[a-h] disks, preferring: (1) exFAT partition, (2) any partition, (3) largest disk. */
    char found_disk[16];
    found_disk[0] = '\0';
    uint64_t found_sectors = 0ULL;
    ssd_part_probe_t best;
    memset(&best, 0, sizeof(best));
    int has_best = 0;
    int best_rank = -1;

    for (char c = 'a'; c <= 'h'; ++c) {
        char dname[8], sz_path[64], dev_path[32], real_dev[512];
        snprintf(dname, sizeof(dname), "sd%c", c);
        snprintf(sz_path, sizeof(sz_path), "/sys/block/%s/size", dname);
        uint64_t secs = ssd_read_sysfs_u64(sz_path);
        if (secs == 0ULL) continue;
        snprintf(dev_path, sizeof(dev_path), "/dev/%s", dname);
        ssd_resolve_path(real_dev, sizeof(real_dev), dev_path);
        if (access(real_dev, F_OK) != 0) continue;

        ssd_part_probe_t d_best;
        memset(&d_best, 0, sizeof(d_best));
        int d_has_part = 0;
        int d_is_exfat = 0;
        for (int p = 1; p <= 15; ++p) {
            char pname[16], ppath[32], real_ppath[512], psz_path[80];
            snprintf(pname, sizeof(pname), "%s%d", dname, p);
            snprintf(ppath, sizeof(ppath), "/dev/%s", pname);
            ssd_resolve_path(real_ppath, sizeof(real_ppath), ppath);
            if (access(real_ppath, F_OK) != 0) continue;
            snprintf(psz_path, sizeof(psz_path), "/sys/block/%s/%s/size", dname, pname);
            uint64_t psecs = ssd_read_sysfs_u64(psz_path);
            ssd_part_probe_t cur;
            if (ssd_probe_one_partition(ppath, psecs * 512ULL, &cur) != 0) continue;
            int cur_exfat = (strcmp(cur.fs_type, "exFAT") == 0);
            if (!d_has_part ||
                (cur_exfat && !d_is_exfat) ||
                (cur_exfat == d_is_exfat && cur.size_bytes > d_best.size_bytes)) {
                d_best = cur;
                d_has_part = 1;
                d_is_exfat = cur_exfat;
            }
        }
        if (!d_has_part) {
            ssd_part_probe_t whole;
            if (ssd_probe_one_partition(dev_path, secs * 512ULL, &whole) == 0 &&
                strcmp(whole.fs_type, "UNKNOWN") != 0) {
                d_best = whole;
                d_has_part = 1;
                d_is_exfat = (strcmp(whole.fs_type, "exFAT") == 0);
            }
        }

        int d_rank = d_is_exfat ? 2 : (d_has_part ? 1 : 0);
        if (!found_disk[0] ||
            d_rank > best_rank ||
            (d_rank == best_rank && secs > found_sectors)) {
            snprintf(found_disk, sizeof(found_disk), "%s", dname);
            found_sectors = secs;
            best = d_best;
            has_best = d_has_part;
            best_rank = d_rank;
        }
    }

    if (!found_disk[0]) return 0;

    /* Tune max_sectors_kb up to min(max_hw_sectors_kb, 1024 KiB) for optimal USB BOT throughput */
    uint32_t cur_sec_kb = 0U, hw_sec_kb = 0U;
    {
        char p_cur[80], p_hw[80];
        snprintf(p_cur, sizeof(p_cur), "/sys/block/%s/queue/max_sectors_kb", found_disk);
        snprintf(p_hw,  sizeof(p_hw),  "/sys/block/%s/queue/max_hw_sectors_kb", found_disk);
        cur_sec_kb = (uint32_t)ssd_read_sysfs_u64(p_cur);
        hw_sec_kb  = (uint32_t)ssd_read_sysfs_u64(p_hw);
        uint32_t want = (hw_sec_kb > 0U && hw_sec_kb < 1024U) ? hw_sec_kb : 1024U;
        if (cur_sec_kb > 0U && cur_sec_kb < want) {
            static const uint32_t cands[4] = { 1024U, 512U, 256U, 0U };
            for (int ci = 0; cands[ci] > 0U; ++ci) {
                uint32_t try_kb = cands[ci];
                if (try_kb > want) try_kb = want;
                if (try_kb <= cur_sec_kb) break;
                char num[16];
                snprintf(num, sizeof(num), "%u\n", try_kb);
                if (ssd_write_text_file(p_cur, num) == 0) break;
            }
            cur_sec_kb = (uint32_t)ssd_read_sysfs_u64(p_cur);
        }
    }

    char vendor[32], model[48], product[64], full_token[80];
    char vpath[64], mpath[64], qdpath[80], topath[80];
    snprintf(vpath, sizeof(vpath), "/sys/block/%s/device/vendor", found_disk);
    snprintf(mpath, sizeof(mpath), "/sys/block/%s/device/model", found_disk);
    snprintf(qdpath, sizeof(qdpath), "/sys/block/%s/device/queue_depth", found_disk);
    snprintf(topath, sizeof(topath), "/sys/block/%s/device/timeout", found_disk);
    (void)ssd_read_sysfs_str(vpath, vendor, sizeof(vendor));
    (void)ssd_read_sysfs_str(mpath, model, sizeof(model));
    int is_uasp = 0;
    int usb_mbps = ssd_find_usb_info(found_disk, product, sizeof(product), &is_uasp);
    uint32_t qdepth = (uint32_t)ssd_read_sysfs_u64(qdpath);
    if (is_uasp) {
        /* Shorten default 30 s SCSI timeout to 10 s on UASP so hot-unplug / bridge stall recovers promptly. */
        (void)ssd_write_text_file(topath, "10\n");
    }

    ssd_format_short_name(vendor, model, product, g_ssd_status.display_name, sizeof(g_ssd_status.display_name));
    snprintf(full_token, sizeof(full_token), "%s", g_ssd_status.display_name);
    ssd_sanitize_token(full_token);
    if (!full_token[0]) strcpy(full_token, "USB_SSD");

    g_ssd_status.ready             = 1;
    g_ssd_status.can_write_files   = 0;
    g_ssd_status.media_is_sd       = 2;
    g_ssd_status.drive_letter      = 'S';
    g_ssd_status.usb_speed_mbps    = usb_mbps;
    g_ssd_status.disk_size_bytes   = found_sectors * 512ULL;
    g_ssd_status.max_sectors_kb    = cur_sec_kb;
    g_ssd_status.max_hw_sectors_kb = hw_sec_kb;
    g_ssd_status.is_uasp           = is_uasp;
    g_ssd_status.queue_depth       = qdepth;
    strcpy(g_ssd_status.media_label, "SSD");
    snprintf(g_ssd_status.disk_node, sizeof(g_ssd_status.disk_node), "/dev/%s", found_disk);
    snprintf(g_ssd_status.model, sizeof(g_ssd_status.model), "%.47s", full_token);
    snprintf(g_ssd_status.drives_str, sizeof(g_ssd_status.drives_str), "%s", found_disk);

    if (prev_disk[0] &&
        strcmp(prev_disk, g_ssd_status.disk_node) == 0 &&
        strcmp(prev_model, g_ssd_status.model) == 0 &&
        prev_disk_size == g_ssd_status.disk_size_bytes) {
        g_ssd_status.speed_mbs = prev_mbs;
        g_ssd_status.bench_failed = prev_bfail;
    }

    if (has_best) {
        snprintf(g_ssd_status.dev_node, sizeof(g_ssd_status.dev_node), "%s", best.dev_node);
        snprintf(g_ssd_status.fs_type, sizeof(g_ssd_status.fs_type), "%s", best.fs_type);
        g_ssd_status.part_size_bytes  = best.size_bytes;
        g_ssd_status.exfat_sec_bytes  = best.exfat_sec_bytes;
        g_ssd_status.exfat_cluster_kb = best.exfat_cluster_kb;
        g_ssd_status.exfat_clusters   = best.exfat_clusters;
        g_ssd_status.can_write_files  = (strcmp(best.fs_type, "exFAT") == 0) ? 1 : 0;
    } else {
        snprintf(g_ssd_status.dev_node, sizeof(g_ssd_status.dev_node), "%s", g_ssd_status.disk_node);
        strcpy(g_ssd_status.fs_type, "NO_PART");
        g_ssd_status.can_write_files = 0;
    }
    ssd_publish_ui_snapshot_locked();
    return 1;
}

/* ---------- exFAT File Ops Binding ---------- */

static uint32_t ssd_current_dos_ts(void) {
    if (g_api.get_ltm) {
        sony_localtime_t ltm;
        memset(&ltm, 0, sizeof(ltm));
        if (g_api.get_ltm(&ltm) == 0 && ltm.year >= 2000U && ltm.year <= 2099U &&
            ltm.month >= 1U && ltm.month <= 12U && ltm.day >= 1U && ltm.day <= 31U) {
            return exfat_make_dos_ts(ltm.year, ltm.month, ltm.day, ltm.hour, ltm.minute, ltm.second);
        }
    }
    return exfat_make_dos_ts(2026U, 1U, 1U, 0U, 0U, 0U);
}

static int ssd_exfat_open(const char *path, uint64_t *fd_out, int flags) {
    return exfat_open(&g_ssd_exfat, path, fd_out, flags, ssd_current_dos_ts());
}
static int ssd_exfat_write(uint64_t fd, const void *buf, uint32_t len) {
    return exfat_write(&g_ssd_exfat, fd, buf, len);
}
static int ssd_exfat_seek(uint64_t fd, int64_t offset, int32_t whence, uint64_t *out_pos) {
    return exfat_seek(&g_ssd_exfat, fd, offset, whence, out_pos);
}
static int ssd_exfat_close(uint64_t fd) {
    return exfat_close(&g_ssd_exfat, fd);
}
static int ssd_exfat_remove(const char *path) {
    return exfat_remove(&g_ssd_exfat, path);
}

static void store_resolve_apis(void) {
    if (!g_api.open_fn)   g_api.open_fn   = ssd_exfat_open;
    if (!g_api.write_fn)  g_api.write_fn  = ssd_exfat_write;
    if (!g_api.seek_fn)   g_api.seek_fn   = ssd_exfat_seek;
    if (!g_api.close_fn)  g_api.close_fn  = ssd_exfat_close;
    if (!g_api.remove_fn) g_api.remove_fn = ssd_exfat_remove;
}

/* ---------- 7-State Machine Core ---------- */

static int ssd_apply_enable_locked(int on, int persist) {
    on = on ? 1 : 0;
    if (!on && (__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE) ||
                __atomic_load_n(&g_storage_busy, __ATOMIC_ACQUIRE))) {
        return -EBUSY;
    }

    g_ssd_enabled = on;
    __atomic_store_n(&g_ssd_want_enabled, on, __ATOMIC_RELEASE);
    __atomic_store_n(&g_ssd_toggle_pending, 0, __ATOMIC_RELEASE);
    ssd_sync_bridge_lock(on);
    if (persist) {
        (void)ssd_cfg_save(on);
    }

    if (!on) {
        __atomic_store_n(&g_raw_mode, 0, __ATOMIC_RELEASE);
        if (g_ssd_exfat.mounted) exfat_unmount(&g_ssd_exfat);
        ssd_teardown_xhci(1000U);
        g_ssd_last_port_rc = ssd_buspwr_set_role(USB_BUSPWR_ROLE_SINK);
        g_ssd_cc_lane = 0U;
        g_ssd_rearm_mono_ms = 0ULL;
        g_ssd_state = SSD_ST_OFF;
        ssd_reset_status_locked();
        return 0;
    }

    (void)ssd_ensure_uasp_kmods();
    int rc = ssd_buspwr_set_role(USB_BUSPWR_ROLE_DRP_HOST);
    g_ssd_last_port_rc = rc;
    g_ssd_cc_lane = 0U;
    if (rc < 0) {
        g_ssd_last_start_rc = rc;
        g_ssd_state = SSD_ST_ERROR;
    } else {
        g_ssd_last_start_rc = 0;
        g_ssd_state = SSD_ST_WAITING;
    }
    ssd_reset_status_locked();
    return rc;
}

/* Non-blocking request from Sony UI menu thread (executes hardware transition on watcher thread). */
static int store_request_ssd_enabled(int on) {
    on = on ? 1 : 0;
    if (!on && (__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE) ||
                __atomic_load_n(&g_storage_busy, __ATOMIC_ACQUIRE))) {
        return -EBUSY;
    }
    __atomic_store_n(&g_ssd_want_enabled, on, __ATOMIC_RELEASE);
    __atomic_store_n(&g_ssd_ui_enabled, on, __ATOMIC_RELEASE);
    if (!on) {
        __atomic_store_n(&g_raw_mode, 0, __ATOMIC_RELEASE);
    }
    __atomic_store_n(&g_ssd_toggle_pending, 1, __ATOMIC_RELEASE);
    ssd_sync_bridge_lock(on);
    pthread_mutex_lock(&g_ctl_mu);
    rawrec_watcher_wake_locked();
    pthread_mutex_unlock(&g_ctl_mu);
    rawrec_kick_ui();
    return 0;
}

/* Bring up DWC3 Host with verified CC1/CC2 10 Gbps polarity and wait for /dev/sdX + exFAT. */
static int ssd_bringup_for_cc_locked(uint8_t cc_lane) {
    /* Verified A7M4 10 Gbps polarity: CC1 -> portMonitor=3, orientation=1; CC2 -> portMonitor=4, orientation=0 */
    int want_orient = (cc_lane == 1U) ? 1 : 0;
    g_ssd_cc_lane = cc_lane;
    g_ssd_state = SSD_ST_LINKING;
    ssd_reset_status_locked();
    /* Notify UI without holding g_ssd_mu, then re-lock to serialize hardware writes against suspend/disable. */
    pthread_mutex_unlock(&g_ssd_mu);
    rawrec_kick_ui();
    pthread_mutex_lock(&g_ssd_mu);

    if (!g_ssd_enabled || g_ssd_state != SSD_ST_LINKING ||
        __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) ||
        (__atomic_load_n(&g_ssd_toggle_pending, __ATOMIC_ACQUIRE) &&
         !__atomic_load_n(&g_ssd_want_enabled, __ATOMIC_ACQUIRE))) {
        return -ECANCELED;
    }

    (void)ssd_portmon_select_cc(cc_lane);
    ssd_sleep_ms(150U);
    if (__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) ||
        (__atomic_load_n(&g_ssd_toggle_pending, __ATOMIC_ACQUIRE) &&
         !__atomic_load_n(&g_ssd_want_enabled, __ATOMIC_ACQUIRE))) {
        ssd_teardown_xhci(250U);
        g_ssd_state = SSD_ST_WAITING;
        ssd_reset_status_locked();
        return -ECANCELED;
    }
    (void)ssd_fusb_set_orientation(want_orient);
    (void)ssd_dwc3_set_power("on");
    ssd_sleep_ms(150U);
    if (__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) ||
        (__atomic_load_n(&g_ssd_toggle_pending, __ATOMIC_ACQUIRE) &&
         !__atomic_load_n(&g_ssd_want_enabled, __ATOMIC_ACQUIRE))) {
        ssd_teardown_xhci(250U);
        g_ssd_state = SSD_ST_WAITING;
        ssd_reset_status_locked();
        return -ECANCELED;
    }
    (void)ssd_ensure_uasp_kmods();
    int drd_rc = ssd_fusb_set_drd(1);
    g_ssd_host_active = 1;
    g_ssd_last_start_rc = drd_rc;

    /* Wait up to 5.0 s (50 x 100 ms) for /dev/sdX + exFAT partition enumeration. */
    int max_iters = g_ssd_mock_root ? 5 : 50;
    int got_disk = 0;
    for (int i = 0; i < max_iters; ++i) {
        if (!g_ssd_enabled || g_ssd_state != SSD_ST_LINKING ||
            __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) ||
            __atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) ||
            (__atomic_load_n(&g_ssd_toggle_pending, __ATOMIC_ACQUIRE) &&
             !__atomic_load_n(&g_ssd_want_enabled, __ATOMIC_ACQUIRE))) {
            if (g_ssd_state == SSD_ST_LINKING) {
                ssd_teardown_xhci(250U);
                g_ssd_state = SSD_ST_WAITING;
                ssd_reset_status_locked();
            }
            return -ECANCELED;
        }
        if (ssd_scan_devices_locked()) {
            got_disk = 1;
            if (g_ssd_status.can_write_files ||
                (strcmp(g_ssd_status.fs_type, "NO_PART") != 0 && i >= (g_ssd_mock_root ? 1 : 10)) ||
                i >= (g_ssd_mock_root ? 2 : 20)) {
                break;
            }
        }
        pthread_mutex_unlock(&g_ssd_mu);
        ssd_sleep_ms(100U);
        pthread_mutex_lock(&g_ssd_mu);
    }

    if (got_disk && g_ssd_status.ready && g_ssd_state == SSD_ST_LINKING) {
        g_ssd_state = SSD_ST_READY;
        g_ssd_status.ssd_state = (int)SSD_ST_READY;
        g_ssd_status.host_active = 1;
        g_ssd_last_start_rc = 0;
        ssd_publish_ui_snapshot_locked();
        return 0;
    }

    if (g_ssd_state == SSD_ST_LINKING) {
        ssd_teardown_xhci(1000U);
        g_ssd_last_start_rc = -ETIMEDOUT;
        g_ssd_state = SSD_ST_ERROR;
        ssd_reset_status_locked();
    }
    return -ETIMEDOUT;
}

static void ssd_resume_from_suspend_locked(void) {
    (void)ssd_ensure_uasp_kmods();
    int rc = ssd_buspwr_set_role(USB_BUSPWR_ROLE_DRP_HOST);
    g_ssd_last_port_rc = rc;
    g_ssd_cc_lane = 0U;
    g_ssd_suspend_mono_ms = 0ULL;
    g_ssd_host_reheals++;
    __atomic_store_n(&g_power_off_active, 0, __ATOMIC_RELEASE);
    if (rc < 0) {
        g_ssd_last_start_rc = rc;
        g_ssd_state = SSD_ST_ERROR;
    } else {
        g_ssd_last_start_rc = 0;
        g_ssd_state = SSD_ST_WAITING;
        if (!g_ssd_mock_root) {
            g_ssd_rearm_mono_ms = ssd_mono_ms() + 2500ULL;
        }
    }
    ssd_reset_status_locked();
}

static int ssd_disk_still_present_locked(void) {
    if (!g_ssd_status.ready || strncmp(g_ssd_status.disk_node, "/dev/", 5) != 0) return 0;
    const char *dname = g_ssd_status.disk_node + 5;
    char sz_path[64];
    snprintf(sz_path, sizeof(sz_path), "/sys/block/%.16s/size", dname);
    return ssd_read_sysfs_u64(sz_path) > 0ULL ? 1 : 0;
}

/* Periodic watcher tick (called from rawrec_watcher_thread every 200-250 ms when enabled). */
static void store_poll_idle(void) {
    int ui_changed = 0;
    pthread_mutex_lock(&g_ssd_mu);
    store_resolve_apis();

    /* 1. Process pending UI enable/disable toggle first */
    if (__atomic_load_n(&g_ssd_toggle_pending, __ATOMIC_ACQUIRE)) {
        int want = __atomic_load_n(&g_ssd_want_enabled, __ATOMIC_ACQUIRE);
        if (want != g_ssd_enabled || (want == 0 && g_ssd_state != SSD_ST_OFF)) {
            if (ssd_apply_enable_locked(want, 1) == 0) {
                ui_changed = 1;
            }
        } else {
            __atomic_store_n(&g_ssd_toggle_pending, 0, __ATOMIC_RELEASE);
            ssd_publish_ui_snapshot_locked();
        }
    }

    if (!g_ssd_status_init) {
        ssd_reset_status_locked();
    }

    /* 2. State machine tick */
    if (!g_ssd_enabled || g_ssd_state == SSD_ST_OFF) {
        pthread_mutex_unlock(&g_ssd_mu);
        if (ui_changed) rawrec_kick_ui();
        return;
    }

    uint64_t now_ms = ssd_mono_ms();
    if (g_ssd_state == SSD_ST_SUSPENDED) {
        uint64_t cur_delta = ssd_boottime_ms() - now_ms;
        if (cur_delta > g_ssd_suspend_delta_ms + 800ULL ||
            (g_ssd_suspend_mono_ms > 0ULL && now_ms >= g_ssd_suspend_mono_ms + 12000ULL)) {
            ssd_resume_from_suspend_locked();
            ui_changed = 1;
        }
    } else if (g_ssd_state == SSD_ST_WAITING) {
        ssd_fusb_info_t fi;
        if (ssd_read_fusb(&fi) == 0 && fi.vbus_port1 == 1) {
            g_ssd_rearm_mono_ms = 0ULL;
            if (now_ms >= g_ssd_cc_retry_mono_ms) {
                pthread_mutex_unlock(&g_ssd_mu);
                uint8_t cc = ssd_beets_query_cc_lane();
                pthread_mutex_lock(&g_ssd_mu);
                if (cc == 0U && !g_ssd_mock_root) {
                    g_ssd_cc_retry_mono_ms = ssd_mono_ms() + 800ULL;
                } else {
                    g_ssd_cc_retry_mono_ms = 0ULL;
                }
                int disable_req = (__atomic_load_n(&g_ssd_toggle_pending, __ATOMIC_ACQUIRE) &&
                                   !__atomic_load_n(&g_ssd_want_enabled, __ATOMIC_ACQUIRE));
                if (g_ssd_enabled && g_ssd_state == SSD_ST_WAITING && !disable_req &&
                    !__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE) &&
                    !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) &&
                    (cc == 1U || cc == 2U)) {
                    (void)ssd_bringup_for_cc_locked(cc);
                    ui_changed = 1;
                }
            }
        } else {
            g_ssd_cc_retry_mono_ms = 0ULL;
            if (g_ssd_rearm_mono_ms != 0ULL && now_ms >= g_ssd_rearm_mono_ms) {
                g_ssd_rearm_mono_ms = 0ULL;
                g_ssd_last_port_rc = ssd_buspwr_set_role(USB_BUSPWR_ROLE_DRP_HOST);
            }
        }
    } else if (g_ssd_state == SSD_ST_READY) {
        /* Lightweight health check ONLY: VBUS + /sys/block/sdX/size (zero VBR pread I/O!). */
        ssd_fusb_info_t fi;
        int vbus_ok = (ssd_read_fusb(&fi) == 0 && fi.vbus_port1 == 1);
        int blk_ok  = ssd_disk_still_present_locked();
        if (!vbus_ok || !blk_ok) {
            if (g_ssd_exfat.mounted) exfat_unmount(&g_ssd_exfat);
            ssd_teardown_xhci(1000U);
            g_ssd_cc_lane = 0U;
            g_ssd_state = SSD_ST_WAITING;
            ssd_reset_status_locked();
            ui_changed = 1;
        }
    } else if (g_ssd_state == SSD_ST_ERROR) {
        /* Unplugging after error automatically returns to WAITING so replug retries cleanly */
        ssd_fusb_info_t fi;
        if (ssd_read_fusb(&fi) == 0 && fi.vbus_port1 == 0) {
            g_ssd_cc_lane = 0U;
            g_ssd_last_start_rc = 0;
            g_ssd_state = SSD_ST_WAITING;
            ssd_reset_status_locked();
            ui_changed = 1;
        }
    }

    pthread_mutex_unlock(&g_ssd_mu);
    if (ui_changed) rawrec_kick_ui();
}

static uint64_t store_poll_interval_ns(void) {
    int st = __atomic_load_n(&g_ssd_ui_state, __ATOMIC_ACQUIRE);
    int en = __atomic_load_n(&g_ssd_ui_enabled, __ATOMIC_ACQUIRE);
    if (!en && st == SSD_ST_OFF) return UINT64_MAX;
    if (st == SSD_ST_READY) return 250000000ULL;
    return 200000000ULL;
}

static void store_on_suspend(void) {
    pthread_mutex_lock(&g_ssd_mu);
    g_ssd_suspend_cnt++;
    __atomic_store_n(&g_ssd_ui_bench_pending, 0, __ATOMIC_RELEASE);
    if (g_ssd_exfat.mounted) {
        exfat_unmount(&g_ssd_exfat);
    }
    if (g_ssd_enabled) {
        if (!g_ssd_mock_root && g_ssd_state == SSD_ST_READY) {
            sync();
        }
        /* Give UASP uas_disconnect() (free_streams + scsi_remove_host) extra settle margin before SINK. */
        ssd_teardown_xhci((g_ssd_status_init && g_ssd_status.is_uasp) ? 500U : 250U);
        g_ssd_last_port_rc = ssd_buspwr_set_role(USB_BUSPWR_ROLE_SINK);
        g_ssd_cc_lane = 0U;
        g_ssd_rearm_mono_ms = 0ULL;
        g_ssd_suspend_mono_ms = ssd_mono_ms();
        g_ssd_suspend_delta_ms = ssd_boottime_ms() - g_ssd_suspend_mono_ms;
        g_ssd_state = SSD_ST_SUSPENDED;
        ssd_reset_status_locked();
    } else {
        __atomic_store_n(&g_power_off_active, 0, __ATOMIC_RELEASE);
    }
    pthread_mutex_unlock(&g_ssd_mu);
}

static void store_init_state(void) {
    pthread_mutex_lock(&g_ssd_mu);
    store_resolve_apis();
    int enabled = 0;
    (void)ssd_cfg_load(&enabled);

    g_ssd_enabled = enabled;
    __atomic_store_n(&g_ssd_want_enabled, enabled, __ATOMIC_RELEASE);
    __atomic_store_n(&g_ssd_toggle_pending, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_ssd_ui_bench_pending, 0, __ATOMIC_RELEASE);
    ssd_sync_bridge_lock(enabled);

    if (!enabled) {
        __atomic_store_n(&g_raw_mode, 0, __ATOMIC_RELEASE);
        g_ssd_state = SSD_ST_OFF;
        g_ssd_host_active = 0;
        g_ssd_cc_lane = 0U;
        ssd_reset_status_locked();
        pthread_mutex_unlock(&g_ssd_mu);
        return;
    }

    /* Cold boot: load UASP kmods (if staged under /log) + arm Beets DRP/Host + 5 s settle re-arm */
    (void)ssd_ensure_uasp_kmods();
    g_ssd_host_active = 0;
    g_ssd_last_port_rc = ssd_buspwr_set_role(USB_BUSPWR_ROLE_DRP_HOST);
    if (g_ssd_last_port_rc < 0) {
        g_ssd_state = SSD_ST_ERROR;
    } else {
        g_ssd_state = SSD_ST_WAITING;
        if (!g_ssd_mock_root) {
            g_ssd_rearm_mono_ms = ssd_mono_ms() + 5000ULL;
        }
    }
    ssd_reset_status_locked();
    pthread_mutex_unlock(&g_ssd_mu);
}

static const char *ssd_state_name(int st) {
    switch ((ssd_state_t)st) {
        case SSD_ST_OFF:       return "OFF";
        case SSD_ST_WAITING:   return "WAITING";
        case SSD_ST_LINKING:   return "LINKING";
        case SSD_ST_READY:     return "READY";
        case SSD_ST_BENCHING:  return "BENCHING";
        case SSD_ST_ERROR:     return "ERROR";
        case SSD_ST_SUSPENDED: return "SUSPENDED";
        default:               return "UNKNOWN";
    }
}

static int ssd_handle_host_cmd(const char *arg) {
    int rc = 0;
    if (strcmp(arg, "status") == 0) {
        /* Read-only status query */
    } else if (strcmp(arg, "on") == 0 || strcmp(arg, "1") == 0) {
        pthread_mutex_lock(&g_ssd_mu);
        rc = ssd_apply_enable_locked(1, 1);
        if (rc == 0 && g_ssd_state == SSD_ST_WAITING) {
            ssd_fusb_info_t fi;
            if (ssd_read_fusb(&fi) == 0 && fi.vbus_port1 == 1) {
                pthread_mutex_unlock(&g_ssd_mu);
                uint8_t cc = ssd_beets_query_cc_lane();
                pthread_mutex_lock(&g_ssd_mu);
                if (cc == 1U || cc == 2U) (void)ssd_bringup_for_cc_locked(cc);
            }
        }
        pthread_mutex_unlock(&g_ssd_mu);
        rawrec_kick_ui();
    } else if (strcmp(arg, "off") == 0 || strcmp(arg, "0") == 0) {
        pthread_mutex_lock(&g_ssd_mu);
        rc = ssd_apply_enable_locked(0, 1);
        pthread_mutex_unlock(&g_ssd_mu);
        rawrec_kick_ui();
    } else {
        write_status("state=ERROR op=ssd_host error=invalid_arg arg=%s\n", arg);
        return -EINVAL;
    }

    raw_store_status_t snap;
    pthread_mutex_lock(&g_ssd_mu);
    if (!g_ssd_status_init) ssd_reset_status_locked();
    g_ssd_status.ssd_enabled = g_ssd_enabled;
    g_ssd_status.ssd_state   = (int)g_ssd_state;
    g_ssd_status.cc_lane     = g_ssd_cc_lane;
    snap = g_ssd_status;
    pthread_mutex_unlock(&g_ssd_mu);

    write_status(
        "state=%s op=ssd_host ssd_enabled=%d ssd_state=%s cc=%u host_active=%d rc=%d port_rc=%d start_rc=%d stop_rc=%d"
        " ssd_ready=%d disk=%s part=%s fs=%s usb_mbps=%d uasp=%d qd=%u model=%s disk_gb=%.1f part_gb=%.1f exfat_ckb=%u speed_mbs=%.1f\n",
        (rc == 0) ? "OK" : "ERROR", snap.ssd_enabled, ssd_state_name(snap.ssd_state), (unsigned)snap.cc_lane,
        snap.host_active, rc, snap.host_port_rc, snap.host_start_rc, snap.host_stop_rc,
        snap.ready, snap.disk_node, snap.dev_node, snap.fs_type,
        snap.usb_speed_mbps, snap.is_uasp, snap.queue_depth, snap.model,
        (double)snap.disk_size_bytes / 1e9, (double)snap.part_size_bytes / 1e9,
        snap.exfat_cluster_kb, snap.speed_mbs);
    return rc;
}

static void store_get_status_ex(raw_store_status_t *out, int force_scan) {
    pthread_mutex_lock(&g_ssd_mu);
    if (!g_ssd_status_init) ssd_reset_status_locked();
    if (force_scan && g_ssd_enabled && g_ssd_host_active && g_ssd_state == SSD_ST_READY) {
        (void)ssd_scan_devices_locked();
    }
    g_ssd_status.ssd_enabled   = g_ssd_enabled;
    g_ssd_status.ssd_state     = (int)g_ssd_state;
    g_ssd_status.cc_lane       = g_ssd_cc_lane;
    g_ssd_status.host_active   = g_ssd_host_active;
    g_ssd_status.host_port_rc  = g_ssd_last_port_rc;
    g_ssd_status.host_start_rc = g_ssd_last_start_rc;
    g_ssd_status.host_stop_rc  = g_ssd_last_stop_rc;
    g_ssd_status.host_reheals  = g_ssd_host_reheals;
    g_ssd_status.host_suspends = g_ssd_suspend_cnt;
    g_ssd_status.uasp_kmod_rc  = g_ssd_uasp_kmod_rc;
    *out = g_ssd_status;
    pthread_mutex_unlock(&g_ssd_mu);
}

static void store_get_status(raw_store_status_t *out) {
    store_get_status_ex(out, 0);
}

/* Hardware sustainable throughput ceiling on ILCE-7M4:
 *   - PCIe Gen3 CP->AP DMA auto-switched during REC (live-verified ~2,888 MB/s; no longer the bottleneck)
 *   - USB 3.2 Gen 2 (10 Gbps) bus ceiling ~950 MB/s (once SSD Speed Test runs, actual sustained write
 *     speed * SSD_BENCH_MARGIN dynamically clamps max_mbs to the attached enclosure/SSD capability)
 *   - USB 3.0 (5 Gbps) -> 350 MB/s; USB 2.0 (480 Mbps) -> 35 MB/s */
#define SSD_MAX_USB31_MBS 950.0
#define SSD_MAX_USB30_MBS 350.0
#define SSD_MAX_USB20_MBS  35.0
#define SSD_BENCH_MARGIN   0.98

static void store_compute_menu_gates(double need6_mbs, double need16_mbs,
                                     uint32_t raw6_bytes, uint32_t raw16_bytes, uint32_t cap_limit,
                                     int *out_r6_ok, int *out_r16_ok) {
    double max_mbs = SSD_MAX_USB31_MBS;
    /* Lock-free atomic read: Sony UI thread never blocks on g_ssd_mu. */
    if (__atomic_load_n(&g_ssd_ui_ready, __ATOMIC_ACQUIRE)) {
        int usb_mbps   = __atomic_load_n(&g_ssd_ui_usb_mbps, __ATOMIC_RELAXED);
        uint32_t sx100 = __atomic_load_n(&g_ssd_ui_speed_x100, __ATOMIC_RELAXED);
        if (usb_mbps > 0 && usb_mbps < 5000) {
            max_mbs = SSD_MAX_USB20_MBS;
        } else if (usb_mbps >= 5000 && usb_mbps < 10000) {
            max_mbs = SSD_MAX_USB30_MBS;
        }
        if (sx100 > 0U) {
            double meas = ((double)sx100 * 0.01) * SSD_BENCH_MARGIN;
            if (meas < max_mbs) max_mbs = meas;
        }
    }

    *out_r6_ok  = (raw6_bytes  <= cap_limit && need6_mbs  <= max_mbs) ? 1 : 0;
    *out_r16_ok = (raw16_bytes <= cap_limit && need16_mbs <= max_mbs) ? 1 : 0;
}

static void store_ensure_dir(const char *dir) { (void)dir; }

static int store_prepare_button_rec(char *out_drive, int *out_slot, char out_err[48]) {
    raw_store_status_t st;
    store_get_status(&st);
    if (!st.ssd_enabled) {
        snprintf(out_err, 48U, "ssd_disabled");
        return -1;
    }
    /* If SSD is currently linking, wait up to 3.0 s for it to finish */
    for (int tries = 0;
         tries < 30 && !g_stop_req && !g_power_off_active && !g_core_shutdown &&
         st.ssd_state == SSD_ST_LINKING;
         ++tries) {
        ssd_sleep_ms(100U);
        store_get_status(&st);
    }
    if (g_stop_req || g_power_off_active || g_core_shutdown) {
        snprintf(out_err, 48U, "aborted_by_user");
        return -1;
    }
    if (!st.ready || st.ssd_state != SSD_ST_READY) {
        snprintf(out_err, 48U, "no_ssd");
        return -1;
    }
    if (strcmp(st.fs_type, "exFAT") != 0) {
        snprintf(out_err, 48U, "ssd_not_exfat_%s", st.fs_type);
        return -1;
    }
    pthread_mutex_lock(&g_ssd_mu);
    if (g_ssd_exfat.mounted) exfat_unmount(&g_ssd_exfat);
    char real_part[512];
    ssd_resolve_path(real_part, sizeof(real_part), st.dev_node);
    if (exfat_mount(&g_ssd_exfat, real_part, ssd_current_dos_ts()) != 0) {
        pthread_mutex_unlock(&g_ssd_mu);
        snprintf(out_err, 48U, "ssd_exfat_mount_fail");
        return -1;
    }
    uint64_t free_b = exfat_count_free_bytes(&g_ssd_exfat);
    if (free_b < 256ULL * 1024ULL * 1024ULL) {
        exfat_unmount(&g_ssd_exfat);
        pthread_mutex_unlock(&g_ssd_mu);
        snprintf(out_err, 48U, "ssd_full_%uMB", (unsigned)(free_b / (1024ULL * 1024ULL)));
        return -1;
    }
    pthread_mutex_unlock(&g_ssd_mu);
    *out_drive = 'S';
    *out_slot  = 0;
    return 0;
}

static void store_finish_button_rec(void) {
    pthread_mutex_lock(&g_ssd_mu);
    if (g_ssd_exfat.mounted) {
        exfat_unmount(&g_ssd_exfat);
    }
    pthread_mutex_unlock(&g_ssd_mu);
}

static void store_build_next_clip_path(char drive, int slot, char out_path[128], int *out_is_sd) {
    (void)drive;
    (void)slot;
    if (out_is_sd) *out_is_sd = 2;
    uint32_t next_n = exfat_next_clip_num(&g_ssd_exfat);
    snprintf(out_path, 128U, "%s/C%04u.SRAW", SSD_CLIP_DIR, next_n);
}

static void store_enter_rec(char drive, int *out_mrec, int *out_pg) {
    (void)drive;
    if (out_mrec) *out_mrec = 0;
    if (out_pg)   *out_pg   = 0;
}

static void store_exit_rec(char drive, int mrec, int pg) {
    (void)drive; (void)mrec; (void)pg;
}

typedef exfat_io_plan_t store_io_plan_t;

static int store_async_write_supported(void) {
    return (g_ssd_status_init && g_ssd_status.ready &&
            g_ssd_status.is_uasp && g_ssd_status.queue_depth >= 4U) ? 1 : 0;
}

static int store_plan_direct_write(uint64_t fd, uint32_t len, store_io_plan_t *plan) {
    return exfat_plan_aligned_write(&g_ssd_exfat, fd, len, plan);
}

static int store_exec_direct_plan(const store_io_plan_t *plan, const void *buf) {
    return exfat_exec_io_plan(&g_ssd_exfat, plan, buf);
}

static int store_truncate_file(uint64_t fd, uint64_t new_size) {
    return exfat_truncate(&g_ssd_exfat, fd, new_size);
}

static void store_mark_io_aborted(void) {
    exfat_mark_io_aborted(&g_ssd_exfat);
}

typedef struct {
    exfat_io_plan_t plan;
    const void     *buf;
    int             rc;
} ssd_bench_qd2_job_t;

static void *ssd_bench_qd2_exec_fn(void *arg) {
    ssd_bench_qd2_job_t *j = (ssd_bench_qd2_job_t *)arg;
    j->rc = exfat_exec_io_plan(&g_ssd_exfat, &j->plan, j->buf);
    return NULL;
}

/* Benchmark USB SSD (exFAT 4/8/16 MiB sequential O_DIRECT write; fallback RO direct for CLI). */
static void store_handle_bench(const char *drive_req, int mb) {
    (void)drive_req;
    if (mb < 16) mb = 16;
    if (mb > 1024) mb = 1024;

    raw_store_status_t st;
    pthread_mutex_lock(&g_ssd_mu);
    if (!g_ssd_status_init) ssd_reset_status_locked();
    if (!g_ssd_enabled || !g_ssd_status.ready || g_ssd_state != SSD_ST_READY) {
        st = g_ssd_status;
        pthread_mutex_unlock(&g_ssd_mu);
        __atomic_store_n(&g_ssd_ui_bench_pending, 0, __ATOMIC_RELEASE);
        write_status("state=ERROR op=bench backend=ssd error=no_ssd ssd_enabled=%d ssd_state=%s\n",
                     st.ssd_enabled, ssd_state_name(st.ssd_state));
        rawrec_kick_ui();
        return;
    }
    g_ssd_state = SSD_ST_BENCHING;
    g_ssd_status.ssd_state = (int)SSD_ST_BENCHING;
    g_ssd_status.bench_failed = 0;
    ssd_publish_ui_snapshot_locked();
    st = g_ssd_status;
    pthread_mutex_unlock(&g_ssd_mu);
    rawrec_kick_ui();

    unsigned char *buf = (unsigned char *)alloc_aligned_4k(ALIGNED_IO_CHUNK);
    if (!buf) {
        pthread_mutex_lock(&g_ssd_mu);
        if (g_ssd_state == SSD_ST_BENCHING) g_ssd_state = SSD_ST_READY;
        g_ssd_status.ssd_state = (int)g_ssd_state;
        g_ssd_status.bench_failed = 1;
        ssd_publish_ui_snapshot_locked();
        pthread_mutex_unlock(&g_ssd_mu);
        __atomic_store_n(&g_ssd_ui_bench_pending, 0, __ATOMIC_RELEASE);
        write_status("state=ERROR op=bench backend=ssd error=aligned_malloc_failed\n");
        rawrec_kick_ui();
        return;
    }

    int bench_ok = 0;
    double best_mbs = 0.0;

    if (strcmp(st.fs_type, "exFAT") == 0) {
        for (uint32_t i = 0U; i < ALIGNED_IO_CHUNK; ++i) {
            buf[i] = (unsigned char)((i * 37U + 13U) & 0xFFU);
        }
        char real_part[512];
        ssd_resolve_path(real_part, sizeof(real_part), st.dev_node);
        if (g_ssd_exfat.mounted) exfat_unmount(&g_ssd_exfat);
        if (exfat_mount(&g_ssd_exfat, real_part, ssd_current_dos_ts()) != 0) {
            free(buf);
            pthread_mutex_lock(&g_ssd_mu);
            if (g_ssd_state == SSD_ST_BENCHING) g_ssd_state = SSD_ST_READY;
            g_ssd_status.ssd_state = (int)g_ssd_state;
            g_ssd_status.bench_failed = 1;
            ssd_publish_ui_snapshot_locked();
            pthread_mutex_unlock(&g_ssd_mu);
            __atomic_store_n(&g_ssd_ui_bench_pending, 0, __ATOMIC_RELEASE);
            write_status("state=ERROR op=bench backend=ssd error=exfat_mount_failed part=%s\n", st.dev_node);
            rawrec_kick_ui();
            return;
        }
        uint64_t free_mb = exfat_count_free_bytes(&g_ssd_exfat) / (1024ULL * 1024ULL);
        write_status("state=BENCHING backend=ssd mode=exfat_write_direct part=%s direct=%d free_mb=%" PRIu64 " chunk_bytes=%u target_mb=%d\n",
                     st.dev_node, g_ssd_exfat.used_direct, free_mb, ALIGNED_IO_CHUNK, mb);

        uint64_t bfd = 0ULL;
        const char *bpath = "/A7IV_RAW/_BENCH.BIN";
        if (exfat_open(&g_ssd_exfat, bpath, &bfd, 6, ssd_current_dos_ts()) != 0) {
            exfat_unmount(&g_ssd_exfat);
            free(buf);
            pthread_mutex_lock(&g_ssd_mu);
            if (g_ssd_state == SSD_ST_BENCHING) g_ssd_state = SSD_ST_READY;
            g_ssd_status.ssd_state = (int)g_ssd_state;
            g_ssd_status.bench_failed = 1;
            ssd_publish_ui_snapshot_locked();
            pthread_mutex_unlock(&g_ssd_mu);
            __atomic_store_n(&g_ssd_ui_bench_pending, 0, __ATOMIC_RELEASE);
            write_status("state=ERROR op=bench backend=ssd error=exfat_open_failed part=%s\n", st.dev_node);
            rawrec_kick_ui();
            return;
        }

        uint32_t nchunks = (uint32_t)((mb + 3) / 4);
        if (nchunks < 2U) nchunks = 2U;
        uint64_t wr_total = 0ULL;
        int errs = 0;
        double sum_sec = 0.0, max_ms = 0.0, max_sec = 0.0;

        /* Warmup 1x 4 MiB chunk */
        if (exfat_write(&g_ssd_exfat, bfd, buf, ALIGNED_IO_CHUNK) != (int)ALIGNED_IO_CHUNK) {
            ++errs;
        }
        for (uint32_t i = 0U; errs == 0 && !g_power_off_active && !g_core_shutdown && i < nchunks; ++i) {
            double t0 = now_sec();
            int wr = exfat_write(&g_ssd_exfat, bfd, buf, ALIGNED_IO_CHUNK);
            double t1 = now_sec();
            if (wr != (int)ALIGNED_IO_CHUNK) {
                ++errs;
                break;
            }
            double dt = t1 - t0;
            if (dt < 0.0) dt = 0.0;
            double ms = dt * 1000.0;
            if (ms > max_ms) max_ms = ms;
            if (dt > max_sec) max_sec = dt;
            sum_sec += dt;
            wr_total += (uint64_t)wr;
        }
        if (g_power_off_active || g_core_shutdown) ++errs;
        double tc0 = now_sec();
        int crc = exfat_close(&g_ssd_exfat, bfd);
        double tc1 = now_sec();
        (void)exfat_remove(&g_ssd_exfat, bpath);
        if (crc != 0) ++errs;

        /* 8 MiB sequential pass matching actual WRITER_MIN_IO_CHUNK (plus QD=2 pipelined pass on UASP) */
        double w8m_mbs = 0.0;
        double w8m_qd2_mbs = 0.0;
        if (errs == 0 && !g_power_off_active && !g_core_shutdown) {
            const uint32_t chunk8 = 2U * ALIGNED_IO_CHUNK;
            unsigned char *buf8 = (unsigned char *)alloc_aligned_4k(chunk8);
            if (buf8) {
                memcpy(buf8, buf, ALIGNED_IO_CHUNK);
                memcpy(buf8 + ALIGNED_IO_CHUNK, buf, ALIGNED_IO_CHUNK);
                uint64_t bfd8 = 0ULL;
                const char *bpath8 = "/A7IV_RAW/_BENCH8.BIN";
                int e8 = 0;
                if (exfat_open(&g_ssd_exfat, bpath8, &bfd8, 6, ssd_current_dos_ts()) == 0) {
                    uint32_t n8 = (uint32_t)((mb + 7) / 8);
                    if (n8 < 4U) n8 = 4U;
                    if (n8 > 16U) n8 = 16U;
                    double t8_0 = now_sec();
                    for (uint32_t i = 0U; e8 == 0 && !g_power_off_active && !g_core_shutdown && i < n8; ++i) {
                        if (exfat_write(&g_ssd_exfat, bfd8, buf8, chunk8) != (int)chunk8) e8 = 1;
                    }
                    if (g_power_off_active || g_core_shutdown) e8 = 1;
                    double t8_1 = now_sec();
                    if (exfat_close(&g_ssd_exfat, bfd8) != 0) e8 = 1;
                    (void)exfat_remove(&g_ssd_exfat, bpath8);
                    if (e8 == 0 && t8_1 > t8_0) {
                        w8m_mbs = ((double)n8 * (double)chunk8) / ((t8_1 - t8_0) * 1e6);
                    }
                }

                /* On UASP (queue_depth >= 4), benchmark the exact QD=2 pipelined write path used during REC. */
                if (e8 == 0 && st.is_uasp && st.queue_depth >= 4U &&
                    !g_power_off_active && !g_core_shutdown) {
                    unsigned char *buf8_b = (unsigned char *)alloc_aligned_4k(chunk8);
                    if (buf8_b) {
                        memcpy(buf8_b, buf8, chunk8);
                        uint64_t bfdq = 0ULL;
                        const char *bpathq = "/A7IV_RAW/_BENCHQ.BIN";
                        int eq = 0;
                        if (exfat_open(&g_ssd_exfat, bpathq, &bfdq, 6, ssd_current_dos_ts()) == 0) {
                            uint32_t nq = (uint32_t)((mb + 7) / 8);
                            if (nq < 8U) nq = 8U;
                            if (nq > 32U) nq = 32U;
                            /* 1x 8 MiB warmup */
                            if (exfat_write(&g_ssd_exfat, bfdq, buf8, chunk8) != (int)chunk8) eq = 1;
                            if (eq == 0) {
                                pthread_t qtid[2];
                                ssd_bench_qd2_job_t qjob[2];
                                int qact[2] = { 0, 0 };
                                const unsigned char *qbufs[2] = { buf8, buf8_b };
                                uint32_t done_q = 0U;
                                double tq_0 = now_sec();
                                for (uint32_t i = 0U; eq == 0 && !g_power_off_active && !g_core_shutdown && i < nq; ++i) {
                                    uint32_t s = i & 1U;
                                    if (qact[s]) {
                                        pthread_join(qtid[s], NULL);
                                        qact[s] = 0;
                                        if (qjob[s].rc != 0) { eq = 1; break; }
                                        ++done_q;
                                    }
                                    memset(&qjob[s], 0, sizeof(qjob[s]));
                                    qjob[s].buf = qbufs[s];
                                    if (exfat_plan_aligned_write(&g_ssd_exfat, bfdq, chunk8, &qjob[s].plan) != 0) {
                                        eq = 1;
                                        break;
                                    }
                                    if (pthread_create(&qtid[s], NULL, ssd_bench_qd2_exec_fn, &qjob[s]) != 0) {
                                        if (exfat_exec_io_plan(&g_ssd_exfat, &qjob[s].plan, qjob[s].buf) != 0) eq = 1;
                                        else ++done_q;
                                    } else {
                                        qact[s] = 1;
                                    }
                                }
                                for (int s = 0; s < 2; ++s) {
                                    if (qact[s]) {
                                        pthread_join(qtid[s], NULL);
                                        qact[s] = 0;
                                        if (qjob[s].rc != 0) eq = 1;
                                        else ++done_q;
                                    }
                                }
                                if (g_power_off_active || g_core_shutdown) eq = 1;
                                double tq_1 = now_sec();
                                if (exfat_close(&g_ssd_exfat, bfdq) != 0) eq = 1;
                                (void)exfat_remove(&g_ssd_exfat, bpathq);
                                if (eq == 0 && done_q == nq && tq_1 > tq_0) {
                                    w8m_qd2_mbs = ((double)nq * (double)chunk8) / ((tq_1 - tq_0) * 1e6);
                                }
                            } else {
                                (void)exfat_close(&g_ssd_exfat, bfdq);
                                (void)exfat_remove(&g_ssd_exfat, bpathq);
                            }
                        }
                        free(buf8_b);
                    }
                }
                free(buf8);
            }
        }

        int used_direct = g_ssd_exfat.used_direct;
        exfat_unmount(&g_ssd_exfat);
        free(buf);

        double eff_sec = sum_sec;
        uint64_t eff_bytes = wr_total;
        if (errs == 0 && nchunks >= 4U && wr_total > (uint64_t)ALIGNED_IO_CHUNK && sum_sec > max_sec) {
            eff_sec = sum_sec - max_sec;
            eff_bytes = wr_total - (uint64_t)ALIGNED_IO_CHUNK;
        }
        double mbs = (errs == 0 && eff_sec > 0.0) ? ((double)eff_bytes / (eff_sec * 1e6)) : 0.0;
        double avg_ms = (errs == 0 && nchunks > 0U) ? ((sum_sec * 1000.0) / (double)nchunks) : 0.0;
        best_mbs = (w8m_mbs > mbs) ? w8m_mbs : mbs;
        if (w8m_qd2_mbs > best_mbs) best_mbs = w8m_qd2_mbs;
        bench_ok = (errs == 0 && best_mbs > 0.0) ? 1 : 0;

        pthread_mutex_lock(&g_ssd_mu);
        if (g_ssd_state == SSD_ST_BENCHING) {
            g_ssd_state = ssd_disk_still_present_locked() ? SSD_ST_READY : SSD_ST_WAITING;
        }
        g_ssd_status.ssd_state = (int)g_ssd_state;
        if (bench_ok && g_ssd_state == SSD_ST_READY) {
            g_ssd_status.speed_mbs = best_mbs;
            g_ssd_status.bench_failed = 0;
        } else if (g_ssd_state == SSD_ST_READY) {
            g_ssd_status.bench_failed = 1;
        }
        ssd_publish_ui_snapshot_locked();
        pthread_mutex_unlock(&g_ssd_mu);
        __atomic_store_n(&g_ssd_ui_bench_pending, 0, __ATOMIC_RELEASE);
        rawrec_kick_ui();

        write_status(
            "state=%s op=bench backend=ssd mode=exfat_write_direct dev=%s part=%s fs=%s usb_mbps=%d uasp=%d qd=%u model=%s"
            " direct=%d max_sec_kb=%u/%u free_mb=%" PRIu64 " chunk_bytes=%u target_mb=%d"
            " write_mbs=%.2f w8m_mbs=%.2f w8m_qd2_mbs=%.2f avg_4m_ms=%.2f max_4m_ms=%.2f"
            " close_ms=%.1f errs=%d exfat_ckb=%u exfat_clusters=%u\n",
            bench_ok ? "DONE" : "ERROR",
            st.disk_node, st.dev_node, st.fs_type, st.usb_speed_mbps, st.is_uasp, st.queue_depth, st.model,
            used_direct, st.max_sectors_kb, st.max_hw_sectors_kb,
            free_mb, ALIGNED_IO_CHUNK, mb, mbs, w8m_mbs, w8m_qd2_mbs, avg_ms, max_ms,
            (tc1 - tc0) * 1000.0, errs, st.exfat_cluster_kb, st.exfat_clusters);
        return;
    }

    /* Non-exFAT fallback (CLI only): read-only O_DIRECT benchmark */
    char real_disk[512];
    ssd_resolve_path(real_disk, sizeof(real_disk), st.disk_node);
    int fd = open(real_disk, O_RDONLY | O_DIRECT);
    int used_direct = 1;
    if (fd < 0) {
        fd = open(real_disk, O_RDONLY);
        used_direct = 0;
    }
    if (fd < 0) {
        free(buf);
        pthread_mutex_lock(&g_ssd_mu);
        if (g_ssd_state == SSD_ST_BENCHING) g_ssd_state = SSD_ST_READY;
        g_ssd_status.ssd_state = (int)g_ssd_state;
        g_ssd_status.bench_failed = 1;
        ssd_publish_ui_snapshot_locked();
        pthread_mutex_unlock(&g_ssd_mu);
        __atomic_store_n(&g_ssd_ui_bench_pending, 0, __ATOMIC_RELEASE);
        write_status("state=ERROR op=bench backend=ssd error=open_failed dev=%s errno=%d\n", st.disk_node, errno);
        rawrec_kick_ui();
        return;
    }

    uint32_t nchunks = (uint32_t)((mb + 3) / 4);
    if (nchunks < 2U) nchunks = 2U;
    uint64_t read_total = 0ULL, off = 0ULL;
    int errs = 0, last_errno = 0;
    double sum_sec = 0.0, max_ms = 0.0, max_sec = 0.0;

    if (pread(fd, buf, ALIGNED_IO_CHUNK, 0) != (ssize_t)ALIGNED_IO_CHUNK) {
        ++errs; last_errno = errno;
    } else {
        off += (uint64_t)ALIGNED_IO_CHUNK;
    }
    for (uint32_t i = 0U; errs == 0 && !g_power_off_active && !g_core_shutdown && i < nchunks; ++i) {
        if (st.disk_size_bytes > (uint64_t)ALIGNED_IO_CHUNK &&
            off + (uint64_t)ALIGNED_IO_CHUNK > st.disk_size_bytes) {
            off = 0ULL;
        }
        double t0 = now_sec();
        ssize_t rd = pread(fd, buf, ALIGNED_IO_CHUNK, (off_t)off);
        double t1 = now_sec();
        if (rd != (ssize_t)ALIGNED_IO_CHUNK) {
            ++errs; last_errno = errno; break;
        }
        double dt = (t1 > t0) ? (t1 - t0) : 0.0;
        if (dt * 1000.0 > max_ms) max_ms = dt * 1000.0;
        if (dt > max_sec) max_sec = dt;
        sum_sec += dt;
        read_total += (uint64_t)rd;
        off += (uint64_t)rd;
    }
    if (g_power_off_active || g_core_shutdown) ++errs;
    free(buf);
    close(fd);

    double eff_sec = sum_sec;
    uint64_t eff_bytes = read_total;
    if (errs == 0 && nchunks >= 4U && read_total > (uint64_t)ALIGNED_IO_CHUNK && sum_sec > max_sec) {
        eff_sec = sum_sec - max_sec;
        eff_bytes = read_total - (uint64_t)ALIGNED_IO_CHUNK;
    }
    double mbs = (errs == 0 && eff_sec > 0.0) ? ((double)eff_bytes / (eff_sec * 1e6)) : 0.0;
    double avg_ms = (errs == 0 && nchunks > 0U) ? ((sum_sec * 1000.0) / (double)nchunks) : 0.0;

    pthread_mutex_lock(&g_ssd_mu);
    if (g_ssd_state == SSD_ST_BENCHING) {
        g_ssd_state = ssd_disk_still_present_locked() ? SSD_ST_READY : SSD_ST_WAITING;
    }
    g_ssd_status.ssd_state = (int)g_ssd_state;
    if (errs == 0 && g_ssd_state == SSD_ST_READY) {
        g_ssd_status.speed_mbs = mbs;
        g_ssd_status.bench_failed = 0;
    } else if (g_ssd_state == SSD_ST_READY) {
        g_ssd_status.bench_failed = 1;
    }
    ssd_publish_ui_snapshot_locked();
    pthread_mutex_unlock(&g_ssd_mu);
    __atomic_store_n(&g_ssd_ui_bench_pending, 0, __ATOMIC_RELEASE);
    rawrec_kick_ui();

    write_status(
        "state=%s op=bench backend=ssd mode=ro_direct dev=%s part=%s fs=%s usb_mbps=%d model=%s"
        " direct=%d chunk_bytes=%u target_mb=%d read_mbs=%.2f avg_4m_ms=%.2f max_4m_ms=%.2f"
        " errs=%d errno=%d exfat_ckb=%u exfat_clusters=%u\n",
        (errs == 0) ? "DONE" : "ERROR",
        st.disk_node, st.dev_node, st.fs_type, st.usb_speed_mbps, st.model,
        used_direct, ALIGNED_IO_CHUNK, mb, mbs, avg_ms, max_ms,
        errs, last_errno, st.exfat_cluster_kb, st.exfat_clusters);
}

#endif /* !RAWREC_ENABLE_INTERNAL_MEDIA */
#endif /* A7M4_RAW_REC_STORE_SSD_H */
