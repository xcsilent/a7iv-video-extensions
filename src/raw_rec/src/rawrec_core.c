/*
 * ILCE-7M4 Monolithic In-Process Continuous RAW Video Recorder Plugin
 * (/usr/lib/librawrec.so or /log/librawrec.so).
 *
 * Loaded once at boot by liba7iv_loader.so via a7iv_plugin_init(appfw_base, bridge):
 *   - Body MOVIE button trigger + native LCD/EVF REC frame, red dot, 0:00 timer, standby RAW badge.
 *   - Orthogonal "RAW Rec" menu (permanent 2 rows: Off / Lossless Comp; RAW16 code retained under #if 0).
 *   - Zero-second-copy 4 MiB-aligned circular byte ring + QD=2 O_DIRECT USB SSD (or optional internal Fsys).
 *   - SRAW v3 container with P0 (hardware VFC + camera RTC SMPTE TC + synced BWF .WAV + shared clip_uid),
 *     P1 (live exposure/lens/WB), P2 (unlimited inline 2000 Hz CP LMB 6-axis Gyro+Accel + O(1) A7M4INDX),
 *     and native Sony UPM MSS + APS power-save inhibition during RAW recording.
 *
 * Modular layout (single-TU hidden-visibility build, zero symbol export bloat):
 *   - raw_rec_common.h   : Timing, thread prio/affinity, LE serialization, SRAW index & ring primitives
 *   - raw_rec_meta.h     : P0 RTC/SMPTE + P1 live appFw.so .bss metadata + SRAW v3 header/frame/index packers
 *   - raw_rec_gyro.h     : P2 2000 Hz CP LMB IMU zero-heap inline ring poller
 *   - raw_rec_audio.h    : ADT OSAL 0x827F0741 audio capture + hardware VFC sync + 4096 B BWF WAV writer
 *   - raw_rec_sys.h      : UPM sleep inhibit, Sony REC beep, API resolution, LED tally & path/mem helpers
 *   - raw_rec_store_*.h  : Compile-time storage backend (USB SSD O_DIRECT exFAT vs optional internal Fsys)
 *   - raw_rec_pipeline.h : Pipelined QD=2 disk writer, multi-slot DMM->ring copy thread & UI/LED ticker
 *   - raw_rec_capture.h  : Continuous RAW capture session engine (handle_rec)
 *   - raw_rec_cp_ctrl.h  : CP RAM DMA bounce, mode geometry, ext-format rules & handle_button_rec
 *   - raw_rec_ui.h       : appFw.so RawPluginBridge HUD, menu gating, strings, layout & key callbacks
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/eventfd.h>
#include <sys/inotify.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#include "rawrec_abi.h"
#include "rawrec_store.h"
#include "a7iv_plugin_abi.h"
#include "a7iv_sony_menu.h"

#define RAWREC_PLUGIN_VERSION 3U
#define RAWREC_MENU_PAGE      1591U
#define RAWREC_MENU_UI_ID     1568U
#define RAWREC_MENU_ITEM_BASE 5600U
#define RAWREC_STR_BASE_ID    0x0200FFE0U

#define CMD_PATH    "/tmp_wbshd/raw_rec_cmd"
#define STATUS_PATH "/tmp_wbshd/raw_rec_status"
#define STATUS_TMP  "/tmp_wbshd/raw_rec_status.tmp"

#define ALIGNED_IO_CHUNK (4U * 1024U * 1024U)  /* 4 MiB base alignment unit (exact multiple of 512B/4K/128K/1M) */
#if RAWREC_ENABLE_INTERNAL_MEDIA
#define WRITER_MIN_IO_CHUNK (4U * 1024U * 1024U)
#define WRITER_MAX_IO_CHUNK (4U * 1024U * 1024U)
#else
/* USB 3.1 BOT benchmarked on Realtek RTL9210: 8 MiB sequential O_DIRECT (+48 MB/s over 4 MiB)
 * cuts xHCI/SCSI pipeline drains in half; dynamically coalesces up to 16 MiB when backlog builds. */
#define WRITER_MIN_IO_CHUNK (8U * 1024U * 1024U)
#define WRITER_MAX_IO_CHUNK (16U * 1024U * 1024U)
#endif

typedef uint32_t (*fsys_get_mount_drives_fn)(void);
typedef int (*fsys_mkdir_fn)(const char *path);
typedef int (*fsys_open_fn)(const char *path, uint64_t *fd_out, int flags);
typedef int (*fsys_write_fn)(uint64_t fd, const void *buf, uint32_t len);
typedef int (*fsys_seek_fn)(uint64_t fd, int64_t offset, int32_t whence, uint64_t *out_pos);
typedef int (*fsys_close_fn)(uint64_t fd);
typedef int (*fsys_remove_fn)(const char *path);
typedef int (*fsys_movie_rec_fn)(char drive);

typedef uint64_t (*dmm_alloc_fn)(uint32_t size, uint32_t *out_handle);
typedef void (*dmm_free_fn)(uint32_t handle);
typedef int (*sen_dma_transfer_fn)(int dir, uint64_t src, uint64_t dst, uint32_t len);

typedef struct {
    int32_t on_off;
    int32_t pattern;
    int32_t param;
    char name[12];
} indctr_state_t;

typedef void *(*indctr_get_instance_fn)(void);
typedef int (*indctr_set_state_fn)(void *inst, int led_id, indctr_state_t *st);
typedef void (*indctr_release_instance_fn)(void *inst);
typedef int (*mpr_get_movie_rec_filename_fn)(const void *in_param, void *out_param);
typedef int (*mpr_get_movie_rec_param_fn)(void *rec_param);
typedef int (*mpr_get_file_path_and_clip_umid_fn)(void *rec_param, uint32_t *slot_ids, uint32_t num_slots,
                                                  uint8_t thumb_id, void *rec_seq_info,
                                                  uint8_t is_take, uint8_t force_inc_title);
typedef int (*mpr_notify_filename_update_fn)(void);
typedef uint32_t (*mpr_get_slot_id_from_drive_fn)(void *msidconv, unsigned char drive);
typedef struct __attribute__((packed)) {
    int16_t  tz_offset_min; /* +0..+1 */
    uint16_t year;          /* +2..+3 (e.g. 2026) */
    uint8_t  month;         /* +4 (1..12) */
    uint8_t  day;           /* +5 (1..31) */
    uint8_t  hour;          /* +6 (0..23) */
    uint8_t  minute;        /* +7 (0..59) */
    uint8_t  second;        /* +8 (0..59) */
    uint8_t  pad9;          /* +9 */
    uint16_t msec;          /* +10..+11 (0..999) */
} sony_localtime_t;
typedef int (*mpr_get_ltm_fn)(sony_localtime_t *out_ltm);

/* OSAL + DataflowInfra ADT (0x827F0741) direct audio tap (zero mpr::Codec / AVBBC conflict) */
typedef int (*osal_dynamic_id_alloc_fn)(uint32_t cmd, uint32_t param, uint32_t *out_id);
typedef int (*osal_dynamic_id_free_fn)(uint32_t cmd, uint32_t param, uintptr_t id);
typedef int (*osal_valloc_msg_wait_fn)(uint32_t dst_id, void **out_msg, uint32_t size, uint32_t flag);
typedef int (*osal_set_msg_src_fn)(void *msg, uint32_t src_id);
typedef int (*osal_snd_msg_fn)(uint32_t dst_id, void *msg);
typedef int (*osal_rcv_msg_tmo_fn)(uint32_t mbx_id, void **out_msg, int32_t tmo);
typedef int (*osal_free_msg_fn)(uint32_t mbx_id, void *msg);
typedef void (*df_ctor_fn)(void *obj);
typedef void (*df_dtor_fn)(void *obj);
typedef int (*df_msg_set_data_fn)(void *msg, void *data, uint16_t len);
typedef int (*df_msg_set_u32_fn)(void *msg, uint32_t id);
typedef int (*df_sender_send_async_fn)(void *sender, uint32_t dst_id, void *df_msg);

static const uint64_t CP_DDR_BUS_MIN   = 0x0500000000ULL;
static const uint64_t CP_DDR_BUS_MAX   = 0x057E000000ULL;
static const uint64_t CP_DDR_LOCAL_MIN = 0x0080000000ULL;
static const uint64_t CP_DDR_LOCAL_MAX = 0x00FE000000ULL;
/* Verified from DmmCfg.bin (unit 0x1d0 / rule 0x192) & libsencore.so:_Z9dmm_allocjPj:
 *   - Unit 0x1d0 is strictly 0x1400000 (20.00 MiB = 20,971,520 B).
 *   - Calling dmm_alloc(size > 20 MiB) triggers a bug in Sony's _Z9dmm_allocjPj where it
 *     acquires the sole 20 MiB unit, fails `cmp req, 0x1400000`, and returns 0 WITHOUT
 *     freeing the handle — causing all future dmm_alloc() calls to block 10 s forever! */
#define AP_DMM_UNIT_BYTES (20U * 1024U * 1024U)
static const uint64_t AP_DMM_PHYS_MIN  = 0x0400000000ULL;
static const uint64_t AP_DMM_PHYS_MAX  = 0x0500000000ULL;
static const uint32_t MAX_FRAME_BYTES  = AP_DMM_UNIT_BYTES - 4096U;
static const uint32_t PROBE_BYTES      = 256U;

typedef struct {
    fsys_get_mount_drives_fn get_drives;
    fsys_mkdir_fn mkdir_fn;
    fsys_open_fn open_fn;
    fsys_write_fn write_fn;
    fsys_seek_fn seek_fn;
    fsys_close_fn close_fn;
    fsys_remove_fn remove_fn;
    fsys_movie_rec_fn enter_movie_rec;
    fsys_movie_rec_fn exit_movie_rec;
    fsys_movie_rec_fn pg_enter;
    fsys_movie_rec_fn pg_exit;
    dmm_alloc_fn dmm_alloc;
    dmm_free_fn dmm_free;
    sen_dma_transfer_fn dma_transfer;
    indctr_get_instance_fn indctr_get;
    indctr_set_state_fn indctr_set;
    indctr_release_instance_fn indctr_rel;
    mpr_get_movie_rec_filename_fn get_movie_filename;
    mpr_get_movie_rec_param_fn get_movie_rec_param;
    mpr_get_file_path_and_clip_umid_fn get_file_path_and_umid;
    mpr_notify_filename_update_fn notify_filename_update;
    mpr_get_slot_id_from_drive_fn get_slot_id_from_drive;
    mpr_get_ltm_fn get_ltm;
    void *mpr_msidconv;
    void *mpr_gp_param_board;
    osal_dynamic_id_alloc_fn osal_dyn_alloc;
    osal_dynamic_id_free_fn osal_dyn_free;
    osal_valloc_msg_wait_fn osal_valloc;
    osal_set_msg_src_fn osal_set_src;
    osal_snd_msg_fn osal_snd;
    osal_rcv_msg_tmo_fn osal_rcv_tmo;
    osal_free_msg_fn osal_free;
    df_ctor_fn df_msg_ctor;
    df_dtor_fn df_msg_dtor;
    df_msg_set_data_fn df_msg_set_data;
    df_msg_set_u32_fn df_msg_set_src;
    df_msg_set_u32_fn df_msg_set_reply;
    df_ctor_fn df_sender_ctor;
    df_dtor_fn df_sender_dtor;
    df_sender_send_async_fn df_sender_send_async;
    void *dl_fsys;
    void *dl_sencore;
    void *dl_mpr;
    void *dl_df;
    void *dl_osal;
    int fsys_ok;
    int sencore_ok;
    int led_ok;
    int mpr_namer_ok;
    int audio_api_ok;
} api_t;

static api_t g_api;
static uint64_t g_raw_page_obj[24];
static uint64_t g_raw_row_objs[RAWREC_MENU_ROWS_MAX][16];
static uint64_t g_ssd_page_objs[RAWREC_SSD_MENU_COUNT][24];
static uint64_t g_ssd_en_rows[2][16];
static uint64_t g_ssd_name_rows[1][16];
static uint64_t g_ssd_speed_rows[1][16];
static uint64_t g_ssd_bench_rows[2][16];
static uint64_t (*g_row_objs_ptr)[16] = g_raw_row_objs;
static volatile int g_core_shutdown = 0;
static pthread_t g_watcher_tid;
static int g_watcher_running = 0;
static int g_plugin_started = 0;

/* Interactive button/menu control state (shared between InfraInput callback & worker thread) */
static volatile int g_raw_mode = 0;           /* 0=Off, 1=RAW6 (12bit SRAW), 2=RAW16 (16bit SRAW) */
static volatile int g_raw6_ok = 0;            /* 1 when active card speed supports RAW6 at current mode/fps */
static volatile int g_raw16_ok = 0;           /* 1 when active card speed supports RAW16 at current mode/fps */
static volatile int g_rec_active = 0;         /* 1 while recording is active */
static volatile int g_ui_rec_show = 0;        /* 1 while native LCD/EVF REC frame + timer should be shown */
static volatile int g_ui_ssd_missing = 0;     /* 1 in SSD backend when no SSD is attached -> HUD shows "NO SSD" */
static volatile uint32_t g_ui_rec_sec = 0U;   /* Elapsed recording seconds for native 0:00 timer */
static volatile uint32_t g_ui_drawn_sec = 0xFFFFFFFFU; /* Last elapsed second actually rendered by UI thread */
static volatile pid_t    g_ui_thread_tid = 0; /* Sony ui_screen_updater TID pinned to CPU0 during REC */
static volatile int      g_ui_thread_pinned = 0;
static volatile uint64_t g_ui_rec_start_ns = 0ULL; /* CLOCK_MONOTONIC start timestamp for jitter-free HUD timer */
static volatile uint32_t g_ui_frame_dim = 0U; /* 0=bright red 0xBB, 1=dim red 0x88 (SD warning pulse) */
static volatile int g_stop_req = 0;           /* 1 to stop current recording immediately */
static volatile int g_btn_start_req = 0;      /* 1 when MOVIE button pressed to start recording */
static volatile int g_bench_req = 0;          /* 1 when Setup > USB > SSD Speed Test clicked */
static volatile int g_swallow_movie_up = 0;
static volatile int g_swallow_menu_up = 0;
static volatile int g_swallow_pb_up = 0;
static int g_bridge_attached = 0;
static uintptr_t g_appfw_base = 0;
static char g_last_warn[96] = "none";

/* Cached mode / frame-budget state (media-agnostic) */
static uint32_t g_cached_mode_key      = 0x0B20U;
static uint32_t g_cached_cap_bytes     = 0U;
static double   g_cached_need6_mbs     = 0.0;
static double   g_cached_need16_mbs    = 0.0;
static double   g_cached_target_fps    = 25.0;

/* Lightweight key-event telemetry ring (read by --ping for live verification) */
static volatile uint32_t g_key_calls = 0U;
static volatile uint32_t g_key_hist_phy[4] = { 0U, 0U, 0U, 0U };
static volatile uint32_t g_key_hist_w1[4]  = { 0U, 0U, 0U, 0U };
static volatile uint32_t g_key_hist_st[4]  = { 0U, 0U, 0U, 0U };
static volatile uint32_t g_key_hist_idx    = 0U;

#define RAW_RESTR_ENABLED        4230U
#define RAW_RESTR_DISABLED       4234U

static pthread_mutex_t g_ctl_mu  = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_ctl_cv;
static int             g_ctl_cv_init = 0;
static int             g_watcher_wake_fd = -1;
static pthread_mutex_t g_menu_mu = PTHREAD_MUTEX_INITIALIZER;
static volatile int    g_storage_busy = 0;

static void rawrec_watcher_wake_locked(void) {
    if (g_ctl_cv_init) pthread_cond_broadcast(&g_ctl_cv);
    if (g_watcher_wake_fd >= 0) {
        uint64_t one = 1ULL;
        ssize_t r = write(g_watcher_wake_fd, &one, sizeof(one));
        (void)r;
    }
}

static int g_led_cur_on = -1;
static uint64_t g_led_last_toggle_ns = 0ULL;
static volatile int g_power_off_active = 0;

/* Forward declarations needed by rawrec_sys.c (defined later in rawrec_cp_ctrl.c / rawrec_ui.c) */
static int is_movie_menu_mode(void);
static uint32_t read_active_ext_sel(void);

/* ---------- Focused Submodules ---------- */
#include "rawrec_common.c"
#include "rawrec_meta.c"
#include "rawrec_gyro.c"
#include "rawrec_audio.c"
#include "rawrec_sys.c"

/* Forward declarations for UI/menu/state helpers defined below */
static void refresh_idle_state(int force_cp_read);
static int is_movie_liveview(void);
static void rawrec_kick_ui(void);
static int rawrec_has_ui_updater(void);
static double compute_strict_target_fps(void);

/* Select compile-time storage backend: default USB SSD vs optional internal SD/CFA */
#if RAWREC_ENABLE_INTERNAL_MEDIA
#include "rawrec_store_internal.c"
#else
#include "rawrec_store_ssd.c"
#endif

/* ---------- Ping & Storage Benchmark ---------- */
static void handle_ping(void) {
    refresh_idle_state(1);
    raw_store_status_t st;
    store_get_status(&st);

    uint32_t sys_m = g_appfw_base ? *(const volatile uint32_t *)(g_appfw_base + 0x7FDB4B8U) : 0U;
    uint32_t sw_m  = g_appfw_base ? *(const volatile uint32_t *)(g_appfw_base + 0x8002328U) : 0U;
    uint32_t dir_m = g_appfw_base ? *(const volatile uint32_t *)(g_appfw_base + 0x7FE28D8U) : 0U;
    uint32_t exp_m = g_appfw_base ? *(const volatile uint32_t *)(g_appfw_base + 0x8002E68U) : 0U;
    int lv_ok = is_movie_liveview();
    char khist[128];
    uint32_t kcnt = g_key_calls;
    if (kcnt == 0U) {
        strcpy(khist, "none");
    } else {
        uint32_t base_i = g_key_hist_idx;
        snprintf(khist, sizeof(khist), "%x:%x:%x,%x:%x:%x,%x:%x:%x,%x:%x:%x",
                 g_key_hist_phy[(base_i + 0U) & 3U], g_key_hist_w1[(base_i + 0U) & 3U], g_key_hist_st[(base_i + 0U) & 3U],
                 g_key_hist_phy[(base_i + 1U) & 3U], g_key_hist_w1[(base_i + 1U) & 3U], g_key_hist_st[(base_i + 1U) & 3U],
                 g_key_hist_phy[(base_i + 2U) & 3U], g_key_hist_w1[(base_i + 2U) & 3U], g_key_hist_st[(base_i + 2U) & 3U],
                 g_key_hist_phy[(base_i + 3U) & 3U], g_key_hist_w1[(base_i + 3U) & 3U], g_key_hist_st[(base_i + 3U) & 3U]);
    }
    uint32_t mem_mb = read_mem_available_mb();
    uint32_t gen = 1U;
    p1_meta_snap_t p1;
    sample_p1_meta_from_appfw(&p1, 1);
    char p1_lens_tok[68];
    if (p1.lens_model[0] != '\0') {
        size_t li;
        for (li = 0U; li < 63U && p1.lens_model[li] != '\0'; ++li) {
            p1_lens_tok[li] = (p1.lens_model[li] == ' ') ? '_' : p1.lens_model[li];
        }
        p1_lens_tok[li] = '\0';
    } else {
        strcpy(p1_lens_tok, "none");
    }
    uint32_t mss_mask = g_appfw_base ? *(const volatile uint32_t *)(g_appfw_base + APPFW_UPM_MSS_MASK_OFF) : 0U;
    uint32_t b_sig = 0U, b_sil = 0U, b_se = 0U;
    read_beep_gates(&b_sig, &b_sil, &b_se);
    write_status(
        "state=READY version=%u gen=%u pid=%d backend=%s rtc_api=%d sencore_ok=%d led_ok=%d audio_api=%d"
        " bridge=%d ui_upd=%d raw_mode=%d raw6_ok=%d raw16_ok=%d raw16_en=%d rec_active=%d"
        " ssd_en=%d ssd_st=%s cc=%u host=%d host_rc=%d/%d/%d host_reheals=%u host_susp=%u ssd_ready=%d can_wr=%d ui_no_ssd=%d media=%s disk=%s part=%s fs=%s usb_mbps=%d uasp=%d qd=%u kmod_rc=%d"
        " model=%s disk_gb=%.1f part_gb=%.1f exfat_ckb=%u max_sec_kb=%u/%u clip_dir=%s speed_mbs=%.1f"
        " ps_held=%d/%d ps_rc=%d/%d/%d/%d mss_mask=0x%x beep=%u/%u/%u/%d"
        " mem_mb=%u mode=0x%04x fps=%.0f need6_mbs=%.1f need16_mbs=%.1f lv=%d(%u:%u:%u:%u)"
        " key_calls=%u keys=%s p1_iso=%u(%s) p1_ss=%u/%u p1_f=%.2f p1_ev=%+.1f p1_fl=%.1f(%u/%u)"
        " p1_wb=m%u/%uK/ab%d/gm%d p1_lens=%s(%u) last_warn=%s drives_mask=0x%08x drives=%s\n",
        RAWREC_PLUGIN_VERSION, gen, (int)getpid(), st.backend_is_ssd ? "ssd" : "internal",
        g_api.get_ltm ? 1 : 0, g_api.sencore_ok, g_api.led_ok, g_api.audio_api_ok,
        g_bridge_attached, rawrec_has_ui_updater(),
        (int)g_raw_mode, (int)g_raw6_ok, (int)g_raw16_ok, RAWREC_ENABLE_RAW16, (int)g_rec_active,
        st.ssd_enabled, ssd_state_name(st.ssd_state), (unsigned)st.cc_lane,
        st.host_active, st.host_port_rc, st.host_start_rc, st.host_stop_rc, st.host_reheals, st.host_suspends,
        st.ready, st.can_write_files, (int)g_ui_ssd_missing, st.media_label, st.disk_node, st.dev_node, st.fs_type,
        st.usb_speed_mbps, st.is_uasp, st.queue_depth, st.uasp_kmod_rc, st.model,
        (double)st.disk_size_bytes / 1e9, (double)st.part_size_bytes / 1e9,
        st.exfat_cluster_kb, st.max_sectors_kb, st.max_hw_sectors_kb, st.clip_dir, st.speed_mbs,
        g_upm_mss_held, g_upm_aps_held,
        g_upm_rc_mss_stop, g_upm_rc_aps_ng, g_upm_rc_aps_ok, g_upm_rc_mss_start, mss_mask,
        b_sig, b_sil, b_se, g_last_beep_rc,
        mem_mb, g_cached_mode_key, g_cached_target_fps,
        g_cached_need6_mbs, g_cached_need16_mbs, lv_ok, sys_m, sw_m, dir_m, exp_m,
        kcnt, khist,
        p1.iso, p1.iso_is_auto ? "A" : "M",
        p1.shutter_num, p1.shutter_den,
        (double)p1.fnumber_x100 * 0.01,
        (double)p1.ev_x100 * 0.01,
        (double)p1.focal_mm_x10 * 0.1, p1.raw_focal_x10, p1.raw_focal_fb,
        (unsigned)p1.wb_mode, (unsigned)p1.wb_kelvin, (int)p1.wb_ab, (int)p1.wb_gm,
        p1_lens_tok, (unsigned)p1.lens_attached,
        g_last_warn, st.drives_mask, st.drives_str);
}

static void handle_bench(const char *drive_req, int mb) {
    store_handle_bench(drive_req, mb);
}

#include "rawrec_pipeline.c"
#include "rawrec_capture.c"

static int is_ext_mode_raw_blocked(uint32_t ext_sel);

static void process_cmd_line(const char *line) {
    char copy[256];
    size_t len = strlen(line);
    if (len >= sizeof(copy)) len = sizeof(copy) - 1U;
    memcpy(copy, line, len);
    copy[len] = '\0';

    char *toks[8];
    int ntok = split_tokens(copy, toks, 8);
    if (ntok < 1) return;

    if (strcmp(toks[0], "ping") == 0) {
        handle_ping();
    } else if (strcmp(toks[0], "bench") == 0) {
        const char *drv = (ntok >= 2) ? toks[1] : "auto";
        int mb = (ntok >= 3) ? (int)parse_u64(toks[2], 0) : 128;
        storage_busy_enter();
        handle_bench(drv, mb);
        storage_busy_leave();
    } else if (strcmp(toks[0], "set_mode") == 0) {
        int m = (ntok >= 2) ? (int)parse_u64(toks[1], 0) : 0;
#if !RAWREC_ENABLE_RAW16
        if (m == 2) {
            write_status("state=ERROR op=set_mode error=raw16_disabled raw_mode=%d\n", (int)g_raw_mode);
            return;
        }
        if (m < 0 || m > 1) m = 0;
#else
        if (m < 0 || m > 2) m = 0;
#endif
        if (m != 0 && is_ext_mode_raw_blocked(read_active_ext_sel())) {
            write_status("state=ERROR op=set_mode error=ext_35k_use_og raw_mode=%d\n", (int)g_raw_mode);
            return;
        }
#if !RAWREC_ENABLE_INTERNAL_MEDIA
        if (m != 0 && !__atomic_load_n(&g_ssd_ui_enabled, __ATOMIC_ACQUIRE)) {
            write_status("state=ERROR op=set_mode error=ssd_disabled raw_mode=%d\n", (int)g_raw_mode);
            return;
        }
#endif
        __atomic_store_n(&g_raw_mode, m, __ATOMIC_RELEASE);
        rawrec_kick_ui();
        write_status("state=OK op=set_mode raw_mode=%d\n", m);
#if !RAWREC_ENABLE_INTERNAL_MEDIA
    } else if (strcmp(toks[0], "ssd_host") == 0) {
        const char *arg = (ntok >= 2) ? toks[1] : "status";
        (void)ssd_handle_host_cmd(arg);
#endif
    } else {
        write_status("state=ERROR error=unknown_cmd cmd=%s\n", toks[0]);
    }
}

#include "rawrec_cp_ctrl.c"
#include "rawrec_ui.c"

/* ---------- Idle Refresh, Background Watcher & Hot-Reload Lifecycle ---------- */
static void refresh_idle_state(int force_cp_read) {
    if (__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE)) return;
    resolve_apis();
    store_poll_idle();
    raw_store_status_t st_hud;
    store_get_status(&st_hud);
    int ssd_missing = (st_hud.backend_is_ssd && !st_hud.ready) ? 1 : 0;
    if (ssd_missing != __atomic_load_n(&g_ui_ssd_missing, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&g_ui_ssd_missing, ssd_missing, __ATOMIC_RELEASE);
        if (__atomic_load_n(&g_raw_mode, __ATOMIC_ACQUIRE) != 0) rawrec_kick_ui();
    }

    /* Skip cross-PCIe CP RAM DMA bounce during idle standby when RAW mode is Off
     * (still read once at boot / on explicit ping / when RAW mode is active). */
    int want_cp_read = force_cp_read ||
                       (__atomic_load_n(&g_raw_mode, __ATOMIC_ACQUIRE) != 0) ||
                       (g_cached_mode_key == 0U);
    if (want_cp_read && g_api.sencore_ok && is_movie_liveview()) {
        cp_bounce_t b;
        if (cp_bounce_open(&b) == 0) {
            unsigned char plan_buf[16];
            unsigned char slots_buf[CP_RING_SLOTS_BYTES];
            uint32_t new_mk = 0U, new_cb = 0U;
            int has_mk = 0, has_cb = 0;
            if (cp_ram_read(&b, CP_MODE_PLAN_VA, plan_buf, sizeof(plan_buf)) == 0) {
                uint32_t mk = get_u32_le(plan_buf);
                if (mk != 0U) { new_mk = mk; has_mk = 1; }
            }
            if (cp_ram_read(&b, CP_RING_SLOTS_VA, slots_buf, sizeof(slots_buf)) == 0) {
                for (uint32_t i = 0U; i < CP_RING_SLOT_COUNT; ++i) {
                    const unsigned char *sp = slots_buf + (size_t)i * CP_RING_SLOT_STRIDE;
                    if ((int32_t)get_u32_le(sp) != -1) {
                        new_cb = get_u32_le(sp + 0x18U);
                        has_cb = 1;
                        break;
                    }
                }
            }
            cp_bounce_close(&b);
            if (has_mk || has_cb) {
                pthread_mutex_lock(&g_menu_mu);
                if (has_mk) g_cached_mode_key = new_mk;
                if (has_cb) g_cached_cap_bytes = new_cb;
                pthread_mutex_unlock(&g_menu_mu);
            }
        }
    }
    update_menu_row_gates();
}

static void *rawrec_watcher_thread(void *arg) {
    (void)arg;
    resolve_apis();
    for (int i = 0; i < 10 && !g_core_shutdown; ++i) {
        struct timespec slp = { 0, 50000000L }; /* 50 ms */
        nanosleep(&slp, NULL);
    }
    if (g_core_shutdown) return NULL;
    refresh_idle_state(1);
    {
        raw_store_status_t st_boot;
        store_get_status(&st_boot);
        write_status("state=BOOTED version=%u gen=1 pid=%d backend=%s host=%d ssd_ready=%d bridge=%d ui_upd=%d led_ok=%d raw6_ok=%d raw16_ok=%d\n",
                     RAWREC_PLUGIN_VERSION,
                     (int)getpid(), st_boot.backend_is_ssd ? "ssd" : "internal",
                     st_boot.host_active, st_boot.ready,
                     g_bridge_attached, rawrec_has_ui_updater(), g_api.led_ok,
                     (int)g_raw6_ok, (int)g_raw16_ok);
    }

    /* Event-driven CMD_PATH watch: zero 20 Hz timer wakeups during idle standby. */
    int in_fd = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
    int in_wd = -1;
    if (in_fd >= 0) {
        in_wd = inotify_add_watch(in_fd, "/tmp_wbshd",
                                  IN_CLOSE_WRITE | IN_MOVED_TO | IN_CREATE);
        if (in_wd < 0) {
            close(in_fd);
            in_fd = -1;
        }
    }

    int last_raw_mode = __atomic_load_n(&g_raw_mode, __ATOMIC_ACQUIRE);
    uint64_t last_refresh_ns = now_ns();
    while (!__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE)) {
        int cur_mode = __atomic_load_n(&g_raw_mode, __ATOMIC_ACQUIRE);
        if (cur_mode != last_raw_mode) {
            last_raw_mode = cur_mode;
            refresh_idle_state(cur_mode != 0 ? 1 : 0);
            last_refresh_ns = now_ns();
        }
#if !RAWREC_ENABLE_INTERNAL_MEDIA
        if (__atomic_load_n(&g_ssd_toggle_pending, __ATOMIC_ACQUIRE)) {
            refresh_idle_state(0);
            last_refresh_ns = now_ns();
        }
#endif
        int do_btn_start = 0;
        int do_menu_bench = 0;
        pthread_mutex_lock(&g_ctl_mu);
        if (__atomic_load_n(&g_btn_start_req, __ATOMIC_ACQUIRE)) {
            __atomic_store_n(&g_btn_start_req, 0, __ATOMIC_RELEASE);
            if (!__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) &&
                !__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE)) {
                /* Clear g_stop_req BEFORE exposing g_rec_active=1 so no concurrent stop/MENU/power-off is lost */
                __atomic_store_n(&g_stop_req, 0, __ATOMIC_RELEASE);
                __atomic_store_n(&g_rec_active, 1, __ATOMIC_RELEASE);
                __atomic_store_n(&g_storage_busy, 1, __ATOMIC_RELEASE);
                do_btn_start = 1;
            }
        } else if (__atomic_load_n(&g_bench_req, __ATOMIC_ACQUIRE)) {
            __atomic_store_n(&g_bench_req, 0, __ATOMIC_RELEASE);
            if (!__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) &&
                !__atomic_load_n(&g_power_off_active, __ATOMIC_ACQUIRE)) {
                __atomic_store_n(&g_storage_busy, 1, __ATOMIC_RELEASE);
                do_menu_bench = 1;
            } else {
#if !RAWREC_ENABLE_INTERNAL_MEDIA
                __atomic_store_n(&g_ssd_ui_bench_pending, 0, __ATOMIC_RELEASE);
#endif
            }
        }
        pthread_mutex_unlock(&g_ctl_mu);

        if (do_btn_start) {
            handle_button_rec();
            pthread_mutex_lock(&g_ctl_mu);
            __atomic_store_n(&g_rec_active, 0, __ATOMIC_RELEASE);
            __atomic_store_n(&g_storage_busy, 0, __ATOMIC_RELEASE);
            if (g_ctl_cv_init) pthread_cond_broadcast(&g_ctl_cv);
            pthread_mutex_unlock(&g_ctl_mu);
            refresh_idle_state(1);
            last_refresh_ns = now_ns();
            continue;
        }

        if (do_menu_bench) {
            handle_bench("auto", 128);
            pthread_mutex_lock(&g_ctl_mu);
            __atomic_store_n(&g_storage_busy, 0, __ATOMIC_RELEASE);
            if (g_ctl_cv_init) pthread_cond_broadcast(&g_ctl_cv);
            pthread_mutex_unlock(&g_ctl_mu);
            update_menu_row_gates();
            rawrec_kick_ui();
            last_refresh_ns = now_ns();
            continue;
        }

        int fd = open(CMD_PATH, O_RDONLY);
        if (fd >= 0) {
            char buf[256];
            ssize_t n = read(fd, buf, sizeof(buf) - 1U);
            close(fd);
            unlink(CMD_PATH);
            if (n > 0) {
                buf[n] = '\0';
                process_cmd_line(buf);
                update_menu_row_gates();
            }
            continue;
        }

        uint64_t t_now = now_ns();
        uint64_t refresh_int_ns = store_poll_interval_ns();
        int fully_idle = (refresh_int_ns == UINT64_MAX &&
                          __atomic_load_n(&g_raw_mode, __ATOMIC_ACQUIRE) == 0);
        if (!fully_idle && refresh_int_ns != UINT64_MAX && t_now - last_refresh_ns >= refresh_int_ns) {
            refresh_idle_state(0);
            last_refresh_ns = t_now;
            t_now = now_ns();
        }

        int pending = (__atomic_load_n(&g_btn_start_req, __ATOMIC_ACQUIRE) ||
                       __atomic_load_n(&g_bench_req, __ATOMIC_ACQUIRE) ||
#if !RAWREC_ENABLE_INTERNAL_MEDIA
                       __atomic_load_n(&g_ssd_toggle_pending, __ATOMIC_ACQUIRE) ||
#endif
                       __atomic_load_n(&g_raw_mode, __ATOMIC_ACQUIRE) != last_raw_mode ||
                       __atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE));
        if (pending) continue;

        if (in_wd >= 0 && g_watcher_wake_fd >= 0) {
            int timeout_ms = -1;
            if (!fully_idle) {
                uint64_t eff_int_ns = (refresh_int_ns == UINT64_MAX) ? 1000000000ULL : refresh_int_ns;
                uint64_t elapsed_ns = (t_now >= last_refresh_ns) ? (t_now - last_refresh_ns) : 0ULL;
                uint64_t rem_ns = (eff_int_ns > elapsed_ns) ? (eff_int_ns - elapsed_ns) : 0ULL;
                timeout_ms = (int)(rem_ns / 1000000ULL);
                if (timeout_ms < 50) timeout_ms = 50;
                if (timeout_ms > 5000) timeout_ms = 5000;
            }
            struct pollfd pfds[2];
            pfds[0].fd = in_fd;
            pfds[0].events = POLLIN;
            pfds[0].revents = 0;
            pfds[1].fd = g_watcher_wake_fd;
            pfds[1].events = POLLIN;
            pfds[1].revents = 0;
            int prc = poll(pfds, 2, timeout_ms);
            if (prc > 0) {
                if (pfds[0].revents & POLLIN) {
                    char ibuf[512] __attribute__((aligned(__alignof__(struct inotify_event))));
                    while (read(in_fd, ibuf, sizeof(ibuf)) > 0) {}
                }
                if (pfds[1].revents & POLLIN) {
                    uint64_t v = 0ULL;
                    while (read(g_watcher_wake_fd, &v, sizeof(v)) > 0) {}
                }
            }
        } else {
            pthread_mutex_lock(&g_ctl_mu);
            if (!__atomic_load_n(&g_btn_start_req, __ATOMIC_ACQUIRE) &&
                !__atomic_load_n(&g_bench_req, __ATOMIC_ACQUIRE) &&
#if !RAWREC_ENABLE_INTERNAL_MEDIA
                !__atomic_load_n(&g_ssd_toggle_pending, __ATOMIC_ACQUIRE) &&
#endif
                !__atomic_load_n(&g_core_shutdown, __ATOMIC_ACQUIRE) &&
                g_ctl_cv_init) {
                if (fully_idle) {
                    (void)pthread_cond_wait(&g_ctl_cv, &g_ctl_mu);
                } else {
                    struct timespec ts;
                    clock_gettime(CLOCK_MONOTONIC, &ts);
                    ts.tv_nsec += 50000000L;
                    if (ts.tv_nsec >= 1000000000L) {
                        ts.tv_sec += 1;
                        ts.tv_nsec -= 1000000000L;
                    }
                    (void)pthread_cond_timedwait(&g_ctl_cv, &g_ctl_mu, &ts);
                }
            }
            pthread_mutex_unlock(&g_ctl_mu);
        }
    }
    if (in_fd >= 0) close(in_fd);
    return NULL;
}

static void rawrec_on_power_off(void) {
    pthread_mutex_lock(&g_ctl_mu);
    __atomic_store_n(&g_power_off_active, 1, __ATOMIC_RELEASE);
    __atomic_store_n(&g_pcie_power_off_seen, 1, __ATOMIC_RELEASE);
    __atomic_store_n(&g_stop_req, 1, __ATOMIC_RELEASE);
    __atomic_store_n(&g_btn_start_req, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_bench_req, 0, __ATOMIC_RELEASE);
    rawrec_watcher_wake_locked();

    /* Wait up to 6.0 s monotonic for active recording or benchmark exFAT/PrFILE2 close to finish cleanly */
    struct timespec dl;
    clock_gettime(CLOCK_MONOTONIC, &dl);
    dl.tv_sec += 6;
    while (__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE) ||
           __atomic_load_n(&g_storage_busy, __ATOMIC_ACQUIRE)) {
        if (g_ctl_cv_init) {
            if (pthread_cond_timedwait(&g_ctl_cv, &g_ctl_mu, &dl) == ETIMEDOUT) break;
        } else {
            pthread_mutex_unlock(&g_ctl_mu);
            struct timespec slp = { 0, 20000000L };
            nanosleep(&slp, NULL);
            pthread_mutex_lock(&g_ctl_mu);
            struct timespec now_t;
            clock_gettime(CLOCK_MONOTONIC, &now_t);
            if (now_t.tv_sec > dl.tv_sec ||
                (now_t.tv_sec == dl.tv_sec && now_t.tv_nsec >= dl.tv_nsec)) {
                break;
            }
        }
    }
    int still_busy = (__atomic_load_n(&g_rec_active, __ATOMIC_ACQUIRE) ||
                      __atomic_load_n(&g_storage_busy, __ATOMIC_ACQUIRE));
    pthread_mutex_unlock(&g_ctl_mu);

    /* Never unmount/destroy exFAT volume mutexes while an active writer or benchmark thread still holds it. */
    if (!still_busy) {
        store_on_suspend();
    } else {
        write_status("state=WARN op=power_off warn=storage_still_busy_skip_unmount\n");
        __atomic_store_n(&g_power_off_active, 0, __ATOMIC_RELEASE);
    }
#if RAWREC_ENABLE_INTERNAL_MEDIA
    /* On SSD backend, store_poll_idle() clears g_power_off_active when the post-resume holdoff expires. */
    __atomic_store_n(&g_power_off_active, 0, __ATOMIC_RELEASE);
#endif
}

/* ---------- Direct Sony 7-Map Registration & RawPluginBridge Attachment ---------- */
static uint32_t rawrec_ssd_always_avail(void) { return 1U; }
static uint32_t rawrec_ssd_zero_get(void) { return 0U; }
static void rawrec_ssd_noop_stage(uint32_t v) { (void)v; }
static void rawrec_ssd_noop_confirm(uint32_t item) { (void)item; }

static uint64_t rawrec_on_leaf_caution(const void *leaf) {
    if (leaf == (const void *)g_raw_page_obj) return 1ULL;
    for (uint32_t i = 0U; i < RAWREC_SSD_MENU_COUNT; ++i) {
        if (leaf == (const void *)g_ssd_page_objs[i]) return 1ULL;
    }
    return 0ULL;
}

static void rawrec_init_ssd_page_base(uint64_t dst[24], const uint64_t *page_tpl,
                                      const uint32_t *usb_leaf_tpl, uint32_t title_str_id,
                                      uint64_t (*rows_ptr)[16], uint32_t row_count,
                                      uint64_t get_fn, uint64_t confirm_fn,
                                      uint64_t screen_fn, uint64_t restr_fn) {
    for (uint32_t i = 0U; i < 24U; ++i) dst[i] = page_tpl[i];
    uint32_t *p = (uint32_t *)dst;
    /* Copy exact Still/Movie/S&Q/Auto visibility bitmap from stock USB Connection Mode (leaf_1113) */
    for (uint32_t i = 10U; i <= 20U; ++i) p[i] = usb_leaf_tpl[i];
    p[0]  = title_str_id;
    p[3]  = 0xFFFFFFFFU;
    p[6]  = 0x02FF0004U;
    p[7]  = 0x02FF0005U;
    p[8]  = 0x000004CFU; /* 1231: uses screen_fn (749) when non-NULL, else silent non-clickable */
    p[21] = row_count;
    p[24] = 0xFFFFFFFFU;
    p[25] = 0x3B98U;
    p[26] = 0x4E21U;
    p[46] = 0x00004E21U;
    dst[11] = (uint64_t)(uintptr_t)rows_ptr;
    dst[14] = (uint64_t)(uintptr_t)rawrec_ssd_always_avail;
    dst[15] = get_fn;
    dst[16] = (uint64_t)(uintptr_t)rawrec_ssd_noop_stage;
    dst[17] = confirm_fn;
    ((unsigned char *)p)[144] = 0U;
    dst[19] = screen_fn;
    dst[20] = 0ULL;
    dst[21] = restr_fn;
    dst[22] = 0ULL;
}

static void rawrec_attach_appfw_bridge(uintptr_t base, a7m4_raw_plugin_bridge_t *bridge) {
    const uint64_t *page_tpl     = (const uint64_t *)(base + A7IV_SONY_PAGE_TPL_VA);
    const uint64_t *row_tpl      = (const uint64_t *)(base + A7IV_SONY_ROW_TPL_XAVC_VA);
    const uint32_t *usb_leaf_tpl = (const uint32_t *)(base + 0x59112E8U); /* stock leaf_1113 */

    /* 1. Register Movie-mode RAW Rec menu (1591/1568, permanent 2 rows: Off / RAW6;
     *    RAW16 code preserved under #if RAWREC_ENABLE_RAW16 for quick future re-enable). */
    for (uint32_t i = 0U; i < 24U; ++i) g_raw_page_obj[i] = page_tpl[i];
    for (uint32_t n = 0U; n < RAWREC_MENU_ROWS; ++n) {
        a7iv_menu_init_row_clean(g_raw_row_objs[n], row_tpl,
                                 RAWREC_MENU_ITEM_BASE + n, RAWREC_STR_BASE_ID + 1U + n, n,
                                 1U, (n == 0U) ? RAW_RESTR_ENABLED : RAW_RESTR_DISABLED,
                                 A7IV_ROW_CLEAR_ICONS_PRMID);
    }
    uint32_t *p = (uint32_t *)g_raw_page_obj;
    p[0]  = RAWREC_STR_BASE_ID;
    p[3]  = 0xFFFFFFFFU;
    p[6]  = 0x02FF0004U;
    p[7]  = 0x02FF0005U;
    p[21] = RAWREC_MENU_ROWS;
    p[24] = 0xFFFFFFFFU;
    p[25] = 0x3B98U;
    p[26] = 0x4E21U;
    g_raw_page_obj[11] = (uint64_t)(uintptr_t)g_raw_row_objs;
    g_raw_page_obj[14] = (uint64_t)(uintptr_t)raw_menu_available;
    g_raw_page_obj[15] = (uint64_t)(uintptr_t)raw_menu_get;
    g_raw_page_obj[16] = (uint64_t)(uintptr_t)raw_menu_stage;
    g_raw_page_obj[17] = (uint64_t)(uintptr_t)raw_menu_confirm;
    ((unsigned char *)p)[144] = 0U;
    g_raw_page_obj[19] = (uint64_t)(uintptr_t)raw_menu_screen_749;
    g_raw_page_obj[20] = 0ULL;
    g_raw_page_obj[21] = (uint64_t)(uintptr_t)raw_menu_restr;
    g_raw_page_obj[22] = 0ULL;
    (void)a7iv_menu_register_leaf_7maps(base, RAWREC_MENU_PAGE, RAWREC_MENU_UI_ID,
                                        g_raw_page_obj, g_raw_row_objs, RAWREC_MENU_ROWS);

    /* 2. Register Setup > USB 4 SSD menu items (1592..1595 / 1569..1572) */
    a7iv_menu_init_row_clean(g_ssd_en_rows[0], row_tpl, RAWREC_SSD_ITEM_EN_OFF, RAWREC_SSD_STR_BASE + 4U, 0U, 1U, RAW_RESTR_ENABLED, A7IV_ROW_CLEAR_ICONS_PRMID);
    a7iv_menu_init_row_clean(g_ssd_en_rows[1], row_tpl, RAWREC_SSD_ITEM_EN_ON,  RAWREC_SSD_STR_BASE + 5U, 1U, 1U, RAW_RESTR_ENABLED, A7IV_ROW_CLEAR_ICONS_PRMID);
    rawrec_init_ssd_page_base(g_ssd_page_objs[0], page_tpl, usb_leaf_tpl, RAWREC_SSD_STR_BASE + 0U,
                              g_ssd_en_rows, 2U,
                              (uint64_t)(uintptr_t)ssd_en_menu_get,
                              (uint64_t)(uintptr_t)ssd_en_menu_confirm,
                              (uint64_t)(uintptr_t)raw_menu_screen_749,
                              (uint64_t)(uintptr_t)ssd_en_menu_restr);
    (void)a7iv_menu_register_leaf_7maps(base, RAWREC_SSD_PAGE_EN, RAWREC_SSD_UI_EN,
                                        g_ssd_page_objs[0], g_ssd_en_rows, 2U);

    a7iv_menu_init_row_clean(g_ssd_name_rows[0], row_tpl, RAWREC_SSD_ITEM_NAME, RAWREC_SSD_STR_BASE + 6U, 0U, 1U, RAW_RESTR_ENABLED, A7IV_ROW_CLEAR_ICONS_PRMID);
    rawrec_init_ssd_page_base(g_ssd_page_objs[1], page_tpl, usb_leaf_tpl, RAWREC_SSD_STR_BASE + 1U,
                              g_ssd_name_rows, 1U,
                              (uint64_t)(uintptr_t)rawrec_ssd_zero_get,
                              (uint64_t)(uintptr_t)rawrec_ssd_noop_confirm,
                              0ULL,
                              (uint64_t)(uintptr_t)ssd_ro_menu_restr);
    (void)a7iv_menu_register_leaf_7maps(base, RAWREC_SSD_PAGE_NAME, RAWREC_SSD_UI_NAME,
                                        g_ssd_page_objs[1], g_ssd_name_rows, 1U);

    a7iv_menu_init_row_clean(g_ssd_speed_rows[0], row_tpl, RAWREC_SSD_ITEM_SPEED, RAWREC_SSD_STR_BASE + 7U, 0U, 1U, RAW_RESTR_ENABLED, A7IV_ROW_CLEAR_ICONS_PRMID);
    rawrec_init_ssd_page_base(g_ssd_page_objs[2], page_tpl, usb_leaf_tpl, RAWREC_SSD_STR_BASE + 2U,
                              g_ssd_speed_rows, 1U,
                              (uint64_t)(uintptr_t)rawrec_ssd_zero_get,
                              (uint64_t)(uintptr_t)rawrec_ssd_noop_confirm,
                              0ULL,
                              (uint64_t)(uintptr_t)ssd_ro_menu_restr);
    (void)a7iv_menu_register_leaf_7maps(base, RAWREC_SSD_PAGE_SPEED, RAWREC_SSD_UI_SPEED,
                                        g_ssd_page_objs[2], g_ssd_speed_rows, 1U);

    a7iv_menu_init_row_clean(g_ssd_bench_rows[0], row_tpl, RAWREC_SSD_ITEM_BENCH_ST, RAWREC_SSD_STR_BASE + 8U, 0U, 0U, RAW_RESTR_ENABLED, A7IV_ROW_CLEAR_ICONS_PRMID);
    a7iv_menu_init_row_clean(g_ssd_bench_rows[1], row_tpl, RAWREC_SSD_ITEM_BENCH_GO, RAWREC_SSD_STR_BASE + 9U, 1U, 1U, RAW_RESTR_ENABLED, A7IV_ROW_CLEAR_ICONS_PRMID);
    rawrec_init_ssd_page_base(g_ssd_page_objs[3], page_tpl, usb_leaf_tpl, RAWREC_SSD_STR_BASE + 3U,
                              g_ssd_bench_rows, 2U,
                              (uint64_t)(uintptr_t)rawrec_ssd_zero_get,
                              (uint64_t)(uintptr_t)ssd_bench_menu_confirm,
                              (uint64_t)(uintptr_t)raw_menu_screen_749,
                              (uint64_t)(uintptr_t)ssd_bench_menu_restr);
    (void)a7iv_menu_register_leaf_7maps(base, RAWREC_SSD_PAGE_BENCH, RAWREC_SSD_UI_BENCH,
                                        g_ssd_page_objs[3], g_ssd_bench_rows, 2U);

    /* 3. Direct-wire RawPluginBridge slots (zero Dekker/shell indirection) */
    bridge->on_set_str       = rawrec_on_set_str;
    bridge->on_layout        = rawrec_on_layout;
    bridge->on_key           = rawrec_on_key_event;
    bridge->on_rec_state     = (void (*)(void *, void *, void *, void *, void *))rawrec_on_rec_state;
    bridge->on_rec_dot       = (void (*)(void *, void *, void *, void *, void *))rawrec_on_rec_dot;
    bridge->on_rec_time      = (void (*)(void *, void *, void *, void *, void *))rawrec_on_rec_time;
    bridge->on_rec_frame_lcd = (void (*)(void *, void *))rawrec_on_rec_frame_lcd;
    bridge->on_rec_frame_evf = (void (*)(void *, void *))rawrec_on_rec_frame_evf;
    bridge->on_power_off     = rawrec_on_power_off;
    bridge->usb_ssd_locked   = 0U;
    bridge->on_leaf_caution  = rawrec_on_leaf_caution;
    __sync_synchronize();
    bridge->magic = A7M4_AP_RAW_BRIDGE_MAGIC;
    g_bridge_attached = 1;
}

__attribute__((visibility("default")))
int a7iv_plugin_init(uintptr_t appfw_base, void *bridge_ptr) {
    if (g_plugin_started) return 0;
    if (!appfw_base || !bridge_ptr) return -1;
    if (*(const volatile uint32_t *)(appfw_base + A7M4_AP_EXT_STATE_OFFSET) != 1U) return -1;
    g_plugin_started = 1;

    g_appfw_base = appfw_base;
    g_row_objs_ptr = g_raw_row_objs;
    g_raw_mode = 0;

    rawrec_attach_appfw_bridge(appfw_base, (a7m4_raw_plugin_bridge_t *)bridge_ptr);
    store_init_state();
    {
        raw_store_status_t st_init;
        store_get_status(&st_init);
        g_ui_ssd_missing = (st_init.backend_is_ssd && !st_init.ready) ? 1 : 0;
    }
    update_menu_row_gates();

    g_core_shutdown = 0;
    g_power_off_active = 0;
    g_storage_busy = 0;
    {
        pthread_condattr_t cattr;
        pthread_condattr_init(&cattr);
        (void)pthread_condattr_setclock(&cattr, CLOCK_MONOTONIC);
        if (pthread_cond_init(&g_ctl_cv, &cattr) == 0) {
            g_ctl_cv_init = 1;
        }
        pthread_condattr_destroy(&cattr);
    }
    g_watcher_wake_fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    g_watcher_running = 0;
    {
        pthread_attr_t wattr;
        pthread_attr_init(&wattr);
        pthread_attr_setdetachstate(&wattr, PTHREAD_CREATE_DETACHED);
        if (pthread_create(&g_watcher_tid, &wattr, rawrec_watcher_thread, NULL) == 0) {
            g_watcher_running = 1;
        }
        pthread_attr_destroy(&wattr);
    }
    return 0;
}
