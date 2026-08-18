// [SPEC]
// Unit: src/hmcslock-c/_hmcs_signal_local.c
//
// _hmcs_signal_local(hmcs_lock_t *level, hmcs_qnode_t *qnode, uint64_t val) -> void
//
// Pre-condition:
//   - level is a non-NULL pointer to an hmcs_lock_t
//   - qnode is a non-NULL pointer to an hmcs_qnode_t through which the calling thread
//     owns level (or was the last owner), and whose successor pointer reflects the
//     current head of the wait queue, if any
//   - No other thread is concurrently modifying qnode->next or the status field of
//     the qnode that qnode->next points to
//
// Post-condition:
//   - If qnode has a successor in the MCS queue (qnode->next is non-NULL when
//     observed with acquire ordering), that successor's status is atomically written
//     with val, causing it to stop spinning; all stores performed by the calling
//     thread before this call are visible to any thread that subsequently observes
//     the status write with acquire ordering
//   - If qnode has no successor and the queue is empty (level->tail == qnode),
//     level->tail is atomically transitioned from qnode to zero, and the function
//     returns without signaling any thread
//   - If qnode has no successor but a new waiter is in the process of enqueuing
//     (level->tail has been updated to a different value but qnode->next is not yet
//     set), the function blocks until qnode->next becomes non-NULL, then signals
//     that successor as above
//   - At most one thread transitions a given successor from waiting to signaled
//     state as a result of this call
//
// Concurrency-contract:
//   Thread-safety: lock-free
//   Memory-ordering: the load of qnode->next uses memory_order_acquire, which
//     synchronizes-with the release-store to qnode->next performed by the thread
//     enqueuing after qnode (in _hmcs_enqueue), ensuring the successor pointer is
//     fully initialized when observed. The CAS on level->tail uses
//     memory_order_seq_cst, providing a total order with other seq_cst operations
//     on level->tail. The store to succ->status uses memory_order_release, which
//     synchronizes-with the successor's memory_order_acquire load of its own status
//     in _hmcs_acquire_real, making all of the releasing thread's prior stores
//     (including critical-section writes) visible to the successor.
//   Atomicity: the handoff of lock ownership from qnode to its successor is atomic
//     with respect to other threads — no other thread can observe an intermediate
//     state where the successor has a stale or inconsistent status value
//   Shared-state: qnode->next (enqueuing successor writes via atomic exchange in
//     _hmcs_enqueue, this thread loads with acquire), succ->status (this thread
//     writes val with release, successor spin-loads with acquire in
//     _hmcs_acquire_real), level->tail (this thread may CAS to zero with seq_cst;
//     enqueuers write via exchange and CAS)
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static void _hmcs_signal_local(hmcs_lock_t *level,
                                hmcs_qnode_t *qnode,
                                uint64_t val)
{
    hmcs_qnode_t *succ = (hmcs_qnode_t *)atomic_load_explicit(
        &qnode->next, memory_order_acquire);

    if (succ == NULL) {
        uintptr_t q = (uintptr_t)qnode;
        if (atomic_compare_exchange_strong_explicit(
                &level->tail, &q, 0,
                memory_order_seq_cst, memory_order_seq_cst)) {
            return;   /* no successor; queue emptied */
        }
        /* A new waiter is enqueuing; wait for next pointer. */
        do {
            succ = (hmcs_qnode_t *)atomic_load_explicit(
                &qnode->next, memory_order_relaxed);
        } while (succ == NULL);
    }

    atomic_store_explicit(&succ->status, val, memory_order_release);
}
