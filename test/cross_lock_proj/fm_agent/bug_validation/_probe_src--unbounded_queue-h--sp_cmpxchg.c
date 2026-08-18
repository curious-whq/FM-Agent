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
