"""Classify GenMC violation traces by reproducibility on real hardware.

GenMC model-checks under weak-memory models (RC11 etc.); real x86 hardware
is TSO (stronger). Not every model violation reproduces on real code:

  - scheduling class:   the fault needs a specific THREAD INTERLEAVING
                        (who runs first, lock order, check-then-act window).
                        Reproducible by the Tier-2 scheduling-injection
                        driver on any hardware.
  - race class:         a non-atomic access races with another thread
                        (Rna in the trace). Reproducible by ThreadSanitizer
                        on real code (happens-before analysis).
  - weak-memory class:  the fault needs a weak-memory behavior that TSO
                        does not produce (relaxed load observing a released
                        pointer but stale data, store reordering). NOT
                        reproducible by scheduling injection or TSan on
                        x86; the model-layer finding stands alone.

This lets the Tier-2 stage interpret a GenMC violation honestly: try
scheduling/TSan reproduction for the first two classes; for weak-memory
class, report that real-hardware confirmation is not possible on x86.
"""

from __future__ import annotations

import re

_NON_ATOMIC_ACCESS = re.compile(r"\bRna\b|\bWna\b")
_WEAK_MEMORY_SIGNALS = re.compile(
    r"\bRrlx\b|\bWrlx\b|\bUWrlx\b"      # relaxed accesses
)
_INIT_READ = re.compile(r"\[INIT\]")
_ERROR_EVENT = re.compile(r"^\s*\(\d+, \d+\):\s*ERROR", re.MULTILINE)
# Symbolic initialization: GenMC materializes static globals as symbolic
# values (`Wna (leaf[0], ?)`); a violating thread that reads one and
# dereferences it (Rna on the target) fails only because of the missing
# concrete initialization — a MODEL artifact, not a real fault.
_SYMBOLIC_INIT = re.compile(r"\(\d+, \d+\):\s*Wna \([^,]+, \?\)")


def classify_violation(genmc_output: str) -> dict:
    """Classify a GenMC violation trace.

    Returns {kind, reproducible, note} where kind is one of
    "scheduling", "race", "weak_memory", "unknown".
    """
    if not genmc_output or "Safety violation" not in genmc_output and \
            "Verification unsuccesful" not in genmc_output:
        return {"kind": "unknown", "reproducible": None,
                "note": "no violation in output"}

    has_non_atomic = bool(_NON_ATOMIC_ACCESS.search(genmc_output))
    has_relaxed = bool(_WEAK_MEMORY_SIGNALS.search(genmc_output))
    has_init_read = bool(_INIT_READ.search(genmc_output))
    has_symbolic_init = bool(_SYMBOLIC_INIT.search(genmc_output))

    # Model-artifact class: the violating thread read a symbolically
    # initialized global (GenMC does not materialize static storage) and
    # dereferenced it. Real code initializes storage (NULL etc.), so this
    # violation never reproduces — it is a model initialization defect.
    if has_symbolic_init:
        return {
            "kind": "model_init",
            "reproducible": "model_artifact",
            "note": (
                "Violating thread read a symbolically-initialized global "
                "(GenMC does not materialize static storage; `Wna (x, ?)` "
                "in the trace). Real code initializes storage explicitly, "
                "so this violation is a MODEL artifact, not a real fault. "
                "Fix: LLM model must explicitly initialize all shared "
                "state before spawning threads."
            ),
        }

    # Race class: a non-atomic access in the violating trace. TSan catches
    # these on real code regardless of memory model.
    if has_non_atomic:
        return {
            "kind": "race",
            "reproducible": "tsan",
            "note": (
                "Non-atomic access in the trace; reproducible with "
                "ThreadSanitizer on real code."
            ),
        }

    # Scheduling class: the violating thread reads the INIT (initial) value
    # — a pure ordering issue (it ran before the writer). x86 reproduces
    # this; guided scheduling injects exactly that order.
    if has_init_read:
        return {
            "kind": "scheduling",
            "reproducible": "scheduler",
            "note": (
                "Violating thread read the initial value: a thread-ordering "
                "issue. Reproducible by guided scheduling (slow the writer "
                "so the reader runs first)."
            ),
        }

    # Weak-memory class: relaxed accesses with no non-atomic access and no
    # INIT read — the fault needs weak-memory reordering that x86 TSO does
    # not produce.
    if has_relaxed:
        return {
            "kind": "weak_memory",
            "reproducible": "model_only",
            "note": (
                "Fault requires weak-memory behavior (relaxed accesses "
                "observing reordered values) that x86 TSO does not produce. "
                "Not reproducible by scheduling injection or TSan on x86; "
                "the model-layer finding stands alone."
            ),
        }

    return {
        "kind": "unknown",
        "reproducible": "unknown",
        "note": "violation trace does not match known classes",
    }
