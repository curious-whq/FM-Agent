# Function-level MHP

This directory contains the first concurrency-pruning layer for FM-Agent. It
answers:

> Does there exist a reachable program point in function `A` and one in
> function `B` that SVF says may happen in parallel?

The output is a may-analysis. A reported pair is a candidate for later
behavior/hazard matching; an unreported pair is pruned.

## Two entry modes

- `application`: analyze the real `main` and its `pthread_create` topology.
- `library`: discover exported function definitions, synthesize two concurrent
  clients, and let either client call any discovered API. This models an
  open-world client that may invoke any two APIs concurrently, including the
  same API twice.
- `auto`: use `application` when a defined `main` exists, otherwise `library`.

The synthetic library entry is deliberately conservative. It is not a claim
that every API pair is feasible for a particular client; it is a candidate
generator for a library whose client is unknown.

Nested calls require no special flattening. SVF propagates thread contexts
through the interprocedural call graph, so an API calling helpers makes those
helpers appear in the resulting function pairs. Andersen pointer analysis is
run before MHP, so resolved indirect calls/function-pointer aliases participate
in the same propagation.

SVF is AGPL-3.0 licensed. The adapter is a separate native executable, but
redistributing its linked binary still requires complying with SVF's license.

## Build

Prerequisites are CMake, Ninja, a mutually compatible Clang/LLVM installation,
and Z3. The scripts pin the tested SVF revision rather than tracking its moving
default branch.

```bash
tools/svf-mhp/scripts/fetch_svf.sh
LLVM_DIR="$(llvm-config --cmakedir)" \
  tools/svf-mhp/scripts/build_svf.sh
LLVM_DIR="$(llvm-config --cmakedir)" \
  tools/svf-mhp/scripts/install_adapter.sh
```

If CMake cannot find Z3, also set `Z3_DIR` to its CMake package or installation
root as required by SVF.

## Run

Compile every relevant translation unit to LLVM bitcode with debug information:

```bash
clang -g -O0 -emit-llvm -c example.c -o example.bc
tools/svf-mhp/.deps/install/bin/fm-function-mhp \
  --mode auto --output function-mhp.json example.bc
```

Multiple `.bc`/`.ll` files are linked in memory before analysis:

```bash
fm-function-mhp --mode library --output function-mhp.json a.bc b.bc
```

For a library, default public APIs are defined, non-local, non-hidden LLVM
functions. To override this heuristic, provide a text file containing one exact
LLVM symbol per line (C++ names are normally mangled):

```bash
fm-function-mhp --mode library --api-file public-api.txt \
  --output function-mhp.json library.bc
```

Python callers can use `src.function_mhp.run_function_mhp`.

## Output and current boundary

The JSON records stable LLVM symbols, demangled display names, debug source
locations when present, discovered APIs, and unordered MHP pairs. Self-pairs
represent possible concurrent invocations of the same function.

This layer intentionally does not prove scheduling/path feasibility and does
not detect races, deadlocks, UAF, or double-free by itself. Those belong after
candidate matching. Its precision is bounded by the linked bitcode and SVF's
call-target/thread analysis; inline assembly, unsupported thread runtimes, and
unresolved callbacks can cause missing call edges and must be handled by later
adapters or conservative fallback edges.
