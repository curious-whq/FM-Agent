# Concurrent Protocol IR

Protocol IR is the domain-independent boundary between target evidence and a
model-checker harness. Target names and meanings belong in protocol instances;
the schema, validator, and future generator operate only on generic objects,
threads, events, relations, properties, and evidence links.

## Inputs and Validation

A protocol instance cites generated evidence inputs:

- a concurrency slice for source seeds, scenario properties, and thread edges;
- one or more atomic-event outputs for event kind, operation, call chain, and
  requested or uniquely lowered order. Multiple optimization-level artifacts
  are allowed, but remain separately named in the protocol input list.

Validate an instance with:

```bash
uv run python -m src.concurrency.protocol_ir \
  third/jemalloc/fm_agent/concurrency/protocols/arena_migration.protocol.json \
  --json
```

The validator checks more than JSON shape. It rejects:

- duplicate or dangling object, thread, event, and property references;
- events scheduled by the wrong or multiple threads;
- atomic operations on non-atomic objects and plain operations on atomic objects;
- unbound assertion variables;
- source locations, thread edges, or atomic events absent from cited evidence;
- event kind, RMW operation, or memory order that disagrees with atomic evidence;
- RMW operands whose call-argument position, bit width, or constant value does
  not match the LLVM call site;
- guarded events whose LLVM comparison, selected branch, branch-exclusive call,
  or declared abstract guard does not match control-flow evidence;
- assertions without a scenario property;
- invalid release/acquire endpoints of a `synchronizes_with` relation.

Environment-owned atomic objects form an explicit fidelity boundary. Their
events must cite a validated source seed and scenario assumption, but are not
required to pretend that an abstract C11 operation is a concrete target atomic
instruction. Shared atomic objects still require exact atomic evidence.

## Current Calibration Instance

The first instance contains seven state objects, two threads, sixteen events,
and four properties. Counter assertions remain in the observer thread, while
owner and resource assertions remain in the worker thread, matching the source
test roles rather than merely reproducing assertion text.

The next step is a deterministic C/GenMC lowering from this IR. The existing
hand-written harness is a golden reference, not an input to the generator.

## Deterministic GenMC Lowering

Generate a harness and its event-to-line mapping with:

```bash
uv run python -m src.concurrency.protocol_genmc \
  third/jemalloc/fm_agent/concurrency/protocols/arena_migration.protocol.json \
  --out third/jemalloc/fm_agent/concurrency/harnesses/arena_migration.generated.genmc.c \
  --map-out third/jemalloc/fm_agent/concurrency/harnesses/arena_migration.generated.map.json
```

The generator validates the schema and cited evidence before writing output.
Each emitted operation carries an `FM_EVENT` marker, and the sidecar records the
protocol hash, harness hash, event kind, owning thread, and generated line.

The target-independent regression fixture lives in
`test/concurrency/protocol_ir/`. It models a producer that performs a relaxed
counter increment and release publication to an acquire observer. This fixture
exercises the validator, generator, native compiler, and GenMC without any
target-specific vocabulary or artifacts.

The versioned-snapshot fixture under
`test/concurrency/protocol_ir/epoch_fixture/` additionally exercises:

- atomic and plain writes whose values are earlier bound expressions;
- an atomic RMW whose old value is bound for later use;
- an atomic wait with a variable comparison predicate;
- consume-order evidence;
- finite guarded correction justified by an indexed scenario assumption;
- event-body swaps for ordering mutations.

Its generated 19-event model explores eight RC11 executions. Publication
before initialization, retirement before quiescence, and observation before
announcement are all detected. This fixture was completed before applying the
constructs to any target project.

LLVM call evidence now records constant integer arguments by argument index,
bit width, and value. An RMW event must identify an `operand` argument, and the
validator requires its IR value to match both the protocol event and an actual
call site. This prevents a harness from silently changing an increment of one
into a different update while retaining the correct helper name and order.

Focused control-flow extraction records LLVM `icmp` predicates, conditional
successors, and direct calls found only on one side of the branch. Guarded
events must cite this evidence and repeat the exact abstract guard used by the
IR event. This proves the structural control dependency while keeping the
concrete-to-abstract value mapping explicit and auditable.

For local pointer guards, the extractor follows the compared SSA value through
a load from an `alloca`, the nearest preceding store to that slot, and the
stored value's defining accessor call. Control evidence must name this accessor
and the IR object it abstracts. Null/non-null encodings are declared on that
object and checked against the predicate and selected branch.

Protocol variants use a restricted evidence-only materializer. It rejects
unknown mapping fields, unused substitutions, unused source-line mappings, and
any change to the executable semantic shape. This provides a direct reuse test:
two target variants may change evidence but cannot silently change the model.

Run target-local semantic mutations against the generated event boundaries:

```bash
uv run python -m tools.genmc.check_generated_harness_mutants \
  third/jemalloc/fm_agent/concurrency/harnesses/arena_migration.generated.genmc.c \
  --mutations third/jemalloc/fm_agent/concurrency/protocols/arena_migration.mutations.json \
  --out third/jemalloc/fm_agent/concurrency/harnesses/arena_migration.generated.mutation_results.json
```
