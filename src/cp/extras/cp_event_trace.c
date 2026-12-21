/* Freestanding CP ring. Clock samples are native CP ticks. */
#include "cp_event_trace.h"

int cp_event_trace_init(struct cp_event_trace *trace, uint64_t session,
                        uint32_t producer, uint32_t post_trigger) {
    if (!session || !producer || post_trigger >= EVENT_TRACE_CAPACITY) return -1;
    static const char magic[] = "CPTRACE1";
    for (size_t i = 0; i < sizeof(*trace); ++i) ((unsigned char *)trace)[i] = 0;
    for (unsigned i = 0; i < sizeof(trace->header.magic); ++i) trace->header.magic[i] = magic[i];
    trace->header.version = 1;
    trace->header.capacity = EVENT_TRACE_CAPACITY;
    trace->header.session = session;
    trace->header.producer = producer;
    trace->header.post_trigger = post_trigger;
    trace->marker.producer = producer;
    trace->marker.session = session;
    __atomic_thread_fence(__ATOMIC_RELEASE);
    return 0;
}

void cp_event_trace_record(struct cp_event_trace *trace, const struct trace_record *sample) {
    if (trace->sequence == UINT32_MAX / 2U ||
        (trace->trigger && trace->sequence - trace->trigger >= trace->header.post_trigger)) return;
    uint32_t sequence = trace->sequence + 1U;
    uint32_t flags = trace->trigger ? sample->flags & ~EVENT_TRACE_TRIGGER : sample->flags;
    struct trace_record record = {sequence, sample->time, sample->correlation, sample->kind,
                                  sample->arg0, sample->arg1, sample->status, flags, 0};
    uint32_t checksum = record_checksum(&record);
    volatile struct trace_record *slot = &trace->records[(sequence - 1U) % EVENT_TRACE_CAPACITY];

    /* An odd marker brackets all slot writes. The DMA reader still requires
     * cache maintenance and verifies the committed sequence and CRCs. */
    __atomic_store_n(&trace->marker.publication, 2U * sequence - 1U, __ATOMIC_RELAXED);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    __atomic_store_n(&slot->checksum, ~checksum, __ATOMIC_RELAXED);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    slot->sequence = record.sequence;
    slot->time = record.time;
    slot->correlation = record.correlation;
    slot->kind = record.kind;
    slot->arg0 = record.arg0;
    slot->arg1 = record.arg1;
    slot->status = record.status;
    slot->flags = record.flags;
    __atomic_store_n(&slot->checksum, checksum, __ATOMIC_RELEASE);
    trace->sequence = sequence;
    if (flags & EVENT_TRACE_TRIGGER) trace->trigger = sequence;
    __atomic_store_n(&trace->marker.publication, 2U * sequence, __ATOMIC_RELEASE);
}
