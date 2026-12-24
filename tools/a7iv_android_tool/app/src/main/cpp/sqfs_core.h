#ifndef A7IV_SQFS_CORE_H
#define A7IV_SQFS_CORE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/**
 * Reads a single regular file from a SquashFS v4 gzip initrd image.
 * Caller must free(*out_buf) on success.
 * Returns 0 on success, non-zero on error (details in err_buf).
 */
int a7iv_sqfs_read_file(
    const char *initrd_path,
    const char *rel_path,
    uint8_t **out_buf,
    size_t *out_len,
    char *err_buf,
    size_t err_cap
);

/**
 * Reads multiple regular files from a SquashFS v4 gzip initrd image using a single open reader bundle.
 * For each index i: if found and regular, sets out_bufs[i] (caller must free) and out_lens[i];
 * otherwise sets out_bufs[i] = NULL and out_lens[i] = 0.
 * Returns 0 if the SquashFS image itself opened cleanly, non-zero on container open error.
 */
int a7iv_sqfs_read_files(
    const char *initrd_path,
    const char *const *rel_paths,
    size_t count,
    uint8_t **out_bufs,
    size_t *out_lens,
    char *err_buf,
    size_t err_cap
);

/**
 * Rebuilds a SquashFS v4 gzip initrd image replacing ONLY the specified regular files,
 * preserving all directories, symlinks, device nodes, FIFOs, sockets, hardlinks,
 * mode/uid/gid/mtime, block size, and exportable flag.
 *
 * Immediately runs an independent full round-trip verification of the output image
 * comparing every inode's metadata and file bytes against the source + replacements.
 *
 * Returns 0 on success, non-zero on error (details in err_buf).
 */
int a7iv_sqfs_patch_initrd(
    const char *src_path,
    const char *dst_path,
    const char *const *replace_paths,
    const uint8_t *const *replace_data,
    const size_t *replace_lens,
    size_t replace_count,
    char *err_buf,
    size_t err_cap
);

#ifdef __cplusplus
}
#endif

#endif
