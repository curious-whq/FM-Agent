# Bounded MPSC Queue Calibration

This is the first calibration case with genuine competing atomic actions. Two
producers each publish two nodes through jemalloc's real `mpsc_queue_gen`
implementation while one consumer performs a concurrent batch pop. The finite
instance is derived from `test/unit/mpsc_queue.c:test_multiple_threads`; it is
not a claim that the million-element stress test or arbitrary queue sizes were
exhaustively verified.

## Evidence recovery

- LLVM 18 bitcode is built from the bounded property harness with the configured
  jemalloc headers and original atomic wrappers.
- SVF recovers two fork edges: `main -> producer` and `main -> consumer`.
- The focused MHP/alias run emits 32 shared-access candidates.
- LLVM evidence recovers a weak compare-exchange with success `release` and
  failure `relaxed`, a relaxed tail load, and an acquire exchange.
- Control evidence recovers the null fast-path predicate and the exchange on
  its non-null branch.

The source harness is
`third/jemalloc/fm_agent/concurrency/harnesses/mpsc_queue_bounded.source.c`.
`FM_GENMC_SHIM` avoids a type collision between glibc pthread declarations and
GenMC's pthread model. It maps only the pointer atomic API required by the
unchanged `mpsc_queue_gen` macro to C11 atomics.

## Source-level result

Run the baseline and target-configured mutants with:

```bash
uv run python tools/genmc/check_compile_flag_mutants.py \
  third/jemalloc/fm_agent/concurrency/harnesses/mpsc_queue_bounded.source.c \
  --config third/jemalloc/fm_agent/concurrency/harnesses/mpsc_queue_bounded.mutations.json \
  --out third/jemalloc/fm_agent/concurrency/harnesses/mpsc_queue_bounded.mutation_results.json
```

Under RC11, the baseline explores 884 complete executions with no reported
error. All three mutants are detected:

| Mutant | Result |
|---|---|
| Producer CAS `release -> relaxed` | Non-atomic race |
| Consumer exchange `acquire -> relaxed` | Non-atomic race |
| Omit stack-to-queue reversal | FIFO safety violation |

The source-level assertions check that all four nodes are consumed exactly
once, each producer's nodes remain in program order, and the final drain leaves
no pending node.

## Generated bounded-sequence model

The target-local Protocol IR is validated and lowered with:

```bash
uv run python -m src.concurrency.protocol_ir \
  third/jemalloc/fm_agent/concurrency/protocols/mpsc_queue_bounded.protocol.json \
  --json

uv run python -m src.concurrency.protocol_genmc \
  third/jemalloc/fm_agent/concurrency/protocols/mpsc_queue_bounded.protocol.json \
  --out third/jemalloc/fm_agent/concurrency/harnesses/mpsc_queue_bounded.generated.c \
  --map-out third/jemalloc/fm_agent/concurrency/harnesses/mpsc_queue_bounded.generated.map.json
```

The generated model contains four threads, two bounded sequence objects, and 20
mapped events. GenMC explores 540 complete RC11 executions with no reported
safety error. Its three executable properties check final empty state, complete
and unique membership, and both producers' program order.

Three generated-model mutants are detected: omitting one publication,
publishing a duplicate node identity, and corrupting the consumer reversal.
The target-independent bounded-sequence fixture kills the corresponding three
mutants before the construct is used for this target.

## Fidelity boundary

The generated model encodes the tail-reachable Treiber stack as a finite
integer sequence. A successful CAS prepends one symbolic node; an acquire
exchange detaches and reverses one batch into the consumed sequence. This
preserves the bounded membership, uniqueness, and order properties while
avoiding target-specific IR constructs.

The remaining abstraction boundary is concrete pointer identity and the
byte-level `qre_prev`/`qre_next` representation. Those operations are exercised
by the separate source-level harness, which kills both memory-order mutants and
the missing-reversal mutant. Agreement between the source harness and generated
model is therefore measured at the four-node property boundary, not claimed as
an unbounded proof of the concrete queue.
