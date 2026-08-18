/*
 * HMCS (Hierarchical MCS) lock.
 *
 * A NUMA-aware hierarchical queued lock. Threads at the same NUMA level
 * form cohorts: within a cohort the lock passes locally (no cross-socket
 * traffic) until the cohort threshold is exhausted, after which the lock
 * is handed off to the next NUMA node that is waiting at the parent level.
 *
 * Usage:
 *
 *   // One root lock and one leaf lock per NUMA socket:
 *   hmcs_lock_t root, leaf;
 *   hmcslock_init(&root, NULL, HMCS_THRESHOLD);   // root: no parent
 *   hmcslock_init(&leaf, &root, HMCS_THRESHOLD);  // leaf: parent = root
 *
 *   // Per-thread qnode (must not be shared between threads):
 *   hmcs_qnode_t qn;
 *   hmcslock_acquire(&leaf, &qn);
 *   // ... critical section ...
 *   hmcslock_release(&leaf, &qn);
 */
#pragma once

#include <stdatomic.h>
#include <stdint.h>

/* ── status sentinels ─────────────────────────────────────────────── */
#define HMCS_WAIT           UINT64_C(0)
#define HMCS_COHORT_START   UINT64_C(1)
#define HMCS_ACQUIRE_PARENT UINT64_MAX
#define HMCS_THRESHOLD      64U        /* default cohort threshold      */

/* ── per-thread queue node ────────────────────────────────────────── */
typedef struct {
    _Atomic uint64_t  status;
    _Atomic uintptr_t next;
} hmcs_qnode_t;

/* ── lock ─────────────────────────────────────────────────────────── */
typedef struct hmcs_lock_s {
    _Atomic uintptr_t    tail;      /* MCS tail pointer                 */
    struct hmcs_lock_s  *parent;    /* NULL for root lock               */
    hmcs_qnode_t         qnode;    /* this lock's node in parent queue */
    uint64_t             threshold; /* max cohort passes before release */
} hmcs_lock_t;

/* ── public API ───────────────────────────────────────────────────── */
void hmcslock_init(hmcs_lock_t *lock, hmcs_lock_t *parent, uint64_t threshold);
void hmcslock_acquire(hmcs_lock_t *lock, hmcs_qnode_t *qnode);
void hmcslock_release(hmcs_lock_t *lock, hmcs_qnode_t *qnode);
