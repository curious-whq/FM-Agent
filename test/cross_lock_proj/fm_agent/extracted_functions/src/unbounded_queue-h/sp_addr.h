// [SPEC]
// Unit: src/unbounded_queue.h
//
// sp_addr(uintptr_t v) -> void *
//
// Pre-condition:
//   - v is a uintptr_t encoding a stamped pointer: the upper bits encode a node address whose lower UQUEUE_STAMP_BITS bits are zero, and the lower UQUEUE_STAMP_BITS bits encode an ABA-prevention stamp
//
// Post-condition:
//   - Returns a void pointer equal to the aligned address portion of v: the result is (void *)(v & UQUEUE_ADDR_MASK)
//   - The returned pointer is 16-byte aligned if the address portion of v encoded a 16-byte-aligned address
//   - The computation is side-effect-free and does not access memory
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static inline void *sp_addr(uintptr_t v)
{
    return (void *)(v & UQUEUE_ADDR_MASK);
}
