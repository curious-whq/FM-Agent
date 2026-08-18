// [SPEC]
// Unit: src/hmcslock.c
//
// hmcslock_acquire(hmcs_lock_t *lock, hmcs_qnode_t *qnode) -> void
//
// Pre-condition:
//   - lock is a non-NULL pointer to an hmcs_lock_t that has been initialized via hmcslock_init
//   - qnode is a non-NULL pointer to an hmcs_qnode_t that is not currently used by any other concurrent operation
//   - qnode->status is HMCS_WAIT at entry (the caller must reinitialize the qnode before reusing it across acquire/release cycles)
//
// Post-condition:
//   - Upon return, the calling thread holds exclusive ownership of lock
//   - qnode->status >= HMCS_COHORT_START, indicating the lock has been granted to this thread
//   - At most one thread per hmcs_lock_t holds the lock at any time (mutual exclusion)
//   - If the lock has a non-NULL parent pointer and the cohort is exhausted (qnode->status == HMCS_ACQUIRE_PARENT), the parent lock is also acquired and this thread participates in the parent's MCS queue
//   - All stores performed by the previous lock holder in its critical section are visible to this thread (happens-before the return of this call)
//
// Concurrency-contract:
//   Thread-safety: lock-free
//   Memory-ordering: the store to qnode->status by the releasing thread that grants the lock
//     must use memory_order_release; the spin-load of qnode->status by the acquiring thread
//     must use memory_order_acquire, together establishing the synchronizes-with edge that
//     makes the previous holder's critical-section writes visible. If either side uses
//     memory_order_relaxed, the happens-before chain is broken and the acquirer may observe
//     stale data from the protected resource.
//   Atomicity: the lock grant (qnode->status transitioning from HMCS_WAIT to a value >=
//     HMCS_COHORT_START) is an atomic observation — no thread can observe a partial
//     or intermediate status value
//   Shared-state: lock->tail (all competing threads read/write via CAS), qnode->status
//     (releasing thread writes, acquiring thread spin-loads), qnode->next (enqueued
//     successor writes, predecessor reads)
// [SPEC]

// [INFO]
// _hmcs_acquire_real(hmcs_lock_t *lock, hmcs_qnode_t *qnode) -> void
//   Pre-condition: lock and qnode are valid, non-NULL; qnode is not in concurrent use;
//     qnode->status is HMCS_WAIT
//   Post-condition: upon return, qnode has been enqueued in the MCS queue and either the
//     lock is granted to qnode locally (qnode->status >= HMCS_COHORT_START) or the
//     thread has recursively acquired the parent lock after cohort exhaustion
//     (qnode->status == HMCS_ACQUIRE_PARENT)
// [INFO]

void hmcslock_acquire(hmcs_lock_t *lock, hmcs_qnode_t *qnode)
{
    assert(lock && qnode);
    _hmcs_acquire_real(lock, qnode);
}
