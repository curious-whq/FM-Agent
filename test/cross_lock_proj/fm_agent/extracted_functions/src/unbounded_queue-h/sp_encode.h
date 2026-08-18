// [SPEC]
// Unit: src/unbounded_queue.h
//
// sp_encode(void *ptr, uint8_t stamp) -> uintptr_t
//
// Pre-condition:
//   - ptr points to a 16-byte-aligned address (the lower 4 bits of the raw address are 0x0)
//   - stamp is in the inclusive range [0, 15]
//
// Post-condition:
//   - Returns a uintptr_t encoding both ptr and stamp: the upper bits equal (uintptr_t)ptr, and the lower UQUEUE_STAMP_BITS (4) bits equal stamp
//   - The encoding is non-destructive: for any valid (ptr, stamp), applying sp_addr to the result recovers ptr, and applying sp_stamp to the result recovers stamp
//   - The result is suitable as a value for atomic operations on stamped_ptr_t: the pointer and stamp share no overlapping bits
//   - The computation is side-effect-free and does not access memory
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static inline uintptr_t sp_encode(void *ptr, uint8_t stamp)
{
    return ((uintptr_t)ptr) | ((uintptr_t)(stamp & UQUEUE_STAMP_MASK));
}
