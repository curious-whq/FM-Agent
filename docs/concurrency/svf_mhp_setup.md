# SVF MHP Setup Plan

This document describes the SVF backend and the jemalloc calibration case. The
project-level research questions, generality boundary, case-study design, and
evaluation plan are defined in `docs/concurrency/research_plan.md`.

FM-Agent's concurrency branch uses SVF as an external MHP backend. The current
goal is to produce a JSON fact file that can later drive concurrency-slice
ranking and GenMC harness generation.

## Why SVF

SVF already has the pieces we need:

- `MTA`: multithreaded analysis driver
- `MHP`: `mayHappenInParallelInst(...)`
- `TCT`: thread creation tree
- `ThreadCallGraph`: thread-aware call graph
- `LockAnalysis`: common-lock filtering
- Andersen pointer analysis for alias queries

SVF's stock MTA race detector performs the core filtering shape we want:

```text
load/store pair
  -> mayHappenInParallelInst
  -> pointer alias
  -> not protected by a common lock
```

## Integration Shape

```text
target.bc
  -> fm-svf-mhp
  -> svf_mhp.json
  -> FM-Agent concurrency slice ranking
  -> GenMC harness synthesis/checking
```

FM-Agent does not import SVF. It invokes an executable through
`src.concurrency.svf_mhp`.

## Build

```bash
tools/svf-mhp/scripts/fetch_svf.sh /tmp/SVF
export Z3_DIR=/path/to/z3
tools/svf-mhp/scripts/build_adapter.sh /tmp/SVF /tmp/SVF-fm-build
export SVF_FM_SVF_MHP_BIN=/tmp/SVF-fm-build/bin/fm-svf-mhp
```

Smoke test with an existing bitcode file:

```bash
python -m src.concurrency.svf_mhp target.bc --stock-mta
python -m src.concurrency.svf_mhp target.bc --out svf_mhp.json --max-pairs 100
```

Use the clang/llvm-link that belongs to the LLVM version SVF was built with.
Mixing producer and consumer versions can turn bitcode loading into a false
blocker. `build_adapter.sh` deliberately uses the system `llvm-config`, rather
than downloading SVF's default LLVM toolchain:

```bash
clang --version
llvm-link --version
llvm-config --version
```

## Reproducible arenas_management Baseline

Given the existing LLVM 18 slice bitcode:

```bash
export SVF_FM_SVF_MHP_BIN=/tmp/SVF-fm-build/bin/fm-svf-mhp
python -m src.concurrency.svf_mhp \
  third/jemalloc/fm_agent/svf_mhp/arenas_management.slice.bc \
  --out third/jemalloc/fm_agent/svf_mhp/arenas_management.baseline.json \
  --max-pairs 100 --timeout 300

python tools/svf-mhp/scripts/validate_result.py \
  third/jemalloc/fm_agent/svf_mhp/arenas_management.baseline.json \
  --expect-thread-entry migrate_worker \
  --expect-thread-entry arena_cleanup_worker \
  --expect-thread-entry iarena_cleanup_worker
```

The validation requires every candidate access to have a containing function.
It allows a bounded fraction of missing line locations because LLVM may omit
`!dbg` metadata on compiler-generated argument and temporary stores; the adapter
records `source_loc_origin` and does not invent a source line.

For property-guided discovery, restrict expensive MHP queries to pairs where at
least one access matches a scenario term. The other side remains unrestricted,
so conflicts with non-focused callees are still considered:

```bash
python -m src.concurrency.svf_mhp \
  third/jemalloc/fm_agent/svf_mhp/arenas_management.slice.bc \
  --out third/jemalloc/fm_agent/svf_mhp/arena_migration.focused.svf_mhp.json \
  --max-pairs 300 \
  --focus migrate --focus arena_nthreads --focus tcache_arena

python -m src.concurrency.slice_ranker \
  third/jemalloc/fm_agent/svf_mhp/arena_migration.focused.svf_mhp.json \
  --scenario docs/concurrency/scenarios/jemalloc_arena_migration.json \
  --source-root third/jemalloc \
  --out third/jemalloc/fm_agent/concurrency/slices/arena_migration.concurrency_slice.json
```

The arena-migration result currently has 145 MHP+alias pairs, all of which are
filtered as stack-only targets. The resulting zero race candidates are therefore
intentional, not evidence that the migration protocol is sequential. The
generated slice keeps the resolved `thd_create -> migrate_worker` edge and ten
validated property-defined protocol locations.

Validate this intentionally empty candidate set with an explicit opt-in:

```bash
uv run python tools/svf-mhp/scripts/validate_result.py \
  third/jemalloc/fm_agent/svf_mhp/arena_migration.focused.svf_mhp.json \
  --expect-thread-entry migrate_worker --allow-empty-candidates
```

## Evidence Layers

The slice keeps three evidence layers distinct:

1. SVF thread topology establishes possible parallel execution and resolves
   indirect pthread entry points.
2. SVF MHP, alias, points-to classification, and locksets identify unprotected
   non-atomic shared-access candidates. Stack-only pairs are rejected.
3. Property-defined protocol seeds identify the expected atomic state
   transitions even when layer 2 is empty.

Layer 3 is not yet a model-checking proof. The next backend must extract LLVM
`load atomic`, `store atomic`, `atomicrmw`, and `cmpxchg` events from those
seeds, attribute inline clones to canonical jemalloc functions, and lower the
result into a GenMC harness.

The first atomic-event extractor is available as:

```bash
uv run python -m src.concurrency.atomic_events \
  third/jemalloc/fm_agent/svf_mhp/arenas_management.slice.bc \
  --scenario docs/concurrency/scenarios/jemalloc_arena_migration.json \
  --out third/jemalloc/fm_agent/concurrency/arena_migration.atomic_events.json
```

It follows bounded direct call chains from scenario `atomic_roots`, groups the
atomic instructions retained in each generic wrapper, and separately recovers
constant jemalloc memory-order arguments at call sites. On the current slice it
recovers relaxed `nthreads` load/add/sub events and acquire/release test
handshake events. This distinction matters because an `-O0` wrapper contains
lowered branches for several orders even when its caller requests only one.

## First GenMC Harness

The first property harness is
`third/jemalloc/fm_agent/concurrency/harnesses/arena_migration.genmc.c`. It
models the evidence-backed relaxed counter transfer, release/acquire result
publication, TSD arena identity, and the active-tcache path:

```bash
uv run python main.py genmc \
  third/jemalloc/fm_agent/concurrency/harnesses/arena_migration.genmc.c \
  --memory-model rc11 --json
```

Run its non-vacuity mutation controls with:

```bash
uv run python -m tools.genmc.check_arena_migration_mutants \
  third/jemalloc/fm_agent/concurrency/harnesses/arena_migration.genmc.c \
  --out third/jemalloc/fm_agent/concurrency/harnesses/arena_migration.mutation_results.json
```

The baseline must succeed. Removing the new-arena increment, removing tcache
reassociation, or weakening the completion publication from release to relaxed
must each produce a reachable GenMC safety violation.

The wrapper writes adapter output to a temporary file and atomically replaces
the requested JSON only after successful parsing. A timeout or interrupted run
therefore cannot turn the last valid result into partial JSON.

## First jemalloc Targets

Use `docs/concurrency/jemalloc_svf_mhp_stress.md` as the seed list.

Start with:

```text
third/jemalloc/test/unit/arenas_management.c
```

because it already creates pthread-backed worker threads through jemalloc's test
`thd_create` wrapper. After that, wrap the serial stress microbench functions in
small pthread harnesses.

## Open Work

- Define the domain-independent concurrent-protocol IR and fidelity checker.
- Regenerate the calibration harness from IR rather than a hand-written model.
- Resolve indirect atomic-wrapper calls when a selected protocol requires them.
- Add debug-metadata/source attribution for lowered atomic instructions.
- Move to new protocol families before further arena-specific refinement.
