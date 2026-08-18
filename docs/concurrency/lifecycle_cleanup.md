# Lifecycle Cleanup Calibration

This is the second protocol-family case. Its purpose is to test transfer from
ownership migration to guarded, idempotent lifecycle cleanup; it is not counted
as an additional weak-memory concurrency result.

## Evidence

- SVF resolves `thd_create -> arena_cleanup_worker`.
- The focused MHP run finds 93 MHP+alias pairs; all 93 are stack-only and none
  are retained as shared unprotected conflicts.
- LLVM evidence recovers the relaxed counter snapshot and the call chain
  `worker -> cleanup -> unbind -> counter decrement -> atomic fetch_sub(1)`.
- Twelve source seeds cover the test, non-null guard, unbind transition, atomic
  counter operations, and four assertions.

## Protocol

The target-local Protocol IR represents a present/absent worker-local owner and
a shared atomic membership counter. The first guarded cleanup decrements and
clears ownership. The repeated cleanup observes absent ownership, so both
guarded transition events are skipped.

```bash
uv run python -m src.concurrency.protocol_ir \
  third/jemalloc/fm_agent/concurrency/protocols/lifecycle_cleanup.protocol.json \
  --json

uv run python -m src.concurrency.protocol_genmc \
  third/jemalloc/fm_agent/concurrency/protocols/lifecycle_cleanup.protocol.json \
  --out third/jemalloc/fm_agent/concurrency/harnesses/lifecycle_cleanup.generated.genmc.c \
  --map-out third/jemalloc/fm_agent/concurrency/harnesses/lifecycle_cleanup.generated.map.json
```

The generated RC11 model succeeds. Three mutations are detected: omitting the
first decrement, omitting owner clearing, and forcing the second decrement past
its guard.

## Current Limits

- The bounded success path assumes an initially present owner and excludes the
  test's skip path.
- No competing thread modifies the counter during the worker-local assertions;
  the current GenMC state space therefore has one complete execution.
- LLVM control evidence now machine-checks `icmp ne ptr ..., null`, the selected
  true branch, and the fact that `unbind` is reachable only from that branch.
- Local value provenance traces the compared SSA value through an alloca
  load/store spill to the canonical owner accessor. The target-local IR declares
  and consistently checks the null/absent and non-null/present encoding.
- Provenance is limited to straight-line local alloca spills; cross-block
  memory definitions and interprocedural return provenance remain explicit
  limitations.

## Evidence-Only Variant Reuse

The internal-state case is materialized from this Protocol IR by
`src.concurrency.protocol_variant`. Its mapping may replace only target entry
symbols, evidence symbols, source locations, evidence input files, and prose.
The executable semantic shape is hashed before output and must remain identical.

The internal variant changes the worker/test entry, cleanup function, owner
accessor, source lines, and evidence files. It does not change any object,
event, guard, atomic operation, event order, or assertion. Both variants
produce the same C body apart from the protocol identifier comment, pass RC11,
and kill the same three lifecycle mutations.
