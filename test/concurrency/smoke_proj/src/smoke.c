/* Synthetic smoke project for the FM-Agent Stage 0 (MHP) test.
 *
 * Exercises both thread-creation shapes the static engine must find:
 *   1. a direct pthread_create with a literal entry function (`worker`);
 *   2. an interposition wrapper chain (`wrapper_create` forwards its
 *      start_routine argument to pthread_create) with entry `wrapped_worker`.
 *
 * g_counter / g_lock are declared extern in inc/smoke.h and referenced from
 * worker code (thread partition) and API code (application partition).
 */

#include <pthread.h>

#include "smoke.h"

int g_counter = 0;
pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;

static void *
worker(void *arg) {
	(void)arg;
	pthread_mutex_lock(&g_lock);
	g_counter++;
	pthread_mutex_unlock(&g_lock);
	return NULL;
}

static int
wrapper_create(pthread_t *thread, const pthread_attr_t *attr,
    void *(*start_routine)(void *), void *arg) {
	return pthread_create(thread, attr, start_routine, arg);
}

static void *
wrapped_worker(void *arg) {
	(void)arg;
	pthread_mutex_lock(&g_lock);
	g_counter += 2;
	pthread_mutex_unlock(&g_lock);
	return NULL;
}

void
spawn_worker(void) {
	pthread_t t;
	(void)pthread_create(&t, NULL, worker, NULL);
}

void
spawn_wrapped_worker(void) {
	pthread_t t;
	(void)wrapper_create(&t, NULL, wrapped_worker, NULL);
}

int
read_counter(void) {
	return g_counter;
}
