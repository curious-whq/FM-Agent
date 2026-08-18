// [SPEC]
// Unit: src/unbounded_queue.c
//
// uqueue_init(uqueue_t *q) -> void
//
// Pre-condition:
//   - q points to a valid, properly allocated uqueue_t struct
//   - The sentinel node q->sentinel resides at a 16-byte aligned address (lower 4 bits of its address are zero)
//   - No other thread is concurrently accessing q during this initialization
//
// Post-condition:
//   - q->sentinel.next is a stamped pointer encoding NULL with stamp 0, representing the end of the queue
//   - q->head is a stamped pointer encoding &q->sentinel with stamp 0
//   - q->tail is a stamped pointer encoding &q->sentinel with stamp 0
//   - The queue is in the canonical empty state: both head and tail point to the sentinel node, and the sentinel has no successor
//
// Concurrency-contract:
//   Thread-safety: none
//   Memory-ordering: all stores use memory_order_relaxed, providing no ordering guarantee between threads; the caller must establish a happens-before edge (e.g., via a release store, thread create, or memory fence) before any other thread accesses q
//   Atomicity: after uqueue_init returns and q is published with full memory ordering by the caller, the entire queue state (head, tail, sentinel.next) is visible as a consistent snapshot to all threads
//   Shared-state: q->head (init writes, enq/deq read+write), q->tail (init writes, enq reads+writes, deq reads), q->sentinel.next (init writes, enq reads+writes, deq reads)
// [SPEC]
//
// [INFO]
// (no callees)
// [INFO]
//
void uqueue_init(uqueue_t *q)
{
    assert(q);
    assert(((uintptr_t)&q->sentinel & UQUEUE_STAMP_MASK) == 0
           && "sentinel node must be stamp-aligned");

    /* sentinel: next = NULL with stamp 0 */
    atomic_store_explicit(&q->sentinel.next, sp_encode(NULL, 0),
                          memory_order_relaxed);

    uintptr_t s = sp_encode(&q->sentinel, 0);
    atomic_store_explicit(&q->head, s, memory_order_relaxed);
    atomic_store_explicit(&q->tail, s, memory_order_relaxed);
}
