# FM-Agent SVF MHP Backend

This directory holds the first SVF integration experiment for FM-Agent's
concurrency branch.

SVF is intentionally treated as an external toolchain. FM-Agent calls an SVF
binary over LLVM bitcode and consumes JSON. This keeps the main Python pipeline
lightweight while still letting us use SVF's MTA/MHP/lockset analyses.

## Layout

```text
tools/svf-mhp/
  README.md
  schema/svf_mhp.schema.json
  scripts/fetch_svf.sh
  scripts/build_svf.sh
  scripts/install_adapter.sh
  src/fm_svf_mhp.cpp
```

## Expected Flow

```text
C/C++ project + pthread harness
  -> LLVM bitcode
  -> fm-svf-mhp target.bc --fm-json svf_mhp.json
  -> src.concurrency.svf_mhp reads result
  -> FM-Agent ranks concurrency slices
  -> GenMC harness synthesis / checking
```

## Quick Start

Clone the pinned SVF revision and build the adapter against the same LLVM used
to produce the target bitcode:

```bash
tools/svf-mhp/scripts/fetch_svf.sh /tmp/SVF
export Z3_DIR=/path/to/z3
tools/svf-mhp/scripts/build_adapter.sh /tmp/SVF /tmp/SVF-fm-build
export SVF_FM_SVF_MHP_BIN=/tmp/SVF-fm-build/bin/fm-svf-mhp
```

`build_adapter.sh` uses `llvm-config --cmakedir`; check `llvm-config --version`
against the producer shown by `llvm-dis` when diagnosing incompatible bitcode.
The Python runner automatically locates the matching `lib/extapi.bc` beside an
adapter built by CMake.

Run either the adapter or SVF's stock `mta` through the Python wrapper:

```bash
python -m src.concurrency.svf_mhp path/to/target.bc \
  --out fm_agent/concurrency/svf_mhp.json --max-pairs 1000
python -m src.concurrency.svf_mhp path/to/target.bc --stock-mta
```

The stock `mta` path is useful as a smoke test before the JSON adapter is fully
compiled.

Validate the evidence needed by a baseline:

```bash
python tools/svf-mhp/scripts/validate_result.py \
  fm_agent/concurrency/svf_mhp.json \
  --expect-thread-entry migrate_worker
```

The adapter stops once `--max-pairs` candidates have been emitted and records
`summary_extra.truncated=true`. Use `--max-pairs 0` only for an exhaustive scan;
the Cartesian load/store query can be expensive on large libraries.

Use repeatable `--focus` options for property-guided discovery. At least one
side of a queried pair must match a focus substring; the opposite access may be
any function, preserving conflicts across the focus boundary:

```bash
python -m src.concurrency.svf_mhp target.bc --out focused.json \
  --focus migrate --focus arena_nthreads --max-pairs 300
```

The adapter classifies each points-to set as stack-only or shared-capable and
does not emit a pair when both accesses are stack-only. Correct atomic protocol
operations are also deliberately outside the unprotected-race candidate set;
they require a separate LLVM atomic-event extraction stage.

## jemalloc Note

jemalloc is a library, so SVF needs a thread-creating harness to see meaningful
MHP facts. A bitcode file containing only jemalloc's implementation may have
little or no pthread-created parallel context.

Use the seeds in `docs/concurrency/jemalloc_svf_mhp_stress.md`:

- start with `test/unit/arenas_management.c` because it already creates worker
  threads via `thd_create`;
- wrap serial stress microbench functions in small pthread workers for
  small/large allocator-path experiments.
