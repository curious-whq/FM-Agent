/*
 * Fine-grained locked BST set.
 *
 * Uses per-node TTAS (test-and-test-and-set) spinlocks with
 * hand-over-hand (lock-coupling) locking for safe concurrent
 * insert, remove, and membership queries.
 *
 * Keys are signed integers; INT_MIN is reserved for the internal
 * head sentinel and must not be inserted by callers.
 */
#pragma once

#include <limits.h>
#include <stdbool.h>
#include <stdatomic.h>

/* ── TTAS spinlock ────────────────────────────────────────────────── */
typedef struct {
    _Atomic int state;   /* 0 = free, 1 = held */
} tspin_t;

static inline void tspin_init(tspin_t *l)
{
    atomic_store_explicit(&l->state, 0, memory_order_relaxed);
}

static inline void tspin_acquire(tspin_t *l)
{
    for (;;) {
        /* Optimistic test to reduce cache-line bouncing. */
        while (atomic_load_explicit(&l->state, memory_order_relaxed) == 1)
            ;
        /* Attempt to take the lock; acquire to see CS writes of prior holder. */
        if (atomic_exchange_explicit(&l->state, 1, memory_order_acquire) == 0)
            return;
    }
}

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

/* ── BST node ─────────────────────────────────────────────────────── */
typedef struct bst_node_s {
    int              key;
    struct bst_node_s *child[2];   /* [0]=left (<key), [1]=right (>=key) */
    tspin_t          lock;
} bst_node_t;

/* ── BST set ──────────────────────────────────────────────────────── */
typedef struct {
    bst_node_t head;   /* sentinel: key=INT_MIN; real root lives in head.child[1] */
} bst_t;

/* ── public API ───────────────────────────────────────────────────── */
void bst_init(bst_t *t);
void bst_destroy(bst_t *t);
bool bst_add(bst_t *t, int key);
bool bst_remove(bst_t *t, int key);
bool bst_contains(bst_t *t, int key);
