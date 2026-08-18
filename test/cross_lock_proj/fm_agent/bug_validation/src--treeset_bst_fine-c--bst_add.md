# Bug Report: bst_add

**Source file:** `fm_agent/extracted_functions/src/treeset_bst_fine-c/bst_add.c`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- When key is not present in the tree at the start of the call: a new leaf node with
    that key is inserted at the correct BST position, and the function returns true.
  - When key is already present in the tree at the start of the call: the tree is
    unmodified and the function returns false.
  - After return, the BST ordering invariant still holds: for every node n, all keys
    in n->child[0] are < n->key and all keys in n->child[1] are >= n->key.
  - The new node, if inserted, is a heap-allocated bst_node_t with both child pointers
    NULL and its lock in the FREE state.
  - No node is ever orphaned: the new node is linked into the tree via parent->child[d]
    only while the parent lock is held.
  - The caller does not acquire ownership of any lock on return; all locks acquired
    during traversal are released before return.

---

### Actual Behavior

After the function `bst_add` returns, the following post-conditions hold, assuming no undefined behavior from the caller (e.g., `t` valid, `key ≠ INT_MIN`) and no concurrent destruction of the tree:

**1. Lock ownership.**
The calling thread holds no locks. Every spinlock acquired during the call has been released exactly once.

**2. BST invariant.**
The tree reachable from `t->head.child[1]` satisfies the binary search tree ordering:
```
∀ n reachable from t->head.child[1] :
    (n->child[0] ≠ NULL ⇒ ∀k ∈ keys(n->child[0]): k < n->key)
   ∧ (n->child[1] ≠ NULL ⇒ ∀k ∈ keys(n->child[1]): n->key < k)
   ∧ n->key ≠ INT_MIN
```
The sentinel node `t->head` has `key == INT_MIN`; its `child[0]` is irrelevant and is never traversed.

**3. Tree modification and return value.**
Let `K_pre` be the set of keys in the BST (excl. `INT_MIN`) before the call, and `K_post` be that set after the call.

- **If `\result == false`:**
  `key ∈ K_pre` and `K_post = K_pre`. The tree is unmodified.

- **If `\result == true` and `node_alloc` returned a non-NULL pointer:**
  `key ∉ K_pre` and `K_post = K_pre ∪ {key}`.
  A fresh node `n` has been allocated with `n->key == key`, `n->child[0] == NULL`, `n->child[1] == NULL`, and `n->lock` in the FREE state.
  There exists a node `parent` (the node reached by the traversal) such that `parent->child[d]` was `NULL` before the call and now equals `n`, with `d = (key > parent->key) ? 1 : 0`. The tree remains a valid BST.

- **If `\result == true` and `node_alloc` returned `NULL`:** (BUG)
  `K_post = K_pre` (the tree is unchanged). The function return value is inconsistent with the tree state — this is an **allocation-failure bug** and violates the specification.

---

## Code Evidence

```
Line 11:             bst_node_t *n = node_alloc(key);
Line 12:             parent->child[d] = n;
Line 13:             tspin_release(&parent->lock);
Line 14:             return true;
```

---

## Trigger Condition

Consider a tree containing only the sentinel head (key INT_MIN). Call `bst_add(t, 5)` when `node_alloc` fails and returns `NULL`. The code reaches lines 11-14: `n` is `NULL`, `parent->child[1]` becomes `NULL`, the lock is released, and `true` is returned. The tree remains unchanged (`K_post = K_pre`), yet the return value signals that the key was inserted. This violates the specification's requirement that a return of `true` implies a new node with the given key has been added to the tree.

---

## How to trigger the bug

When `node_alloc` fails (e.g., `malloc` returns `NULL`), `bst_add` does not check the return value. It assigns `NULL` to `parent->child[d]` (a no-op), releases the lock, and returns `true`. The caller sees `true` as if the key was inserted, but the tree is unchanged.

### Inputs

| Parameter | Value |
|-----------|-------|
| `t` | valid pointer to initialized `bst_t` with only sentinel head |
| `key` | `5` (any key != INT_MIN) |

### Expected (spec-correct) Output

`false` — the key could not be inserted because memory allocation failed; the return value should indicate failure.

### Actual (buggy) Output

`true` — the function claims success, but no node was added to the tree (`t.head.child[1]` remains `NULL`).

### How to Reproduce

1. Navigate to the repo root.
2. Run the following snippet:

```c
// node_alloc returns NULL to simulate allocation failure
bst_t t;
bst_init(&t);
bool result = bst_add(&t, 5);
// result = true  (BUG: should be false)
// t.head.child[1] = NULL  (no node was added)
```

---

## Probe Script

```c
#include <assert.h>
#include <limits.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct {
    _Atomic int state;
} tspin_t;

typedef struct bst_node_s {
    int key;
    struct bst_node_s *child[2];
    tspin_t lock;
} bst_node_t;

typedef struct {
    bst_node_t head;
} bst_t;

static inline void tspin_init(tspin_t *l) {
    atomic_store_explicit(&l->state, 0, memory_order_relaxed);
}
static inline void tspin_acquire(tspin_t *l) {
    for (;;) {
        while (atomic_load_explicit(&l->state, memory_order_relaxed) == 1)
            ;
        if (atomic_exchange_explicit(&l->state, 1, memory_order_acquire) == 0)
            return;
    }
}
static inline void tspin_release(tspin_t *l) {
    atomic_store_explicit(&l->state, 0, memory_order_relaxed);
}

static bst_node_t *node_alloc(int key)
{
    (void)key;
    return NULL;
}

void bst_init(bst_t *t)
{
    assert(t);
    t->head.key      = INT_MIN;
    t->head.child[0] = NULL;
    t->head.child[1] = NULL;
    tspin_init(&t->head.lock);
}

bool bst_add(bst_t *t, int key)
{
    assert(t);
    assert(key != INT_MIN);

    bst_node_t *parent = &t->head;
    tspin_acquire(&parent->lock);

    for (;;) {
        int d = (key > parent->key) ? 1 : 0;
        bst_node_t *curr = parent->child[d];

        if (curr == NULL) {
            bst_node_t *n = node_alloc(key);
            parent->child[d] = n;
            tspin_release(&parent->lock);
            return true;
        }

        if (curr->key == key) {
            tspin_release(&parent->lock);
            return false;
        }

        tspin_acquire(&curr->lock);
        tspin_release(&parent->lock);
        parent = curr;
    }
}

int main(void)
{
    bst_t t;
    bst_init(&t);

    bool empty_before = (t.head.child[1] == NULL);
    bool result = bst_add(&t, 5);
    bool node_added = (t.head.child[1] != NULL);

    if (result == true && !node_added) {
        printf("CONFIRMED — bst_add returned true but no node was inserted (allocation failure not handled)\n");
        printf("  result=%d, node_added=%d, empty_before=%d\n", result, node_added, empty_before);
    } else if (result == false && !node_added) {
        printf("NOT CONFIRMED — bst_add correctly returned false when allocation failed\n");
    } else {
        printf("NOT CONFIRMED — unexpected state: result=%d, node_added=%d\n", result, node_added);
    }

    return 0;
}
```

### Probe Output

```
CONFIRMED — bst_add returned true but no node was inserted (allocation failure not handled)
  result=1, node_added=0, empty_before=1
```
