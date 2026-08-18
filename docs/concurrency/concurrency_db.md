# Concurrency Fact Database

FM-Agent stores offline concurrency-analysis facts in a target-local SQLite
database:

```text
<target>/fm_agent/concurrency.db
```

This database is separate from `.codegraph/codegraph.db`. Codegraph is an
external source index; `concurrency.db` is FM-Agent's derived fact store for MHP,
shared accesses, lock filtering, ranking, and later GenMC harness selection.

## Current Import Path

```bash
python -m src.concurrency.store import-svf \
  third/jemalloc/fm_agent/svf_mhp/arenas_management.slice.svf_mhp.json \
  --db third/jemalloc/fm_agent/concurrency.db
```

Summarize:

```bash
python -m src.concurrency.store summary third/jemalloc/fm_agent/concurrency.db
```

## Schema Shape

`analysis_runs`

- one row per offline analyzer run
- records backend, input JSON path, bitcode list, summary, and summary_extra

`memory_accesses`

- one normalized load/store access per run
- stores raw SVF statement text
- parses SVF source locations into `file`, `line`, and `column`
- leaves `function_name` nullable until a later codegraph/debug-info join

`access_pairs`

- one MHP + alias candidate pair
- links store and load accesses
- records `mhp`, `alias`, `protected_by_common_lock`
- keeps raw JSON evidence for auditability

`thread_edges`

- one resolved SVF thread-fork edge per analysis run
- records creator, thread entry, underlying API, and indirect/direct resolution
- normalizes the fork site's source file, line, and column
- keeps the raw JSON edge as auditable evidence

## First Query Pattern

Find high-signal candidate locations:

```sql
SELECT
  s.file AS store_file,
  s.line AS store_line,
  l.file AS load_file,
  l.line AS load_line,
  COUNT(*) AS n
FROM access_pairs p
JOIN memory_accesses s ON s.id = p.store_access_id
JOIN memory_accesses l ON l.id = p.load_access_id
WHERE p.mhp = 1
  AND p.alias = 1
  AND p.protected_by_common_lock = 0
GROUP BY s.file, s.line, l.file, l.line
ORDER BY n DESC;
```

## Ranking and Protocol Seeds

`src.concurrency.slice_ranker` now:

- downrank common infrastructure files such as `atomic.h`, `tsd.h`, `witness.h`
- uprank project source files such as `src/arena.c`, `src/arenas_management.c`
- group repeated inline/header candidates by source line
- cap repeated function-pair groups deterministically
- merge property-defined protocol source seeds with MHP thread edges
- optionally validate every seed against a target source root
- emit a concurrency slice even when all raw access pairs are correctly rejected

The next database extension should store LLVM atomic events separately from
`access_pairs`; an atomic protocol event is evidence for behavioral
model-checking, not an unprotected data-race candidate.
