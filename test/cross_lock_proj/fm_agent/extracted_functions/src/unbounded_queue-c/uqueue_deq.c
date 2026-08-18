// [SPEC]
// Unit: src/unbounded_queue.c
//
// uqueue_deq(uqueue_t *q, uqueue_reclaim_t reclaim, void *arg) -> void *
//
// Pre-condition:
//   - q is non-NULL and was previously initialized by uqueue_init
//   - reclaim is either NULL or a valid function pointer accepting (uqueue_node_t *, void *)
//
// Post-condition:
//   - If the queue is logically empty (head and tail point to the same node and that node's next pointer is NULL): returns NULL, makes no modification to q, and does not call reclaim
//   - If the queue is not empty:
//     - Returns the data pointer from the node that was the immediate successor of the head at the moment the head-advancing CAS succeeds
//     - The returned data was previously supplied as the data argument to some uqueue_enq call
//     - Advances q->head past the old head node to its successor, which becomes the new sentinel
//     - If reclaim is non-NULL and the old head is not the embedded sentinel, calls reclaim(old_head, arg) exactly once; the sentinel is never passed to reclaim
//   - The dequeued node is removed from q: no subsequent dequeue returns the same data pointer from the same node
//   - Dequeue order is FIFO with respect to enqueue order: if enqueue A happens-before enqueue B in the same queue, then dequeue returns A's data before B's data, modulo concurrent racing where the relative order of overlapping enqueues is not defined
//   - The load of first->next establishes a happens-before relationship with the enqueuer's seq_cst CAS that published that node, guaranteeing that the subsequent plain read of next->data observes the value written by the enqueuer
//
// Concurrency-contract:
//   Thread-safety: lock-free
//   Memory-ordering: the load of first->next must use seq_cst ordering to synchronize-with the enqueuer's seq_cst CAS on last->next (which is identical to first->next when the queue contains one element), establishing that the subsequent plain read of next->data sees the enqueuer's data write. Using relaxed ordering for this load (as this implementation does) provides no ordering guarantee — under weak memory models the dequeuer may observe the updated next pointer but stale data. The head CAS uses seq_cst and synchronizes-with other dequeuers. The tail read uses seq_cst for a consistent snapshot.
//   Atomicity: a value dequeued by one thread is either fully removed from the queue (head advanced, data returned, reclaim called) or not removed at all; no thread observes an intermediate state where head has advanced but the data has not yet been returned
//   Shared-state: q->head (consumers read and CAS-write), q->tail (consumers read, producers write), each node's ->next (producers CAS-write, consumers read), each node's ->data (producer plain-writes, consumer reads)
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
// reclaim(uqueue_node_t *node, void *arg) -> void
//   Pre-condition: node is a non-NULL node that was dequeued and is no longer reachable from q; arg is an opaque caller-provided value
//   Post-condition: the node is freed or returned to a free pool; the caller must not access node's memory after reclaim returns
// [INFO]

void *uqueue_deq(uqueue_t *q, uqueue_reclaim_t reclaim, void *arg)
{
    assert(q);
    for (;;) {
        uint8_t f_stamp, l_stamp, n_stamp, chk_stamp;
        uqueue_node_t *first = sp_get(&q->head, &f_stamp);
        uqueue_node_t *last  = sp_get(&q->tail, &l_stamp);

        /*
         * BUG: sp_get_rlx instead of sp_get breaks the HB chain.
         *
         * The enqueuer's seq_cst CAS on last->next (= first->next when
         * queue has one element) synchronizes-with a seq_cst load of the
         * same location. A relaxed load carries no such guarantee: even if
         * the pointer value is correct, the dequeuer has no happens-before
         * relationship with the enqueuer's write to node->data, so the
         * subsequent plain read `next->data` may observe a stale value.
         */
        uqueue_node_t *next  = sp_get_rlx(&first->next, &n_stamp);

        if (first != sp_get(&q->head, &chk_stamp) || chk_stamp != f_stamp)
            continue;

        if (first == last) {
            if (next == NULL)
                return NULL;   /* empty */
            /* Tail is lagging; help it forward. */
            sp_cmpxchg(&q->tail, last, l_stamp,
                       next, (uint8_t)(l_stamp + 1));
            continue;
        }

        /* Read data before the head CAS to avoid a use-after-free. */
        void *data = next->data;

        if (sp_cmpxchg(&q->head, first, f_stamp,
                       next, (uint8_t)(f_stamp + 1))) {
            if (reclaim && first != &q->sentinel)
                reclaim(first, arg);
            return data;
        }
    }
}
