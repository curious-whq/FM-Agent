// [SPEC]
// Unit: src/unbounded_queue.h
//
// sp_get(stamped_ptr_t *a, uint8_t *out_stamp) -> void *
//
// Pre-condition:
//   - a is non-NULL and points to a valid _Atomic uintptr_t
//   - out_stamp is either NULL or points to a valid uint8_t
//
// Post-condition:
//   - Atomically loads the value of *a with memory_order_seq_cst ordering.
//   - Returns the pointer portion of the loaded stamped value: the aligned address with the lower UQUEUE_STAMP_BITS bits masked to zero.
//   - If out_stamp is non-NULL, writes the stamp portion (the lower UQUEUE_STAMP_BITS bits) of the loaded value into *out_stamp.
//   - The returned pointer is a valid node address if *a contained an encoded node pointer at the time of the load.
//   - The seq_cst load synchronizes-with all prior seq_cst stores or CAS writes to *a: any plain (non-atomic) stores that happened-before a seq_cst store to *a are visible to the caller after this load returns.
//   - The load returns a consistent snapshot: the pointer and stamp belong to the same atomic value of *a.
//
// Concurrency-contract:
//   Thread-safety: lock-free
//   Memory-ordering: the load uses memory_order_seq_cst, providing total ordering with respect to all other seq_cst operations on *a across threads. The load participates in the single total order S of all seq_cst operations and synchronizes-with any seq_cst store or CAS to *a that is ordered before it in S.
//   Atomicity: the load reads a coherent snapshot of *a — the returned pointer and stamp correspond to a single value that existed at some point in the modification order of *a. No tearing: all bits of the uintptr_t are read in a single atomic access.
//   Shared-state: *a (all threads may read and write)
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static inline void *sp_get(stamped_ptr_t *a, uint8_t *out_stamp)
{
    uintptr_t v = atomic_load_explicit(a, memory_order_seq_cst);
    if (out_stamp) *out_stamp = sp_stamp(v);
    return sp_addr(v);
}
