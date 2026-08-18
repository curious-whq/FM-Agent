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
