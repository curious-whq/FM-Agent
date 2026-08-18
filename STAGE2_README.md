# Stage 2 — BuildAdapter

## What changed

Stage 1 required manually passing compiler flags. Stage 2 adds
`src/concurrency/build_adapter.py`, which reads `compile_commands.json` and
replays the real compilation environment as LLVM bitcode compilation.

The transformation is intentionally small:

```text
original compile command
    ↓
remove original compiler/output/source/action/dependency-output flags
    ↓
preserve semantic flags (-I, -D, -std, -include, -pthread, ...)
    ↓
clang/clang++ -emit-llvm -c source -o source.bc
```

No jemalloc-specific logic is present.

## Strict behavior

- `arguments` is preferred over `command`.
- `command` uses `shlex.split()`, not `str.split()`.
- Multiple distinct compile entries for the same source are treated as
  ambiguous rather than silently selecting one.
- Missing compile database / missing source entry / unsupported wrapper causes
  `INCONCLUSIVE` through `RealSourceRunner`.
- `ccache` and `sccache` are recognized and removed when switching to clang.
- arbitrary `env ... compiler` wrappers are rejected for now.
- the harness reuses the first real source's compile environment because
  harnesses normally do not appear in `compile_commands.json`.

## Run tests

```bash
python3 -m unittest discover -s test/concurrency -p 'test_*.py' -v
```

If LLVM tools and GenMC are installed, the final integration test verifies both
the safe and broken counter through:

```text
compile_commands.json → BuildAdapter → LLVM bitcode → GenMC → Trust Core
```

## CLI

```bash
python3 -m src.concurrency.real_source \
  --project /path/to/project \
  --source /path/to/project/src/foo.c \
  --harness /path/to/harness.c \
  --out-dir /tmp/fmagent-stage2
```

If the compile database is not at `<project>/compile_commands.json` or
`<project>/build/compile_commands.json`, add:

```bash
--compile-db /path/to/compile_commands.json
```
