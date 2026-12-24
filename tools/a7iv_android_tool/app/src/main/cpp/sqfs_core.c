#include "sqfs_core.h"

#include "config.h"
#include "simple_writer.h"
#include "fstree.h"
#include "sqfs/compressor.h"
#include "sqfs/data_reader.h"
#include "sqfs/dir_reader.h"
#include "sqfs/error.h"
#include "sqfs/id_table.h"
#include "sqfs/inode.h"
#include "sqfs/io.h"
#include "sqfs/super.h"
#include "sqfs/block_processor.h"

#include <errno.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <unistd.h>

static void set_err(char *buf, size_t cap, const char *fmt, ...) {
    if (!buf || cap == 0) return;
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, cap, fmt, ap);
    va_end(ap);
}

typedef struct {
    sqfs_file_t *file;
    sqfs_super_t super;
    sqfs_compressor_t *cmp;
    sqfs_id_table_t *idtbl;
    sqfs_dir_reader_t *dr;
    sqfs_data_reader_t *data;
} sqfs_reader_bundle_t;

static void close_reader_bundle(sqfs_reader_bundle_t *b) {
    if (!b) return;
    if (b->data) sqfs_destroy(b->data);
    if (b->dr) sqfs_destroy(b->dr);
    if (b->idtbl) sqfs_destroy(b->idtbl);
    if (b->cmp) sqfs_destroy(b->cmp);
    if (b->file) sqfs_destroy(b->file);
    memset(b, 0, sizeof(*b));
}

static int open_reader_bundle(const char *path, sqfs_reader_bundle_t *b, char *err, size_t err_cap) {
    memset(b, 0, sizeof(*b));
    b->file = sqfs_open_file(path, SQFS_FILE_OPEN_READ_ONLY);
    if (!b->file) {
        set_err(err, err_cap, "cannot open squashfs: %s", path);
        return -1;
    }
    int ret = sqfs_super_read(&b->super, b->file);
    if (ret != 0) {
        set_err(err, err_cap, "sqfs_super_read failed (%d)", ret);
        close_reader_bundle(b);
        return -1;
    }
    if (b->super.compression_id != SQFS_COMP_GZIP) {
        set_err(err, err_cap, "unsupported compression_id=%u (expected gzip=1)", b->super.compression_id);
        close_reader_bundle(b);
        return -1;
    }
    if (b->super.xattr_id_table_start != 0xFFFFFFFFFFFFFFFFULL) {
        set_err(err, err_cap, "unexpected xattr table in initrd");
        close_reader_bundle(b);
        return -1;
    }
    sqfs_compressor_config_t ccfg;
    sqfs_compressor_config_init(&ccfg, (SQFS_COMPRESSOR)b->super.compression_id,
                                b->super.block_size, SQFS_COMP_FLAG_UNCOMPRESS);
    ret = sqfs_compressor_create(&ccfg, &b->cmp);
    if (ret != 0) {
        set_err(err, err_cap, "sqfs_compressor_create failed (%d)", ret);
        close_reader_bundle(b);
        return -1;
    }
    b->idtbl = sqfs_id_table_create(0);
    if (!b->idtbl || sqfs_id_table_read(b->idtbl, b->file, &b->super, b->cmp) != 0) {
        set_err(err, err_cap, "sqfs_id_table_read failed");
        close_reader_bundle(b);
        return -1;
    }
    b->dr = sqfs_dir_reader_create(&b->super, b->cmp, b->file, 0);
    if (!b->dr) {
        set_err(err, err_cap, "sqfs_dir_reader_create failed");
        close_reader_bundle(b);
        return -1;
    }
    b->data = sqfs_data_reader_create(b->file, b->super.block_size, b->cmp, 0);
    if (!b->data || sqfs_data_reader_load_fragment_table(b->data, &b->super) != 0) {
        set_err(err, err_cap, "sqfs_data_reader_create/frag failed");
        close_reader_bundle(b);
        return -1;
    }
    return 0;
}

static int read_inode_all(sqfs_data_reader_t *dr, const sqfs_inode_generic_t *inode,
                          uint8_t **out_buf, size_t *out_len) {
    sqfs_u64 sz = 0;
    sqfs_inode_get_file_size(inode, &sz);
    if (sz > 64ULL * 1024ULL * 1024ULL) return -1;
    uint8_t *buf = (uint8_t *)malloc(sz > 0 ? (size_t)sz : 1);
    if (!buf) return -1;
    size_t done = 0;
    while (done < (size_t)sz) {
        sqfs_s32 n = sqfs_data_reader_read(dr, inode, (sqfs_u64)done, buf + done,
                                           (sqfs_u32)((size_t)sz - done));
        if (n <= 0) {
            free(buf);
            return -1;
        }
        done += (size_t)n;
    }
    *out_buf = buf;
    *out_len = (size_t)sz;
    return 0;
}

int a7iv_sqfs_read_file(
    const char *initrd_path,
    const char *rel_path,
    uint8_t **out_buf,
    size_t *out_len,
    char *err_buf,
    size_t err_cap
) {
    sqfs_reader_bundle_t b;
    if (open_reader_bundle(initrd_path, &b, err_buf, err_cap) != 0) return -1;

    sqfs_inode_generic_t *inode = NULL;
    int ret = sqfs_dir_reader_find_by_path(b.dr, NULL, rel_path, &inode);
    if (ret != 0 || !inode) {
        set_err(err_buf, err_cap, "path not found in squashfs: %s (%d)", rel_path, ret);
        close_reader_bundle(&b);
        return -1;
    }
    if (inode->base.type != SQFS_INODE_FILE && inode->base.type != SQFS_INODE_EXT_FILE) {
        set_err(err_buf, err_cap, "not a regular file: %s", rel_path);
        free(inode);
        close_reader_bundle(&b);
        return -1;
    }
    ret = read_inode_all(b.data, inode, out_buf, out_len);
    free(inode);
    close_reader_bundle(&b);
    if (ret != 0) {
        set_err(err_buf, err_cap, "failed reading file data: %s", rel_path);
        return -1;
    }
    return 0;
}

int a7iv_sqfs_read_files(
    const char *initrd_path,
    const char *const *rel_paths,
    size_t count,
    uint8_t **out_bufs,
    size_t *out_lens,
    char *err_buf,
    size_t err_cap
) {
    if (!initrd_path || (!rel_paths && count > 0) || (!out_bufs && count > 0) || (!out_lens && count > 0)) {
        set_err(err_buf, err_cap, "invalid arguments to a7iv_sqfs_read_files");
        return -1;
    }
    for (size_t i = 0; i < count; i++) {
        out_bufs[i] = NULL;
        out_lens[i] = 0;
    }
    sqfs_reader_bundle_t b;
    if (open_reader_bundle(initrd_path, &b, err_buf, err_cap) != 0) return -1;

    for (size_t i = 0; i < count; i++) {
        if (!rel_paths[i]) continue;
        sqfs_inode_generic_t *inode = NULL;
        if (sqfs_dir_reader_find_by_path(b.dr, NULL, rel_paths[i], &inode) != 0 || !inode) {
            continue;
        }
        if (inode->base.type == SQFS_INODE_FILE || inode->base.type == SQFS_INODE_EXT_FILE) {
            uint8_t *buf = NULL;
            size_t len = 0;
            if (read_inode_all(b.data, inode, &buf, &len) == 0) {
                out_bufs[i] = buf;
                out_lens[i] = len;
            }
        }
        free(inode);
    }
    close_reader_bundle(&b);
    return 0;
}

/* Hardlink tracking table during tree walk */
typedef struct {
    sqfs_u32 inode_num;
    char *first_path;
    int replaced;
} hl_entry_t;

typedef struct {
    hl_entry_t *items;
    size_t count;
    size_t cap;
} hl_table_t;

static void hl_free(hl_table_t *t) {
    for (size_t i = 0; i < t->count; i++) free(t->items[i].first_path);
    free(t->items);
    memset(t, 0, sizeof(*t));
}

static hl_entry_t *hl_find(const hl_table_t *t, sqfs_u32 ino) {
    for (size_t i = 0; i < t->count; i++) {
        if (t->items[i].inode_num == ino) return &t->items[i];
    }
    return NULL;
}

static int hl_add(hl_table_t *t, sqfs_u32 ino, const char *path, int replaced) {
    if (t->count == t->cap) {
        size_t ncap = t->cap ? t->cap * 2 : 64;
        hl_entry_t *ni = (hl_entry_t *)realloc(t->items, ncap * sizeof(hl_entry_t));
        if (!ni) return -1;
        t->items = ni;
        t->cap = ncap;
    }
    t->items[t->count].inode_num = ino;
    t->items[t->count].first_path = strdup(path);
    t->items[t->count].replaced = replaced;
    if (!t->items[t->count].first_path) return -1;
    t->count++;
    return 0;
}

typedef struct {
    const char *const *paths;
    const uint8_t *const *data;
    const size_t *lens;
    size_t count;
    int *used;
} replace_set_t;

static int find_replacement(const replace_set_t *rs, const char *rel_path) {
    for (size_t i = 0; i < rs->count; i++) {
        if (strcmp(rs->paths[i], rel_path) == 0) return (int)i;
    }
    return -1;
}

static mode_t sqfs_mode_from_inode(const sqfs_inode_generic_t *in) {
    mode_t perm = (mode_t)(in->base.mode & 07777);
    switch (in->base.type) {
        case SQFS_INODE_DIR:
        case SQFS_INODE_EXT_DIR:    return S_IFDIR | perm;
        case SQFS_INODE_FILE:
        case SQFS_INODE_EXT_FILE:   return S_IFREG | perm;
        case SQFS_INODE_SLINK:
        case SQFS_INODE_EXT_SLINK:  return S_IFLNK | perm;
        case SQFS_INODE_BDEV:
        case SQFS_INODE_EXT_BDEV:   return S_IFBLK | perm;
        case SQFS_INODE_CDEV:
        case SQFS_INODE_EXT_CDEV:   return S_IFCHR | perm;
        case SQFS_INODE_FIFO:
        case SQFS_INODE_EXT_FIFO:   return S_IFIFO | perm;
        case SQFS_INODE_SOCKET:
        case SQFS_INODE_EXT_SOCKET: return S_IFSOCK | perm;
        default: return perm;
    }
}

static dev_t sqfs_rdev_from_inode(const sqfs_inode_generic_t *in) {
    sqfs_u32 rdev = 0;
    switch (in->base.type) {
        case SQFS_INODE_BDEV:
        case SQFS_INODE_CDEV:     rdev = in->data.dev.devno; break;
        case SQFS_INODE_EXT_BDEV:
        case SQFS_INODE_EXT_CDEV: rdev = in->data.dev_ext.devno; break;
        default: return 0;
    }
    /* SquashFS stores Linux 32-bit devno: major = (rdev >> 8) & 0xfff, minor = (rdev & 0xff) | ((rdev >> 12) & 0xfff00) */
    unsigned int maj = (rdev >> 8) & 0xfff;
    unsigned int minv = (rdev & 0xff) | ((rdev >> 12) & 0xfff00);
    return makedev(maj, minv);
}

static int write_regular_file_data(
    sqfs_writer_t *wr,
    tree_node_t *tn,
    const uint8_t *buf,
    size_t len,
    char *err,
    size_t err_cap
) {
    int ret = sqfs_block_processor_begin_file(wr->data, &tn->data.file.inode, NULL, 0);
    if (ret != 0) {
        set_err(err, err_cap, "begin_file failed (%d)", ret);
        return -1;
    }
    size_t off = 0;
    while (off < len) {
        size_t chunk = len - off;
        if (chunk > 65536) chunk = 65536;
        ret = sqfs_block_processor_append(wr->data, buf + off, chunk);
        if (ret != 0) {
            set_err(err, err_cap, "append failed (%d)", ret);
            return -1;
        }
        off += chunk;
    }
    ret = sqfs_block_processor_end_file(wr->data);
    if (ret != 0) {
        set_err(err, err_cap, "end_file failed (%d)", ret);
        return -1;
    }
    return 0;
}

static int copy_tree_recursive(
    const sqfs_tree_node_t *node,
    const char *parent_rel,
    sqfs_reader_bundle_t *src,
    sqfs_writer_t *wr,
    hl_table_t *hls,
    replace_set_t *rs,
    char *err,
    size_t err_cap
) {
    for (const sqfs_tree_node_t *c = node->children; c != NULL; c = c->next) {
        char rel[1024];
        if (parent_rel[0] == '\0') {
            snprintf(rel, sizeof(rel), "%s", (const char *)c->name);
        } else {
            snprintf(rel, sizeof(rel), "%s/%s", parent_rel, (const char *)c->name);
        }

        const sqfs_inode_generic_t *in = c->inode;
        mode_t mode = sqfs_mode_from_inode(in);

        /* Handle regular file hardlinks (refuse patching regardless of visit order) */
        if (S_ISREG(mode)) {
            int is_rep = (find_replacement(rs, rel) >= 0);
            hl_entry_t *existing = hl_find(hls, in->base.inode_number);
            if (existing != NULL) {
                if (is_rep || existing->replaced) {
                    set_err(err, err_cap, "refusing to patch hardlinked target: %s <-> %s",
                            existing->first_path, rel);
                    return -1;
                }
                if (!fstree_add_hard_link(&wr->fs, rel, existing->first_path)) {
                    set_err(err, err_cap, "fstree_add_hard_link failed for %s -> %s",
                            rel, existing->first_path);
                    return -1;
                }
                continue;
            }
            if (hl_add(hls, in->base.inode_number, rel, is_rep) != 0) {
                set_err(err, err_cap, "out of memory tracking hardlink");
                return -1;
            }
        }

        struct stat sb;
        memset(&sb, 0, sizeof(sb));
        sb.st_mode = mode;
        sb.st_uid = c->uid;
        sb.st_gid = c->gid;
        sb.st_mtime = (time_t)in->base.mod_time;
        sb.st_rdev = sqfs_rdev_from_inode(in);

        char *extra_alloc = NULL;
        const char *extra = NULL;
        if (S_ISLNK(mode)) {
            sqfs_u32 slen = (in->base.type == SQFS_INODE_SLINK)
                ? in->data.slink.target_size
                : in->data.slink_ext.target_size;
            if (slen > 65536U) {
                set_err(err, err_cap, "symlink target too long (%u) at %s", slen, rel);
                return -1;
            }
            extra_alloc = (char *)malloc((size_t)slen + 1U);
            if (!extra_alloc) { set_err(err, err_cap, "oom symlink"); return -1; }
            if (slen > 0U) memcpy(extra_alloc, in->extra, (size_t)slen);
            extra_alloc[slen] = '\0';
            extra = extra_alloc;
        }

        tree_node_t *tn = fstree_add_generic(&wr->fs, rel, &sb, extra);
        free(extra_alloc);
        if (!tn) {
            set_err(err, err_cap, "fstree_add_generic failed for %s (errno=%d)", rel, errno);
            return -1;
        }

        if (S_ISREG(mode)) {
            int ridx = find_replacement(rs, rel);
            if (ridx >= 0) {
                rs->used[ridx] = 1;
                if (write_regular_file_data(wr, tn, rs->data[ridx], rs->lens[ridx], err, err_cap) != 0) {
                    return -1;
                }
            } else {
                uint8_t *orig_buf = NULL;
                size_t orig_len = 0;
                if (read_inode_all(src->data, in, &orig_buf, &orig_len) != 0) {
                    set_err(err, err_cap, "failed reading source file: %s", rel);
                    return -1;
                }
                int wr_ret = write_regular_file_data(wr, tn, orig_buf, orig_len, err, err_cap);
                free(orig_buf);
                if (wr_ret != 0) return -1;
            }
        } else if (S_ISDIR(mode)) {
            if (copy_tree_recursive(c, rel, src, wr, hls, rs, err, err_cap) != 0) return -1;
        }
    }
    return 0;
}

static int verify_trees_equal(
    const sqfs_tree_node_t *a,
    const sqfs_tree_node_t *b,
    const char *parent_rel,
    sqfs_reader_bundle_t *ra,
    sqfs_reader_bundle_t *rb,
    const replace_set_t *rs,
    char *err,
    size_t err_cap
) {
    /* Compare root/directory metadata */
    if (sqfs_mode_from_inode(a->inode) != sqfs_mode_from_inode(b->inode) ||
        a->uid != b->uid || a->gid != b->gid ||
        a->inode->base.mod_time != b->inode->base.mod_time) {
        set_err(err, err_cap, "roundtrip metadata mismatch at '%s'", parent_rel);
        return -1;
    }

    const sqfs_tree_node_t *ca = a->children;
    const sqfs_tree_node_t *cb = b->children;
    while (ca && cb) {
        if (strcmp((const char *)ca->name, (const char *)cb->name) != 0) {
            set_err(err, err_cap, "roundtrip entry order/name mismatch: %s vs %s", ca->name, cb->name);
            return -1;
        }
        char rel[1024];
        if (parent_rel[0] == '\0') snprintf(rel, sizeof(rel), "%s", (const char *)ca->name);
        else snprintf(rel, sizeof(rel), "%s/%s", parent_rel, (const char *)ca->name);

        mode_t ma = sqfs_mode_from_inode(ca->inode);
        mode_t mb = sqfs_mode_from_inode(cb->inode);
        if (ma != mb || ca->uid != cb->uid || ca->gid != cb->gid ||
            ca->inode->base.mod_time != cb->inode->base.mod_time ||
            sqfs_rdev_from_inode(ca->inode) != sqfs_rdev_from_inode(cb->inode)) {
            set_err(err, err_cap, "roundtrip inode metadata mismatch at %s", rel);
            return -1;
        }
        if (S_ISLNK(ma)) {
            sqfs_u32 la = (ca->inode->base.type == SQFS_INODE_SLINK) ? ca->inode->data.slink.target_size : ca->inode->data.slink_ext.target_size;
            sqfs_u32 lb = (cb->inode->base.type == SQFS_INODE_SLINK) ? cb->inode->data.slink.target_size : cb->inode->data.slink_ext.target_size;
            if (la != lb || (la > 0U && memcmp(ca->inode->extra, cb->inode->extra, (size_t)la) != 0)) {
                set_err(err, err_cap, "roundtrip symlink target mismatch at %s", rel);
                return -1;
            }
        } else if (S_ISREG(ma)) {
            uint8_t *db = NULL; size_t lb = 0;
            if (read_inode_all(rb->data, cb->inode, &db, &lb) != 0) {
                set_err(err, err_cap, "roundtrip read failed at %s", rel);
                return -1;
            }
            int ridx = find_replacement(rs, rel);
            if (ridx >= 0) {
                if (lb != rs->lens[ridx] || (lb > 0 && memcmp(db, rs->data[ridx], lb) != 0)) {
                    free(db);
                    set_err(err, err_cap, "roundtrip replaced file content mismatch at %s", rel);
                    return -1;
                }
            } else {
                uint8_t *da = NULL; size_t la = 0;
                if (read_inode_all(ra->data, ca->inode, &da, &la) != 0) {
                    free(db);
                    set_err(err, err_cap, "roundtrip source read failed at %s", rel);
                    return -1;
                }
                int eq = (la == lb && (la == 0 || memcmp(da, db, la) == 0));
                free(da);
                if (!eq) {
                    free(db);
                    set_err(err, err_cap, "roundtrip untouched file changed at %s", rel);
                    return -1;
                }
            }
            free(db);
        } else if (S_ISDIR(ma)) {
            if (verify_trees_equal(ca, cb, rel, ra, rb, rs, err, err_cap) != 0) return -1;
        }
        ca = ca->next;
        cb = cb->next;
    }
    if (ca || cb) {
        set_err(err, err_cap, "roundtrip child count mismatch at '%s'", parent_rel);
        return -1;
    }
    return 0;
}

int a7iv_sqfs_patch_initrd(
    const char *src_path,
    const char *dst_path,
    const char *const *replace_paths,
    const uint8_t *const *replace_data,
    const size_t *replace_lens,
    size_t replace_count,
    char *err_buf,
    size_t err_cap
) {
    if (!src_path || !dst_path) {
        set_err(err_buf, err_cap, "null path argument");
        return -1;
    }
    if (strcmp(src_path, dst_path) == 0) {
        set_err(err_buf, err_cap, "src_path and dst_path must differ");
        return -1;
    }
    sqfs_reader_bundle_t src;
    if (open_reader_bundle(src_path, &src, err_buf, err_cap) != 0) return -1;

    sqfs_tree_node_t *src_root = NULL;
    int ret = sqfs_dir_reader_get_full_hierarchy(src.dr, src.idtbl, NULL, 0, &src_root);
    if (ret != 0 || !src_root) {
        set_err(err_buf, err_cap, "sqfs_dir_reader_get_full_hierarchy failed (%d)", ret);
        close_reader_bundle(&src);
        return -1;
    }

    sqfs_writer_cfg_t cfg;
    sqfs_writer_cfg_init(&cfg);
    cfg.filename = dst_path;
    cfg.block_size = src.super.block_size;
    cfg.comp_id = SQFS_COMP_GZIP;
    cfg.comp_extra = NULL; /* SQFS_GZIP_DEFAULT_LEVEL is already 9; avoids bionic getsubopt() in-place mutation */
    cfg.num_jobs = 1;
    cfg.max_backlog = 4;
    cfg.outmode = SQFS_FILE_OPEN_OVERWRITE;
    cfg.exportable = (src.super.flags & SQFS_FLAG_EXPORTABLE) != 0;
    cfg.no_xattr = true;
    cfg.quiet = true;

    sqfs_writer_t wr;
    memset(&wr, 0, sizeof(wr));
    if (sqfs_writer_init(&wr, &cfg) != 0) {
        set_err(err_buf, err_cap, "sqfs_writer_init failed");
        sqfs_dir_tree_destroy(src_root);
        close_reader_bundle(&src);
        return -1;
    }

    /* Preserve root inode attributes & superblock modification time */
    wr.super.modification_time = src.super.modification_time;
    wr.fs.root->mode = sqfs_mode_from_inode(src_root->inode);
    wr.fs.root->uid = src_root->uid;
    wr.fs.root->gid = src_root->gid;
    wr.fs.root->mod_time = src_root->inode->base.mod_time;

    int *used = (int *)calloc(replace_count ? replace_count : 1, sizeof(int));
    replace_set_t rs = { replace_paths, replace_data, replace_lens, replace_count, used };
    hl_table_t hls;
    memset(&hls, 0, sizeof(hls));

    int status = copy_tree_recursive(src_root, "", &src, &wr, &hls, &rs, err_buf, err_cap);
    hl_free(&hls);

    if (status == 0) {
        for (size_t i = 0; i < replace_count; i++) {
            if (!used[i]) {
                set_err(err_buf, err_cap, "replacement target missing in source initrd: %s", replace_paths[i]);
                status = -1;
                break;
            }
        }
    }
    if (status == 0) {
        if (fstree_post_process(&wr.fs) != 0) {
            set_err(err_buf, err_cap, "fstree_post_process failed");
            status = -1;
        }
    }
    if (status == 0) {
        if (sqfs_writer_finish(&wr, &cfg) != 0) {
            set_err(err_buf, err_cap, "sqfs_writer_finish failed");
            status = -1;
        }
    }
    sqfs_writer_cleanup(&wr, status);

    /* Independent full round-trip verification of rebuilt SquashFS */
    if (status == 0) {
        sqfs_reader_bundle_t dst;
        if (open_reader_bundle(dst_path, &dst, err_buf, err_cap) != 0) {
            status = -1;
        } else {
            sqfs_tree_node_t *dst_root = NULL;
            if (sqfs_dir_reader_get_full_hierarchy(dst.dr, dst.idtbl, NULL, 0, &dst_root) != 0 || !dst_root) {
                set_err(err_buf, err_cap, "roundtrip hierarchy read failed");
                status = -1;
            } else {
                status = verify_trees_equal(src_root, dst_root, "", &src, &dst, &rs, err_buf, err_cap);
                sqfs_dir_tree_destroy(dst_root);
            }
            close_reader_bundle(&dst);
        }
    }

    free(used);
    sqfs_dir_tree_destroy(src_root);
    close_reader_bundle(&src);
    if (status != 0 && strcmp(src_path, dst_path) != 0) unlink(dst_path);
    return status;
}
