#include "hmcslock.h"

#include <assert.h>
#include <stddef.h>

/* ── init ─────────────────────────────────────────────────────────── */

void hmcslock_init(hmcs_lock_t *lock, hmcs_lock_t *parent, uint64_t threshold)
{
    assert(lock);
    atomic_store_explicit(&lock->tail, 0, memory_order_relaxed);
    lock->parent    = parent;
    lock->threshold = (threshold > 0) ? threshold : HMCS_THRESHOLD;
    atomic_store_explicit(&lock->qnode.status, HMCS_WAIT, memory_order_relaxed);
    atomic_store_explicit(&lock->qnode.next,   0,         memory_order_relaxed);
}

/* ── internal helpers ─────────────────────────────────────────────── */

/*
 * _hmcs_signal_local — hand the lock at 'level' to 'qnode's immediate
 * local successor, spinning until the successor has linked itself.
 * If there is no successor, the tail CAS clears the queue; on failure
 * (a new waiter is arriving) we spin on qnode->next until it appears.
 *
 * 'val' is the status value written to the successor's qnode. It MUST
 * carry release semantics so that the successor's acquire-wait on its
 * status field establishes a happens-before edge covering all writes
 * made by the current CS holder.
 */
static void _hmcs_signal_local(hmcs_lock_t *level,
                                hmcs_qnode_t *qnode,
                                uint64_t val)
{
    hmcs_qnode_t *succ = (hmcs_qnode_t *)atomic_load_explicit(
        &qnode->next, memory_order_acquire);

    if (succ == NULL) {
        uintptr_t q = (uintptr_t)qnode;
        if (atomic_compare_exchange_strong_explicit(
                &level->tail, &q, 0,
                memory_order_seq_cst, memory_order_seq_cst)) {
            return;   /* no successor; queue emptied */
        }
        /* A new waiter is enqueuing; wait for next pointer. */
        do {
            succ = (hmcs_qnode_t *)atomic_load_explicit(
                &qnode->next, memory_order_relaxed);
        } while (succ == NULL);
    }

    atomic_store_explicit(&succ->status, val, memory_order_release);
}

/*
 * _hmcs_enqueue — MCS enqueue at 'level'. Returns a pointer to the
 * predecessor's qnode, or NULL if the queue was empty (lock was free).
 */
static hmcs_qnode_t *_hmcs_enqueue(hmcs_lock_t *level, hmcs_qnode_t *qnode)
{
    atomic_store_explicit(&qnode->status, HMCS_WAIT, memory_order_relaxed);
    atomic_store_explicit(&qnode->next,   0,         memory_order_relaxed);

    uintptr_t prev = atomic_exchange_explicit(
        &level->tail, (uintptr_t)qnode, memory_order_seq_cst);
    return (hmcs_qnode_t *)prev;
}

/* ── acquire ──────────────────────────────────────────────────────── */

/*
 * _hmcs_acquire_real — recursive acquisition.
 *
 * Enqueues 'qnode' in 'level's MCS queue and waits for the lock to be
 * granted. If the granting status is HMCS_ACQUIRE_PARENT, this node
 * must itself acquire the next level before returning.
 */
static void _hmcs_acquire_real(hmcs_lock_t *level, hmcs_qnode_t *qnode)
{
    hmcs_qnode_t *pred = _hmcs_enqueue(level, qnode);

    if (pred == NULL) {
        /* First in queue: own the lock; start a fresh cohort. */
        if (level->parent != NULL) {
            /* Acquire the parent level on behalf of this cohort. */
            _hmcs_acquire_real(level->parent, &level->qnode);
        }
        atomic_store_explicit(&qnode->status, HMCS_COHORT_START,
                              memory_order_relaxed);
        return;
    }

    /* Announce ourselves to the predecessor. */
    atomic_store_explicit(&pred->next, (uintptr_t)qnode, memory_order_release);

    /* Spin until the predecessor (or parent acquire path) grants us. */
    uint64_t cur;
    do {
        cur = atomic_load_explicit(&qnode->status, memory_order_acquire);
    } while (cur == HMCS_WAIT);

    if (cur != HMCS_ACQUIRE_PARENT) {
        /* Cohort grant: we enter the CS directly. */
        return;
    }

    /* Cohort has ended; we must acquire the parent ourselves. */
    if (level->parent != NULL) {
        _hmcs_acquire_real(level->parent, &level->qnode);
    }
    atomic_store_explicit(&qnode->status, HMCS_COHORT_START,
                          memory_order_relaxed);
}

void hmcslock_acquire(hmcs_lock_t *lock, hmcs_qnode_t *qnode)
{
    assert(lock && qnode);
    _hmcs_acquire_real(lock, qnode);
}

/* ── release ──────────────────────────────────────────────────────── */

/*
 * _hmcs_release_real — recursive release.
 *
 * Decides whether to pass the lock within the cohort (if count is below
 * threshold and there is a local successor) or to release the parent
 * and let the next NUMA node acquire.
 */
static void _hmcs_release_real(hmcs_lock_t *level, hmcs_qnode_t *qnode)
{
    uint64_t count = atomic_load_explicit(&qnode->status, memory_order_relaxed);

    if (count < level->threshold) {
        hmcs_qnode_t *succ = (hmcs_qnode_t *)atomic_load_explicit(
            &qnode->next, memory_order_acquire);

        if (succ != NULL) {
            /*
             * BUG: memory_order_relaxed instead of memory_order_release.
             *
             * This write is the ONLY synchronization point between the
             * current CS holder and its cohort successor. The successor
             * spins on its status field with an acquire-load
             * (memory_order_acquire inside _hmcs_acquire_real). A
             * synchronizes-with edge between this store and that load
             * requires that this store uses at least memory_order_release.
             *
             * With memory_order_relaxed, no synchronizes-with is formed:
             * even though the successor will eventually observe count+1
             * (due to cache-coherence), there is no HB edge from the
             * current thread's CS to the successor's CS entry. Under RC11
             * or IMM, non-atomic writes to shared variables made during the
             * current thread's CS may therefore appear to the successor as
             * if they never happened, producing incorrect reads of the
             * protected data structure.
             */
            atomic_store_explicit(&succ->status, count + 1U,
                                  memory_order_relaxed);   /* BUG */
            return;
        }
    }

    /*
     * Threshold exceeded or no local successor: release the parent level
     * and ask the next local waiter (if any) to acquire it themselves.
     */
    if (level->parent != NULL) {
        _hmcs_signal_local(level->parent, &level->qnode, HMCS_WAIT);
        atomic_store_explicit(&level->qnode.status, HMCS_WAIT,
                              memory_order_relaxed);
    }
    _hmcs_signal_local(level, qnode, HMCS_ACQUIRE_PARENT);
}

void hmcslock_release(hmcs_lock_t *lock, hmcs_qnode_t *qnode)
{
    assert(lock && qnode);
    _hmcs_release_real(lock, qnode);
}
