// [SPEC]
// Unit: src/unbounded_queue.h
//
// sp_stamp(uintptr_t v) -> uint8_t
//
// Pre-condition:
//   - v is a valid uintptr_t value, typically one produced by sp_encode or loaded atomically from a stamped_ptr_t
//
// Post-condition:
//   - Returns the lower UQUEUE_STAMP_BITS bits of v, i.e., (v & UQUEUE_STAMP_MASK), as a uint8_t
//   - The returned value is in the range [0, 15] inclusive, because UQUEUE_STAMP_MASK is 0x0F (4 bits)
//   - For any pointer ptr that is 16-byte aligned: if v == sp_encode(ptr, stamp) for some stamp in [0, 15], then sp_stamp(v) == stamp
//   - The function is a pure bitmask operation: it performs no side effects, reads no shared or global state, and its result depends only on the value of v
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static inline uint8_t sp_stamp(uintptr_t v)
{
    return (uint8_t)(v & UQUEUE_STAMP_MASK);
}
