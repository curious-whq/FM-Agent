# Bug Report: bst_contains

**Source file:** `/home/whq/Desktop/code_list/FM-Agent/test/cross_lock_proj/fm_agent/extracted_functions/src/treeset_bst_fine-c/bst_contains.c`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- Returns true iff key equals the key of some node in the tree at the time that node
    is examined during the traversal; returns false otherwise.
  - The tree is not modified: no allocations, no deallocations, no pointer updates,
    and no key changes occur.
  - The BST ordering invariant is preserved.
  - The caller does not acquire ownership of any lock on return; all locks acquired
    during traversal are released before return.

---

### Actual Behavior

### Natural language post-condition
The function returns `true` if and only if, during its handoverhand traversal, it read a node whose `key` field equals the argument `key`. The read of that nodes key occurred while the search held the parents lock, which was acquired with `memory_order_acquire`; this establishes a synchronizeswith edge with any prior `memory_order_release` that published the node. Therefore, a concurrent insertion that published the key using a release store on the parents lock *before* this searchs acquire of that same lock is guaranteed to be observed (the function will return `true`). Conversely, if the function returns `false`, no such node was observed during the traversal; however, a concurrent insertion may have completed without the required ordering or after the pertinent lock acquisition, in which case the key may still be absent from the searchs view.  

When the function returns, **no locks are held** (every acquired lock has been released), and the BST structure (nodes, keys, child pointers) is **not modified** by this call. Any modifications made by other threads concurrently are subject to the same lockcoupling protocol and memoryordering rules.

### Formal logic
Let  

- `V` be the set of all `bst_node_t` objects accessible from `t->head.child[1]` before the call.  
- `\result` be the boolean return value.  
- `happens_before(ev, ev)` denote the standard happensbefore relation in the C11 memory model.  
- `publish(N)` be the event of writing a pointer to node `N` into its parents `child` array under the parents lock, followed by a `tspin_release` on that parents lock.  
- `search_acquire(L)` be an event where the search acquires lock `L` with `memory_order_acquire`.  

The postcondition holds at every return point:

1. **Lock state**  
   `node in V: node->lock is not held by the current thread`.

2. **No own modifications**  
   The values of `key` and `child[0..1]` of any node, and th...

---

## Code Evidence

Line 7:         int d = (key > curr->key) ? 1 : 0;
Line 13:         if (next->key == key) {

---

## Trigger Condition

The equality test is performed only on the child node (`next->key`), never on the current node `curr`. Hence a key stored in the very first node (the head sentinel) is never matched, even when it equals the search key. The specification requires a true result whenever the examined nodes key matches the argument, regardless of whether that node is the head or a descendant. This missing check causes a concrete violation.

---

## How to trigger the bug

The equality test is performed only on the child node (`next->key`), never on the current node `curr`. The first node visited is the head sentinel (`t->head`, key = INT_MIN). Its key is never compared against the search key. When `key == INT_MIN`, the function computes `d = (INT_MIN > INT_MIN) ? 1 : 0 = 0`, reads `curr->child[0]` which is NULL, and returns `false` — even though a node with key INT_MIN (the head sentinel itself) was examined during the traversal.

### Inputs

| Parameter | Value |
|-----------|-------|
| t | pointer to initialized bst_t |
| key | INT_MIN |

### Expected (spec-correct) Output

`true` (the head sentinel node with key INT_MIN is examined during traversal)

### Actual (buggy) Output

`false` (the head sentinel's key is never compared against the search key)

### How to Reproduce

1. Navigate to the repo root.
2. Run the following snippet (uses the package entry point):

```c
#include "../../src/treeset_bst_fine.h"
#include <limits.h>
#include <stdio.h>

int main(void) {
    bst_t t;
    bst_init(&t);
    int result = bst_contains(&t, INT_MIN);
    printf("bst_contains(t, INT_MIN) = %d\n", result);
    // actual (buggy) output: 0
    // expected (correct) output: 1
    bst_destroy(&t);
    return 0;
}
```

---

## Probe Script

```c
#include <stdio.h>
#include <stdlib.h>
#include <limits.h>
#include "../../src/treeset_bst_fine.h"

int main(void) {
    bst_t t;
    bst_init(&t);

    int actual, expected, passed;

    actual   = bst_contains(&t, INT_MIN);
    /* Per spec: the head sentinel (key=INT_MIN) is a node examined during traversal,
       so bst_contains(t, INT_MIN) should return true. */
    expected = 1;
    passed   = (actual != expected);

    if (passed) {
        printf("CONFIRMED — actual: %d | expected: %d\n", actual, expected);
    } else {
        printf("NOT CONFIRMED — actual matched expected: %d\n", actual);
    }

    bst_destroy(&t);
    return 0;
}
```

### Probe Output

```
CONFIRMED — actual: 0 | expected: 1
```
