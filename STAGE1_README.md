# Stage 1 — Trust Core

This incremental package adds only the first trusted concurrency-verification
layer. It does not invoke GenMC, LLVM, jemalloc, MHP, SVF, Protocol IR, or an LLM.

## Trust rule

Only `REAL_SOURCE_BITCODE` evidence can produce source-level conclusions:

- `REAL_SOURCE_BITCODE + SAFE` -> `BOUNDED_SAFE`
- `REAL_SOURCE_BITCODE + VIOLATION` -> `SOURCE_VIOLATION`
- unresolved real-source capsules -> `INCONCLUSIVE`
- real-source evidence without source provenance -> `INCONCLUSIVE`
- any conclusive `MODEL_ONLY` result -> `MODEL_ONLY`

Therefore a model-level violation can never be promoted to
`SOURCE_VIOLATION`.

## Apply

Extract this archive into the root of the `concurrency-v2` checkout.

## Test

```bash
python -m unittest discover -s test/concurrency -p 'test_*.py' -v
```

No additional dependency is required.
