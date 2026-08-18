# Cross-Project Pilot: userspace-rcu Publication and Reclamation

This pilot tests whether the FM-Agent evidence pipeline transfers from allocator
protocols to an RCU publication/grace-period protocol. The pinned target is
`third/userspace-rcu` revision
`07d074dd3c9daa7562985466cb762b673aa3afbb`
(`v0.15.0-76-g07d074d`). The selected source property comes from
`tests/benchmark/test_urcu_assign.c`.

## Recovered real-source evidence

The real benchmark and linked library build with Clang/LLVM 18. A native run
with one reader, one writer, and one second completes successfully. The linked
bitcode artifact is 246,436 bytes with SHA-256
`fc34aa3f744adc4f76f8ad40e9501917aaeafdcff409cef0475de0b13a2cae0a`.
A clean full WLLVM build with two make workers takes 18.93 seconds and peaks at
110,080 KiB RSS on the artifact machine.

Focused SVF analysis recovers both relevant fork edges, `main -> thr_reader`
and `main -> thr_writer`. It reports 327 MHP+alias pairs, filters 54 stack-local
pairs, and retains 268 unprotected candidates without truncation. Property
ranking selects 30 source groups; the highest-ranked group is the writer's
publication at line 218 against the reader's dereference at line 179.

LLVM extraction reaches 21 atomic-bearing functions, 26 event families, and
105 lowered instructions from seven actual roots. The reader dereference has a
local order-decoder request of `CMM_CONSUME`; the unoptimized generic atomic
implementation contains acquire and other lowered branches as alternatives.
This distinction is retained in the evidence rather than silently rewriting
consume to acquire. Control extraction records 18 predicates, including the
payload assertion and both grace-period branches.

The scenario is `docs/concurrency/scenarios/userspace_rcu_assign.json`. Its 17
manual source seeds are validated against the pinned source tree.

## Bounded executable environment

The first GenMC environment has one reader, one writer, one replacement, and
one grace period. It preserves these property-facing events:

- initialize payload before release publication;
- load the published pointer with consume ordering inside a protected interval;
- wait for a pre-existing reader to become quiescent;
- poison the retired object only after that wait;
- assert that a protected non-null object still contains payload value 8.

The finite epoch handshake is an environment abstraction, not a copied or
generated implementation of `synchronize_rcu`. In particular, TLS registration,
the two-phase memb algorithm, architecture assembly barriers, futex operations,
waiter queues, and benchmark scheduling are not passed to GenMC as if they were
ordinary C11 events. The auditable mapping and six abstraction classes are in
`rcu_assign_bounded.model.map.json` beside the harness.

Run the bounded baseline and frozen mutants with:

```bash
uv run python tools/genmc/check_compile_flag_mutants.py \
  third/userspace-rcu/fm_agent/concurrency/harnesses/rcu_assign_bounded.model.c \
  --config third/userspace-rcu/fm_agent/concurrency/harnesses/rcu_assign_bounded.mutations.json \
  --out third/userspace-rcu/fm_agent/concurrency/harnesses/rcu_assign_bounded.mutation_results.json
```

Under RC11, the baseline completes nine executions without a reported error.
All three mutants fixed before the baseline verdict are detected:

| Mutant | GenMC result |
|---|---|
| Publish pointer before payload initialization | Non-atomic race |
| Poison retired object before the grace period | Safety violation |
| Dereference before entering reader protection | Safety violation |

The source also compiles under Clang 18 with `-std=c11 -Wall -Wextra -Werror`
and completes as a native pthread program.

## Generated Protocol IR model

The target-independent versioned-snapshot fixture first introduced expression
writes, RMW result binding, a variable wait predicate, consume-order evidence,
and one assumption-indexed validation correction. Its 19-event generated model
passes eight RC11 executions and kills publication-before-initialization,
retirement-before-quiescence, and observation-before-announcement mutants.

The same generic structure is instantiated in
`third/userspace-rcu/fm_agent/concurrency/protocols/rcu_assign_bounded.protocol.json`.
The protocol consumes both unoptimized and optimized LLVM evidence: the former
retains the source `CMM_CONSUME` request, while the 220,760-byte optimized
artifact exposes the uniquely lowered release publication. These are separate
cited evidence inputs rather than silently merged claims.

The generated target model contains 19 mapped events and explores eight RC11
executions without an error. All three target mutations are detected:

| Generated-model mutant | GenMC result |
|---|---|
| Publish before initialization | Non-atomic race |
| Retire before the grace wait | Non-atomic race |
| Dereference before announcement | Safety violation |

The manually reviewed reference explores nine executions; the generated model
explores eight. This is an expected coverage difference from unrolling the
validation correction once under the fixed single-version-advance assumption,
not a claim of state-space equivalence. Both models agree on the baseline
verdict and mutation score.

## What this establishes

This passes the cross-domain feasibility and generated-Protocol-IR gates: real
LLVM/SVF evidence guides a mutation-sensitive bounded safety model without a
project-specific branch in the generic core. The `version` and `announcement`
objects remain explicitly classified as environment state. Therefore this is
still not a proof of the concrete two-phase grace-period implementation,
architecture barriers, futex progress, or arbitrary reader counts.

The next experiment should increase the bound to two readers and measure the
state-space and mutation behavior before attempting any claim about the
concrete grace-period implementation.
