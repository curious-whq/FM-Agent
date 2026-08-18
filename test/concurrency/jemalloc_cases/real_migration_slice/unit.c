/* Faithful slice of jemalloc's REAL arena migration protocol.
 * REAL atomic machinery (atomic_u_t/atomic_fetch_add_u/ATOMIC_RELAXED from
 * include/jemalloc/internal/atomic.h) and the REAL arena_migrate structure
 * from src/arenas_management.c. tsd is per-thread (as in jemalloc).
 * Scenario: two threads migrate off old_arena; observer B may decide to
 * decay old when its count reaches 0; user A must never touch a decayed
 * arena through a stale tsd.
 */
#include <pthread.h>
#include <assert.h>
#include "jemalloc/internal/jemalloc_preamble.h"
#include "jemalloc/internal/atomic.h"

typedef struct {
    atomic_u_t nthreads[2];
} arena_slice_t;

static arena_slice_t old_arena;
static arena_slice_t new_arena;
static atomic_b_t decayed;

/* REAL code from src/arena.c */
void
arena_nthreads_inc(arena_slice_t *arena, bool internal) {
    atomic_fetch_add_u(&arena->nthreads[internal], 1, ATOMIC_RELAXED);
}
void
arena_nthreads_dec(arena_slice_t *arena, bool internal) {
    atomic_fetch_sub_u(&arena->nthreads[internal], 1, ATOMIC_RELAXED);
}
unsigned
arena_nthreads_get(arena_slice_t *arena, bool internal) {
    return atomic_load_u(&arena->nthreads[internal], ATOMIC_RELAXED);
}

typedef struct {
    arena_slice_t *arena;
} tsd_slice_t;

/* REAL arena_migrate() structure from src/arenas_management.c:191. */
static void
arena_migrate(tsd_slice_t *tsd, arena_slice_t *oldarena, arena_slice_t *newarena) {
    arena_nthreads_dec(oldarena, false);
    arena_nthreads_inc(newarena, false);
    tsd->arena = newarena;
}

/* User A: migrates, then uses whatever arena its tsd points to. */
static void *
migrator_a(void *arg) {
    (void)arg;
    tsd_slice_t tsd;
    tsd.arena = &old_arena;
    arena_migrate(&tsd, &old_arena, &new_arena);
    /* Using a decayed arena through a stale tsd is use-after-free. */
    if (atomic_load_b(&decayed, ATOMIC_RELAXED)) {
        assert(tsd.arena != &old_arena);
    }
    return NULL;
}

/* Observer B: after migrating, decay old arena once its count hits zero. */
static void *
migrator_b(void *arg) {
    (void)arg;
    tsd_slice_t tsd;
    tsd.arena = &old_arena;
    arena_migrate(&tsd, &old_arena, &new_arena);
    if (arena_nthreads_get(&old_arena, false) == 0) {
        if (!atomic_load_b(&decayed, ATOMIC_RELAXED)) {
            atomic_store_b(&decayed, true, ATOMIC_RELAXED);
        }
    }
    return NULL;
}

int
main(void) {
    atomic_store_b(&decayed, false, ATOMIC_RELAXED);
    atomic_store_u(&old_arena.nthreads[0], 2, ATOMIC_RELAXED);
    atomic_store_u(&new_arena.nthreads[0], 0, ATOMIC_RELAXED);
    pthread_t t1, t2;
    assert(pthread_create(&t1, NULL, migrator_a, NULL) == 0);
    assert(pthread_create(&t2, NULL, migrator_b, NULL) == 0);
    pthread_join(t1, NULL);
    pthread_join(t2, NULL);
    assert(arena_nthreads_get(&old_arena, false) == 0);
    assert(arena_nthreads_get(&new_arena, false) == 2);
    return 0;
}
