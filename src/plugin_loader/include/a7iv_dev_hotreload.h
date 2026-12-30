/* Optional lightweight dev-only hot-reload scaffold for NEW plugins under active
 * development (e.g., OSD M1). Stable graduated plugins (librawrec.so, libclk.so)
 * and liba7iv_loader.so do NOT include this header.
 *
 * Design: crash-safety floor only, zero heavy Stage-2 rollback state machine:
 *   1. ARM64 SEQ_CST inflight refcount guard (never dlclose while a callback is active).
 *   2. Atomic staging copy (unlink + O_CREAT|O_EXCL + write/close verify + rename)
 *      with monotonic <pid>_<seq> path in stage_dir (prevents SIGBUS / glibc aliasing).
 *   3. Pre-flight dlopen + dlsym(init_symbol) before stopping the running core.
 *   4. Watch-first inotify thread (strict ev->name match, exits cleanly on error, never polls).
 *   5. Optional pre_reload_guard / quiesce_before_unload callbacks & bounded inflight drain.
 */
#ifndef A7IV_DEV_HOTRELOAD_H
#define A7IV_DEV_HOTRELOAD_H

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/inotify.h>
#include <time.h>
#include <unistd.h>

typedef const void *(*a7iv_dev_core_init_fn)(void *host_ctx);

typedef struct {
    const char *plugin_name;         /* e.g. "osd" */
    const char *core_log_path;       /* e.g. "/log/libosd_core.so" */
    const char *core_usr_path;       /* optional fallback e.g. "/usr/lib/libosd_core.so" */
    const char *reload_dir;          /* e.g. "/tmp_wbshd" */
    const char *reload_file;         /* basename in reload_dir, e.g. "osd_reload" */
    const char *stage_dir;           /* e.g. "/tmp_wbshd" */
    const char *status_path;         /* e.g. "/tmp_wbshd/osd_status" */
    const char *init_symbol;         /* e.g. "osd_core_init" */
    uint32_t    drain_timeout_ms;    /* 0 -> default 3000 ms */
    void       *host_ctx;

    /* Optional module hooks */
    int  (*pre_reload_guard)(const void *cur_ops, void *host_ctx);      /* return 0 to reject */
    int  (*quiesce_before_unload)(const void *cur_ops, void *host_ctx); /* return 0 ok, !=0 abort */
    void (*call_shutdown)(const void *ops);
    void (*on_after_reload)(const void *new_ops, void *host_ctx, int is_initial);
} a7iv_dev_hotreload_cfg_t;

typedef struct {
    a7iv_dev_hotreload_cfg_t cfg;
    const void *volatile     ops;
    volatile int             inflight;
    void                    *handle;
    char                     stage_path[192];
    uint32_t                 reload_gen;
    uint32_t                 stage_seq;
    pthread_mutex_t          mu;
    int                      watcher_started;
} a7iv_dev_hotreload_t;

static inline uint64_t a7iv_dev_now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static inline const void *a7iv_dev_enter(a7iv_dev_hotreload_t *rt) {
    __atomic_fetch_add(&rt->inflight, 1, __ATOMIC_SEQ_CST);
    const void *ops = __atomic_load_n(&rt->ops, __ATOMIC_SEQ_CST);
    if (!ops) {
        __atomic_fetch_sub(&rt->inflight, 1, __ATOMIC_RELEASE);
        return NULL;
    }
    return ops;
}

static inline void a7iv_dev_leave(a7iv_dev_hotreload_t *rt) {
    __atomic_fetch_sub(&rt->inflight, 1, __ATOMIC_RELEASE);
}

static inline void a7iv_dev_write_status(a7iv_dev_hotreload_t *rt, const char *fmt, ...) {
    if (!rt->cfg.status_path || !rt->cfg.status_path[0]) return;
    char tmp_path[224];
    int tn = snprintf(tmp_path, sizeof(tmp_path), "%s.devtmp", rt->cfg.status_path);
    if (tn <= 0 || (size_t)tn >= sizeof(tmp_path)) return;
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (n <= 0) return;
    if ((size_t)n >= sizeof(buf)) n = (int)(sizeof(buf) - 1u);
    (void)unlink(tmp_path);
    int fd = open(tmp_path, O_WRONLY | O_CREAT | O_EXCL, 0644);
    if (fd < 0) return;
    ssize_t w = write(fd, buf, (size_t)n);
    int crc = close(fd);
    if (w == (ssize_t)n && crc == 0) {
        (void)rename(tmp_path, rt->cfg.status_path);
    } else {
        (void)unlink(tmp_path);
    }
}

static inline int a7iv_dev_copy_atomic(const char *src, const char *dst) {
    char tmp_path[224];
    int tn = snprintf(tmp_path, sizeof(tmp_path), "%s.tmp", dst);
    if (tn <= 0 || (size_t)tn >= sizeof(tmp_path)) return -1;
    int in_fd = open(src, O_RDONLY);
    if (in_fd < 0) return -1;
    (void)unlink(tmp_path);
    int out_fd = open(tmp_path, O_WRONLY | O_CREAT | O_EXCL, 0755);
    if (out_fd < 0) {
        close(in_fd);
        return -1;
    }
    unsigned char buf[16384];
    int rc = 0;
    for (;;) {
        ssize_t r = read(in_fd, buf, sizeof(buf));
        if (r == 0) break;
        if (r < 0) {
            if (errno == EINTR) continue;
            rc = -1;
            break;
        }
        ssize_t off = 0;
        while (off < r) {
            ssize_t w = write(out_fd, buf + off, (size_t)(r - off));
            if (w < 0) {
                if (errno == EINTR) continue;
                rc = -1;
                break;
            }
            off += w;
        }
        if (rc != 0) break;
    }
    int close_rc = close(out_fd);
    close(in_fd);
    if (rc != 0 || close_rc != 0) {
        (void)unlink(tmp_path);
        return -1;
    }
    if (rename(tmp_path, dst) != 0) {
        (void)unlink(tmp_path);
        return -1;
    }
    return 0;
}

static inline int a7iv_dev_init(a7iv_dev_hotreload_t *rt, const a7iv_dev_hotreload_cfg_t *cfg) {
    memset(rt, 0, sizeof(*rt));
    rt->cfg = *cfg;
    pthread_mutex_init(&rt->mu, NULL);
    return 0;
}

static inline int a7iv_dev_reload(a7iv_dev_hotreload_t *rt, int is_initial) {
    pthread_mutex_lock(&rt->mu);
    uint64_t t0 = a7iv_dev_now_ns();

    const char *src = NULL;
    int is_dev_core = 0;
    if (rt->cfg.core_log_path && access(rt->cfg.core_log_path, F_OK) == 0) {
        src = rt->cfg.core_log_path;
        is_dev_core = 1;
    } else if (rt->cfg.core_usr_path && access(rt->cfg.core_usr_path, F_OK) == 0) {
        src = rt->cfg.core_usr_path;
    }
    if (!src) {
        a7iv_dev_write_status(rt, "state=ERROR op=reload error=no_core_file\n");
        pthread_mutex_unlock(&rt->mu);
        return -1;
    }

    const void *cur = __atomic_load_n(&rt->ops, __ATOMIC_SEQ_CST);
    if (cur && rt->cfg.pre_reload_guard && !rt->cfg.pre_reload_guard(cur, rt->cfg.host_ctx)) {
        a7iv_dev_write_status(rt, "state=ERROR op=reload error=guard_rejected\n");
        pthread_mutex_unlock(&rt->mu);
        return -1;
    }

    /* Stage 1: pre-flight copy + dlopen + dlsym while old core stays live */
    char stage[192];
    stage[0] = '\0';
    const char *load_path = src;
    if (is_dev_core) {
        rt->stage_seq++;
        snprintf(stage, sizeof(stage), "%s/lib%s_core_%d_%u.so",
                 rt->cfg.stage_dir ? rt->cfg.stage_dir : "/tmp_wbshd",
                 rt->cfg.plugin_name ? rt->cfg.plugin_name : "dev",
                 (int)getpid(), rt->stage_seq);
        if (a7iv_dev_copy_atomic(src, stage) != 0) {
            a7iv_dev_write_status(rt, "state=ERROR op=reload error=copy_failed\n");
            pthread_mutex_unlock(&rt->mu);
            return -1;
        }
        load_path = stage;
    }

    void *new_h = dlopen(load_path, RTLD_NOW | RTLD_LOCAL);
    if (!new_h) {
        if (stage[0]) (void)unlink(stage);
        a7iv_dev_write_status(rt, "state=ERROR op=reload error=dlopen_failed\n");
        pthread_mutex_unlock(&rt->mu);
        return -1;
    }

    a7iv_dev_core_init_fn new_init = NULL;
    void *sym = dlsym(new_h, rt->cfg.init_symbol);
    memcpy(&new_init, &sym, sizeof(new_init));
    if (!new_init) {
        dlclose(new_h);
        if (stage[0]) (void)unlink(stage);
        a7iv_dev_write_status(rt, "state=ERROR op=reload error=missing_init_symbol\n");
        pthread_mutex_unlock(&rt->mu);
        return -1;
    }

    /* Stage 2: bounded inflight drain -> optional quiesce -> swap (no heavy rollback) */
    __atomic_store_n(&rt->ops, NULL, __ATOMIC_SEQ_CST);
    uint32_t timeout_ms = rt->cfg.drain_timeout_ms ? rt->cfg.drain_timeout_ms : 3000u;
    uint64_t deadline = a7iv_dev_now_ns() + (uint64_t)timeout_ms * 1000000ULL;
    while (__atomic_load_n(&rt->inflight, __ATOMIC_SEQ_CST) > 0) {
        if (a7iv_dev_now_ns() >= deadline) {
            __atomic_store_n(&rt->ops, cur, __ATOMIC_SEQ_CST);
            dlclose(new_h);
            if (stage[0]) (void)unlink(stage);
            a7iv_dev_write_status(rt, "state=ERROR op=reload error=drain_timeout inflight=%d\n",
                                  __atomic_load_n(&rt->inflight, __ATOMIC_SEQ_CST));
            pthread_mutex_unlock(&rt->mu);
            return -1;
        }
        struct timespec ts = { 0, 500000 };
        nanosleep(&ts, NULL);
    }

    if (cur && rt->cfg.pre_reload_guard && !rt->cfg.pre_reload_guard(cur, rt->cfg.host_ctx)) {
        __atomic_store_n(&rt->ops, cur, __ATOMIC_SEQ_CST);
        dlclose(new_h);
        if (stage[0]) (void)unlink(stage);
        a7iv_dev_write_status(rt, "state=ERROR op=reload error=guard_rejected_after_drain\n");
        pthread_mutex_unlock(&rt->mu);
        return -1;
    }

    if (cur && rt->cfg.quiesce_before_unload) {
        int qrc = rt->cfg.quiesce_before_unload(cur, rt->cfg.host_ctx);
        if (qrc != 0) {
            __atomic_store_n(&rt->ops, cur, __ATOMIC_SEQ_CST);
            dlclose(new_h);
            if (stage[0]) (void)unlink(stage);
            a7iv_dev_write_status(rt, "state=ERROR op=reload error=quiesce_failed rc=%d\n", qrc);
            pthread_mutex_unlock(&rt->mu);
            return -1;
        }
    }

    if (cur && rt->cfg.call_shutdown) rt->cfg.call_shutdown(cur);
    if (rt->handle) {
        dlclose(rt->handle);
        rt->handle = NULL;
    }
    if (rt->stage_path[0]) {
        (void)unlink(rt->stage_path);
        rt->stage_path[0] = '\0';
    }

    /* Advance reload_gen BEFORE invoking new_init so cold boot sees gen=1 and reloads see gen>=2. */
    uint32_t next_gen = is_initial ? 1u : (rt->reload_gen < 1u ? 2u : rt->reload_gen + 1u);
    rt->reload_gen = next_gen;

    const void *new_ops = new_init(rt->cfg.host_ctx);
    if (!new_ops) {
        dlclose(new_h);
        if (stage[0]) (void)unlink(stage);
        a7iv_dev_write_status(rt, "state=ERROR op=reload error=init_returned_null\n");
        pthread_mutex_unlock(&rt->mu);
        return -1;
    }

    rt->handle = new_h;
    snprintf(rt->stage_path, sizeof(rt->stage_path), "%s", stage);
    __atomic_store_n(&rt->ops, new_ops, __ATOMIC_SEQ_CST);
    if (rt->cfg.on_after_reload) rt->cfg.on_after_reload(new_ops, rt->cfg.host_ctx, is_initial);

    double ms = (double)(a7iv_dev_now_ns() - t0) * 1e-6;
    if (!is_initial) {
        a7iv_dev_write_status(rt, "state=RELOADED op=reload gen=%u reload_ms=%.2f pid=%d\n",
                              rt->reload_gen, ms, (int)getpid());
    }
    pthread_mutex_unlock(&rt->mu);
    return 0;
}

static inline void a7iv_dev_consume_trigger(a7iv_dev_hotreload_t *rt) {
    char trig[224];
    snprintf(trig, sizeof(trig), "%s/%s", rt->cfg.reload_dir, rt->cfg.reload_file);
    if (unlink(trig) == 0) {
        (void)a7iv_dev_reload(rt, 0);
    }
}

static inline void *a7iv_dev_watcher_main(void *arg) {
    a7iv_dev_hotreload_t *rt = (a7iv_dev_hotreload_t *)arg;
    int ifd = inotify_init1(IN_CLOEXEC);
    if (ifd < 0) return NULL;
    uint32_t mask = IN_CLOSE_WRITE | IN_MOVED_TO | IN_CREATE | IN_ATTRIB | IN_DELETE_SELF;
    int wd = inotify_add_watch(ifd, rt->cfg.reload_dir, mask);
    if (wd < 0) {
        close(ifd);
        return NULL;
    }
    /* Consume any trigger created before watch was armed (no startup TOCTOU). */
    a7iv_dev_consume_trigger(rt);

    char ev_buf[2048] __attribute__((aligned(__alignof__(struct inotify_event))));
    for (;;) {
        ssize_t n = read(ifd, ev_buf, sizeof(ev_buf));
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            break; /* Never degrade into polling */
        }
        int matched = 0;
        int stop = 0;
        for (ssize_t off = 0; off < n;) {
            const struct inotify_event *ev = (const struct inotify_event *)(ev_buf + off);
            if (ev->mask & (IN_DELETE_SELF | IN_IGNORED)) stop = 1;
            if (ev->mask & IN_Q_OVERFLOW) matched = 1;
            if (ev->len > 0 && strcmp(ev->name, rt->cfg.reload_file) == 0) matched = 1;
            off += (ssize_t)(sizeof(struct inotify_event) + ev->len);
        }
        if (matched) a7iv_dev_consume_trigger(rt);
        if (stop) break;
    }
    close(ifd);
    return NULL;
}

static inline int a7iv_dev_start_watcher(a7iv_dev_hotreload_t *rt) {
    if (rt->watcher_started || !rt->cfg.reload_dir || !rt->cfg.reload_file) return 0;
    pthread_attr_t attr;
    pthread_t tid;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&attr, 512u * 1024u);
    int rc = pthread_create(&tid, &attr, a7iv_dev_watcher_main, rt);
    pthread_attr_destroy(&attr);
    if (rc == 0) rt->watcher_started = 1;
    return rc == 0 ? 0 : -1;
}

#endif /* A7IV_DEV_HOTRELOAD_H */
