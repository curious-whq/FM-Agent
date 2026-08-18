#pragma once
#include <pthread.h>

extern pthread_mutex_t lock_a;
extern pthread_mutex_t lock_b;
extern int value_a;
extern int value_b;

void store_ab(int a, int b);
void store_ba(int b, int a);
