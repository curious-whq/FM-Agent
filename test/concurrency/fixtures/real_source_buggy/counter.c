#include <stdatomic.h>

static _Atomic int counter;

void counter_reset(void) {
    atomic_store_explicit(&counter, 0, memory_order_relaxed);
}

/* Deliberately broken atomicity: two threads can both read 0 and both write 1. */
void counter_increment(void) {
    int old = atomic_load_explicit(&counter, memory_order_relaxed);
    atomic_store_explicit(&counter, old + 1, memory_order_relaxed);
}

int counter_read(void) {
    return atomic_load_explicit(&counter, memory_order_relaxed);
}
