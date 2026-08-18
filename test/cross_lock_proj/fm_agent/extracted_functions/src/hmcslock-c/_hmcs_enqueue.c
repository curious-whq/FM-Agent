// [SPEC]
// Unit: src/hmcslock-c/_hmcs_enqueue.c
//
// _hmcs_enqueue(hmcs_lock_t *level, hmcs_qnode_t *qnode) -> hmcs_qnode_t *
//
// Pre-condition:
//   - level is a non-NULL pointer to an hmcs_lock_t initialized via hmcslock_init
//   - qnode is a non-NULL pointer to an hmcs_qnode_t that is not currently enqueued
//     in any MCS queue and is not in concurrent use by any other operation
//
// Post-condition:
//   - qnode->status is set to HMCS_WAIT and qnode->next is set to NULL, establishing
//     qnode as a waiting node in level's MCS queue
//   - qnode is atomically installed as the new tail of level's MCS wait queue
//   - The returned value is the previous tail of the queue: zero (NULL) if the queue
//     was empty before this call, or a pointer to the predecessor hmcs_qnode_t that
//     is now immediately ahead of qnode in the queue
//   - The atomic exchange on level->tail provides a total order with respect to all
//     other seq_cst operations on the same variable, ensuring every concurrent
//     enqueuer and dequeuer observes a consistent queue order
//
// Concurrency-contract:
//   Thread-safety: lock-free
//   Memory-ordering: the atomic exchange on level->tail uses memory_order_seq_cst,
//     which guarantees a single total order across all threads performing seq_cst
//     operations; every concurrent enqueuer and dequeuer on the same hmcs_lock_t
//     observes a well-defined queue order that is consistent with program order
//     in every participating thread
//   Atomicity: qnode is installed as the queue tail in one indivisible atomic step;
//     any thread reading level->tail sees either the old tail (before this call)
//     or the new tail (qnode), never a partial or inconsistent pointer value
//   Shared-state: level->tail (all competing enqueuers and dequeuers read/write
//     via atomic exchange and CAS), qnode->status (this thread writes HMCS_WAIT;
//     other threads read), qnode->next (this thread writes NULL; the thread that
//     finds qnode as its predecessor later writes its own qnode pointer here)
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static hmcs_qnode_t *_hmcs_enqueue(hmcs_lock_t *level, hmcs_qnode_t *qnode)
{
    atomic_store_explicit(&qnode->status, HMCS_WAIT, memory_order_relaxed);
    atomic_store_explicit(&qnode->next,   0,         memory_order_relaxed);

    uintptr_t prev = atomic_exchange_explicit(
        &level->tail, (uintptr_t)qnode, memory_order_seq_cst);
    return (hmcs_qnode_t *)prev;
}
