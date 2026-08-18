# Bug Report: node_alloc

**Source file:** `src/treeset_bst_fine.c`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- Returns a pointer to a newly heap-allocated bst_node_t with the given key,
    both child pointers (child[0], child[1]) set to NULL, and its lock initialized
    to the FREE state.
  - Returns NULL if memory allocation fails.

---

### Actual Behavior

Natural language post-condition:
The function returns a pointer to a dynamically allocated `bst_node_t` structure. The returned pointer is not `NULL`. The allocated structure is fully initialized: its `key` field holds the value of the input parameter `key` (which is an `int` not equal to `INT_MIN`), both `child[0]` and `child[1]` are set to `NULL`, and the `lock` field is initialized via `tspin_init`. The memory is freshly allocated on the heap, and no other valid pointer in the program refers to this object. The caller acquires sole ownership of the allocated memory and is responsible for eventually freeing it to avoid memory leaks. If `malloc` were to return `NULL`, the `assert(n)` would abort the program, so no normal return occurs; thus the post-condition only applies when the function returns normally.

Formal logic post-condition (expressed in a C verification style, e.g., ACSL-like):
```
ensures \result != \null;
ensures \result->key == key;
ensures \result->child[0] == \null;
ensures \result->child[1] == \null;
ensures tspin_init_post(&(\result->lock));  // lock is in initialized state
ensures \fresh(\result, sizeof(bst_node_t));
ensures \valid(\result);
```
The pointer satisfies allocation-specific properties: it may be safely passed to `free`, and it does not alias any other pointer valid in the current state.

---

## Code Evidence

Line 4:     assert(n);

---

## Trigger Condition

The specification requires that if memory allocation fails (malloc returns NULL), the function must return NULL. The code uses assert(n) which aborts the program when n is NULL, thus never returns NULL. A concrete counterexample: invoke node_alloc(5) in an environment where malloc fails and returns NULL. The program will abort instead of returning NULL, violating condition B.

---

## How to trigger the bug

The spec claims `node_alloc` returns NULL on malloc failure, but the implementation calls `assert(n)` on the malloc result, aborting the program instead. When `malloc` returns NULL, the spec-violating abort is triggered.

### Inputs

| Parameter | Value |
|-----------|-------|
| key (via bst_add) | 42 |
| Environment | malloc forced to return NULL on next call |

### Expected (spec-correct) Output

`node_alloc` returns NULL; `bst_add` reacts accordingly (or returns false).

### Actual (buggy) Output

Program aborts via `assert(n)` in `node_alloc` (line 13 of `src/treeset_bst_fine.c`).

### How to Reproduce

1. Navigate to the repo root.
2. Compile with `--wrap=malloc` to intercept the next `malloc` call and force it to return NULL.
3. Call `bst_add()` which internally calls `node_alloc()`.

```c
// Compile: gcc -o probe probe.c src/treeset_bst_fine.c -I src -Wl,--wrap=malloc -lpthread
// Trigger: force malloc to return NULL once, then call bst_add(42)
// actual (buggy) output: SIGABRT via assert(n)
// expected (correct) output: function returns NULL (or caller handles gracefully)
```

---

## Probe Script

```c
#define _GNU_SOURCE
#include <stdlib.h>
#include <stdio.h>
#include <signal.h>
#include <setjmp.h>

static int g_malloc_fail = 0;
static sigjmp_buf g_abort_jmp;

void *__real_malloc(size_t size);

void *__wrap_malloc(size_t size) {
    if (g_malloc_fail) {
        g_malloc_fail = 0;
        return NULL;
    }
    return __real_malloc(size);
}

static void on_sigabrt(int sig) {
    (void)sig;
    siglongjmp(g_abort_jmp, 1);
}

#include "treeset_bst_fine.h"

int main(void) {
    struct sigaction sa;
    sa.sa_handler = on_sigabrt;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = 0;
    sigaction(SIGABRT, &sa, NULL);

    bst_t tree;
    bst_init(&tree);

    g_malloc_fail = 1;

    if (sigsetjmp(g_abort_jmp, 1) == 0) {
        bool result = bst_add(&tree, 42);
        printf("NOT CONFIRMED — bst_add returned: %d (expected abort)\n", result);
        bst_destroy(&tree);
    } else {
        printf("CONFIRMED — abort() called via assert(n) on malloc failure instead of returning NULL\n");
    }
    return 0;
}
```

### Probe Output

```
CONFIRMED — abort() called via assert(n) on malloc failure instead of returning NULL
```
