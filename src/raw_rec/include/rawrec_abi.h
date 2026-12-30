/* Monolithic RAW recorder menu & layout definitions (no shell/core split).
 *
 * Permanently exposes 2 menu rows (Off / RAW6). Legacy RAW16 menu & CP fmt16
 * code is retained under `#if RAWREC_ENABLE_RAW16` (locked to 0) so it can be
 * re-enabled quickly if needed later.
 */
#ifndef RAW_REC_ABI_H
#define RAW_REC_ABI_H

#include <stddef.h>
#include <stdint.h>
#include "raw_bridge_abi.h"

/* Permanently 2 rows (Off / RAW6); keep RAW16 guarded code intact under #if 0. */
#define RAWREC_ENABLE_RAW16       0
#define RAWREC_MENU_ROWS          2U
#define RAWREC_MENU_ROWS_MAX      3U

#define RAWREC_PLUGIN_PATH_LOG    "/log/librawrec.so"
#define RAWREC_PLUGIN_PATH_USR    "/usr/lib/librawrec.so"

/* Setup > USB 4-row SSD menu IDs (allocated above RAW Rec 1591/1568/5600..5602) */
#define RAWREC_SSD_MENU_COUNT     4U
#define RAWREC_SSD_PAGE_EN        1592U
#define RAWREC_SSD_PAGE_NAME      1593U
#define RAWREC_SSD_PAGE_SPEED     1594U
#define RAWREC_SSD_PAGE_BENCH     1595U
#define RAWREC_SSD_UI_EN          1569U
#define RAWREC_SSD_UI_NAME        1570U
#define RAWREC_SSD_UI_SPEED       1571U
#define RAWREC_SSD_UI_BENCH       1572U
#define RAWREC_SSD_ITEM_EN_OFF    5603U
#define RAWREC_SSD_ITEM_EN_ON     5604U
#define RAWREC_SSD_ITEM_NAME      5605U
#define RAWREC_SSD_ITEM_SPEED     5606U
#define RAWREC_SSD_ITEM_BENCH_ST  5607U
#define RAWREC_SSD_ITEM_BENCH_GO  5608U

#define RAWREC_SSD_STR_BASE       0x0200FFD0U

typedef void (*rawrec_ui_upd4_fn)(void *, void *, void *, void *);
typedef void (*rawrec_ui_upd1_fn)(void *);

#endif /* RAW_REC_ABI_H */
