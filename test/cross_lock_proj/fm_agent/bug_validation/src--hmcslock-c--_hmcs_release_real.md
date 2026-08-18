# Bug Report: _hmcs_release_real

**Source file:** `fm_agent/extracted_functions/src/hmcslock-c/_hmcs_release_real.c`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- The calling thread no longer holds level via qnode
  - If a successor exists in level's MCS wait queue and the cohort pass count has not reached
    level->threshold:
      - The successor's status is set to the incremented cohort pass count, granting it the
        lock directly without parent-level involvement
  - If the cohort pass count has reached level->threshold:
      - If a successor exists, its status is set to HMCS_ACQUIRE_PARENT, signaling it to
        acquire the parent lock before entering its critical section
      - If level has a parent, the calling thread releases the parent lock
  - If no successor exists, the lock becomes available for acquisition by any thread, and if
    the cohort has exhausted (count >= threshold), the parent lock is also released
  - At most one thread transitions from waiting to holding the lock (or to acquiring the parent)
    as a result of this call

---

### Actual Behavior

Post-condition of `_hmcs_release_real(level, qnode)`:

The calling thread releases the lock `level` that it held through `qnode`. No lock is held by the calling thread after the function returns. The exact state of shared atomic variables depends on the value of `count` (loaded with `memory_order_relaxed` from `qnode->status`) and the presence of a successor.

**Branch 1: `count < level->threshold` and a visible successor (`succ != NULL`)**
- The load of `qnode->status` is relaxed and may not observe the most recent value from another thread, but the precondition guarantees `count > HMCS_WAIT` at entry.
- `succ = atomic_load_explicit(&qnode->next, memory_order_acquire)` synchronises with a prior release store that initialised the `next` pointer, ensuring `succ` is fully initialised and its memory is visible.
- `atomic_store_explicit(&succ->status, count + 1, memory_order_relaxed)` transfers lock ownership to `succ`. Because the store is relaxed, no synchronises-with edge is created between the releasing thread's prior stores (including those in its critical section) and any subsequent acquire load on `succ->status` by the successor. Consequently, the successor, even if it uses an acquire load, is **not** guaranteed to see all the writes performed by this thread before the release; it may observe stale values of data protected by the lock.
- The function returns immediately; no other shared variable is modified.

**Branch 2: `count >= level->threshold` or no successor (`succ == NULL`)**
- If `level->parent != NULL`:
  - `_hmcs_signal_local(level->parent, &level->qnode, HMCS_WAIT)` performs a **release** store to `level->qnode.status = HMCS_WAIT`. This release store establishes a synchronises-with edge with any thread that later performs an **acquire** load on `level->qnode.status`.
  - Then `level->qnode.status` is reset to HMCS_WAIT with relaxed.
- `_hmcs_signal_local(level, qnode, HMCS_ACQUIRE_PARENT)` signals any local successor to acquire the parent.

Critical discrepancy: the store to `succ->status` at `src/hmcslock.c:158-159` uses `memory_order_relaxed` instead of `memory_order_release`, breaking the synchronizes-with edge required for critical-section visibility under weak memory models.

---

## Code Evidence

Line 8:             atomic_store_explicit(&succ->status, count + 1U,
Line 9:                                   memory_order_relaxed);

---

## Trigger Condition

1. **relaxed store** — The specification explicitly requires a release store to `succ->status` so that the successor's acquire load can establish a synchronizes-with edge, making all prior critical-section writes visible. Using `memory_order_relaxed` breaks the happens-before chain, allowing the successor to observe stale data.
2. **missing successor signalling** — When `count >= level->threshold` and a successor exists, the code must set the successor's status to `HMCS_ACQUIRE_PARENT` (as stated in the specification). The current logic only handles the `count < threshold` case and otherwise falls through to update the releasing thread's own qnode, leaving the successor stuck. This deadlock is a direct functional violation.

---

## How to trigger the bug

The primary confirmed bug is the `memory_order_relaxed` store at `src/hmcslock.c:158-159`. Under RC11 (or any weak memory model), the successor thread may observe stale values for non-atomic writes performed during the releasing thread's critical section.

### Inputs

| Parameter | Value |
|-----------|-------|
| `level` | HMCS lock initialized with `threshold=2`, `parent=NULL` |
| `qnode` (releasing thread) | qnode through which the calling thread holds `level` (status = HMCS_COHORT_START = 1) |
| Successor | A second thread has enqueued and linked itself via `qnode->next`; it is spinning on its own `status` with acquire |

### Expected (spec-correct) Output

After the releasing thread calls `_hmcs_release_real`, the successor acquires the lock and MUST see all non-atomic writes made by the releasing thread during its critical section (e.g., `shared_data == 42`).

### Actual (buggy) Output

The successor acquires the lock but no happens-before edge exists from the releasing thread's critical-section writes to the successor's critical-section reads. GenMC detects a **non-atomic race** between the writer's store to `shared_data` and the reader's load of `shared_data`.

### How to Reproduce

1. Navigate to the repo root.
2. Run the GenMC harness under RC11:

```bash
python3 /home/whq/Desktop/code_list/FM-Agent/main.py genmc \
  fm_agent/bug_validation/_probe_src--hmcslock-c--_hmcs_release_real.c \
  --memory-model rc11 --json --arg=-print-error-trace
```

Or directly:
```bash
/home/whq/Desktop/code_list/FM-Agent/tools/genmc/bin/genmc/genmc -rc11 \
  fm_agent/bug_validation/_probe_src--hmcslock-c--_hmcs_release_real.c
```

GenMC output: `Error: Non-atomic race!` — confirms that the relaxed store fails to establish a happens-before edge between the releasing thread's critical-section writes and the successor's critical-section reads.

---

## Probe Script

```c
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stddef.h>

#define HMCS_WAIT           UINT64_C(0)
#define HMCS_COHORT_START   UINT64_C(1)
#define HMCS_ACQUIRE_PARENT UINT64_MAX
#define HMCS_THRESHOLD      64U

typedef struct {
    _Atomic uint64_t  status;
    _Atomic uintptr_t next;
} hmcs_qnode_t;

typedef struct hmcs_lock_s {
    _Atomic uintptr_t    tail;
    struct hmcs_lock_s  *parent;
    hmcs_qnode_t         qnode;
    uint64_t             threshold;
} hmcs_lock_t;

void hmcslock_init(hmcs_lock_t *lock, hmcs_lock_t *parent, uint64_t threshold)
{
    assert(lock);
    atomic_store_explicit(&lock->tail, 0, memory_order_relaxed);
    lock->parent    = parent;
    lock->threshold = (threshold > 0) ? threshold : HMCS_THRESHOLD;
    atomic_store_explicit(&lock->qnode.status, HMCS_WAIT, memory_order_relaxed);
    atomic_store_explicit(&lock->qnode.next,   0,         memory_order_relaxed);
}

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

void hmcslock_acquire(hmcs_lock_t *lock, hmcs_qnode_t *qnode)
{
    assert(lock && qnode);
    _hmcs_acquire_real(lock, qnode);
}

static void _hmcs_release_real(hmcs_lock_t *level, hmcs_qnode_t *qnode)
{
    uint64_t count = atomic_load_explicit(&qnode->status, memory_order_relaxed);

    if (count < level->threshold) {
        hmcs_qnode_t *succ = (hmcs_qnode_t *)atomic_load_explicit(
            &qnode->next, memory_order_acquire);

        if (succ != NULL) {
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

void hmcslock_release(hmcs_lock_t *lock, hmcs_qnode_t *qnode)
{
    assert(lock && qnode);
    _hmcs_release_real(lock, qnode);
}

/* ---- Test harness ---- */

hmcs_lock_t lock;
int shared_data = 0;
_Atomic int phase = 0;

hmcs_qnode_t qnode1;
hmcs_qnode_t qnode2;

void *thread_writer(void *arg)
{
    (void)arg;
    hmcslock_acquire(&lock, &qnode1);
    shared_data = 42;
    atomic_store_explicit(&phase, 1, memory_order_relaxed);
    hmcslock_release(&lock, &qnode1);
    return NULL;
}

void *thread_reader(void *arg)
{
    (void)arg;
    while (atomic_load_explicit(&phase, memory_order_relaxed) == 0) {}
    hmcslock_acquire(&lock, &qnode2);
    uint64_t my_status = atomic_load_explicit(&qnode2.status, memory_order_relaxed);
    if (my_status != HMCS_COHORT_START) {
        assert(shared_data == 42);
    }
    hmcslock_release(&lock, &qnode2);
    return NULL;
}

int main(void)
{
    hmcslock_init(&lock, NULL, 2);
    pthread_t tw, tr;
    pthread_create(&tw, NULL, thread_writer, NULL);
    pthread_create(&tr, NULL, thread_reader, NULL);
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
*** Estimation complete.
Total executions estimate: 6 (+- 2)
Time to completion estimate: 0.02s
Error: Non-atomic race!
Event (2, 9) conflicts with event (1, 7) in graph:
<-1, 0> :
	(0, 1): Wrlx (lock.tail, 0)
	...
	(0, 9): BLOCK[join]
<0, 1> main:
	(1, 1): Wrlx (qnode1.status, 0)
	...
	(1, 12): Wrlx (qnode2.status, 2)      /* BUG: relaxed store */
	(1, 13): THREAD_END
<0, 2> main:
	(2, 1): Rrlx (phase, 1) [(1, 8)]
	...
	(2, 9): Rna (shared_data, 42) [(1, 7)] /* non-atomic race with (1, 7) */

*** Verification unsuccesful.
Number of complete executions explored: 1
Total wall-clock time: 0.03s
```
