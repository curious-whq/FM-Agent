// [SPEC]
// Unit: src/treeset_bst_fine.h
//
// tspin_acquire(tspin_t *l) -> void
//
// Pre-condition:
//   - l is a valid pointer to an initialized tspin_t whose state field is 0 (FREE) or 1 (HELD).
//   - The calling thread does not already hold l.
//
// Post-condition:
//   - The calling thread holds the lock: l->state == HELD and no other thread
//     concurrently observes l->state == HELD as a result of this acquisition.
//   - The atomic exchange that acquired the lock uses memory_order_acquire,
//     establishing a synchronizes-with edge with the most recent release of l.
//     All writes performed by the previous lock holder during its critical
//     section are visible to the calling thread.
//   - The function returns only after successfully acquiring the lock; it blocks
//     (spins) indefinitely while the lock is held by another thread.
//
// Concurrency-contract:
//   Thread-safety: lock-free (the exchange operation is non-blocking and at least
//     one contending thread makes progress on every retry cycle)
//   Memory-ordering: the atomic_exchange_explicit on l->state with
//     memory_order_acquire synchronizes-with the prior release-store on l->state.
//     The relaxed-load loop is an optimistic probe that provides no ordering
//     guarantee between threads; correctness of mutual exclusion and visibility
//     of the prior critical section depends solely on the acquire exchange.
//   Atomicity: at most one thread observes the exchange returning 0 (FREE);
//     all other contenders observe 1 and retry. The transition FREE→HELD is
//     atomic and exclusive.
//   Shared-state: l->state (written by tspin_acquire and tspin_release, read
//     by all threads spinning in tspin_acquire)
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static inline void tspin_acquire(tspin_t *l)
{
    for (;;) {
        /* Optimistic test to reduce cache-line bouncing. */
        while (atomic_load_explicit(&l->state, memory_order_relaxed) == 1)
            ;
        /* Attempt to take the lock; acquire to see CS writes of prior holder. */
        if (atomic_exchange_explicit(&l->state, 1, memory_order_acquire) == 0)
            return;
    }
}
