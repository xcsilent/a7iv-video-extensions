/* Sony ILCE-7M4 (Official 6.02) minimal generic plugin loader (liba7iv_loader.so).
 *
 * Zero business logic, zero .init_array constructors, zero background threads.
 * Loaded once by appFw.so:ext_load_raw_plugin(), which invokes a7iv_loader_init()
 * after dlopen() returns (outside glibc _dl_load_lock).
 *
 * Responsibilities:
 *   1. Check external read-only kill switches:
 *        /log/disable_plugins         -> skip all plugins
 *        /log/disable_<name>          -> skip a single plugin
 *   2. For each whitelisted plugin <name> ("rawrec", "clk", ...):
 *        - If /log/lib<name>.so exists: load ONLY from /log (do NOT silently
 *          fall back to /usr/lib if the dev build is broken).
 *        - Otherwise if /usr/lib/lib<name>.so exists: load from /usr/lib.
 *        - Otherwise skip cleanly (supports subset packaging with zero residue).
 *   3. Invoke a7iv_plugin_init(appfw_base, bridge) on each loaded plugin.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "a7iv_plugin_abi.h"
#include "raw_bridge_abi.h"

#pragma GCC visibility push(hidden)

static const char *const k_plugin_names[] = {
    "rawrec",
    "clk",
    "af",
};

static int g_loader_ran = 0;

/* Optional test-only root directory overrides (empty in production). */
static char g_log_dir[160] = A7IV_PLUGIN_DIR_LOG;
static char g_usr_dir[160] = A7IV_PLUGIN_DIR_USR;

static int file_exists(const char *path) {
    return (path && access(path, F_OK) == 0) ? 1 : 0;
}

static int is_disabled_all(void) {
    char p[224];
    snprintf(p, sizeof(p), "%s/disable_plugins", g_log_dir);
    return file_exists(p);
}

static int is_disabled_one(const char *name) {
    char p[224];
    snprintf(p, sizeof(p), "%s/disable_%s", g_log_dir, name);
    return file_exists(p);
}

static int load_one_plugin(const char *name, uintptr_t appfw_base, void *bridge) {
    if (is_disabled_one(name)) return 0;

    char log_path[224];
    char usr_path[224];
    snprintf(log_path, sizeof(log_path), "%s/lib%s.so", g_log_dir, name);
    snprintf(usr_path, sizeof(usr_path), "%s/lib%s.so", g_usr_dir, name);

    const char *chosen = NULL;
    if (file_exists(log_path)) {
        /* Dev override exists: never silently fall back to /usr/lib if broken. */
        chosen = log_path;
    } else if (file_exists(usr_path)) {
        chosen = usr_path;
    } else {
        return 0; /* Subset build: plugin absent -> zero hooks, zero residue. */
    }

    void *h = dlopen(chosen, RTLD_NOW | RTLD_LOCAL);
    if (!h) return -1;

    a7iv_plugin_init_fn init_fn = NULL;
    void *sym = dlsym(h, A7IV_PLUGIN_ENTRY_SYM);
    memcpy(&init_fn, &sym, sizeof(init_fn));
    if (!init_fn) {
        dlclose(h);
        return -1;
    }

    return init_fn(appfw_base, bridge);
}

static int loader_run(uintptr_t appfw_base, void *bridge) {
    if (g_loader_ran) return 0;
    if (is_disabled_all()) {
        g_loader_ran = 1;
        return 0;
    }
    if (appfw_base == 0u || !bridge) return -1;

    volatile uint32_t *ext_ready = (volatile uint32_t *)(appfw_base + A7IV_AP_EXT_STATE_OFFSET);
    if (*ext_ready != 1u) return -1;

    /* Latch only after host readiness is verified so an early unready call cannot brick retry. */
    g_loader_ran = 1;

    /* Ensure RawPluginBridge magic is always initialized even in subset builds (e.g. --no-rawrec). */
    a7iv_raw_plugin_bridge_t *br = (a7iv_raw_plugin_bridge_t *)bridge;
    if (br->magic == 0ULL) {
        __sync_synchronize();
        br->magic = A7IV_AP_RAW_BRIDGE_MAGIC;
    }

    size_t count = sizeof(k_plugin_names) / sizeof(k_plugin_names[0]);
    for (size_t i = 0u; i < count; ++i) {
        (void)load_one_plugin(k_plugin_names[i], appfw_base, bridge);
    }
    return 0;
}

#pragma GCC visibility pop

__attribute__((visibility("default")))
int a7iv_loader_init(uintptr_t appfw_base, void *bridge) {
    return loader_run(appfw_base, bridge);
}

#ifdef A7IV_LOADER_TEST
static void a7iv_loader_test_reset(const char *log_dir, const char *usr_dir) {
    g_loader_ran = 0;
    snprintf(g_log_dir, sizeof(g_log_dir), "%s", log_dir ? log_dir : A7IV_PLUGIN_DIR_LOG);
    snprintf(g_usr_dir, sizeof(g_usr_dir), "%s", usr_dir ? usr_dir : A7IV_PLUGIN_DIR_USR);
}
#endif

