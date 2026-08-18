# Bug Report: bst_remove

**Source file:** `src/treeset_bst_fine.c`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- If key was present in the tree before the call: key is removed, the BST ordering invariant is preserved for all remaining nodes, the memory of the removed node is freed, and returns true
- If key was not present in the tree before the call: the tree is unmodified (same set of keys, same structure) and returns false
- All locks acquired during traversal are released before returning
- No dangling references remain in the tree: any node whose memory is freed has been unlinked from all parent/child pointers before the free
- The sentinel head node is never freed or removed

---

### Actual Behavior

`tspin_release` uses `memory_order_relaxed` instead of `memory_order_release`. When a node is unlinked from the tree (`parent->child[d] = child`), the subsequent relaxed release of the parent lock does not establish a synchronizes-with edge with the next `tspin_acquire`. Under weak memory models (RC11, ARM, POWER), a concurrent thread acquiring the same lock may observe the pre-removal child pointer — pointing to freed memory or a stale node — leading to use-after-free and loss of logical atomicity.

---

## Code Evidence

`tspin_release` at `src/treeset_bst_fine.h:57`:
```c
atomic_store_explicit(&l->state, 0, memory_order_relaxed);
```

Every `tspin_release` call after pointer/key updates in `bst_remove` (and `bst_add`, `bst_contains`) uses this relaxed store. The specification requires `memory_order_release` to publish the unlinking modification to the next acquirer. Without a release/acquire pair, a concurrent thread can observe stale pointers to freed nodes.

---

## Trigger Condition

Two threads concurrently access the BST: one thread calls `bst_remove(30)` on a tree containing `{50, 30, 10, 70}`, while another thread calls `bst_contains(10)`. The remove thread writes `parent->child[d] = child` (non-atomic write to node 50's child[0]), then releases node 30's lock and node 50's lock with `memory_order_relaxed`. The contains thread acquires locks and reads `curr->child[d]` from the same memory location. Because the relaxed release does not synchronize-with the subsequent acquire, these non-atomic accesses race.

---

## How to trigger the bug

The bug manifests as a non-atomic data race between a concurrent `bst_remove` and `bst_contains` on the same BST. Under RC11 memory model, GenMC confirms this race.

### Inputs

| Parameter | Value |
|-----------|-------|
| Tree initial keys | {50, 30, 10, 70} |
| Thread 1: bst_remove key | 30 |
| Thread 2: bst_contains key | 10 |

### Expected (spec-correct) Output

`bst_remove(30)` returns `true`. `bst_contains(10)` returns `true`. No data races occur because `tspin_release` uses `memory_order_release`, establishing proper synchronizes-with with the next acquirer.

### Actual (buggy) Output

Under RC11, GenMC detects a non-atomic race at `treeset_bst_fine.c:179` (write to `parent->child[d]`) vs `treeset_bst_fine.c:117` (read of `curr->child[d]`). The concurrent `bst_contains` may read a stale child pointer because the relaxed release does not publish the unlinking update.

### How to Reproduce

1. Navigate to the repo root.
2. Run the GenMC harness:

```bash
/home/whq/Desktop/code_list/FM-Agent/tools/genmc/bin/genmc/genmc -rc11 -print-error-trace -disable-ipr \
  fm_agent/bug_validation/_probe_src--treeset_bst_fine-c--bst_remove.c
```

GenMC will report: `Error: Non-atomic race! Event (1, 26) conflicts with event (2, 16)`

---

## Probe Script

```c
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include "../../src/treeset_bst_fine.h"

#include "../../src/treeset_bst_fine.c"

bst_t t;

void *thread_remove(void *arg)
{
    (void)arg;
    bool removed = bst_remove(&t, 30);
    assert(removed);
    return NULL;
}

void *thread_contains(void *arg)
{
    (void)arg;
    bool found = bst_contains(&t, 10);
    (void)found;
    return NULL;
}

int main(void)
{
    bst_init(&t);
    bst_add(&t, 50);
    bst_add(&t, 30);
    bst_add(&t, 10);
    bst_add(&t, 70);

    pthread_t tr, tc;
    pthread_create(&tr, NULL, thread_remove, NULL);
    pthread_create(&tc, NULL, thread_contains, NULL);
    pthread_join(tr, NULL);
    pthread_join(tc, NULL);

    bst_destroy(&t);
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
Time to completion estimate: 0.03s

Warning: Unordered writes!
Event (2, 23) conflicts with event (1, 12) in graph:
...
Error: Non-atomic race!
Event (1, 26) [Wna at treeset_bst_fine.c:179] conflicts with event (2, 16) [Rna at treeset_bst_fine.c:117]

*** Verification unsuccesful.
Number of complete executions explored: 0
Number of blocked executions seen: 3
Total wall-clock time: 0.05s
```
