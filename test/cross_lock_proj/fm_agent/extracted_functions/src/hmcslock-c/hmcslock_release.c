// [SPEC]
// Unit: src/hmcslock-c/hmcslock_release.c
//
// hmcslock_release(hmcs_lock_t *lock, hmcs_qnode_t *qnode) -> void
//
// Pre-condition:
//   - lock is non-NULL and was initialized via hmcslock_init
//   - qnode is non-NULL and is the qnode through which the calling thread holds lock
//   - The calling thread acquired lock on behalf of qnode (via hmcslock_acquire) and has not yet released it
//
// Post-condition:
//   - The calling thread no longer holds lock and qnode->status is not HMCS_WAIT
//   - If a successor qnode exists in lock's MCS wait queue:
//       - If the cohort pass count has not reached threshold - 1: the successor receives
//         the lock directly by having its status set to the incremented pass count
//       - If the cohort pass count equals threshold - 1: the successor's status is set to
//         HMCS_ACQUIRE_PARENT, the successor will acquire the parent lock, and the releasing
//         thread recursively releases the parent level
//   - If no successor exists, the lock becomes available for acquisition by any thread
//   - At most one thread (the successor, if any) transitions from waiting to holding the
//     lock or acquiring the parent as a result of this call; no other thread is affected
//
// Concurrency-contract:
//   Thread-safety: lock-free
//   Memory-ordering: the store to a successor's status that transfers lock ownership must
//     use memory_order_release to establish a synchronizes-with edge with the successor's
//     memory_order_acquire spin on status. Without this edge, the successor may observe
//     stale state from the releasing thread's critical section.
//   Atomicity: lock ownership transitions atomically from the releasing thread to at most
//     one successor; concurrent release of a different lock or concurrent acquire does not
//     interfere with this transition
//   Shared-state: lock->tail (enqueuers CAS, dequeuers read), qnode->next (predecessor
//     writes, successor reads), successor->status (releaser writes, successor spins)
// [SPEC]

// [INFO]
// _hmcs_release_real(hmcs_lock_t *lock, hmcs_qnode_t *qnode) -> void
//   Pre-condition: lock and qnode are non-NULL; qnode currently holds lock; the calling
//     thread must have exclusive ownership of lock via qnode
//   Post-condition: performs the actual MCS queue tail update, successor detection, cohort
//     pass-count management, and recursive parent release; satisfies the same post-condition
//     as hmcslock_release
// [INFO]

void hmcslock_release(hmcs_lock_t *lock, hmcs_qnode_t *qnode)
{
    assert(lock && qnode);
    _hmcs_release_real(lock, qnode);
}
