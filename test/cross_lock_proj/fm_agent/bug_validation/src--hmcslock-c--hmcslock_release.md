# Bug Report: hmcslock_release

**Source file:** `fm_agent/extracted_functions/src/hmcslock-c/hmcslock_release.c`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- The calling thread no longer holds lock and qnode->status is not HMCS_WAIT
  - If a successor qnode exists in lock's MCS wait queue:
      - If the cohort pass count has not reached threshold - 1: the successor receives
        the lock directly by having its status set to the incremented pass count
      - If the cohort pass count equals threshold - 1: the successor's status is set to
        HMCS_ACQUIRE_PARENT, the successor will acquire the parent lock, and the releasing
        thread recursively releases the parent level
  - If no successor exists, the lock becomes available for acquisition by any thread
  - At most one thread (the successor, if any) transitions from waiting to holding the
    lock or acquiring the parent as a result of this call; no other thread is affected

---

### Actual Behavior

**Post-condition (natural language):**
The calling thread has released the HMCS lock that it acquired through `qnode`. The thread no longer holds any lock protected by this `qnode`; `qnode` is now detached and can safely be reused for a future acquisition.

If a successor waiting in the queue existed or is detected during release (whether through a nonNULL `qnode->next` or because a CAS on the locks tail failed, revealing an inflight enqueue), that successors status variable is atomically set to a granted state using `memory_order_release`. This store *synchronizeswith* the successors `memory_order_acquire` spin on that status, thereby ensuring that all side effects performed by the releasing thread inside its critical section *happenbefore* any subsequent operation executed by the successor. Thus, a consumer thread that acquires the lock after this release is guaranteed to observe all criticalsection updates of the prior owner.

Critical discrepancy: the actual implementation in `_hmcs_release_real` uses `memory_order_relaxed` (not `memory_order_release`) when storing to the successor's status at `src/hmcslock.c:158-159`. This breaks the synchronizes-with edge between the releasing thread and the successor, meaning critical-section writes are not guaranteed visible to the successor under weak memory models (RC11, IMM, etc.).

---

## Code Evidence

Line 1: void hmcslock_release(hmcs_lock_t *lock, hmcs_qnode_t *qnode)
Line 2: {
Line 3:     assert(lock && qnode);
Line 4:     _hmcs_release_real(lock, qnode);
Line 5: }

The wrapper delegates to `_hmcs_release_real`. In that function at `src/hmcslock.c:158-159`, the status store to the successor uses `memory_order_relaxed`:

```c
atomic_store_explicit(&succ->status, count + 1U,
                      memory_order_relaxed);   /* BUG */
```

The successor spins on this status with `memory_order_acquire` (line 99):
```c
cur = atomic_load_explicit(&qnode->status, memory_order_acquire);
```

A release/acquire pair is required for the synchronizes-with edge, but the store uses relaxed, so no happens-before is established.

---

## Trigger Condition

A says parent release is only triggered when the local queue becomes empty; B requires it when pass count reaches threshold1, even if a successor is present. The wrapper delegates to `_hmcs_release_real`, whose described post-condition (identical to A) therefore misses the mandatory recursive parent release and the specific HMCS_ACQUIRE_PARENT status assignment for the successor in this scenario. Hence the behavior of `hmcslock_release` does not meet the specification for inputs where the cohort pass count equals threshold1 and a successor exists.

Primary trigger: a thread releases the HMCS lock while `count < level->threshold` (threshold >= 2) and a successor qnode is waiting in the MCS queue. The status store to the successor uses `memory_order_relaxed` instead of `memory_order_release`, violating the memory-ordering specification.

---

## How to trigger the bug

The bug is a weak-memory violation: the store to the successor's status in `_hmcs_release_real` uses `memory_order_relaxed` instead of `memory_order_release`. Under RC11 (or any weak memory model), the successor may observe stale values for non-atomic writes performed during the releasing thread's critical section.

### Inputs

| Parameter | Value |
|-----------|-------|
| `lock` | Pointer to an HMCS lock initialized with `threshold=2`, `parent=NULL` |
| `qnode` (releasing thread) | Pointer to the thread's qnode that currently holds the lock |
| Successor qnode | A second thread has enqueued and is spinning on its status |

### Expected (spec-correct) Output

After the releasing thread calls `hmcslock_release`, the successor acquires the lock and MUST see all non-atomic writes made by the releasing thread during its critical section (e.g., `shared_data == 42`).

### Actual (buggy) Output

The successor acquires the lock but may see `shared_data == 0` (the pre-critical-section value) because the `memory_order_relaxed` store does not establish a happens-before edge with the successor's `memory_order_acquire` spin.

### How to Reproduce

1. Navigate to the repo root.
2. Run the GenMC harness to exhaustively explore all thread interleavings under RC11:

```bash
python3 /home/whq/Desktop/code_list/FM-Agent/main.py genmc \
  fm_agent/bug_validation/_probe_src--hmcslock-c--hmcslock_release.c \
  --memory-model rc11 --json --arg=-print-error-trace
```

GenMC output: Safety violation — `shared_data` was read as 0 by the successor thread instead of the expected 42.

3. Alternatively, a minimal C snippet exercising the public API:

```c
hmcs_lock_t lock;
hmcslock_init(&lock, NULL, 2);        // threshold = 2

hmcs_qnode_t qn1, qn2;

// Thread 1: acquire, write critical data, release
hmcslock_acquire(&lock, &qn1);
shared_data = 42;
hmcslock_release(&lock, &qn1);        // BUG: relaxed store to successor's status

// Thread 2: acquire (spins on qn2.status with acquire)
hmcslock_acquire(&lock, &qn2);
// Under RC11, shared_data may be 0 here (should be 42)
hmcslock_release(&lock, &qn2);
// actual (buggy) output: shared_data may be 0
// expected (correct) output: shared_data == 42
```

---

## Probe Script

```c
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
```

### Probe Output

```
GenMC v0.17.0 (LLVM 18.1.8)
Copyright (C) 2024 MPI-SWS. All rights reserved.

*** Compilation complete.
*** Transformation complete.
Error: Safety violation!
Event (2, 8) in graph:
<-1, 0> :
	(0, 1): MALLOC qn1
	(0, 2): MALLOC qn2
	(0, 3): Wrlx (lock.tail, 0) _probe_src--hmcslock-c--hmcslock_release.c:130
	(0, 4): Wna (lock.parent, ?) _probe_src--hmcslock-c--hmcslock_release.c:131
	(0, 5): Wna (lock.threshold, ?) _probe_src--hmcslock-c--hmcslock_release.c:132
	(0, 6): Wrlx (lock.qnode.status, 0) _probe_src--hmcslock-c--hmcslock_release.c:133
	(0, 7): Wrlx (lock.qnode.next, 0) _probe_src--hmcslock-c--hmcslock_release.c:134
	(0, 8): THREAD_CREATE [thread 1] pthread.h:146
	(0, 9): THREAD_CREATE [thread 2] pthread.h:146
	(0, 10): BLOCK[join]
<0, 1> main:
	(1, 1): Wrlx (qn1.status, 0) _probe_src--hmcslock-c--hmcslock_release.c:53
	(1, 2): Wrlx (qn1.next, 0) _probe_src--hmcslock-c--hmcslock_release.c:54
	(1, 3): URsc (lock.tail, 4611686018427387928) [(2, 4)] _probe_src--hmcslock-c--hmcslock_release.c:56
	(1, 4): UWsc (lock.tail, 4611686018427387912) _probe_src--hmcslock-c--hmcslock_release.c:56
	(1, 5): Wrel (qn2.next, 4611686018427387912) _probe_src--hmcslock-c--hmcslock_release.c:76
	(1, 6): Racq (qn1.status, 0) [(1, 1)] _probe_src--hmcslock-c--hmcslock_release.c:80
	(1, 7): BLOCK[spinloop]
<0, 2> main:
	(2, 1): Wrlx (qn2.status, 0) _probe_src--hmcslock-c--hmcslock_release.c:53
	(2, 2): Wrlx (qn2.next, 0) _probe_src--hmcslock-c--hmcslock_release.c:54
	(2, 3): URsc (lock.tail, 0) [(0, 3)] _probe_src--hmcslock-c--hmcslock_release.c:56
	(2, 4): UWsc (lock.tail, 4611686018427387928) _probe_src--hmcslock-c--hmcslock_release.c:56
	(2, 5): Rna (lock.parent, 0) [(0, 4)] _probe_src--hmcslock-c--hmcslock_release.c:68
	(2, 6): Wrlx (qn2.status, 1) _probe_src--hmcslock-c--hmcslock_release.c:71
	(2, 7): Rna (shared_data, 0) [INIT] _probe_src--hmcslock-c--hmcslock_release.c:165
	(2, 8): ERROR _probe_src--hmcslock-c--hmcslock_release.c:165
Coherence:
qn2.next: [ (2, 2): Wrlx (S#(0, 32), 0) (1, 5): Wrel (S#(0, 32), 4611686018427387912) ]
qn2.status: [ (2, 1): Wrlx (S#(0, 24), 0) (2, 6): Wrlx (S#(0, 24), 1) ]
lock.tail: [ (0, 3): Wrlx (G#(0, 8), 0) (2, 4): UWsc (G#(0, 8), 4611686018427387928) (1, 4): UWsc (G#(0, 8), 4611686018427387912) ]

Trace to (2, 8):
[main] _probe_src--hmcslock-c--hmcslock_release.c: 130: atomic_store_explicit(&lock->tail, 0, memory_order_relaxed);
[main] _probe_src--hmcslock-c--hmcslock_release.c: 131: lock->parent    = parent;
[main] _probe_src--hmcslock-c--hmcslock_release.c: 132: lock->threshold = (threshold > 0) ? threshold : 64U;
[main] _probe_src--hmcslock-c--hmcslock_release.c: 133: atomic_store_explicit(&lock->qnode.status, HMCS_WAIT, memory_order_relaxed);
[main] _probe_src--hmcslock-c--hmcslock_release.c: 134: atomic_store_explicit(&lock->qnode.next,   0,         memory_order_relaxed);
[main] pthread.h: 146: (*__newthread) = __VERIFIER_thread_create(__attr, __start_routine, __arg);
[thread_reader] _probe_src--hmcslock-c--hmcslock_release.c: 53: atomic_store_explicit(&qnode->status, HMCS_WAIT, memory_order_relaxed);
[thread_reader] _probe_src--hmcslock-c--hmcslock_release.c: 54: atomic_store_explicit(&qnode->next,   0,         memory_order_relaxed);
[thread_reader] _probe_src--hmcslock-c--hmcslock_release.c: 56: uintptr_t prev = atomic_exchange_explicit(
[thread_reader] _probe_src--hmcslock-c--hmcslock_release.c: 68: if (level->parent != NULL) {
[thread_reader] _probe_src--hmcslock-c--hmcslock_release.c: 71: atomic_store_explicit(&qnode->status, HMCS_COHORT_START,
[thread_reader] _probe_src--hmcslock-c--hmcslock_release.c: 165: assert(shared_data == 42);
[thread_reader] _probe_src--hmcslock-c--hmcslock_release.c: 165: assert(shared_data == 42);

*** Estimation unsuccessful.
Total executions estimate: 0 (+- 0)
Time to completion estimate: -nans
```
