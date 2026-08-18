// [SPEC]
// Unit: src/unbounded_queue.h
//
// sp_cmpxchg(stamped_ptr_t *a, void *exp_ptr, uint8_t exp_stamp, void *new_ptr, uint8_t new_stamp) -> bool
//
// Pre-condition:
//   - a is non-NULL and points to a valid _Atomic uintptr_t
//   - exp_ptr is non-NULL, 16-byte aligned, and encodes a valid node address
//   - new_ptr is either NULL or 16-byte aligned and encodes a valid node address
//   - exp_stamp and new_stamp are each in [0, 15]
//
// Post-condition:
//   - Atomically reads the current value of *a. If that value equals sp_encode(exp_ptr, exp_stamp), then writes sp_encode(new_ptr, new_stamp) to *a and returns true. Otherwise, writes the pointer portion of the current *a value into *exp_ptr, the stamp portion into *exp_stamp, and returns false.
//   - The read-modify-write is a single indivisible operation: no intervening store to *a can be observed between the compare and the store.
//   - Both success and failure paths execute with memory_order_seq_cst ordering.
//   - On failure, the updated *exp_ptr and *exp_stamp reflect a consistent snapshot of *a taken atomically during the CAS attempt.
//   - The return value unambiguously indicates whether the exchange occurred.
//
// Concurrency-contract:
//   Thread-safety: lock-free
//   Memory-ordering: the CAS uses seq_cst for both success and failure, providing total ordering consistent with all other seq_cst operations on the same atomic object. A successful CAS synchronizes-with all subsequent seq_cst loads of *a. A failed CAS's load is seq_cst and participates in the total order even without performing a store.
//   Atomicity: the compare-and-exchange is indivisible — concurrent CAS or store operations on *a either happen-before or happen-after this CAS; no intermediate overwrite can occur between the compare and the exchange.
//   Shared-state: *a (all threads CAS-write; all threads may read)
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static inline bool sp_cmpxchg(stamped_ptr_t *a,
                               void *exp_ptr, uint8_t exp_stamp,
                               void *new_ptr, uint8_t new_stamp)
{
    uintptr_t exp = sp_encode(exp_ptr, exp_stamp);
    uintptr_t val = sp_encode(new_ptr, new_stamp);
    return atomic_compare_exchange_strong_explicit(
        a, &exp, val, memory_order_seq_cst, memory_order_seq_cst);
}
