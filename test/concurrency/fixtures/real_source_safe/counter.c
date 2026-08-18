#include <stdatomic.h>

static _Atomic int counter;

void counter_reset(void) {
    atomic_store_explicit(&counter, 0, memory_order_relaxed);
}

void counter_increment(void) {
    atomic_fetch_add_explicit(&counter, 1, memory_order_relaxed);
}

int counter_read(void) {
    return atomic_load_explicit(&counter, memory_order_relaxed);
}
