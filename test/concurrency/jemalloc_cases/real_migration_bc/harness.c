/* Harness: two threads migrate off old_arena onto new_arena, using the REAL
 * jemalloc arena_t and arena_nthreads_* linked in as bitcode. Uses GenMC's
 * direct __VERIFIER_* thread API (no runtime extension needed). */
#include <assert.h>
#include "jemalloc/internal/jemalloc_preamble.h"
#include "jemalloc/internal/arena.h"

typedef void *(*__fm_routine)(void *);
extern int __VERIFIER_thread_create(const void *attr, __fm_routine start, void *arg);
extern void *__VERIFIER_thread_join(unsigned long th);

static arena_t g_old;
static arena_t g_new;

static void *
migrator(void *arg) {
    (void)arg;
    arena_nthreads_inc(&g_new, false);
    arena_nthreads_dec(&g_old, false);
    return NULL;
}

int
main(void) {
    unsigned long t1, t2;
    atomic_store_u(&g_old.nthreads[0], 2, ATOMIC_RELAXED);
    atomic_store_u(&g_new.nthreads[0], 0, ATOMIC_RELAXED);
    t1 = __VERIFIER_thread_create(NULL, migrator, NULL);
    t2 = __VERIFIER_thread_create(NULL, migrator, NULL);
    __VERIFIER_thread_join(t1);
    __VERIFIER_thread_join(t2);
    assert(atomic_load_u(&g_old.nthreads[0], ATOMIC_RELAXED) == 0);
    assert(atomic_load_u(&g_new.nthreads[0], ATOMIC_RELAXED) == 2);
    return 0;
}
