# real_migrate_asym — real arena_migrate + real decay decision, 2 threads

The REAL `arena_migrate()` (src/arenas_management.c) runs on the migrator
thread; the main thread runs the REAL decay decision on the old arena
(an arena with zero threads and no background threads is decayed). This is
exactly what real jemalloc does: `arena_migrate` decays `oldarena` once its
nthreads count reaches zero.

## Results

- **Baseline: 4 complete executions, no violation.**
- **Mutant M1 (drop `arena_nthreads_dec`)**: caught — final old count != 0.
- **Mutant M2 (reorder `tsd_arena_set` before the accounting)**: NOT caught —
  and this is CORRECT. Under real jemalloc semantics only the old arena is
  decayed; new is never concurrently decayed during migration, so publishing
  the tsd earlier is unobservable in this scenario. A scenario that decays
  `new` (e.g. concurrent `arena_reset` on the target arena) would expose it,
  but that is not current jemalloc behavior.

## GenMC bitcode-path limitations discovered

1. **Thread args / `__VERIFIER_thread_self` are not propagated reliably**
   in `.bc` input mode: two threads spawned with different `arg` values both
   observed the first thread's value (verified with a minimal repro). Use
   at most 2 threads with distinct roles, or keep threads symmetric.
2. **Ordinary (non-atomic) stores are materialized symbolically**: reading a
   plain variable written by another thread yields a symbolic value, and
   pointer-equality assertions on it become undecidable (both branches
   explored). tsd's plain `arena` field is exactly this case — do not assert
   on `tsd_arena_get()` results across threads; assert protocol invariants
   (counts, flags) instead, with atomic flags where a fact must cross
   threads.
3. **`memset` on static arrays is symbolic**: initialize with concrete
   stores, or write through accessors in the owning thread.
4. **`-disable-ipr -disable-sr`** silence unordered-write / symmetry
   warnings that GenMC otherwise reports as errors on shared write flags;
   prefer single-writer flags to avoid the noise.

## What this scenario adds to the suite

- `real_migrate_bc`: migration correctness (2 symmetric migrators, 24 execs).
- `real_migrate_asym`: migration + decay-decision race safety (4 execs),
  with two real-source mutants (inc/dec dropped) both killed.

Run:
    uv run python tools/genmc/run_real_bc.py \
        --src third/jemalloc/src/arenas_management.c \
              test/concurrency/jemalloc_cases/real_migrate_asym/real_nthreads.c \
        --harness test/concurrency/jemalloc_cases/real_migrate_asym/harness.c \
        --include third/jemalloc/include \
        "--cflags=-DJEMALLOC_NO_PRIVATE_NAMESPACE"
