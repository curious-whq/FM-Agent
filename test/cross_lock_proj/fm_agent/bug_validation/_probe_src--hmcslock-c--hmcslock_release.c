#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>

/* ── status sentinels ─────────────────────────────────────────────── */
#define HMCS_WAIT           UINT64_C(0)
#define HMCS_COHORT_START   UINT64_C(1)
#define HMCS_ACQUIRE_PARENT UINT64_MAX

/* ── per-thread queue node ────────────────────────────────────────── */
typedef struct {
    _Atomic uint64_t  status;
    _Atomic uintptr_t next;
} hmcs_qnode_t;

/* ── lock ─────────────────────────────────────────────────────────── */
typedef struct hmcs_lock_s {
    _Atomic uintptr_t    tail;
    struct hmcs_lock_s  *parent;
    hmcs_qnode_t         qnode;
    uint64_t             threshold;
} hmcs_lock_t;

/* ── internal helpers ─────────────────────────────────────────────── */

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
            return;
        }
        do {
            succ = (hmcs_qnode_t *)atomic_load_explicit(
                &qnode->next, memory_order_relaxed);
        } while (succ == NULL);
    }

    atomic_store_explicit(&succ->status, val, memory_order_release);
}

static hmcs_qnode_t *_hmcs_enqueue(hmcs_lock_t *level, hmcs_qnode_t *qnode)
{
    atomic_store_explicit(&qnode->status, HMCS_WAIT, memory_order_relaxed);
    atomic_store_explicit(&qnode->next,   0,         memory_order_relaxed);

    uintptr_t prev = atomic_exchange_explicit(
        &level->tail, (uintptr_t)qnode, memory_order_seq_cst);
    return (hmcs_qnode_t *)prev;
}

/* ── acquire ──────────────────────────────────────────────────────── */

static void _hmcs_acquire_real(hmcs_lock_t *level, hmcs_qnode_t *qnode)
{
    hmcs_qnode_t *pred = _hmcs_enqueue(level, qnode);

    if (pred == NULL) {
        if (level->parent != NULL) {
            _hmcs_acquire_real(level->parent, &level->qnode);
        }
        atomic_store_explicit(&qnode->status, HMCS_COHORT_START,
                              memory_order_relaxed);
        return;
    }

    atomic_store_explicit(&pred->next, (uintptr_t)qnode, memory_order_release);

    uint64_t cur;
    do {
        cur = atomic_load_explicit(&qnode->status, memory_order_acquire);
    } while (cur == HMCS_WAIT);

    if (cur != HMCS_ACQUIRE_PARENT) {
        return;
    }

    if (level->parent != NULL) {
        _hmcs_acquire_real(level->parent, &level->qnode);
    }
    atomic_store_explicit(&qnode->status, HMCS_COHORT_START,
                          memory_order_relaxed);
}

/* ── release (contains the bug) ───────────────────────────────────── */

static void _hmcs_release_real(hmcs_lock_t *level, hmcs_qnode_t *qnode)
{
    uint64_t count = atomic_load_explicit(&qnode->status, memory_order_relaxed);

    if (count < level->threshold) {
        hmcs_qnode_t *succ = (hmcs_qnode_t *)atomic_load_explicit(
            &qnode->next, memory_order_acquire);

        if (succ != NULL) {
            /*
             * BUG: memory_order_relaxed instead of memory_order_release.
             * The successor spins with memory_order_acquire on its status,
             * so this store must use at least memory_order_release to
             * establish a synchronizes-with edge for CS visibility.
             */
            atomic_store_explicit(&succ->status, count + 1U,
                                  memory_order_relaxed);   /* BUG */
            return;
        }
    }

    if (level->parent != NULL) {
        _hmcs_signal_local(level->parent, &level->qnode, HMCS_WAIT);
        atomic_store_explicit(&level->qnode.status, HMCS_WAIT,
                              memory_order_relaxed);
    }
    _hmcs_signal_local(level, qnode, HMCS_ACQUIRE_PARENT);
}

/* ── public wrappers ──────────────────────────────────────────────── */

static void hmcslock_init(hmcs_lock_t *lock, hmcs_lock_t *parent, uint64_t threshold)
{
    assert(lock);
    atomic_store_explicit(&lock->tail, 0, memory_order_relaxed);
    lock->parent    = parent;
    lock->threshold = (threshold > 0) ? threshold : 64U;
    atomic_store_explicit(&lock->qnode.status, HMCS_WAIT, memory_order_relaxed);
    atomic_store_explicit(&lock->qnode.next,   0,         memory_order_relaxed);
}

static void hmcslock_acquire(hmcs_lock_t *lock, hmcs_qnode_t *qnode)
{
    assert(lock && qnode);
    _hmcs_acquire_real(lock, qnode);
}

static void hmcslock_release(hmcs_lock_t *lock, hmcs_qnode_t *qnode)
{
    assert(lock && qnode);
    _hmcs_release_real(lock, qnode);
}

/* ── GenMC harness ────────────────────────────────────────────────── */

hmcs_lock_t lock;
int shared_data = 0;

void *thread_writer(void *arg) {
    hmcs_qnode_t *qnode = (hmcs_qnode_t *)arg;
    hmcslock_acquire(&lock, qnode);
    shared_data = 42;
    hmcslock_release(&lock, qnode);
    return NULL;
}

void *thread_reader(void *arg) {
    hmcs_qnode_t *qnode = (hmcs_qnode_t *)arg;
    hmcslock_acquire(&lock, qnode);
    assert(shared_data == 42);
    hmcslock_release(&lock, qnode);
    return NULL;
}

int main(void) {
    hmcslock_init(&lock, NULL, 2);

    hmcs_qnode_t qn1, qn2;
    pthread_t tw, tr;
    pthread_create(&tw, NULL, thread_writer, &qn1);
    pthread_create(&tr, NULL, thread_reader, &qn2);
    pthread_join(tw, NULL);
    pthread_join(tr, NULL);
    return 0;
}
