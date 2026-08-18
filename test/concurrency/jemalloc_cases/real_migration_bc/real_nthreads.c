/* VERBATIM real jemalloc code (src/arena.c) for nthreads accounting. */
#include "jemalloc/internal/jemalloc_preamble.h"
#include "jemalloc/internal/arena.h"

void
arena_nthreads_inc(arena_t *arena, bool internal) {
	atomic_fetch_add_u(&arena->nthreads[internal], 1, ATOMIC_RELAXED);
}

void
arena_nthreads_dec(arena_t *arena, bool internal) {
	atomic_fetch_sub_u(&arena->nthreads[internal], 1, ATOMIC_RELAXED);
}

unsigned
arena_nthreads_get(const arena_t *arena, bool internal) {
	return atomic_load_u(&arena->nthreads[internal], ATOMIC_RELAXED);
}
