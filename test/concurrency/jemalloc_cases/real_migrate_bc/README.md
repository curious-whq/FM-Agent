# real_migrate_bc — REAL jemalloc arena_migrate verified under GenMC

Verifies the **real** `arena_migrate()` from `third/jemalloc/src/arenas_management.c`
(plus verbatim `arena_nthreads_*` from `src/arena.c`) through the
bitcode-linking path (clang -> .bc -> llvm-link -> GenMC). No GenMC runtime
extension required.

## What is real vs modeled

| Piece | Source |
|---|---|
| `arena_migrate` body (nthreads dec/inc, tsd reassociation, decay decision) | real `src/arenas_management.c` |
| `arena_nthreads_dec/inc/get` | real `src/arena.c` (verbatim) |
| `tsd_arena_set/get` (inline) | real `include/.../tsd.h` macro-generated accessors |
| `background_thread_enabled` (inline) | real `background_thread_inlines.h` |
| tsd storage | 2 plain globals `g_tsd[2]` (thread-local in jemalloc too) |
| `arena_decay()` | stub: records the decision (purge action abstracted) |
| unreferenced globals of the linked file | address-only stubs with real types |

## Results

- **Baseline (real code): 24 complete executions, no violation** — the real
  migration protocol is correct in the bounded double-migration scenario.
- **Mutation: drop `arena_nthreads_inc`** — caught (Safety violation). The
  path detects real-code faults.
- **Mutation: move `tsd_arena_set` before the accounting** — NOT caught.
  Honest finding: in this 2-migrator scenario no thread dereferences the old
  arena after migration, so the reordering is unobservable. Catching it needs
  a scenario where a thread uses its (stale) tsd between the dec and the
  reassociation — a 3-thread or asymmetric-migration harness.

## Notes on the harness

- Each thread migrates its OWN tsd (as in jemalloc); both share old/new arenas.
- The decay decision (`nthreads_get == 0 && !background_thread_enabled`) is
  the real code; only the decay *action* is stubbed.
- GenMC resolves module globals eagerly, so every `extern` global referenced
  by the linked real file needs storage with its real declared type
  (see harness.c).

Run:
    uv run python tools/genmc/run_real_bc.py \
        --src third/jemalloc/src/arenas_management.c \
              test/concurrency/jemalloc_cases/real_migrate_bc/real_nthreads.c \
        --harness test/concurrency/jemalloc_cases/real_migrate_bc/harness.c \
        --include third/jemalloc/include \
        "--cflags=-DJEMALLOC_NO_PRIVATE_NAMESPACE"
