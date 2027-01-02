#ifndef A7M4_RAW_REC_STORE_H
#define A7M4_RAW_REC_STORE_H

#include <stddef.h>
#include <stdint.h>

/* Compile-time storage backend selection:
 *   0 (DEFAULT): USB SSD backend ONLY (rawrec_store_ssd.c).
 *                Internal SD/CFA Fsys, MPR XavcsNamer, slot routing, and boot
 *                card auto-benchmark are completely excluded from compilation.
 *   1 (OPT-IN):  Internal SD/CFA backend (rawrec_store_internal.c), enabled via
 *                build_raw_rec.py --with-internal-media. */
#ifndef RAWREC_ENABLE_INTERNAL_MEDIA
#define RAWREC_ENABLE_INTERNAL_MEDIA 0
#endif

typedef enum {
    SSD_ST_OFF       = 0, /* SSD External Rec OFF: USB-C stays 100% stock Sink/Peripheral */
    SSD_ST_WAITING   = 1, /* Armed in Beets DRP/Host, waiting for passive USB-C SSD attach */
    SSD_ST_LINKING   = 2, /* VBUS+CC detected: polarity flip + DWC3 Host + block scan */
    SSD_ST_READY     = 3, /* USB SSD block device online (exFAT or non-exFAT) */
    SSD_ST_BENCHING  = 4, /* Async 128 MB exFAT O_DIRECT write speed test in progress */
    SSD_ST_ERROR     = 5, /* Enumeration timed out or failed (unplug returns to WAITING) */
    SSD_ST_SUSPENDED = 6, /* Cleanly quiesced to Sink/Device before Warm Suspend */
} ssd_state_t;

/* Lock-free UI snapshot consumed by Sony UI thread (zero mutex blocking). */
typedef struct {
    int      enabled;
    int      state;          /* ssd_state_t */
    int      ready;          /* 1 when block device online */
    int      can_write;      /* 1 when exFAT partition ready */
    int      usb_speed_mbps; /* 10000 / 5000 / 480 / 0 */
    uint32_t speed_x100;     /* measured MB/s * 100 (0 if untested) */
    int      bench_failed;   /* 1 if last speed test failed on this disk */
    int      bench_pending;  /* 1 while user-triggered speed test queued/running */
    char     display_name[32]; /* trimmed <=24 char SCSI vendor+model for menu */
} raw_ssd_ui_snap_t;

typedef struct {
    int      backend_is_ssd;    /* 1=USB SSD, 0=Internal SD/CFA */
    int      ssd_enabled;       /* 1 when Setup > USB > SSD External Rec is ON */
    int      ssd_state;         /* ssd_state_t */
    uint8_t  cc_lane;           /* 1=CC1, 2=CC2, 0=unknown */
    int      ready;             /* 1 when target media is detected & usable */
    int      can_write_files;   /* 1 when file creation/write ops are implemented & ready */
    int      host_active;       /* 1 when DWC3 USB Host mode is currently active (SSD backend) */
    int      host_port_rc;      /* last Beets buspwr ioctl return code */
    int      host_start_rc;     /* last bring-up return code */
    int      host_stop_rc;      /* last teardown return code */
    uint32_t host_reheals;      /* count of automatic post-suspend Beets recoveries */
    uint32_t host_suspends;     /* count of clean pre-suspend Host teardowns */
    int      usb_speed_mbps;    /* 480 / 5000 / 10000 / 0 */
    int      media_is_sd;       /* 1=SD, 0=CFA, 2=SSD, -1=NONE */
    int      slot_1based;       /* 1/2 for internal slots, 0 for SSD */
    char     drive_letter;      /* 'A'/'B'/... for internal, 'S' for SSD, 0 if none */
    char     media_label[16];   /* "SSD", "SD", "CFA", "NONE" */
    char     dev_node[32];      /* "/dev/sda2" or "A:" */
    char     disk_node[32];     /* "/dev/sda" or "" */
    char     fs_type[16];       /* "exFAT", "FAT32", "NTFS", "PrFILE", "NONE" */
    char     model[48];         /* sanitized log token e.g. "WDC_WDS500G2B0C-00PXH0" */
    char     display_name[32];  /* UI display name <=24 chars e.g. "WDS500G2B0C-00PXH0" */
    char     clip_dir[96];      /* "/A7IV_RAW" or "A:/PRIVATE/M4ROOT/CLIP" */
    uint64_t disk_size_bytes;   /* whole disk size in bytes */
    uint64_t part_size_bytes;   /* selected partition size in bytes */
    uint32_t exfat_cluster_kb;  /* exFAT cluster size in KiB (0 if not exFAT) */
    uint32_t exfat_clusters;    /* exFAT total cluster count */
    uint32_t exfat_sec_bytes;   /* exFAT bytes per sector */
    uint32_t max_sectors_kb;    /* current /sys/block/sdX/queue/max_sectors_kb (0 if N/A) */
    uint32_t max_hw_sectors_kb; /* /sys/block/sdX/queue/max_hw_sectors_kb (0 if N/A) */
    int      is_uasp;           /* 1 when USB disk interface is bound to kernel uas driver */
    uint32_t queue_depth;       /* /sys/block/sdX/device/queue_depth (e.g. 30 on 32-stream UASP, 1 on BOT) */
    int      uasp_kmod_rc;      /* 0=uas loaded, -ENOENT=no .ko found, <0=errno */
    double   speed_mbs;         /* measured MB/s (-1.0 if unmeasured) */
    int      bench_failed;      /* 1 if last speed test failed on this disk */
    uint32_t drives_mask;       /* internal Fsys drive mask (0 in SSD mode) */
    char     drives_str[32];    /* internal drives list or SSD dev summary */
} raw_store_status_t;

#endif /* A7M4_RAW_REC_STORE_H */
