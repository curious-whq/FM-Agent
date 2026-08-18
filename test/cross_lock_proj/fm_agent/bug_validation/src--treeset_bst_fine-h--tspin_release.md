# Bug Report: tspin_release

**Source file:** `/home/whq/Desktop/code_list/FM-Agent/test/cross_lock_proj/fm_agent/extracted_functions/src/treeset_bst_fine-h/tspin_release.h`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- l->state == FREE, releasing the lock so that a subsequent tspin_acquire
    by any thread may succeed.
  - The atomic store that sets l->state to FREE must use memory_order_release
    so that all writes performed by the calling thread during its critical
    section happen-before any subsequent acquire of the same lock by another
    thread. A tspin_acquire on l that returns after this release sees all
    modifications made under the lock.

---

### Actual Behavior

After the function returns, the following holds:

- The lock state `l->state` has been atomically updated to 0.
- The calling thread no longer holds the lock `l` (its prior acquire has been logically released).

However, because the store uses `memory_order_relaxed`, it provides **no** interthread ordering guarantees:

- There is no *happensbefore* relationship between any memory access performed by the calling thread before this store (i.e., inside the critical section) and any memory access performed by another thread that later observes `l->state == 0` and acquires the lock. A consumer thread that sees `l->state == 0` is **not** guaranteed to see the sideeffects of prior writes made under the lockthey may observe stale values of shared data.
- The new value `0` is not guaranteed to become visible to other threads in any bounded time; a concurrent `tspin_acquire` may spin indefinitely or acquire the lock without seeing the critical sections writes.
- The store itself is atomic and lockfree; no thread can observe a torn or partially modified state, but the updates visibility is entirely at the mercy of the hardwares cache coherence without ordering enforcement.

**Formal postcondition** (using a simplified concurrent separation logic / happensbefore model):

```
{ held(l, current_thread)  l->state = 0 ? }
tspin_release(l)
{ l->state = 0
   held(l, current_thread)
   w  writes_before(current_thread, this_store),
      r  reads_after(t, Successful_acquire_on_l) with t  current_thread,
        (w happens-before r)
}
```

In natural language: `l->state == 0` and the lock is no longer held by the caller, but there exists **no happensbefore** edge between any prior write in the caller and any subsequent read by another thread that successfully acquires `l`. The implementation therefore violates the required release semantics, making the lock unsafe for protecting shared data under the weakmemory model.

---

## Code Evidence

Line 3:     atomic_store_explicit(&l->state, 0, memory_order_relaxed);

---

## Trigger Condition

The `tspin_release` implementation uses `memory_order_relaxed` for the atomic store that releases the lock. This fails to establish a happensbefore relation between the criticalsection writes of the releasing thread and subsequent reads by a thread that later acquires the lock. In the C11/C++11 memory model, a release store synchronizeswith an acquire load on the same atomic variable, creating a happensbefore edge that guarantees visibility of all prior writes in the releasing thread. Because this code uses relaxed ordering, no such synchronizeswith edge exists, so a thread that successfully acquires the lock after this release may observe stale values of shared data. The specification explicitly demands that the store use `memory_order_release` to ensure that a subsequent `tspin_acquire` sees all modifications made under the lock. The observed behavior violates this requirement.

---

## How to trigger the bug

Describe the concrete inputs used in the probe, what the buggy code returns, and what the specification requires.

### Inputs

| Parameter | Value |
|-----------|-------|
| lock | initialized tspin_t with state=0 |
| shared_data | 0 (initial), written to 42 by writer thread |

### Expected (spec-correct) Output

Thread reader should see `shared_data == 42` after acquiring the lock, because a correct implementation with `memory_order_release` would create a happens-before edge from the writer's critical-section write.

### Actual (buggy) Output

Thread reader reads `shared_data == 0` (the pre-write value), because `memory_order_relaxed` on the release store does not establish a synchronizes-with relationship with the subsequent acquire. GenMC (RC11 model) found a violating execution where the assertion `assert(shared_data == 42)` fails.

### How to Reproduce

1. Navigate to the repo root.
2. Run GenMC on the probe harness:

```bash
/home/whq/Desktop/code_list/FM-Agent/tools/genmc/bin/genmc/genmc -rc11 fm_agent/bug_validation/_probe_src--treeset_bst_fine-h--tspin_release.c
```

The assertion at the probe file line 20 (`assert(shared_data == 42)`) will fail, showing that the reader thread observes stale data (0 instead of 42).

---

## Probe Script

```c
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include "../../src/treeset_bst_fine.h"

tspin_t lock;
int shared_data = 0;

void *thread_writer(void *arg) {
    (void)arg;
    tspin_acquire(&lock);
    shared_data = 42;
    tspin_release(&lock);
    return NULL;
}

void *thread_reader(void *arg) {
    (void)arg;
    tspin_acquire(&lock);
    assert(shared_data == 42);
    tspin_release(&lock);
    return NULL;
}

int main(void) {
    tspin_init(&lock);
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
Error: Safety violation!
Event (2, 7) in graph:
<-1, 0> :
	(0, 1): Wrlx (lock.state, 0) treeset_bst_fine.h:24
	(0, 2): THREAD_CREATE [thread 1] pthread.h:146
	(0, 3): THREAD_CREATE [thread 2] pthread.h:146
	(0, 4): BLOCK[join]
<0, 1> main:
	(1, 1): LOOP_BEGIN treeset_bst_fine.h:29
	(1, 2): SPIN_START
	(1, 3): Rrlx (lock.state, 1) [(2, 5)] treeset_bst_fine.h:31
	(1, 4): BLOCK[spinloop]
<0, 2> main:
	(2, 1): LOOP_BEGIN treeset_bst_fine.h:29
	(2, 2): SPIN_START
	(2, 3): Rrlx (lock.state, 0) [(0, 1)] treeset_bst_fine.h:31
	(2, 4): URacq (lock.state, 0) [(0, 1)] treeset_bst_fine.h:34
	(2, 5): UWacq (lock.state, 1) treeset_bst_fine.h:34
	(2, 6): Rna (shared_data, 0) [INIT] _probe_src--treeset_bst_fine-h--tspin_release.c:20
	(2, 7): ERROR _probe_src--treeset_bst_fine-h--tspin_release.c:20
Coherence:
lock.state: [ (0, 1): Wrlx (G#(0, 4), 0) (2, 5): UWacq (G#(0, 4), 1) ]

Trace to (2, 7):
[main] treeset_bst_fine.h: 24: atomic_store_explicit(&l->state, 0, memory_order_relaxed);
[main] pthread.h: 146: (*__newthread) = __VERIFIER_thread_create(__attr, __start_routine, __arg);
[thread_reader] treeset_bst_fine.h: 29: for (;;) {
[thread_reader] treeset_bst_fine.h: 31: while (atomic_load_explicit(&l->state, memory_order_relaxed) == 1)
[thread_reader] treeset_bst_fine.h: 34: if (atomic_exchange_explicit(&l->state, 1, memory_order_acquire) == 0)
[thread_reader] _probe_src--treeset_bst_fine-h--tspin_release.c: 20: assert(shared_data == 42);
[thread_reader] _probe_src--treeset_bst_fine-h--tspin_release.c: 20: assert(shared_data == 42);

*** Estimation unsuccessful.
Total executions estimate: 0 (+- 0)
Time to completion estimate: -nans
```
