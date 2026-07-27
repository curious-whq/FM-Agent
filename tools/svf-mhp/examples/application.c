#include <pthread.h>

static void left_leaf(void) {}
static void right_leaf(void) {}

static void *left_worker(void *unused) {
    (void)unused;
    left_leaf();
    return 0;
}

static void *right_worker(void *unused) {
    (void)unused;
    right_leaf();
    return 0;
}

int main(void) {
    pthread_t left;
    pthread_t right;
    void *(*left_entry)(void *) = left_worker;
    pthread_create(&left, 0, left_entry, 0);
    pthread_create(&right, 0, right_worker, 0);
    pthread_join(left, 0);
    pthread_join(right, 0);
    return 0;
}
