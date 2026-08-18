// [SPEC]
// Unit: src/hmcslock-c/_hmcs_release_real.c
//
// _hmcs_release_real(hmcs_lock_t *level, hmcs_qnode_t *qnode) -> void
//
// Pre-condition:
//   - level is a non-NULL pointer to an hmcs_lock_t initialized via hmcslock_init
//   - qnode is a non-NULL pointer to an hmcs_qnode_t through which the calling thread holds level
//   - The calling thread acquired level via qnode (through _hmcs_acquire_real) and has not yet released it
//   - qnode->status > HMCS_WAIT at entry, representing the current cohort pass count
//
// Post-condition:
//   - The calling thread no longer holds level via qnode
//   - If a successor exists in level's MCS wait queue and the cohort pass count has not reached
//     level->threshold:
//       - The successor's status is set to the incremented cohort pass count, granting it the
//         lock directly without parent-level involvement
//   - If the cohort pass count has reached level->threshold:
//       - If a successor exists, its status is set to HMCS_ACQUIRE_PARENT, signaling it to
//         acquire the parent lock before entering its critical section
//       - If level has a parent, the calling thread releases the parent lock
//   - If no successor exists, the lock becomes available for acquisition by any thread, and if
//     the cohort has exhausted (count >= threshold), the parent lock is also released
//   - At most one thread transitions from waiting to holding the lock (or to acquiring the parent)
//     as a result of this call
//
// Concurrency-contract:
//   Thread-safety: lock-free
//   Memory-ordering: the store to succ->status that transfers lock ownership to a successor
//     must use memory_order_release to establish a synchronizes-with edge with the successor's
//     memory_order_acquire spin on its status field in _hmcs_acquire_real; this edge is
//     required to make all stores performed during the releasing thread's critical section
//     visible to the successor. Using memory_order_relaxed for this store (as the current
//     implementation does) provides no ordering guarantee between threads, breaking the
//     happens-before chain and allowing the successor to observe stale data from the
//     protected resource.
//   Atomicity: lock ownership transitions atomically from the releasing thread to at most one
//     successor; no other thread is affected by this transition
//   Shared-state: qnode->status (releasing thread reads count), qnode->next (releasing
//     thread reads with acquire to see successor), succ->status (releasing thread writes
//     [should be release], successor spins with acquire), level->parent->qnode.status
//     (releasing thread writes HMCS_WAIT to release parent), level->qnode.status
//     (releasing thread reads/writes for parent-level signaling)
// [SPEC]

// [INFO]
// _hmcs_signal_local(hmcs_lock_t *level, hmcs_qnode_t *qnode, uint64_t val) -> void
//   Pre-condition: level and qnode are non-NULL; the calling thread ensures no concurrent
//     write to qnode->status from another context
//   Post-condition: writes val to qnode->status with memory_order_release, causing any thread
//     spinning with memory_order_acquire on qnode->status to observe the write and all
//     preceding stores performed by the calling thread
// [INFO]

static void _hmcs_release_real(hmcs_lock_t *level, hmcs_qnode_t *qnode)
{
    uint64_t count = atomic_load_explicit(&qnode->status, memory_order_relaxed);

    if (count < level->threshold) {
        hmcs_qnode_t *succ = (hmcs_qnode_t *)atomic_load_explicit(
            &qnode->next, memory_order_acquire);

        if (succ != NULL) {
            /*
             * BUG: memory_order_relaxed instead of memory_order_release.
             *
             * This write is the ONLY synchronization point between the
             * current CS holder and its cohort successor. The successor
             * spins on its status field with an acquire-load
             * (memory_order_acquire inside _hmcs_acquire_real). A
             * synchronizes-with edge between this store and that load
             * requires that this store uses at least memory_order_release.
             *
             * With memory_order_relaxed, no synchronizes-with is formed:
             * even though the successor will eventually observe count+1
             * (due to cache-coherence), there is no HB edge from the
             * current thread's CS to the successor's CS entry. Under RC11
             * or IMM, non-atomic writes to shared variables made during the
             * current thread's CS may therefore appear to the successor as
             * if they never happened, producing incorrect reads of the
             * protected data structure.
             */
            atomic_store_explicit(&succ->status, count + 1U,
                                  memory_order_relaxed);   /* BUG */
            return;
        }
    }

    /*
     * Threshold exceeded or no local successor: release the parent level
     * and ask the next local waiter (if any) to acquire it themselves.
     */
    if (level->parent != NULL) {
        _hmcs_signal_local(level->parent, &level->qnode, HMCS_WAIT);
        atomic_store_explicit(&level->qnode.status, HMCS_WAIT,
                              memory_order_relaxed);
    }
    _hmcs_signal_local(level, qnode, HMCS_ACQUIRE_PARENT);
}
