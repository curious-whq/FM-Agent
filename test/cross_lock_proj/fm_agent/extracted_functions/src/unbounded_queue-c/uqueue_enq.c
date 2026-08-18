// [SPEC]
// Unit: src/unbounded_queue.c
//
// uqueue_enq(uqueue_t *q, uqueue_node_t *node, void *data) -> void
//
// Pre-condition:
//   - q is non-NULL and was previously initialized by uqueue_init
//   - node is non-NULL, 16-byte aligned, and is a caller-allocated node not currently linked into any queue
//   - node is distinct from q->sentinel and from all other live nodes in q
//
// Post-condition:
//   - node is linked into q as the last reachable node: node becomes the successor of whichever node was the tail at the moment the next-linking CAS succeeded, and node->next is the NULL successor
//   - node->data == data
//   - Any thread that subsequently observes node via a seq_cst load of a stamped pointer that reaches node also observes node->data == data (the plain store to data happens-before the seq_cst CAS that publishes node)
//   - q->tail is advanced to node or to a node inserted after node (if another enqueuer advanced tail concurrently)
//   - No node is removed from the queue; the sentinel invariant and tail-reachability invariant are preserved
//   - The ABA stamp in the CAS target's stamped pointer is incremented, so that address reuse between a load and a CAS causes CAS failure
//
// Concurrency-contract:
//   Thread-safety: lock-free
//   Memory-ordering: the seq_cst CAS on last->next synchronizes-with any seq_cst load of that same stamped pointer in another thread, establishing a happens-before edge that guarantees the data store is visible to the consumer. The relaxed load of last->next is an optimistic peek whose correctness is guarded by the subsequent CAS; it provides no inter-thread ordering on its own. The tail CAS also uses seq_cst for consistent snapshot ordering across threads.
//   Atomicity: a concurrent dequeuer either observes node fully linked (next pointer set, data written) or does not observe node at all; no thread observes a partially linked node
//   Shared-state: q->head (consumers read), q->tail (producers read and CAS-write, consumers read), each node's ->next (producers CAS-write, consumers read), each node's ->data (producer plain-writes, consumer reads)
// [SPEC]

// [INFO]
// sp_get(stamped_ptr_t *a, uint8_t *stamp_out) -> void *
//   Pre-condition: a points to a valid _Atomic uintptr_t
//   Post-condition: returns the pointer portion of the stamped value and writes the stamp portion to *stamp_out; the load uses seq_cst ordering and synchronizes-with all prior seq_cst stores to *a
// [SPLIT]
// sp_get_rlx(stamped_ptr_t *a, uint8_t *stamp_out) -> void *
//   Pre-condition: a points to a valid _Atomic uintptr_t
//   Post-condition: returns the pointer portion and stamp portion (same extraction as sp_get) but with relaxed memory ordering; provides no inter-thread happens-before guarantees
// [SPLIT]
// sp_cmpxchg(stamped_ptr_t *a, void *e_ptr, uint8_t e_stamp, void *n_ptr, uint8_t n_stamp) -> bool
//   Pre-condition: a points to a valid _Atomic uintptr_t; e_ptr is 16-byte aligned; n_ptr is 16-byte aligned or NULL; both stamps are in [0, 15]
//   Post-condition: atomically compares the value at *a with sp_encode(e_ptr, e_stamp); on match, stores sp_encode(n_ptr, n_stamp) and returns true; on mismatch, updates the caller-visible e_ptr/e_stamp to the current value at *a and returns false. Both success and failure use seq_cst ordering.
// [SPLIT]
// sp_encode(void *ptr, uint8_t stamp) -> uintptr_t
//   Pre-condition: ptr is 16-byte aligned (lower 4 bits zero); stamp is in [0, 15]
//   Post-condition: returns (uintptr_t)ptr | (uintptr_t)stamp; the lower 4 bits encode the stamp and the upper bits encode the aligned pointer address
// [SPLIT]
// atomic_store_explicit(_Atomic uintptr_t *a, uintptr_t v, memory_order_seq_cst) -> void
//   Pre-condition: a points to a valid _Atomic uintptr_t
//   Post-condition: atomically stores v to *a with seq_cst ordering; synchronizes-with all subsequent seq_cst loads from *a by any thread
// [INFO]

void uqueue_enq(uqueue_t *q, uqueue_node_t *node, void *data)
{
    assert(q && node);
    assert(((uintptr_t)node & UQUEUE_STAMP_MASK) == 0
           && "node must be stamp-aligned (128-byte)");

    node->data = data;

    /* Preserve the old stamp in node->next to avoid immediate ABA reuse. */
    uint8_t old_stamp;
    sp_get_rlx(&node->next, &old_stamp);
    atomic_store_explicit(&node->next,
                          sp_encode(NULL, old_stamp),
                          memory_order_seq_cst);

    for (;;) {
        uint8_t l_stamp, n_stamp, cur_stamp;
        uqueue_node_t *last = sp_get(&q->tail, &l_stamp);
        uqueue_node_t *next = sp_get(&last->next, &n_stamp);

        if (last != sp_get(&q->tail, &cur_stamp) || cur_stamp != l_stamp)
            continue;

        if (next == NULL) {
            /* Try to link the new node at the tail's next. */
            if (sp_cmpxchg(&last->next, next, n_stamp,
                           node, (uint8_t)(n_stamp + 1))) {
                /* Swing tail forward; OK if another thread does it first. */
                sp_cmpxchg(&q->tail, last, l_stamp,
                           node, (uint8_t)(l_stamp + 1));
                return;
            }
        } else {
            /* Tail is lagging; help swing it forward. */
            sp_cmpxchg(&q->tail, last, l_stamp,
                       next, (uint8_t)(l_stamp + 1));
        }
    }
}
