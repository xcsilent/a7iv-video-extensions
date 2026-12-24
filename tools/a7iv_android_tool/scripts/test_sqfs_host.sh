#!/usr/bin/env bash
set -euo pipefail

SQ="${SQFS_NG_DIR:-$HOME/android-dev/squashfs-tools-ng-1.3.2}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CPP="$ROOT/app/src/main/cpp"
UPDATER_DIR="$(cd "$ROOT/../.." && pwd)/build/official/extracted/updater-initrd"

echo ">>> Compiling host test for sqfs_core.c against squashfs-tools-ng-1.3.2..."
gcc -O2 -std=c11 -D_GNU_SOURCE -D_FILE_OFFSET_BITS=64 \
    -Wno-unused-parameter -Wno-sign-compare \
    -I"$CPP/sqfs_config" -I"$CPP" -I"$SQ/include" -I"$SQ/lib/sqfs" \
    "$SQ"/lib/sqfs/block_processor/*.c \
    "$SQ"/lib/sqfs/block_writer.c \
    "$SQ"/lib/sqfs/comp/compressor.c \
    "$SQ"/lib/sqfs/comp/gzip.c \
    "$SQ"/lib/sqfs/data_reader.c \
    "$SQ"/lib/sqfs/dir_reader/*.c \
    "$SQ"/lib/sqfs/dir_writer.c \
    "$SQ"/lib/sqfs/frag_table.c \
    "$SQ"/lib/sqfs/id_table.c \
    "$SQ"/lib/sqfs/inode.c \
    "$SQ"/lib/sqfs/meta_reader.c \
    "$SQ"/lib/sqfs/meta_writer.c \
    "$SQ"/lib/sqfs/misc.c \
    "$SQ"/lib/sqfs/read_inode.c \
    "$SQ"/lib/sqfs/read_super.c \
    "$SQ"/lib/sqfs/read_table.c \
    "$SQ"/lib/sqfs/readdir.c \
    "$SQ"/lib/sqfs/super.c \
    "$SQ"/lib/sqfs/unix/io_file.c \
    "$SQ"/lib/sqfs/write_inode.c \
    "$SQ"/lib/sqfs/write_super.c \
    "$SQ"/lib/sqfs/write_table.c \
    "$SQ"/lib/sqfs/xattr/*.c \
    "$SQ"/lib/fstree/*.c \
    "$SQ"/lib/common/comp_opt.c \
    "$SQ"/lib/common/compress.c \
    "$SQ"/lib/common/data_writer.c \
    "$SQ"/lib/common/hardlink.c \
    "$SQ"/lib/common/parse_size.c \
    "$SQ"/lib/common/perror.c \
    "$SQ"/lib/common/print_size.c \
    "$SQ"/lib/common/writer/*.c \
    "$SQ"/lib/util/alloc.c \
    "$SQ"/lib/util/array.c \
    "$SQ"/lib/util/canonicalize_name.c \
    "$SQ"/lib/util/file_cmp.c \
    "$SQ"/lib/util/filename_sane.c \
    "$SQ"/lib/util/hash_table.c \
    "$SQ"/lib/util/is_memory_zero.c \
    "$SQ"/lib/util/mempool.c \
    "$SQ"/lib/util/rbtree.c \
    "$SQ"/lib/util/source_date_epoch.c \
    "$SQ"/lib/util/str_table.c \
    "$SQ"/lib/util/threadpool.c \
    "$SQ"/lib/util/threadpool_serial.c \
    "$SQ"/lib/util/xxhash.c \
    "$SQ"/lib/io/istream.c \
    "$SQ"/lib/io/ostream.c \
    "$SQ"/lib/io/unix/istream.c \
    "$SQ"/lib/io/unix/ostream.c \
    "$CPP/sqfs_core.c" "$CPP/test_sqfs_host.c" \
    -lz -pthread -o /tmp/test_sqfs_host

echo ">>> Building SquashFS v4 gzip 128KB fixture (PEM + binary .so + symlink + subdirs)..."
FIX_DIR="/tmp/a7iv_sqfs_fixture"
rm -rf "$FIX_DIR" /tmp/test_src_initrd.img /tmp/test_rebuilt_1.img /tmp/test_rebuilt_2.img
mkdir -p "$FIX_DIR/etc" "$FIX_DIR/usr/lib" "$FIX_DIR/dev" "$FIX_DIR/empty_dir"
printf -- '-----BEGIN PUBLIC KEY-----\nMIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAtesthostfixture\n-----END PUBLIC KEY-----\n' > "$FIX_DIR/etc/VerificationKey.pem"
dd if=/dev/urandom of="$FIX_DIR/usr/lib/libsdfileinputupdaterapi.so" bs=1024 count=128 status=none
ln -s libsdfileinputupdaterapi.so "$FIX_DIR/usr/lib/libsdfileinputupdaterapi.so.1"
mksquashfs "$FIX_DIR" /tmp/test_src_initrd.img -comp gzip -b 131072 -noappend -quiet

echo ">>> Running sqfs_core roundtrip test on etc/VerificationKey.pem and libsdfileinputupdaterapi.so..."
/tmp/test_sqfs_host /tmp/test_src_initrd.img /tmp/test_rebuilt_1.img etc/VerificationKey.pem
/tmp/test_sqfs_host /tmp/test_src_initrd.img /tmp/test_rebuilt_2.img usr/lib/libsdfileinputupdaterapi.so
ls -la /tmp/test_src_initrd.img /tmp/test_rebuilt_1.img /tmp/test_rebuilt_2.img
rm -rf "$FIX_DIR" /tmp/test_sqfs_host /tmp/test_src_initrd.img /tmp/test_rebuilt_1.img /tmp/test_rebuilt_2.img
echo ">>> Host SquashFS test PASSED!"
