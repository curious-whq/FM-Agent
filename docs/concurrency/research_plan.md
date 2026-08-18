# Research Plan: Evidence-Guided Model Checking for Entryless Concurrent Libraries

## Research Objective

The project studies whether an agent can construct traceable, bounded
model-checking environments for large concurrent libraries that do not provide
a single application `main`. jemalloc arena migration is a calibration case,
not the research contribution or the organizing abstraction.

The intended pipeline is:

```text
library + tests/clients
  -> environment and thread-entry recovery
  -> property-guided concurrency slice
  -> generic concurrent-protocol IR
  -> evidence-constrained GenMC harness
  -> model checking and source-level counterexample mapping
```

## Research Questions

- **RQ1 — Environment recovery:** How accurately can the method recover useful
  thread topology and MHP context from tests, examples, and synthesized clients?
- **RQ2 — Abstraction fidelity:** How often does the generated protocol model
  preserve the source operations, memory orders, synchronization, and checked
  property without inventing unsupported behavior?
- **RQ3 — Verification effectiveness:** How many seeded and historical protocol
  faults are detected, and at what false-positive rate and analysis cost?
- **RQ4 — Generalization:** Does the method transfer across protocol families,
  modules, and projects without project-specific changes to the analysis core?

## Generality Boundary

Core analysis and generation code must not contain domain terms such as
`arena`, `tcache`, `jemalloc`, or `nthreads`. Those names may occur only in
target-local scenario files, evidence, generated artifacts, and adapters that
map target concepts to the generic IR.

The protocol IR will use domain-independent concepts:

- threads, entry points, and lifecycle events;
- shared and thread-local objects;
- atomic read, write, RMW, CAS, and fence events;
- plain state updates and ownership transfer;
- publication, lock regions, waiting, and ordering constraints;
- assumptions, invariants, assertions, and source-evidence links.

Every generated event must cite source or analysis evidence. Unsupported events
are generation errors rather than agent assumptions.

## Case-Study Design

Protocol diversity is required before adding many superficially similar
targets.

| Tier | Required coverage | Purpose |
|---|---|---|
| Calibration | jemalloc arena migration | End-to-end golden case and regression oracle |
| Within-project transfer | lifecycle/idempotent cleanup; cache-to-shared transfer; lock or background-worker state machine | Demonstrate transfer across protocol families without changing the core |
| Same-domain transfer | One additional production allocator selected by a short feasibility pilot | Test whether allocator-specific knowledge leaked into the method |
| Cross-domain transfer | One library centered on lock-free, epoch, RCU, or concurrent-container protocols | Test domain transfer and CAS/RMW-heavy behavior |

A target enters the final evaluation only if reproducible bitcode, a bounded
environment, and at least one independently checkable property can be obtained
within the pilot budget. Project selection is therefore an experimental step,
not a precommitted result.

## Evaluation Matrix

Compare at least these configurations:

1. LLM-only harness synthesis;
2. LLM plus source/function retrieval;
3. FM-Agent with MHP and alias evidence;
4. full FM-Agent with protocol IR, atomic-event evidence, fidelity validation,
   and GenMC;
5. manually written harnesses where available, used as an upper-bound reference.

Measure:

- environment/thread-entry recovery precision and recall;
- harness compilation and model-checking success rates;
- evidence coverage and unsupported-event count;
- agreement with manual protocol models;
- seeded/historical fault detection and mutation score;
- false positives caused by infeasible environments or lossy abstraction;
- slice size, explored executions, runtime, and human edits;
- transfer cost, measured as core-code changes needed for a new target.

## Revised Execution Plan

### Phase 0 — Calibration complete

The arena-migration case currently provides MHP thread evidence, stack-only
false-candidate filtering, atomic-event extraction, a property slice, a GenMC
harness, and three killed semantic mutants. It remains a golden regression.

No additional arena-specific feature is added until Phase 1 passes.

### Phase 1 — Generic protocol IR and fidelity checker

1. Define a versioned JSON schema for the generic protocol IR. **Complete.**
2. Translate the existing calibration artifacts into that IR using a target-local
   mapping, with no arena vocabulary in the translator core.
   **The first target-local instance is complete.**
3. Generate the existing GenMC harness from the IR. **Initial deterministic
   lowering and event-to-line mapping complete.**
4. Check event kind, memory order, source location, thread role, and assertion
   provenance against the slice and atomic-event evidence. **Initial validator,
   generated event correspondence, call-chain checks, constant RMW operand
   provenance, and explicit CAS success/failure-order validation are complete.
   Weak/strong compare-exchange and bounded retry lowering are exercised first
   by a target-independent fixture and then by the MPSC case.**
5. Use the hand-written harness as a golden semantic comparison, then retire it
   as the primary generation path.

**Exit criterion:** the generated calibration harness passes GenMC and all
existing mutants, while a repository search finds no jemalloc-specific term in
the generic IR, validator, or generator implementation.

### Phase 2 — Protocol-family transfer inside jemalloc

Add one scenario at a time:

1. idempotent lifecycle cleanup;
2. thread-local cache to shared-state transfer;
3. lock ordering or background-worker state transition.

Each scenario must contribute a new generic IR construct or reuse existing
constructs without a core change. If a construct is added, it must be phrased
and tested independently of jemalloc.

The first lifecycle case has introduced generic guarded events, first exercised
in the synthetic counter-publication fixture. Its generated model and mutations
pass. LLVM evidence validates the comparison, selected CFG branch, and
branch-exclusive call. Local alloca-spill provenance and explicit null/non-null encoding close that
mapping for the calibration path; cross-block and interprocedural provenance
remain out of scope for this first extractor.

The external/internal lifecycle variants now share one executable protocol
shape. A restricted target mapping changes only evidence inputs, entries,
accessors, and source locations; both variants pass the same generated-model
and mutation checks without changes to the generic core.

The bounded MPSC case adds genuine competing actions: two producers execute
weak release-CAS retry loops while a consumer performs an acquire exchange.
SVF recovers both producer and consumer thread edges. The real source-level
harness explores 884 RC11 executions and detects relaxed-publication,
relaxed-consumption, and missing-stack-reversal mutants. A target-independent
bounded-sequence construct is first validated on a synthetic 20-execution
fixture and three mutants. Applied to MPSC, the generated model explores 540
complete executions and checks final empty state, membership, uniqueness, and
per-producer order; its corresponding three mutants are all detected.

**Exit criterion:** at least three distinct protocol families work through the
same IR and harness generator.

### Phase 3 — Cross-project transfer

Run bounded pilots on candidate projects, select one same-domain and one
cross-domain target, and freeze the selection criteria before measuring final
results.

**Exit criterion:** adding each selected project requires scenario/evidence
mappings but no project-name branch in the analysis core.

The selected cross-domain userspace-rcu pilot now passes environment recovery
and the first bounded safety check. Real linked bitcode, both benchmark worker
edges, a ranked publication/dereference conflict, consume-order source evidence,
and grace-period control evidence are recovered. A manually reviewed finite
epoch environment passes nine RC11 executions and kills all three frozen
publication/reclamation/protection mutants. It remains an upper-bound reference:
the concrete two-phase grace-period implementation and progress behavior have
not been verified by this model.

The target-independent versioned-snapshot fixture now validates the required
expression writes, RMW binding, variable wait predicate, consume evidence, and
assumption-indexed finite correction. Its 19-event model explores eight RC11
executions and kills three ordering mutants. The userspace-rcu Protocol IR uses
the same generic constructs, also explores eight executions, and kills the same
three target fault classes. The manual reference retains nine executions; the
one-execution difference is reported as finite-unrolling coverage rather than
hidden.

### Phase 4 — Effectiveness and ablation study

Build a fault set from source-level mutants and suitable historical bugs. Run
the full configuration matrix, classify every false positive and missed fault,
and report timeouts rather than silently dropping them.

### Phase 5 — Paper artifact

Package pinned revisions, bitcode recipes, scenario definitions, generated IR,
harnesses, GenMC outputs, mutation operators, and result tables. Ensure every
headline number is reproducible from a clean command sequence.

## Immediate Next Work

Phase 1 now includes generic CAS success/failure orders and retry lowering in
addition to the original schema, validator, deterministic generation, and
event mapping. Phase 2 contains a genuine multi-producer CAS case with a
mutation-sensitive real source harness and an evidence-validated generated
synchronization skeleton.

The target-independent bounded collection/link abstraction now passes its
synthetic fixture and closes the MPSC generated-model gap at the finite symbolic
node boundary. The remaining concrete-pointer abstraction is measured by the
separate source harness rather than hidden.

Cross-project criteria are frozen and the cross-domain generated-model pilot is
positive. The next bounded experiment increases the cross-domain instance to
two readers and records state-space growth, timeout behavior, and whether the
same mutants remain observable. In parallel, the same-domain allocator audit
remains a separate selection task; no new jemalloc-specific protocol should be
added in the meantime.
