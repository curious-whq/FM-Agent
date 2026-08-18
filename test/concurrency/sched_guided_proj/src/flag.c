#include <pthread.h>
#include <stdbool.h>
#include "jemalloc/internal/jemalloc_preamble.h"
#include "jemalloc/internal/atomic.h"

static atomic_b_t flag;
static pthread_mutex_t sync_mu = PTHREAD_MUTEX_INITIALIZER;

void flag_init(void) { atomic_store_b(&flag, false, ATOMIC_RELAXED); }
void flag_publish(void) {
    pthread_mutex_lock(&sync_mu);
    atomic_store_b(&flag, true, ATOMIC_RELAXED);
    pthread_mutex_unlock(&sync_mu);
}
bool flag_observe(void) {
    pthread_mutex_lock(&sync_mu);
    pthread_mutex_unlock(&sync_mu);
    return atomic_load_b(&flag, ATOMIC_RELAXED);
}
