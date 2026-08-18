#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include "../../src/treeset_bst_fine.h"

#include "../../src/treeset_bst_fine.c"

bst_t t;

void *thread_remove(void *arg)
{
    (void)arg;
    bool removed = bst_remove(&t, 30);
    assert(removed);
    return NULL;
}

void *thread_contains(void *arg)
{
    (void)arg;
    bool found = bst_contains(&t, 10);
    (void)found;
    return NULL;
}

int main(void)
{
    bst_init(&t);
    bst_add(&t, 50);
    bst_add(&t, 30);
    bst_add(&t, 10);
    bst_add(&t, 70);

    pthread_t tr, tc;
    pthread_create(&tr, NULL, thread_remove, NULL);
    pthread_create(&tc, NULL, thread_contains, NULL);
    pthread_join(tr, NULL);
    pthread_join(tc, NULL);

    bst_destroy(&t);
    return 0;
}
