#include <pthread.h>
#include <assert.h>
#include <stdatomic.h>
static atomic_bool flag = false;
static void *producer(void *a) {
    (void)a;
    atomic_store_explicit(&flag, true, memory_order_relaxed);
    return NULL;
}
static void *consumer(void *a) {
    (void)a;
    assert(atomic_load_explicit(&flag, memory_order_relaxed));
    return NULL;
}
int main(void) {
    pthread_t p, c;
    pthread_create(&p, NULL, producer, NULL);
    pthread_create(&c, NULL, consumer, NULL);
    pthread_join(p, NULL);
    pthread_join(c, NULL);
    return 0;
}
