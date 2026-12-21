#ifndef MEMDBG_EVENT_TRACE_WIRE_H
#define MEMDBG_EVENT_TRACE_WIRE_H

#include <stddef.h>
#include <stdint.h>

#define EVENT_TRACE_TRIGGER 1U
#define EVENT_TRACE_CAPACITY 128U

struct trace_header {
    char magic[8];
    uint32_t version, capacity;
    uint64_t session;
    uint32_t producer, post_trigger;
};

struct trace_record {
    uint64_t sequence, time, correlation;
    uint32_t kind, arg0, arg1;
    int32_t status;
    uint32_t flags, checksum;
};

_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "little-endian trace wire format");
_Static_assert(sizeof(struct trace_header) == 32, "trace header size");
_Static_assert(sizeof(struct trace_record) == 48, "trace record size");

#define EVENT_TRACE_WIRE_BYTES (sizeof(struct trace_header) + EVENT_TRACE_CAPACITY * sizeof(struct trace_record))
#define CP_TRACE_ALIGNMENT 64U
#define CP_TRACE_MARKER_OFFSET ((EVENT_TRACE_WIRE_BYTES + CP_TRACE_ALIGNMENT - 1U) & ~(CP_TRACE_ALIGNMENT - 1U))

struct cp_trace_marker {
    uint32_t publication;
    uint32_t producer;
    uint64_t session;
};

_Static_assert(sizeof(struct cp_trace_marker) == 16, "CP trace marker size");

static inline uint32_t record_checksum(const struct trace_record *record) {
    /* Reflected CRC-32, four bits per lookup. Keep the wire checksum
     * compatible with zlib while bounding time in the CP recorder. */
    static const uint32_t table[16] = {
        0x00000000U, 0x1db71064U, 0x3b6e20c8U, 0x26d930acU,
        0x76dc4190U, 0x6b6b51f4U, 0x4db26158U, 0x5005713cU,
        0xedb88320U, 0xf00f9344U, 0xd6d6a3e8U, 0xcb61b38cU,
        0x9b64c2b0U, 0x86d3d2d4U, 0xa00ae278U, 0xbdbdf21cU,
    };
    const unsigned char *p = (const unsigned char *)record;
    uint32_t crc = UINT32_MAX;
    for (size_t i = 0; i < offsetof(struct trace_record, checksum); ++i) {
        crc ^= p[i];
        crc = (crc >> 4) ^ table[crc & 15U];
        crc = (crc >> 4) ^ table[crc & 15U];
    }
    return ~crc;
}

#endif
