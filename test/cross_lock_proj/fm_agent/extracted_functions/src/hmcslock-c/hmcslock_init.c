// [SPEC]
// Unit: src/hmcslock.c
//
// hmcslock_init(hmcs_lock_t *lock, hmcs_lock_t *parent, uint64_t threshold) -> void
//
// Pre-condition:
//   - lock is a non-NULL pointer to an hmcs_lock_t that is not concurrently accessed by any thread during initialization
//
// Post-condition:
//   - lock->tail is atomically set to 0, representing an empty MCS queue (no waiters)
//   - lock->parent is set to the caller-supplied parent pointer (NULL for a root lock; non-NULL to chain this lock into a NUMA hierarchy under parent)
//   - If threshold > 0, lock->threshold is set to threshold; otherwise lock->threshold is set to HMCS_THRESHOLD (64), the default cohort maximum
//   - lock->qnode.status is atomically set to HMCS_WAIT, marking the embedded queue node as ready for the first cohort member to enqueue in the parent's MCS queue
//   - lock->qnode.next is atomically set to 0 (no successor), indicating the embedded node has no next waiter in the parent queue
//   - The lock is fully initialized and ready for concurrent use by hmcslock_acquire and hmcslock_release
//
// Concurrency-contract:
//   Thread-safety: none
//   Memory-ordering: all stores use memory_order_relaxed; no cross-thread ordering is established
//     between these stores and any subsequent load in another thread, which is acceptable because
//     the lock must not be used concurrently until initialization has completed and a
//     synchronizing operation (such as a thread-creation fence or mutex handoff) has been performed
//   Atomicity: each individual field store is atomic (no torn writes), but there is no atomicity
//     guarantee across multiple fields — callers must ensure no concurrent readers during initialization
//   Shared-state: lock->tail, lock->qnode.status, lock->qnode.next (initializing thread writes
//     exclusively; no concurrent readers are permitted)
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

void hmcslock_init(hmcs_lock_t *lock, hmcs_lock_t *parent, uint64_t threshold)
{
    assert(lock);
    atomic_store_explicit(&lock->tail, 0, memory_order_relaxed);
    lock->parent    = parent;
    lock->threshold = (threshold > 0) ? threshold : HMCS_THRESHOLD;
    atomic_store_explicit(&lock->qnode.status, HMCS_WAIT, memory_order_relaxed);
    atomic_store_explicit(&lock->qnode.next,   0,         memory_order_relaxed);
}
