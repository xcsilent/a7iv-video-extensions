/* Single source of truth for CP resident diagnostics & .stream 64B tail RAM layout. */
#ifndef A7M4_CP_DIAG_ABI_H
#define A7M4_CP_DIAG_ABI_H

#define A7M4_CP_DIAG_MAGIC         0x4B345348u /* 'HS4K' */
#define A7M4_CP_STREAM_BOUND_VA    0x015643FCu /* 16 B .bss: bound, init_taken, desired, snapshot */
#define A7M4_CP_STREAM_BASE_VA     0x01564410u
#define A7M4_CP_STREAM_END_VA      0x01568000u

/* Reserved 64-byte shared tail RAM at top of .stream (0x01567FC0..0x01568000).
 * Linker enforces SIZEOF(.stream) <= (A7M4_CP_STREAM_TAIL_VA - A7M4_CP_STREAM_BASE_VA) = 0x3BB0. */
#define A7M4_CP_STREAM_TAIL_VA     0x01567FC0u
#define A7M4_CP_MLUT_VEF_MASK_VA   0x01567FC0u /* 1 x u32 = 4 B: VEF playback channel bitmask (bits 0..3) */
#define A7M4_CP_MLUT_DIAG_VA       0x01567FD0u /* 7 x u32 = 28 B (0x01567FD0..0x01567FEB) */
#define A7M4_CP_MLUT_DIAG_WORDS    7u
#define A7M4_CP_RAWFMT_TAIL_VA     0x01567FF0u /* 3 x u32 = 12 B (0x01567FF0..0x01567FFB) */
#define A7M4_CP_RAWFMT_TAIL_BYTES  12u

_Static_assert(A7M4_CP_MLUT_VEF_MASK_VA >= A7M4_CP_STREAM_TAIL_VA, "MLUT VEF mask below tail");
_Static_assert(A7M4_CP_MLUT_VEF_MASK_VA + 4u <= A7M4_CP_MLUT_DIAG_VA, "MLUT VEF mask overlaps MLUT diag");
_Static_assert(A7M4_CP_MLUT_DIAG_VA >= A7M4_CP_STREAM_TAIL_VA, "MLUT diag below tail");
_Static_assert(A7M4_CP_MLUT_DIAG_VA + A7M4_CP_MLUT_DIAG_WORDS * 4u <= A7M4_CP_RAWFMT_TAIL_VA,
               "MLUT diag overlaps RAW_FMT_CTL");
_Static_assert(A7M4_CP_RAWFMT_TAIL_VA + A7M4_CP_RAWFMT_TAIL_BYTES <= A7M4_CP_STREAM_END_VA,
               "RAW_FMT_CTL exceeds .stream end");

#endif /* A7M4_CP_DIAG_ABI_H */
