# Bug Report: sp_get

**Source file:** `/home/whq/Desktop/code_list/FM-Agent/test/cross_lock_proj/fm_agent/extracted_functions/src/unbounded_queue-h/sp_get.h`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- Atomically loads the value of *a with memory_order_seq_cst ordering.
  - Returns the pointer portion of the loaded stamped value: the aligned address with the lower UQUEUE_STAMP_BITS bits masked to zero.
  - If out_stamp is non-NULL, writes the stamp portion (the lower UQUEUE_STAMP_BITS bits) of the loaded value into *out_stamp.
  - The returned pointer is a valid node address if *a contained an encoded node pointer at the time of the load.
  - The seq_cst load synchronizes-with all prior seq_cst stores or CAS writes to *a: any plain (non-atomic) stores that happened-before a seq_cst store to *a are visible to the caller after this load returns.
  - The load returns a consistent snapshot: the pointer and stamp belong to the same atomic value of *a.

---

### Actual Behavior

**Post-condition (natural language):**
After the function returns, the following holds for the calling thread:

1. The pointer returned by `sp_get` equals the address portion extracted from a `uintptr_t` value `v` that was atomically loaded from `*a` using `memory_order_seq_cst`.
2. If `out_stamp` was nonNULL, the value stored at `*out_stamp` is the stamp portion of that same `v`.
3. The value `v` corresponds to a coherent snapshot of `*a` that existed at some point in the global modification order of `*a`. No tearing occurred during the load.
4. Because the load is `memory_order_seq_cst`, it participates in the single total order `S` of all `seq_cst` operations on `*a`.
   - Let `S_store` be the `seq_cst` store (or CAS) that wrote `v` into `*a` and is immediately before this load in `S`.
   - The load synchronizes with `S_store`, which establishes a **happensbefore** relationship. Therefore, all memory operations (including nonatomic ones) that are sequenced before `S_store` in the storing thread are visible to the current thread after the load.
5. The function does not write to `*a` or to any other shared variable; the only sideeffect on memory is the possible write to `*out_stamp`, which is threadlocal (the pointer `out_stamp` is either NULL or points to a valid `uint8_t` whose location is not shared).
6. Because the returned values are derived from an atomic snapshot, concurrent modifications of `*a` that occur after the load (even after the load but before `sp_stamp` or `sp_addr` are computed) do not affect the stamp or the returned pointer.

---

## Code Evidence

Line 3: `uintptr_t v = atomic_load_explicit(a, memory_order_seq_cst);`

---

## Trigger Condition

Consider three threads with a shared atomic variable `a` and a plain `int data` initially 0.

- Thread A: `data = 1;` (plain store) then `atomic_store_explicit(a, v1, memory_order_seq_cst);`
- Thread B: `atomic_store_explicit(a, v2, memory_order_seq_cst);`
- Thread C: calls `sp_get(a, &stamp)` and afterwards reads `data`.

In C11, the seq_cst load in `sp_get` reads `v2` and synchronizes **only** with the store that wrote `v2` (Thread B). It does **not** synchronize with the earlier seq_cst store from Thread A, so there is no guarantee that the plain store `data = 1` (which happenedbefore Thread As store) is visible to Thread C. On a weaklyordered machine, Thread C could observe `data == 0` after `sp_get` returns `v2`. The specification, however, claims the load synchronizeswith **all** prior seq_cst stores, which would force `data == 1` to be visible. The concrete violation is that the code fails to provide this visibility guarantee demanded by the specification.

---

## How to trigger the bug

The specification claims the seq_cst load in `sp_get` synchronizes-with **all** prior seq_cst stores to `*a`. Under C11 semantics, a seq_cst load only synchronizes-with the single store whose value it reads (the last store in modification order before the load). When a third thread stores a different value, the load does not synchronize with stores that precede the one it reads from, so plain (non-atomic) data written before those earlier stores may **not** be visible to the caller.

### Inputs

| Thread | Action |
|--------|--------|
| Thread A | `data = 1;` then `atomic_store_explicit(&a, sp_encode(0x10, 1), seq_cst);` |
| Thread B | `atomic_store_explicit(&a, sp_encode(0x20, 2), seq_cst);` |
| Thread C | `sp_get(&a, &stamp);` reads stamp `2`; then reads `data` |

### Expected (spec-correct) Output

`data == 1` — the specification demands that the seq_cst load in `sp_get` synchronizes-with Thread A's seq_cst store, making the prior plain write to `data` visible to Thread C.

### Actual (buggy) Output

`data` can be `0` — the seq_cst load synchronizes only with Thread B's store (value v2, stamp 2), so there is no happens-before chain from Thread A's `data = 1` to Thread C's read of `data`. GenMC found an execution where Thread C reads `data == 0` after `sp_get` returns stamp 2.

### How to Reproduce

1. Navigate to the repo root.
2. Run the GenMC harness:

```bash
python3 /home/whq/Desktop/code_list/FM-Agent/main.py genmc fm_agent/bug_validation/_probe_src--unbounded_queue-h--sp_get.c --memory-model rc11 --json --arg=-print-error-trace
```

GenMC reports a safety violation: the assertion `assert(data == 1)` fails because Thread C observes `data == 0` (the initial value) after `sp_get` returns stamp 2, confirming the synchronization gap.

---

## Probe Script

```c
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>

#include "../../src/unbounded_queue.h"

stamped_ptr_t a;
_Atomic int data = 0;
uint8_t stamp_out;

void *thread_A(void *arg) {
    (void)arg;
    atomic_store_explicit(&data, 1, memory_order_relaxed);
    atomic_store_explicit(&a, sp_encode((void*)0x10, 1), memory_order_seq_cst);
    return NULL;
}

void *thread_B(void *arg) {
    (void)arg;
    atomic_store_explicit(&a, sp_encode((void*)0x20, 2), memory_order_seq_cst);
    return NULL;
}

void *thread_C(void *arg) {
    (void)arg;
    void *ptr = sp_get(&a, &stamp_out);
    if (stamp_out == 2) {
        int d = atomic_load_explicit(&data, memory_order_relaxed);
        assert(d == 1);
    }
    return NULL;
}

int main(void) {
    atomic_store_explicit(&a, sp_encode((void*)0, 0), memory_order_relaxed);

    pthread_t ta, tb, tc;
    pthread_create(&ta, NULL, thread_A, NULL);
    pthread_create(&tb, NULL, thread_B, NULL);
    pthread_create(&tc, NULL, thread_C, NULL);

    pthread_join(ta, NULL);
    pthread_join(tb, NULL);
    pthread_join(tc, NULL);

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
Total executions estimate: 7 (+- 2)
Time to completion estimate: 0.02s
Error: Safety violation!
Event (3, 5) in graph:
<-1, 0> :
	(0, 1): Wrlx (a, 0) _probe_src--unbounded_queue-h--sp_get.c:37
	(0, 2): THREAD_CREATE [thread 1] pthread.h:146
	(0, 3): THREAD_CREATE [thread 2] pthread.h:146
	(0, 4): THREAD_CREATE [thread 3] pthread.h:146
	(0, 5): THREAD_JOIN [thread 1] pthread.h:163
	(0, 6): THREAD_JOIN [thread 2] pthread.h:163
	(0, 7): BLOCK[join]
<0, 1> main:
	(1, 1): Wrlx (data, 1) _probe_src--unbounded_queue-h--sp_get.c:15
	(1, 2): Wsc (a, 17) _probe_src--unbounded_queue-h--sp_get.c:16
	(1, 3): THREAD_END
<0, 2> main:
	(2, 1): Wsc (a, 34) _probe_src--unbounded_queue-h--sp_get.c:22
	(2, 2): THREAD_END
<0, 3> main:
	(3, 1): Rsc (a, 34) [(2, 1)] unbounded_queue.h:46
	(3, 2): Wna (stamp_out, ?) unbounded_queue.h:47
	(3, 3): Rna (stamp_out, 2) [(3, 2)] _probe_src--unbounded_queue-h--sp_get.c:29
	(3, 4): Rrlx (data, 0) [INIT] _probe_src--unbounded_queue-h--sp_get.c:30
	(3, 5): ERROR _probe_src--unbounded_queue-h--sp_get.c:31
Coherence:
a: [ (0, 1): Wrlx (G#(0, 8), 0) (1, 2): Wsc (G#(0, 8), 17) (2, 1): Wsc (G#(0, 8), 34) ]

Trace to (3, 5):
[main] _probe_src--unbounded_queue-h--sp_get.c: 37: atomic_store_explicit(&a, sp_encode((void*)0, 0), memory_order_relaxed);
[main] pthread.h: 146: (*__newthread) = __VERIFIER_thread_create(__attr, __start_routine, __arg);
[thread_B] _probe_src--unbounded_queue-h--sp_get.c: 22: atomic_store_explicit(&a, sp_encode((void*)0x20, 2), memory_order_seq_cst);
[thread_C] unbounded_queue.h: 46: uintptr_t v = atomic_load_explicit(a, memory_order_seq_cst);
[thread_C] unbounded_queue.h: 47: if (out_stamp) *out_stamp = sp_stamp(v);
[thread_C] _probe_src--unbounded_queue-h--sp_get.c: 29: if (stamp_out == 2) {
[thread_C] _probe_src--unbounded_queue-h--sp_get.c: 30: int d = atomic_load_explicit(&data, memory_order_relaxed);
[thread_C] _probe_src--unbounded_queue-h--sp_get.c: 31: assert(d == 1);

*** Verification unsuccesful.
Number of complete executions explored: 2
Total wall-clock time: 0.02s
```
