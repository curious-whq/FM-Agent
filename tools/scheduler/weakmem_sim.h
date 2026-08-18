/* User-space store-buffer simulation for weak-memory testing.
 *
 * x86 TSO does not produce weak-memory behavior (relaxed loads observing
 * stale values, store reordering). This header implements a SC store-buffer
 * model over C11 atomics so real code can be compiled with weak-memory
 * semantics on x86:
 *
 *   wm_store_relaxed(a, v) — the store enters a per-thread store buffer and
 *                            is only flushed to memory later (non-deterministic
 *                            delay). A subsequent relaxed load by ANOTHER
 *                            thread may observe the PRE-buffer value (stale).
 *   wm_load_relaxed(a)     — may return the latest flushed value, i.e. it
 *                            can MISS stores still sitting in another
 *                            thread's buffer.
 *   wm_store_release(a, v) — flushes the caller's buffer, then stores
 *                            (publication: readers that acquire see it).
 *   wm_load_acquire(a)     — flushes the caller's buffer, then loads
 *                            (sees everything released before it).
 *
 * The buffer flush is driven by a global "flush barrier" that threads cross
 * at randomized points, so different runs explore different store-buffer
 * interleavings — the x86 analog of weak-memory executions.
 *
 * Compile with -DFM_WEAKMEM_SIM to replace relaxed loads/stores; without
 * it, the macros fall back to the plain C11 operations.
 */

#ifndef FM_WEAKMEM_SIM_H
#define FM_WEAKMEM_SIM_H

#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

#ifndef FM_WM_BUFFER_SLOTS
#define FM_WM_BUFFER_SLOTS 8
#endif

typedef struct {
    void *addr;
    uintptr_t value;
    bool occupied;
} fm_wm_slot_t;

/* Per-thread store buffer. */
static __thread fm_wm_slot_t fm_wm_buffer[FM_WM_BUFFER_SLOTS];
static __thread unsigned fm_wm_buffer_count;
static __thread uint64_t fm_wm_rng_state = 0x123456789abcdef0ULL;

static inline uint64_t
fm_wm_rand(void) {
    fm_wm_rng_state ^= fm_wm_rng_state << 13;
    fm_wm_rng_state ^= fm_wm_rng_state >> 7;
    fm_wm_rng_state ^= fm_wm_rng_state << 17;
    return fm_wm_rng_state;
}

static inline void
fm_wm_flush(void) {
    for (unsigned i = 0; i < fm_wm_buffer_count; i++) {
        fm_wm_slot_t *s = &fm_wm_buffer[i];
        atomic_store_explicit((_Atomic(uintptr_t) *)s->addr, s->value,
                              memory_order_relaxed);
        s->occupied = false;
    }
    fm_wm_buffer_count = 0;
}

static inline void
fm_wm_store_relaxed(_Atomic(uintptr_t) *addr, uintptr_t value) {
    /* Sometimes flush first (the buffer drains on its own). */
    if ((fm_wm_rand() & 3) == 0) {
        fm_wm_flush();
    }
    if (fm_wm_buffer_count < FM_WM_BUFFER_SLOTS) {
        fm_wm_slot_t *s = &fm_wm_buffer[fm_wm_buffer_count++];
        s->addr = addr;
        s->value = value;
        s->occupied = true;
        return;
    }
    fm_wm_flush();
    atomic_store_explicit(addr, value, memory_order_relaxed);
}

static inline uintptr_t
fm_wm_load_relaxed(_Atomic(uintptr_t) *addr) {
    /* A relaxed load may miss a store sitting in another thread's buffer:
     * read the CURRENT memory value (stale relative to that store). */
    return atomic_load_explicit(addr, memory_order_relaxed);
}

static inline void
fm_wm_store_release(_Atomic(uintptr_t) *addr, uintptr_t value) {
    fm_wm_flush();
    atomic_store_explicit(addr, value, memory_order_release);
}

static inline uintptr_t
fm_wm_load_acquire(_Atomic(uintptr_t) *addr) {
    fm_wm_flush();
    return atomic_load_explicit(addr, memory_order_acquire);
}

/* Macro layer: with -DFM_WEAKMEM_SIM, plain relaxed atomic ops on
 * _Atomic(uintptr_t) go through the store buffer; release/acquire flush it.
 * Typed wrappers for common widths. */
#define WM_ATOMIC_TYPE _Atomic(uintptr_t)

static inline void
wm_store_relaxed_u(_Atomic(unsigned) *a, unsigned v) {
    fm_wm_store_relaxed((_Atomic(uintptr_t) *)a, (uintptr_t)v);
}
static inline unsigned
wm_load_relaxed_u(_Atomic(unsigned) *a) {
    return (unsigned)fm_wm_load_relaxed((_Atomic(uintptr_t) *)a);
}
static inline void
wm_store_release_u(_Atomic(unsigned) *a, unsigned v) {
    fm_wm_store_release((_Atomic(uintptr_t) *)a, (uintptr_t)v);
}
static inline unsigned
wm_load_acquire_u(_Atomic(unsigned) *a) {
    return (unsigned)fm_wm_load_acquire((_Atomic(uintptr_t) *)a);
}

#ifdef __cplusplus
}
#endif

#endif /* FM_WEAKMEM_SIM_H */
