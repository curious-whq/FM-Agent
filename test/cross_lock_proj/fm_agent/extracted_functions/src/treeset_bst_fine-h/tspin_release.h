// [SPEC]
// Unit: src/treeset_bst_fine.h
//
// tspin_release(tspin_t *l) -> void
//
// Pre-condition:
//   - l is a valid pointer to an initialized tspin_t.
//   - The calling thread holds l (its prior tspin_acquire on l has returned
//     and it has not yet called tspin_release on l since that acquisition).
//
// Post-condition:
//   - l->state == FREE, releasing the lock so that a subsequent tspin_acquire
//     by any thread may succeed.
//   - The atomic store that sets l->state to FREE must use memory_order_release
//     so that all writes performed by the calling thread during its critical
//     section happen-before any subsequent acquire of the same lock by another
//     thread. A tspin_acquire on l that returns after this release sees all
//     modifications made under the lock.
//
// Concurrency-contract:
//   Thread-safety: lock-free (a single atomic store, always completes in
//     bounded steps regardless of other thread activity)
//   Memory-ordering: correct implementation requires memory_order_release on
//     the store to l->state, so that critical-section writes (e.g.,
//     parent->child[d] = new_node in bst_add) happen-before the next
//     tspin_acquire on l. The current implementation uses
//     memory_order_relaxed, which provides no ordering guarantee between
//     threads — a subsequent acquirer may observe stale values for writes
//     performed under this lock.
//   Atomicity: the store to l->state is atomic; no thread observes a
//     partially written state value.
//   Shared-state: l->state (written by tspin_release, read by all threads
//     spinning in tspin_acquire)
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static inline void tspin_release(tspin_t *l)
{
    /*
     * BUG: memory_order_relaxed instead of memory_order_release.
     *
     * Correctness of the hand-over-hand protocol requires that writes
     * made inside the critical section (e.g., node->child[d] = new_node)
     * are visible to the NEXT thread that acquires this lock. That
     * visibility is guaranteed only when the unlock store carries
     * release semantics, creating a synchronizes-with edge with the
     * subsequent acquire exchange in tspin_acquire.
     *
     * A relaxed store provides no such ordering: under RC11 or any
     * architecture weaker than x86-TSO (e.g., ARM, POWER), the write
     * to child[d] may remain invisible to the next lock holder, causing
     * it to traverse a stale (possibly NULL) child pointer and miss
     * nodes that have already been inserted.
     */
    atomic_store_explicit(&l->state, 0, memory_order_relaxed);
}
