# Stage 3 — Concurrency Discovery v1

## Goal

Given a target function, report which project functions may execute in parallel with it, why they may overlap, and which shared state may conflict.

```text
compile_commands.json
        ↓
BuildAdapter
        ↓
clang JSON AST
        ↓
direct call graph + pthread_create/join
        ↓
MHP over-approximation
        ↓
shared global / field access summaries
        ↓
ranked concurrency candidates
```

## Candidate evidence

Each candidate contains:

- target and peer function;
- MHP basis;
- target/peer thread roots;
- shared objects;
- read/write mode;
- ranking score.

MHP bases currently include:

- `active-spawn-interval`: direct call occurs after `pthread_create` and before the matching `pthread_join`;
- `different-thread-roots`: distinct internally created thread roots may overlap;
- `repeated-thread-root`: the same start routine is spawned multiple times;
- `external-callers`: externally reachable library entry functions may be called by independent application threads;
- `external-vs-thread-root`: an external caller may overlap an internally created worker.

## Shared-state model

`global:foo` is an exact source-level global match.

`field:nthreads` is conservative: two accesses to a field named `nthreads` are considered potentially aliasing until pointer/SVF analysis is added. This intentionally prefers false positives over false negatives during discovery.

Read/read-only pairs are filtered; at least one side must write.

## Important trust boundary

Discovery does **not** create a bug verdict.

```text
Discovery candidate
    ↓
future scenario / capsule construction
    ↓
real-source GenMC
    ↓
Trust Core verdict
```

Therefore a false-positive MHP candidate cannot become `SOURCE_VIOLATION` by itself.

## Current limitations

- direct project calls only; indirect function-pointer resolution comes later;
- `pthread_create` / `pthread_join` supported in v1; `std::thread` is not yet modeled;
- field aliasing is field-name based rather than points-to based;
- advanced barriers/condition-variable lifetime reasoning is not yet modeled;
- this stage intentionally over-approximates MHP.

## Run tests

```bash
python3 -m unittest discover \
    -s test/concurrency \
    -p 'test_*.py' \
    -v
```

## Run on a project

```bash
python3 -m src.concurrency.discovery \
    --project /path/to/project \
    --target target_function
```

If the same static function name occurs in multiple translation units, qualify it:

```text
/path/to/source.c::function_name
```
