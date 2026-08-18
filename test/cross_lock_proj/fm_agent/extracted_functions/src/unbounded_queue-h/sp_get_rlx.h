// [SPEC]
// Unit: src/unbounded_queue.h
//
// sp_get_rlx(stamped_ptr_t *a, uint8_t *out_stamp) -> void *
//
// Pre-condition:
//   - a is non-NULL and points to a valid _Atomic uintptr_t (stamped_ptr_t)
//
// Post-condition:
//   - Returns a void pointer corresponding to the upper bits (address portion) of the _Atomic uintptr_t at *a, loaded atomically with memory_order_relaxed
//   - If out_stamp is non-NULL, writes the lower UQUEUE_STAMP_BITS bits of the loaded value into *out_stamp
//   - The returned pointer is 16-byte aligned if the stamped_ptr_t at *a was encoded from a properly aligned pointer
//   - The load is atomic with respect to other atomic operations on *a: the caller either sees a fully written stamped pointer value or a prior one, never a torn read
//   - The load provides no inter-thread ordering guarantees: a subsequent plain (non-atomic) read of memory written by another thread before that thread's release or seq_cst store to *a may observe stale values, because memory_order_relaxed does not establish a synchronizes-with or happens-before relationship
//
// Concurrency-contract:
//   Thread-safety: lock-free
//   Memory-ordering: no ordering guarantee between threads — the atomic_load_explicit with memory_order_relaxed reads the current value of *a atomically but does not participate in any release/acquire or seq_cst total order; the caller cannot rely on this load to make visible any non-atomic stores that were ordered before a release or seq_cst store to *a in another thread
//   Atomicity: the load of the uintptr_t value at *a is indivisible under concurrent writes to *a — the caller observes a complete stamped pointer encoding, not a partially updated value
//   Shared-state: reads the _Atomic uintptr_t at *a (any thread may write); writes *out_stamp (caller-local, not shared)
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static inline void *sp_get_rlx(stamped_ptr_t *a, uint8_t *out_stamp)
{
    uintptr_t v = atomic_load_explicit(a, memory_order_relaxed);
    if (out_stamp) *out_stamp = sp_stamp(v);
    return sp_addr(v);
}
