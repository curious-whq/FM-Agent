#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include "../../src/unbounded_queue.h"
#include "../../src/unbounded_queue.c"

static uqueue_t q;
static uqueue_node_t node __attribute__((aligned(UQUEUE_ALIGN)));

void *thread_enqueuer(void *arg) {
    (void)arg;
    uqueue_enq(&q, &node, (void *)0x1234);
    return NULL;
}

void *thread_dequeuer(void *arg) {
    (void)arg;
    void *data = uqueue_deq(&q, NULL, NULL);
    if (data != NULL)
        assert(data == (void *)0x1234);
    return NULL;
}

int main(void) {
    uqueue_init(&q);

    pthread_t te, td;
    pthread_create(&td, NULL, thread_dequeuer, NULL);
    pthread_create(&te, NULL, thread_enqueuer, NULL);
    pthread_join(te, NULL);
    pthread_join(td, NULL);
    return 0;
}
