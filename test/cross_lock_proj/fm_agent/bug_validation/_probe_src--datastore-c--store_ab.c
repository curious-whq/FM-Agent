#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <signal.h>
#include <unistd.h>
#include "../../src/datastore.h"

static volatile int t1_ready = 0;
static volatile int t2_ready = 0;
static volatile int go = 0;

void timeout_handler(int sig) {
    (void)sig;
    printf("CONFIRMED — deadlock detected: store_ab and store_ba deadlocked when called concurrently\n");
    _exit(0);
}

void *call_store_ab(void *arg) {
    (void)arg;
    t1_ready = 1;
    while (!go) { }
    store_ab(1, 2);
    return NULL;
}

void *call_store_ba(void *arg) {
    (void)arg;
    t2_ready = 1;
    while (!go) { }
    store_ba(3, 4);
    return NULL;
}

int main(void) {
    int i;
    for (i = 0; i < 100; i++) {
        pthread_t t1, t2;
        t1_ready = 0;
        t2_ready = 0;
        go = 0;

        pthread_create(&t1, NULL, call_store_ab, NULL);
        pthread_create(&t2, NULL, call_store_ba, NULL);

        while (!t1_ready || !t2_ready) { }

        signal(SIGALRM, timeout_handler);
        alarm(1);
        go = 1;

        pthread_join(t1, NULL);
        pthread_join(t2, NULL);
        alarm(0);
    }
    printf("NOT CONFIRMED — ran %d iterations without deadlock\n", i);
    return 0;
}
