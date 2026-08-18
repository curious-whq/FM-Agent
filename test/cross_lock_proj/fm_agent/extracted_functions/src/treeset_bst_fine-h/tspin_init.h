// [SPEC]
// Unit: src/treeset_bst_fine-h/tspin_init.h
//
// tspin_init(tspin_t *l) -> void
//
// Pre-condition:
//   - l is a non-null pointer to an uninitialized tspin_t.
//   - No other thread is concurrently accessing *l.
//
// Post-condition:
//   - l->state == 0 (FREE). The lock is ready for tspin_acquire / tspin_release operations.
//
// Concurrency-contract:
//   Thread-safety: none (caller guarantees exclusive access during initialization)
//   Memory-ordering: the relaxed atomic store to l->state provides no ordering guarantee
//     between threads, which is sufficient because initialization occurs before any
//     concurrent access; the initialized state is made visible to other threads through
//     subsequent acquire/release synchronization on the same lock
//   Atomicity: l->state is written atomically to the FREE value; no thread can observe a
//     partially written state
//   Shared-state: l->state (written once by the initializing thread; subsequently read and
//     written by threads performing tspin_acquire and tspin_release)
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static inline void tspin_init(tspin_t *l)
{
    atomic_store_explicit(&l->state, 0, memory_order_relaxed);
}
