# Frozen Cross-Project Pilot Protocol

This document freezes project-selection and stopping rules before running the
cross-project experiments. The criteria are project-independent and may not be
relaxed after seeing a model-checking result without reporting the change.

## Eligibility gates

A candidate must satisfy every gate:

1. A revision and build recipe can be pinned and redistributed or fetched by a
   documented artifact procedure.
2. At least one C/C++ concurrency path can be compiled to LLVM 18 bitcode.
3. A real test/client exposes pthread entries, or a bounded property harness can
   be derived without changing the target algorithm.
4. The property has an independently reviewable oracle, such as an assertion,
   reference test, linearization condition, or mutation set.
5. The bounded baseline completes under GenMC in 60 seconds on the artifact
   machine, or the timeout is reported as a pilot failure.
6. Target integration introduces no project-name or domain-name branch into the
   generic Protocol IR, validator, generator, or mutation runner.
7. At least two meaningful source or protocol mutants can be defined before the
   baseline verdict is inspected.

## Pilot budget and stopping rule

- Maximum environment-recovery effort: one working day per candidate.
- Maximum bounded harness: four application threads and eight abstract data
  items for the first run.
- Maximum focused SVF output: 500 candidate pairs before property ranking.
- A candidate is rejected after two independent, documented blockers among
  bitcode generation, thread recovery, unsupported primitives, or state-space
  timeout. A rejected candidate remains part of the feasibility results.
- No new generic IR construct is accepted directly from a target. It must first
  pass an independent synthetic fixture and mutation test.

## Metrics frozen before selection

Record revision, build time, bitcode size, recovered thread edges, retained MHP
pairs, atomic/control evidence counts, manual source seeds, unsupported-event
count, generated-event count, GenMC complete/blocked executions, runtime,
mutation score, false positives, and target-specific versus core-code changes.

## Cross-domain selection

`third/userspace-rcu` at revision
`07d074dd3c9daa7562985466cb762b673aa3afbb` is the selected cross-domain pilot.
The initial protocol is RCU publication and reclamation, derived from
`tests/benchmark/test_urcu_assign.c`:

- a writer initializes and publishes a new object;
- a reader dereferences it inside an RCU read-side critical section;
- the writer waits for a grace period before poisoning or reusing the old
  object;
- the bounded property forbids observing a partially initialized or reclaimed
  object inside the protected read-side interval.

The wait-free queue unit test is retained only as a fallback. It is not the
primary target because it is too close to the jemalloc MPSC protocol family.

Expected mutants are fixed before checking the baseline:

1. publish before payload initialization;
2. reclaim/poison the old object before the grace period;
3. remove or weaken the reader-side protected dereference ordering.

### Cross-domain pilot status

The environment-recovery and first bounded-safety gates pass. LLVM 18 linked
bitcode is 246,436 bytes; SVF recovers both benchmark worker edges and emits 268
retained candidates after 54 stack-only filters. The evidence-constrained
one-reader/one-writer RC11 model explores nine complete executions, and all
three frozen mutants are detected. A target-independent versioned-snapshot
fixture now supports the required generic IR constructs, and the generated
target instance explores eight executions while detecting the same three fault
classes. Six concrete environment classes remain explicit abstractions; the
nine-execution manual model remains a reference rather than a proof target.
Full measurements and the claim boundary are recorded in
`docs/concurrency/userspace_rcu_assign.md`.

## Same-domain selection

The same-domain allocator is intentionally not selected by reputation. Each
candidate must undergo the same build/bitcode/thread/property audit. Selection
is by the eligibility gates and then by the lowest target-specific integration
cost; ties are broken by protocol-family difference from arena migration and
MPSC queueing.
