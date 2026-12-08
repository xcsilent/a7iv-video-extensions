#ifndef MEMDBG_CP_EVENT_TRACE_H
#define MEMDBG_CP_EVENT_TRACE_H

#include "event_trace_wire.h"

/* One non-reentrant writer per ring. Initialize before exposing the address.
 * Keep the allocation and session fixed until all readers have finished. */
struct cp_event_trace {
    struct trace_header header;
    struct trace_record records[EVENT_TRACE_CAPACITY];
    _Alignas(CP_TRACE_ALIGNMENT) struct cp_trace_marker marker;
    uint32_t sequence;
    uint32_t trigger;
};

_Static_assert(offsetof(struct cp_event_trace, marker) == CP_TRACE_MARKER_OFFSET, "marker layout");
_Static_assert(sizeof(struct cp_event_trace) == CP_TRACE_MARKER_OFFSET + CP_TRACE_ALIGNMENT, "owned final cache line");

int cp_event_trace_init(struct cp_event_trace *trace, uint64_t session,
                        uint32_t producer, uint32_t post_trigger);
void cp_event_trace_record(struct cp_event_trace *trace, const struct trace_record *sample);

#endif
