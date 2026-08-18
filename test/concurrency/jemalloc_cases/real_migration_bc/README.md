# real_migration_bc

REAL jemalloc code verified via the **bitcode-linking path** (no GenMC runtime
extension):

- `real_nthreads.c` — verbatim `arena_nthreads_inc/dec/get` from
  `third/jemalloc/src/arena.c`, compiled with clang to bitcode.
- `harness.c` — drives the REAL functions through GenMC's direct
  `__VERIFIER_thread_create/join` API (runtime symbols are resolved from the
  linked bitcode; pthread_* wrappers are NOT needed).
- `assert_stub.c` (tools/genmc/) — routes glibc `__assert_fail` to
  `__VERIFIER_assert_fail` so asserts in the linked bitcode are safety checks.

Run:
    uv run python tools/genmc/run_real_bc.py \
        --src test/concurrency/jemalloc_cases/real_migration_bc/real_nthreads.c \
        --harness test/concurrency/jemalloc_cases/real_migration_bc/harness.c \
        --include third/jemalloc/include \
        --cflags -DJEMALLOC_NO_PRIVATE_NAMESPACE

Expected: success, complete executions explored >= 2.
