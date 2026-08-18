# real_migration_slice

Faithful slice of jemalloc's REAL arena-migration protocol:

- REAL atomic machinery: `atomic_u_t`, `atomic_fetch_add_u`,
  `atomic_load_u`, `ATOMIC_RELAXED` from
  `third/jemalloc/include/jemalloc/internal/atomic.h` (compiled through the
  REAL `jemalloc_preamble.h` under GenMC's runtime).
- REAL code transcribed from jemalloc 5.3.1:
  - `arena_nthreads_inc/dec/get` — src/arena.c (verbatim bodies)
  - `arena_migrate` structure — src/arenas_management.c:191 (tsd modeled as
    per-thread local, decay action replaced by a flag + assertion)
- Scenario: two threads migrate off `old_arena`; an observer may decay old
  once its nthreads count reaches zero; a user thread must never touch a
  decayed arena through a stale tsd.

GenMC (rc11): 10 complete executions, no violation — the real migration
pattern is verified correct in this bounded double-migration scenario.

This case is the bridge between the protocol models (arena_migration,
lifecycle_cleanup, tcache_transfer) and real jemalloc code. The compile
recipe (GenMC + real jemalloc headers) is:

    -std=gnu11 -D_GNU_SOURCE -DJEMALLOC_NO_PRIVATE_NAMESPACE
    -D_BITS_PTHREADTYPES_COMMON_H -D_BITS_PTHREADTYPES_ARCH_H
    -D__have_pthread_attr_t -I third/jemalloc/include
