# jemalloc SVF/MHP Stress Seeds

This file tracks the first jemalloc tests we will use as seed programs for the
SVF-backed MHP experiment. The goal is not to run jemalloc's whole stress suite
inside SVF at once; it is to start with small, explainable entry programs whose
call paths exercise allocator concurrency mechanisms.

## Selection Criteria

- Has a clear allocator entry path, preferably through public jemalloc APIs.
- Reaches shared allocator state such as arenas, bins, tcaches, large extents,
  background-thread state, or mallctl state.
- Can be wrapped in a small pthread harness if the original test is a serial
  microbenchmark.
- Avoids the PA trace microbenchmark initially because it has large file-input
  and custom PA infrastructure that will complicate the first bitcode target.

## First Batch

| Priority | Source | Seed functions / tests | Why it is useful | Harness need |
|---|---|---|---|---|
| 1 | `test/unit/arenas_management.c` | `test_thread_migrate_arena`, `migrate_worker`, `test_arena_cleanup`, `arena_cleanup_worker`, `test_iarena_cleanup`, `iarena_cleanup_worker` | Already creates worker threads via `thd_create`, touches arena assignment, `nthreads`, tcache reassociation, mallctl stats, and atomic handshakes. Best sanity case for SVF MHP. | Use mostly as-is. |
| 2 | `test/stress/microbench.c` | `malloc_free`, `mallocx_free`, `malloc_dallocx`, `malloc_sdallocx`, `malloc_sallocx_free` | Covers public allocation/deallocation API variants and the small-object fast path. Good as thread-body functions in a two-thread harness. | Wrap two or more functions in pthread workers. |
| 3 | `test/stress/large_microbench.c` | `large_mallocx_free`, `small_mallocx_free` | Contrasts large allocation path with small allocation path; large path reaches `arena->large_mtx` and page allocator layers. | Wrap both functions as concurrent workers. |
| 4 | `test/stress/fill_flush.c` | `array_alloc_dalloc_small`, `item_alloc_dalloc_small`, `array_alloc_dalloc_large`, `item_alloc_dalloc_large` | Forces repeated alloc/free and tcache fill/flush behavior; useful for bin/tcache/large interactions. | Reduce loop counts and wrap workers. |
| 5 | `test/unit/background_thread.c` and `test/unit/background_thread_enable.c` | `test_background_thread_ctl`, `test_background_thread_running`, `test_deferred`, `test_max_background_threads` | Exercises background-thread enable/disable, thread state, mallctl control paths, and arena creation. This is valuable but more complex than the first batch. | Use after the basic SVF pipeline works. |
| Later | `test/stress/mallctl.c` | `mallctl_short`, `mallctlbymib_short`, `mallctl_long`, `mallctlbymib_long` | Mostly serial control-plane reads; useful for mallctl state and stats locks, but weaker for allocator data races unless paired with concurrent allocation workers. | Pair with allocation worker. |
| Later | `test/stress/pa/pa_microbench.c` | PA trace driver | Directly exercises PA/HPA internals, but has heavy trace input and custom infrastructure. Keep for a later targeted PA/HPA experiment. | Needs a custom reduced harness. |

## Initial SVF Harness Shapes

### Small API Pair

Use functions from `test/stress/microbench.c` as thread bodies:

```c
void *t_malloc_free(void *arg) {
    for (int i = 0; i < 2; i++) {
        malloc_free();
    }
    return NULL;
}

void *t_mallocx_sdallocx(void *arg) {
    for (int i = 0; i < 2; i++) {
        malloc_sdallocx();
    }
    return NULL;
}
```

Expected MHP surface:

- public API path: `malloc` / `mallocx` / `free` / `sdallocx`
- tcache local accesses
- arena/bin refill and flush paths when tcache misses

### Small vs Large Pair

Use `test/stress/large_microbench.c`:

```c
void *t_large(void *arg) {
    large_mallocx_free();
    return NULL;
}

void *t_small(void *arg) {
    small_mallocx_free();
    return NULL;
}
```

Expected MHP surface:

- small bin path
- large allocation path
- `arena->large_mtx`
- PA/PAC extent allocation/deallocation

### Arena Migration Sanity

Use `test/unit/arenas_management.c` directly first. It already creates threads
and has atomic coordination between the main thread and worker.

Expected MHP surface:

- `thd_create` -> `pthread_create`
- `migrate_worker`
- `thread_migrate_arena`
- arena `nthreads` counters
- tcache reassociation and flushing

## Notes

- The stress microbench files are serial by design. For MHP they should be
  treated as reusable thread-body libraries, not as complete concurrent tests.
- Loop counts should be reduced for bitcode/SVF experiments. MHP is structural,
  so two iterations are usually enough to preserve allocation/free patterns.
- The first pass should report function-level MHP and access-pair candidates.
  Source-line precise race candidates can come after we have stable bitcode.
