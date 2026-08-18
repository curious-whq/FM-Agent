# Stage 1 Round 2 — Real-source GenMC path

This archive includes the Stage 1 Trust Core plus the new minimal real-source
verification path.

## What is implemented

```text
real C sources + harness.c
        |
        v
clang -emit-llvm
        |
        v
llvm-link
        |
        v
llvm-nm --undefined-only
        |
        +-- unresolved project symbol --> INCONCLUSIVE
        |
        v
GenMC
        |
        v
Trust Core
        |
        +-- explicit no-error result --> BOUNDED_SAFE
        +-- reachable violation       --> SOURCE_VIOLATION
        +-- timeout/error/unknown     --> INCONCLUSIVE
```

The runner never skips a source file and never creates automatic stubs.

## Stage boundary

For this round, source files and compiler arguments are still supplied
explicitly.  Stage 2 will replace that manual knowledge with
`compile_commands.json`.

## Run all tests

```bash
python -m unittest discover -s test/concurrency -p 'test_*.py' -v
```

The real GenMC integration test auto-skips when GenMC/LLVM tools are not
installed. Unit tests still validate the complete trust/status mapping.

## Manual runner

```bash
python -m src.concurrency.real_source \
  --source path/to/source.c \
  --harness path/to/harness.c \
  --out-dir /tmp/fmagent-bc
```
