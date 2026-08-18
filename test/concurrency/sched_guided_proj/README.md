# sched_guided_proj — Tier1(GenMC) → Tier2(guided scheduling) end-to-end

Two-tier concurrency verification workflow:

1. **Tier 1 — model**: `model.c` is a clean model of the publish-read
   protocol (atomics + busy-wait; GenMC's runtime has no condvar). GenMC
   exhaustively explores interleavings and reports a safety violation:
   the consumer can read `flag == false` when it runs before the producer.

2. **Tier 2 — real code, guided**: `src/flag.c` is the REAL implementation
   (with a mutex sync point, as real code has). `run_real_drive.py
   --genmc-trace <violation>` parses the GenMC trace, derives which thread
   must run first to reproduce the bug, and runs the real binary under the
   LD_PRELOAD scheduling-injection library with guided mode — slowing the
   flagged thread at every sync point so the bad interleaving is forced.
   The contract assertion (`observed`) then fails on the real code,
   confirming the bug on real sources.

Demonstration numbers (15 rounds):
- random scheduling: 1/15 reproduce
- guided (derived from GenMC trace): 2/15 reproduce, deterministically
  steering toward the flagged interleaving

Files:
- `model.c`      — Tier-1 GenMC model (violating)
- `src/flag.c`   — real code under test (buggy publish-read order)
- `flag.h`       — declarations for the real code
- `slots.json`   — slot payload (shared state, threads, assertions)

Run:
    # Tier 1
    genmc -rc11 model.c > /tmp/violation.txt
    # Tier 2 (guided)
    uv run python tools/scheduler/run_real_drive.py \
        --slots test/concurrency/sched_guided_proj/slots.json \
        --unit flag.h \
        --unit-src test/concurrency/sched_guided_proj/src/flag.c \
        --include test/concurrency/sched_guided_proj \
        --include third/jemalloc/include \
        "--cflags=-DJEMALLOC_NO_PRIVATE_NAMESPACE" \
        --genmc-trace /tmp/violation.txt --rounds 15
