#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <signal.h>
#include <string.h>

pthread_mutex_t lock_a = PTHREAD_MUTEX_INITIALIZER;
pthread_mutex_t lock_b = PTHREAD_MUTEX_INITIALIZER;
int value_a = 0;
int value_b = 0;

atomic_int phase = 0;
volatile int deadlocked = 1;

void alarm_handler(int sig) {
    (void)sig;
    if (deadlocked) {
        const char *msg = "CONFIRMED — deadlock detected: threads blocked after 2s timeout\n";
        write(STDOUT_FILENO, msg, strlen(msg));
        _exit(0);
    }
}

void *thread_ab_fn(void *arg) {
    (void)arg;
    while (atomic_load(&phase) != 1) {}
    pthread_mutex_lock(&lock_a);
    atomic_fetch_add(&phase, 1);
    while (atomic_load(&phase) != 3) {}
    pthread_mutex_lock(&lock_b);
    value_a = 100;
    value_b = 200;
    pthread_mutex_unlock(&lock_b);
    pthread_mutex_unlock(&lock_a);
    return NULL;
}

void *thread_ba_fn(void *arg) {
    (void)arg;
    while (atomic_load(&phase) != 2) {}
    pthread_mutex_lock(&lock_b);
    atomic_fetch_add(&phase, 1);
    while (atomic_load(&phase) != 5) {}
    pthread_mutex_lock(&lock_a);
    value_b = 300;
    value_a = 400;
    pthread_mutex_unlock(&lock_a);
    pthread_mutex_unlock(&lock_b);
    return NULL;
}

int main(void) {
    pthread_t t_ab, t_ba;

    signal(SIGALRM, alarm_handler);
    alarm(2);

    pthread_create(&t_ab, NULL, thread_ab_fn, NULL);
    pthread_create(&t_ba, NULL, thread_ba_fn, NULL);

    usleep(10000);
    atomic_store(&phase, 1);
    while (atomic_load(&phase) != 2) {}
    usleep(10000);
    atomic_store(&phase, 3);
    while (atomic_load(&phase) != 4) {}
    usleep(10000);
    atomic_store(&phase, 5);

    pthread_join(t_ab, NULL);
    pthread_join(t_ba, NULL);

    deadlocked = 0;
    printf("NOT CONFIRMED — both threads completed: value_a=%d, value_b=%d\n", value_a, value_b);
    return 0;
}
