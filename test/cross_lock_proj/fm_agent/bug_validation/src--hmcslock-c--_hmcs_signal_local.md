# Bug Report: _hmcs_signal_local

**Source file:** `src/hmcslock.c`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- If qnode has a successor in the MCS queue (qnode->next is non-NULL when
    observed with acquire ordering), that successor's status is atomically written
    with val, causing it to stop spinning; all stores performed by the calling
    thread before this call are visible to any thread that subsequently observes
    the status write with acquire ordering
  - If qnode has no successor and the queue is empty (level->tail == qnode),
    level->tail is atomically transitioned from qnode to zero, and the function
    returns without signaling any thread
  - If qnode has no successor but a new waiter is in the process of enqueuing
    (level->tail has been updated to a different value but qnode->next is not yet
    set), the function blocks until qnode->next becomes non-NULL, then signals
    that successor as above
  - At most one thread transitions a given successor from waiting to signaled
    state as a result of this call

---

### Actual Behavior

**Natural language post-condition**

After `_hmcs_signal_local` returns, the calling thread has released ownership of the HMCS lock `level`. There are two exclusive outcomes:

1. **No successor exists at unlock time and the lock becomes free**
   If the initial load of `qnode->next` yielded `NULL` and the sequential-consistency compare-and-exchange (`CAS`) on `level->tail` succeeded (i.e., it changed the value from `qnode` to `0`), then:
   - `level->tail` equals `0` (the store was performed with `memory_order_seq_cst`).
   - `qnode->next` remains `NULL`.
   - No store to any successor's `status` field is performed.
   - The calling thread no longer holds the lock and no other thread will be handed lock ownership.

2. **A successor exists (immediately or appears after spinning)**
   Otherwise, a successor node `succ` is observed (either the initial load saw a non-NULL pointer, or the `CAS` failed and the function spin-waits until `qnode->next` becomes non-NULL). In this case:
   - `qnode->next` points to the successor node `succ` (the pointer is not further modified by this function).
   - The successor's `status` field is set to `val`. The store uses `memory_order_release`, which *synchronizes-with* any subsequent `memory_order_acquire` load of `succ->status` that sees `val`. Consequently, all prior stores of the releasing thread (including any writes performed in a critical section) *happen-before* any operations in the successor thread that follow that acquire load; the successor is guaranteed to observe those stores.
   - If the `CAS` on `level->tail` was attempted, it left `level->tail` unchanged because it failed; the variable's value after return is not further constrained by this function, but `level->tail` was not equal to `qnode` at the point of the `CAS`.
   - The calling thread has relinquished the lock to `succ`.

In both scenarios, the `qnode` provided by the caller is no longer used to represent an owned lock.

---

## Code Evidence

Line 15:             succ = (hmcs_qnode_t *)atomic_load_explicit(
Line 16:                 &qnode->next, memory_order_relaxed);

---

## Trigger Condition

The specification's concurrency contract requires that the load of `qnode->next` uses `memory_order_acquire` to synchronize-with the release-store performed by the enqueuing thread, ensuring the successor pointer is fully initialized when it is observed (its `status` field and other state are visible). In the case where no successor was found initially and the CAS on `level->tail` fails, the code enters a spin loop that reloads `qnode->next` with `memory_order_relaxed`. Because relaxed loads provide no ordering guarantees, they do **not** establish a happens-before relationship with the enqueuer's release store. Therefore, the thread can see a non-NULL `succ` pointer while the successor node's initialization (e.g., the store to `succ->status` performed by the enqueuer before publishing the `next` pointer) may not yet be visible. The subsequent release-store to `succ->status` then writes to a potentially uninitialized object, which is undefined behavior and violates the requirement that the signaling occur only after the successor is fully ready. This constitutes a clear violation of the specified memory-ordering guarantees.

---

## How to trigger the bug

The bug is a memory-ordering violation in the spin-loop of `_hmcs_signal_local` (line 47-48 of `src/hmcslock.c`). When the CAS on `level->tail` fails (a new waiter is enqueuing), the code spin-waits on `qnode->next` using `memory_order_relaxed` instead of the required `memory_order_acquire`. This breaks the transitive happens-before chain from the enqueuer to the successor.

### Inputs

| Parameter | Value |
|-----------|-------|
| level | non-NULL hmcs_lock_t pointer, threshold=1 |
| qnode | pointer to the releasing thread's qnode |
| val | HMCS_ACQUIRE_PARENT (UINT64_MAX) |

### Expected (spec-correct) Output

When the CAS on `level->tail` fails, the spin loop should use `memory_order_acquire` to load `qnode->next`. This establishes a synchronizes-with edge with the enqueuer's `memory_order_release` store, ensuring the successor node's initialization is fully visible before the release-store to `succ->status`.

### Actual (buggy) Output

The spin loop uses `memory_order_relaxed`, which provides no synchronizes-with edge. The transitive happens-before chain from the enqueuer's initialization to the successor's observation is broken, causing a non-atomic data race on the successor node's state.

### How to Reproduce

1. Navigate to the repo root.
2. Run the GenMC probe harness:

```bash
python3 /home/whq/Desktop/code_list/FM-Agent/main.py genmc \
  fm_agent/bug_validation/_probe_src--hmcslock-c--_hmcs_signal_local.c \
  --json --memory-model rc11 --arg=-disable-ipr
```

GenMC reports: `Error: Non-atomic race!` — the relaxed load at `(2,1)` (the spin loop) reads the enqueuer's release store at `(1,2)` but does not synchronize-with it, so the successor's non-atomic read of `g_payload` at `(3,2)` lacks a happens-before edge to the enqueuer's non-atomic write at `(1,1)`.

---

## Probe Script

```c
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>

/*
 * Minimal model of the _hmcs_signal_local relaxed-spin bug.
 *
 * T_setup writes a non-atomic payload, then publishes via a release
 * store (modelling the enqueuer in _hmcs_acquire_real who stores to
 * pred->next with memory_order_release after initialising the qnode).
 *
 * T_signal spins on the publication variable with a relaxed load
 * (BUG — the spec requires memory_order_acquire), then does a
 * release store to a second variable (modelling the store to
 * succ->status in _hmcs_signal_local).
 *
 * T_succ spins on the second variable with an acquire load, then
 * reads the non-atomic payload written by T_setup.
 *
 * With a correct acquire spin in T_signal, T_succ must see the
 * payload.  With the relaxed spin, the transitive happens-before
 * chain is broken and T_succ may read a stale value.                */

_Atomic uintptr_t g_publish = 0;   /* like qnode->next                    */
_Atomic uint64_t  g_status  = 0;   /* like succ->status                    */
int               g_payload = 0;   /* non-atomic successor state           */


void *thread_setup(void *arg)
{
    (void)arg;

    g_payload = 42;

    /* the status field is already zero from global init — we skip an
     * explicit relaxed store to avoid the IPR unordered-write warning */

    atomic_store_explicit(&g_publish, 1, memory_order_release);
    return NULL;
}


void *thread_signal(void *arg)
{
    (void)arg;

    /* BUG: relaxed load — should be memory_order_acquire */
    uintptr_t val;
    do {
        val = atomic_load_explicit(&g_publish, memory_order_relaxed);
    } while (val == 0);

    atomic_store_explicit(&g_status, 1, memory_order_release);
    return NULL;
}


void *thread_succ(void *arg)
{
    (void)arg;

    uint64_t s;
    do {
        s = atomic_load_explicit(&g_status, memory_order_acquire);
    } while (s == 0);

    assert(g_payload == 42);
    return NULL;
}


int main(void)
{
    pthread_t t_setup, t_signal, t_succ;
    pthread_create(&t_setup,  NULL, thread_setup,  NULL);
    pthread_create(&t_signal, NULL, thread_signal, NULL);
    pthread_create(&t_succ,   NULL, thread_succ,   NULL);
    pthread_join(t_setup,  NULL);
    pthread_join(t_signal, NULL);
    pthread_join(t_succ,   NULL);
    return 0;
}
```

### Probe Output

```
GenMC v0.17.0 (LLVM 18.1.8)
Copyright (C) 2024 MPI-SWS. All rights reserved.

*** Compilation complete.
*** Transformation complete.
Tip: Estimating state-space size before verification. For better performance, you can use --disable-estimation.
*** Estimation complete.
Total executions estimate: 2 (+- 0)
Time to completion estimate: 0.00s
Error: Non-atomic race!
Event (3, 2) conflicts with event (1, 1) in graph:
<-1, 0> :
	(0, 1): THREAD_CREATE [thread 1] pthread.h:146
	(0, 2): THREAD_CREATE [thread 2] pthread.h:146
	(0, 3): THREAD_CREATE [thread 3] pthread.h:146
	(0, 4): THREAD_JOIN [thread 1] pthread.h:163
	(0, 5): THREAD_JOIN [thread 2] pthread.h:163
	(0, 6): BLOCK[join]
<0, 1> main:
	(1, 1): Wna (g_payload, ?) _probe_src--hmcslock-c--_hmcs_signal_local.c:34
	(1, 2): Wrel (g_publish, 1) _probe_src--hmcslock-c--_hmcs_signal_local.c:39
	(1, 3): THREAD_END
<0, 2> main:
	(2, 1): Rrlx (g_publish, 1) [(1, 2)] _probe_src--hmcslock-c--_hmcs_signal_local.c:51
	(2, 2): Wrel (g_status, 1) _probe_src--hmcslock-c--_hmcs_signal_local.c:54
	(2, 3): THREAD_END
<0, 3> main:
	(3, 1): Racq (g_status, 1) [(2, 2)] _probe_src--hmcslock-c--_hmcs_signal_local.c:65
	(3, 2): Rna (g_payload, 42) [(1, 1)] _probe_src--hmcslock-c--_hmcs_signal_local.c:68


*** Verification unsuccesful.
Number of complete executions explored: 0
Total wall-clock time: 0.02s
```
