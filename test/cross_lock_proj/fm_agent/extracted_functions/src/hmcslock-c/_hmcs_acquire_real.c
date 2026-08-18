// [SPEC]
// Unit: src/hmcslock-c/_hmcs_acquire_real.c
//
// _hmcs_acquire_real(hmcs_lock_t *level, hmcs_qnode_t *qnode) -> void
//
// Pre-condition:
//   - level is a non-NULL pointer to an hmcs_lock_t initialized via hmcslock_init
//   - qnode is a non-NULL pointer to an hmcs_qnode_t that is not in concurrent use by any other operation
//   - qnode->status is HMCS_WAIT at entry
//   - qnode->next is NULL at entry
//
// Post-condition:
//   - Upon return, qnode has been enqueued in the MCS queue of level and the calling thread holds
//     exclusive ownership of level via qnode
//   - qnode->status >= HMCS_COHORT_START, indicating the lock has been granted
//   - If the thread was first in the MCS queue and level has a parent, the parent lock has also been
//     acquired before return
//   - If qnode->status == HMCS_ACQUIRE_PARENT on return, the thread has recursively acquired the
//     parent lock and the local status has been reset to HMCS_COHORT_START to begin a new cohort
//   - All stores performed by the previous lock holder during its critical section are visible to the
//     calling thread at the point of return
//   - At most one thread per hmcs_lock_t holds level at any time
//
// Concurrency-contract:
//   Thread-safety: lock-free
//   Memory-ordering: the store to pred->next must use memory_order_release to publish the new
//     qnode to the predecessor and establish a synchronizes-with edge with the predecessor's
//     acquire-read of its next field; the spin-load of qnode->status must use
//     memory_order_acquire to synchronize-with the releasing thread's store to status,
//     forming the happens-before chain that makes the previous holder's critical-section
//     writes visible to the acquirer
//   Atomicity: the transition of qnode->status from HMCS_WAIT to a value >=
//     HMCS_COHORT_START is observed atomically — no thread can observe a partial or
//     intermediate status value
//   Shared-state: level->tail (all competing threads read/write via CAS in _hmcs_enqueue),
//     qnode->status (releasing thread writes, acquiring thread spin-loads), pred->next
//     (this thread writes with release, predecessor reads with acquire)
// [SPEC]

// [INFO]
// _hmcs_enqueue(hmcs_lock_t *lock, hmcs_qnode_t *qnode) -> hmcs_qnode_t *
//   Pre-condition: lock and qnode are non-NULL; qnode is not currently enqueued in any MCS queue
//   Post-condition: atomically inserts qnode at the tail of lock's MCS queue via CAS on
//     lock->tail; returns the predecessor qnode, or NULL if qnode is the first entry in the queue
// [SPLIT]
// _hmcs_acquire_real(hmcs_lock_t *level, hmcs_qnode_t *qnode) -> void
//   Pre-condition: same pre-condition as this function, applied to the given level and qnode
//   Post-condition: same post-condition as this function, applied to the given level and qnode
// [INFO]

static void _hmcs_acquire_real(hmcs_lock_t *level, hmcs_qnode_t *qnode)
{
    hmcs_qnode_t *pred = _hmcs_enqueue(level, qnode);

    if (pred == NULL) {
        /* First in queue: own the lock; start a fresh cohort. */
        if (level->parent != NULL) {
            /* Acquire the parent level on behalf of this cohort. */
            _hmcs_acquire_real(level->parent, &level->qnode);
        }
        atomic_store_explicit(&qnode->status, HMCS_COHORT_START,
                              memory_order_relaxed);
        return;
    }

    /* Announce ourselves to the predecessor. */
    atomic_store_explicit(&pred->next, (uintptr_t)qnode, memory_order_release);

    /* Spin until the predecessor (or parent acquire path) grants us. */
    uint64_t cur;
    do {
        cur = atomic_load_explicit(&qnode->status, memory_order_acquire);
    } while (cur == HMCS_WAIT);

    if (cur != HMCS_ACQUIRE_PARENT) {
        /* Cohort grant: we enter the CS directly. */
        return;
    }

    /* Cohort has ended; we must acquire the parent ourselves. */
    if (level->parent != NULL) {
        _hmcs_acquire_real(level->parent, &level->qnode);
    }
    atomic_store_explicit(&qnode->status, HMCS_COHORT_START,
                          memory_order_relaxed);
}
