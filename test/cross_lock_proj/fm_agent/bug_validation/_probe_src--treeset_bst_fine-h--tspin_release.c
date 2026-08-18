#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include "../../src/treeset_bst_fine.h"

tspin_t lock;
int shared_data = 0;

void *thread_writer(void *arg) {
    (void)arg;
    tspin_acquire(&lock);
    shared_data = 42;
    tspin_release(&lock);
    return NULL;
}

void *thread_reader(void *arg) {
    (void)arg;
    tspin_acquire(&lock);
    assert(shared_data == 42);
    tspin_release(&lock);
    return NULL;
}

int main(void) {
    tspin_init(&lock);
    pthread_t tw, tr;
    pthread_create(&tw, NULL, thread_writer, NULL);
    pthread_create(&tr, NULL, thread_reader, NULL);
    pthread_join(tw, NULL);
    pthread_join(tr, NULL);
    return 0;
}
