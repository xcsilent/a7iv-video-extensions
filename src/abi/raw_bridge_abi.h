/* Single source of truth for AP <-> /log/librawrec.so bridge & CP RAW format override ABI. */
#ifndef A7M4_RAW_BRIDGE_ABI_H
#define A7M4_RAW_BRIDGE_ABI_H

#include <stdint.h>

#define A7M4_AP_EXT_STATE_OFFSET   0x08F60000ULL
#define A7M4_AP_EXT_SELECTED_OFF   0x08F60008ULL
#define A7M4_AP_RAW_BRIDGE_OFFSET  0x08F60F00ULL
#define A7M4_AP_RAW_BRIDGE_MAGIC   0x5241574252494447ULL /* "RAWBRIDG" */

/* CP RAM control block for optional Layer-1 RAW format override (--raw-fmt). */
#define A7M4_CP_RAW_FMT_CTL_VA     0x01567FF0u
#define A7M4_CP_RAW_FMT_CTL_MAGIC  0x52415746u /* "RAWF" */

typedef struct {
    uint64_t magic;                                                        /* +0:  "RAWBRIDG" */
    uint64_t (*on_key)(int handle, void *ev);                              /* +8:  1=swallow, 0=passthrough */
    void (*on_layout)(uint32_t *layout_buf);                               /* +16: back-screen layout injector */
    void (*on_set_str)(void *sprite, uint32_t id);                         /* +24: 0x0200FFD0..0x0200FFEF */
    void *ui_updater;                                                      /* +32: captured ui_updater* */
    void (*on_rec_state)(void *, void *, void *, void *, void *);          /* +40: 0x241CB24 */
    void (*on_rec_dot)(void *, void *, void *, void *, void *);            /* +48: 0x241CC30 */
    void (*on_rec_time)(void *, void *, void *, void *, void *);           /* +56: 0x241CCAC */
    void (*on_rec_frame_lcd)(void *, void *);                              /* +64: 0x218D740 */
    void (*on_rec_frame_evf)(void *, void *);                              /* +72: 0x21981A8 */
    void (*on_power_off)(void);                                            /* +80: 0x35AE7B4 */
    volatile uint32_t usb_ssd_locked;                                      /* +88: !=0 greys out stock USB 1113/1120/1121 */
    uint32_t reserved_u32;                                                 /* +92: alignment padding */
    uint64_t (*on_leaf_caution)(const void *leaf);                         /* +96: 0x1C0EC78; 1=silent swallow */
} a7m4_raw_plugin_bridge_t;

_Static_assert(sizeof(a7m4_raw_plugin_bridge_t) == 104u, "a7m4_raw_plugin_bridge_t ABI size");

#endif /* A7M4_RAW_BRIDGE_ABI_H */
