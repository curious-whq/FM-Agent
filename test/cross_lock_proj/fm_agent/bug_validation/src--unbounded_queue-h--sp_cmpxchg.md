# Bug Report: sp_cmpxchg

**Source file:** `/home/whq/Desktop/code_list/FM-Agent/test/cross_lock_proj/fm_agent/extracted_functions/src/unbounded_queue-h/sp_cmpxchg.h`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- Atomically reads the current value of *a. If that value equals sp_encode(exp_ptr, exp_stamp), then writes sp_encode(new_ptr, new_stamp) to *a and returns true. Otherwise, writes the pointer portion of the current *a value into *exp_ptr, the stamp portion into *exp_stamp, and returns false.
- The read-modify-write is a single indivisible operation: no intervening store to *a can be observed between the compare and the store.
- Both success and failure paths execute with memory_order_seq_cst ordering.
- On failure, the updated *exp_ptr and *exp_stamp reflect a consistent snapshot of *a taken atomically during the CAS attempt.
- The return value unambiguously indicates whether the exchange occurred.

---

### Actual Behavior

On CAS failure, `atomic_compare_exchange_strong_explicit` writes the actual value of `*a` into the local variable `exp`, but the function then returns `false` without communicating that value back to the caller. The caller's `exp_ptr` and `exp_stamp` receive no updates — the actual value that prevented the CAS is discarded.

---

## Code Evidence

Line 1: static inline bool sp_cmpxchg(stamped_ptr_t *a,
Line 2:                         void *exp_ptr, uint8_t exp_stamp,
Line 3:                         void *new_ptr, uint8_t new_stamp)
Line 4: {
Line 5:     uintptr_t exp = sp_encode(exp_ptr, exp_stamp);
Line 6:     uintptr_t val = sp_encode(new_ptr, new_stamp);
Line 7:     return atomic_compare_exchange_strong_explicit(
Line 8:         a, &exp, val, memory_order_seq_cst, memory_order_seq_cst);
Line 9: }

The local `exp` variable IS modified by `atomic_compare_exchange_strong_explicit` on failure (it receives the actual value of `*a`), but lines 5–9 contain no code to write `sp_addr(exp)` back to the caller through `exp_ptr` or `sp_stamp(exp)` through `exp_stamp`.

---

## Trigger Condition

The specification requires that when the CAS fails (the current value of `*a` does not equal `sp_encode(exp_ptr, exp_stamp)`), the function must write the pointer portion of the actual `*a` into `*exp_ptr` and the stamp portion into `*exp_stamp`, then return `false`. The implementation only performs the CAS and discards the actual value stored in the local `exp` variable. It never writes anything to the caller's locations that `exp_ptr` points to or that `exp_stamp` would point to. Therefore, the on-failure updates mandated by the specification are absent. A concrete counterexample exists: whenever the CAS fails, the returned `false` is not accompanied by the required updates, making the behavior deviate from the specification.

---

## How to trigger the bug

Call `sp_cmpxchg` with expected pointer and stamp values that do NOT match the current value of `*a`. The CAS will fail and return `false`, but the function does not communicate the actual value of `*a` back to the caller — the expected values remain unchanged.

### Inputs

| Parameter | Value |
|-----------|-------|
| `*a` | `sp_encode(real_ptr, 3)` where `real_ptr` is a 16-byte-aligned malloc'd pointer |
| `exp_ptr` | a different 16-byte-aligned pointer (≠ real_ptr) |
| `exp_stamp` | `5` (≠ 3) |
| `new_ptr` | any 16-byte-aligned pointer |
| `new_stamp` | `0` |

### Expected (spec-correct) Output

`return false`, and after the call:
- `exp_ptr` (pointer available to caller) reflects `real_ptr` (the actual pointer in `*a`)
- `exp_stamp` reflects `3` (the actual stamp in `*a`)

### Actual (buggy) Output

`return false`, but `exp_ptr` and `exp_stamp` are **unchanged** — the actual value of `*a` is discarded.

### How to Reproduce

1. Navigate to the repo root.
2. Run the following snippet (uses the package entry point):

```c
#include "src/unbounded_queue.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>

int main(void)
{
    stamped_ptr_t target;

    void *real_ptr = malloc(UQUEUE_ALIGN);
    void *exp_ptr  = malloc(UQUEUE_ALIGN);
    void *new_ptr  = malloc(UQUEUE_ALIGN);
    assert(real_ptr && exp_ptr && new_ptr);

    uintptr_t init_val = sp_encode(real_ptr, 3);
    atomic_store_explicit(&target, init_val, memory_order_seq_cst);

    uint8_t exp_stamp = 5;
    bool result = sp_cmpxchg(&target, exp_ptr, exp_stamp,
                              new_ptr, 0);
    // result == false (CAS mismatch)
    // exp_ptr is still the original value, NOT real_ptr
    // exp_stamp is still 5, NOT 3
    // → spec violation: on-failure updates are absent

    printf("result: %s\n", result ? "true" : "false");
    printf("exp_ptr unchanged? %s\n", exp_ptr != real_ptr ? "yes (BUG)" : "no");
    printf("exp_stamp unchanged? %s\n", exp_stamp != 3 ? "yes (BUG)" : "no");

    free(real_ptr); free(exp_ptr); free(new_ptr);
    return 0;
}
// actual (buggy) output: exp_ptr unchanged, exp_stamp unchanged
// expected (correct) output: exp_ptr updated to real_ptr, exp_stamp updated to 3
```

---

## Probe Script

```c
#include "src/unbounded_queue.h"
#include <stdio.h>
#include <stdlib.h>
#include <assert.h>

int main(void)
{
    stamped_ptr_t target;

    void *real_ptr = malloc(UQUEUE_ALIGN);
    void *exp_ptr  = malloc(UQUEUE_ALIGN);
    void *new_ptr  = malloc(UQUEUE_ALIGN);
    assert(real_ptr && exp_ptr && new_ptr);

    /* store a known value into target: real_ptr with stamp 3 */
    uintptr_t init_val = sp_encode(real_ptr, 3);
    atomic_store_explicit(&target, init_val, memory_order_seq_cst);

    /* call sp_cmpxchg with wrong expected: exp_ptr+5, not real_ptr+3 */
    uint8_t exp_stamp = 5;
    uint8_t new_stamp = 0;

    bool result = sp_cmpxchg(&target, exp_ptr, exp_stamp,
                              new_ptr, new_stamp);

    int bug_confirmed = 0;

    if (result == false) {
        /*
         * Spec claims: on failure, *exp_ptr should be updated to sp_addr(*a)
         * (= real_ptr), and *exp_stamp should be sp_stamp(*a) (= 3).
         *
         * But exp_ptr is void* (by-value) and exp_stamp is uint8_t (by-value),
         * so the function CANNOT update them.  The actual value of *a is lost.
         * We confirm the bug by verifying neither was updated.
         */
        if (exp_ptr != real_ptr && exp_stamp != 3) {
            bug_confirmed = 1;
        }
    }

    if (bug_confirmed) {
        printf("CONFIRMED — sp_cmpxchg does not update expected values on CAS failure\n");
        printf("  exp_ptr: %p (should be: %p)\n", (void *)exp_ptr, (void *)real_ptr);
        printf("  exp_stamp: %u (should be: %u)\n", (unsigned)exp_stamp, 3U);
    } else {
        printf("NOT CONFIRMED\n");
    }

    free(real_ptr);
    free(exp_ptr);
    free(new_ptr);
    return 0;
}
```

### Probe Output

```
CONFIRMED — sp_cmpxchg does not update expected values on CAS failure
  exp_ptr: 0x265902c0 (should be: 0x265902a0)
  exp_stamp: 5 (should be: 3)
```
