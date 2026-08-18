/*
 * Unbounded lock-free MPMC queue with stamp-based ABA prevention.
 *
 * Based on the Michael-Scott queue. Node memory management is the
 * caller's responsibility: supply a pre-allocated node to enq(); the
 * reclaim callback passed to deq() receives ownership of the retired
 * sentinel node.
 *
 * Nodes MUST be at least UQUEUE_ALIGN-byte aligned so that the lower
 * UQUEUE_STAMP_BITS bits of the node address are always zero and can
 * carry the ABA stamp.
 */
#pragma once

#include <stdatomic.h>
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

/* ── stamp layout ─────────────────────────────────────────────────── */
/* 4-bit stamp → 16-byte alignment; compatible with standard malloc.  */
#define UQUEUE_STAMP_BITS  4U
#define UQUEUE_ALIGN       (1U << UQUEUE_STAMP_BITS)   /* 16 bytes   */
#define UQUEUE_STAMP_MASK  ((uintptr_t)(UQUEUE_ALIGN - 1U))
#define UQUEUE_ADDR_MASK   (~UQUEUE_STAMP_MASK)

/* ── stamped atomic pointer ───────────────────────────────────────── */
typedef _Atomic uintptr_t stamped_ptr_t;

static inline uintptr_t sp_encode(void *ptr, uint8_t stamp)
{
    return ((uintptr_t)ptr) | ((uintptr_t)(stamp & UQUEUE_STAMP_MASK));
}
static inline void *sp_addr(uintptr_t v)
{
    return (void *)(v & UQUEUE_ADDR_MASK);
}
static inline uint8_t sp_stamp(uintptr_t v)
{
    return (uint8_t)(v & UQUEUE_STAMP_MASK);
}

/* seq_cst load */
static inline void *sp_get(stamped_ptr_t *a, uint8_t *out_stamp)
{
    uintptr_t v = atomic_load_explicit(a, memory_order_seq_cst);
    if (out_stamp) *out_stamp = sp_stamp(v);
    return sp_addr(v);
}

/* relaxed load — used internally where ordering is intentionally omitted */
static inline void *sp_get_rlx(stamped_ptr_t *a, uint8_t *out_stamp)
{
    uintptr_t v = atomic_load_explicit(a, memory_order_relaxed);
    if (out_stamp) *out_stamp = sp_stamp(v);
    return sp_addr(v);
}

/* seq_cst CAS; returns true on success */
static inline bool sp_cmpxchg(stamped_ptr_t *a,
                               void *exp_ptr, uint8_t exp_stamp,
                               void *new_ptr, uint8_t new_stamp)
{
    uintptr_t exp = sp_encode(exp_ptr, exp_stamp);
    uintptr_t val = sp_encode(new_ptr, new_stamp);
    return atomic_compare_exchange_strong_explicit(
        a, &exp, val, memory_order_seq_cst, memory_order_seq_cst);
}

/* ── queue node ───────────────────────────────────────────────────── */
typedef struct uqueue_node_s {
    void         *data;
    stamped_ptr_t next;
} __attribute__((aligned(UQUEUE_ALIGN))) uqueue_node_t;

/* ── queue ────────────────────────────────────────────────────────── */
typedef struct {
    stamped_ptr_t  head;
    stamped_ptr_t  tail;
    uqueue_node_t  sentinel;   /* embedded; no external allocation needed for init */
} uqueue_t;

/* Called when deq retires the old sentinel; receives the node and arg. */
typedef void (*uqueue_reclaim_t)(uqueue_node_t *node, void *arg);

/* ── public API ───────────────────────────────────────────────────── */
void  uqueue_init(uqueue_t *q);
void  uqueue_enq(uqueue_t *q, uqueue_node_t *node, void *data);
void *uqueue_deq(uqueue_t *q, uqueue_reclaim_t reclaim, void *arg);
