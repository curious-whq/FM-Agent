#include <pthread.h>
#include "datastore.h"

pthread_mutex_t lock_a = PTHREAD_MUTEX_INITIALIZER;
pthread_mutex_t lock_b = PTHREAD_MUTEX_INITIALIZER;
int value_a = 0;
int value_b = 0;

void store_ab(int a, int b) {
    pthread_mutex_lock(&lock_a);
    pthread_mutex_lock(&lock_b);
    value_a = a;
    value_b = b;
    pthread_mutex_unlock(&lock_b);
    pthread_mutex_unlock(&lock_a);
}

void store_ba(int b, int a) {
    pthread_mutex_lock(&lock_b);
    pthread_mutex_lock(&lock_a);
    value_b = b;
    value_a = a;
    pthread_mutex_unlock(&lock_a);
    pthread_mutex_unlock(&lock_b);
}
