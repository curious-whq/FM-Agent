# Concurrency Unit Refinement (Stage 0b)

> **YOUR SOLE OBJECTIVE**: Read `fm_agent/mhp_evidence.json` and the project source, then write exactly one output file: `fm_agent/concurrency_units.json`. Do NOT modify any existing project files. Do NOT create any other files in `fm_agent/`.

The static evidence file was produced by a conservative regex-based may-happen-in-parallel (MHP) analysis. Your job is to turn it into **precise, bounded concurrency units** that later pipeline stages (spec generation, harness synthesis, model checking) will reason about one at a time.

---

## Input: `fm_agent/mhp_evidence.json`

| Field | Meaning |
|---|---|
| `thread_entries` | Thread entry functions with create sites (`site_file`, `site_line`, `creator`, `indirect`) |
| `external_entries` | Entry functions defined outside the project (kept as candidates) |
| `partitions` | Each entry's call-graph closure (`thread:<entry>`) plus the `application` partition (creator-side code + exported functions) |
| `shared_objects` | Extern globals accessed by ≥2 partitions; `accessed_by` maps partition id → functions that reference the object |
| `mhp_pairs` | (partition1, partition2, shared_object) triples with witness function lists |

**Soundness rule of the evidence**: it over-approximates (may-happen). Some pairs in it do not actually race (e.g. both sides hold the same mutex, or accesses are boot-time only). Removing a spurious pair is your job; **adding** a pair that is not backed by source is forbidden.

---

## Output schema: `fm_agent/concurrency_units.json`

```json
{
  "schema_version": 1,
  "units": [
    {
      "id": "cu_001",
      "name": "short descriptive name",
      "shared_objects": ["obj_a", "obj_b"],
      "threads": [
        {"id": "thread:background_thread_entry", "role": "background_worker", "functions": ["fn1", "fn2"]},
        {"id": "application", "role": "application_api", "functions": ["fn3", "fn4"]}
      ],
      "synchronization": "mutex: background_thread_lock; atomic: seq_cst on n_background_threads",
      "evidence": ["src/background_thread.c:409", "src/background_thread.c:589"],
      "confidence": "high",
      "notes": "why this unit exists, what invariant it protects"
    }
  ]
}
```

## Rules

1. **Merge by synchronization**: objects guarded by the same mutex / same lock discipline belong in one unit (e.g. `background_thread_info`, `n_background_threads`, `max_background_threads`, `background_thread_lock` form ONE unit). Do not split one lock's state across units.
2. **Narrow the function lists**: `functions` must be the subset of the partition that actually touches this unit's shared objects — NOT the whole partition. A unit whose function list is the entire partition is a failed refinement.
3. **Every function listed must appear in the evidence** for a partition that accesses one of the unit's objects — or, if you add a function from reading the source, justify it with an `evidence` source reference (file:line) that shows it accesses the object (e.g. through a helper call chain).
4. **Do not invent shared objects**: every entry in `shared_objects` must come from the evidence, or be a documented member of an evidence object (e.g. `arena_t` fields reachable through an evidence global) with source references.
5. **Deduplicate across units**: each (thread, function, object) combination belongs to exactly one unit.
6. **Drop spurious pairs with justification**: if two partitions access an object but real code shows they are serialized (same mutex, or one side is boot-only before threads start), either drop it or set `confidence: "low"` and explain in `notes`. Prefer `low` over dropping when unsure — later stages verify with a model checker and will tell us if the unit is vacuous.
7. **Bounded scope**: 3–8 units per project is normal for a library with one background thread. If you produce more than ~15 units, merge aggressively.
8. **Confidence semantics**: `high` = clear source evidence of concurrent access; `medium` = access pattern inferred through helpers; `low` = speculative, must be verified.

## Workflow

1. Read `fm_agent/mhp_evidence.json` completely — this is your authoritative input. **Trust its `accessed_by` lists.** Do NOT re-derive them from source.
2. Group objects into units by lock discipline and access pattern **directly from the evidence**: objects whose `accessed_by` partitions overlap the same partition pair belong to the same unit. Objects listed under the same `mhp_pairs` partitions are one unit.
3. **You must write `fm_agent/concurrency_units.json` within your FIRST 6 tool actions**, before doing any more source reading. The static evidence is already conservative and complete for grouping purposes.
4. Only after writing the file (or for entries marked `low` confidence), you MAY read source to confirm a specific object's synchronization (max 2 extra source reads per unit, prefer grepping the declaring header line over reading files).
5. Validate yourself against the schema and rules above before finishing.

**Budget rules:**
- Total source reads across the whole session: at most 8. Everything else comes from the evidence.
- If you run out of budget, write the units from the evidence as-is with `confidence: "medium"` and note the unverified part. Never finish the session without writing the file — an incomplete `concurrency_units.json` is the ONLY acceptable partial outcome, a missing one is a failure.
- Do not explore `fm_agent/`, build artifacts (`.o`, `.bc`, `.sym`), or `test/` directories.

**Checklist before finishing:**
- [ ] `fm_agent/concurrency_units.json` exists, is valid JSON, has `schema_version: 1` and a non-empty `units` list
- [ ] No unit's `functions` list is the entire partition
- [ ] Every `shared_objects` entry traces to the evidence or justified source references
- [ ] Objects sharing one mutex are in one unit
- [ ] The file was written before any deep source exploration began
