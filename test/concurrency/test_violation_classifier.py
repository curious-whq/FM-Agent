"""Manual test for the GenMC violation classifier.

Classifies violation traces into reproducibility classes so Tier-2 (real
scheduling / TSan) interprets GenMC findings honestly:

  model_init   — GenMC read a symbolically-initialized global (model artifact)
  scheduling   — thread-ordering fault, guided scheduling can reproduce
  race         — non-atomic access, TSan can reproduce
  weak_memory  — needs weak-memory reordering x86 TSO does not produce

Run:  uv run python test/concurrency/test_violation_classifier.py
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.concurrency.violation_classifier import classify_violation  # noqa: E402

failures = []


def check(cond, label):
    if cond:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}")


def main():
    # 1. model_init: symbolic-init global dereferenced (emap case).
    trace_model = """Error: Safety violation!
Event (2, 4) in graph:
	(0, 3): Wna (leaf[0], ?) model.c:67
	(2, 1): Racq (leaf[0], 70417) [(0, 3)] model.c:44
	(2, 4): ERROR model.c:48
*** Verification unsuccesful."""
    r = classify_violation(trace_model)
    check(r["kind"] == "model_init" and r["reproducible"] == "model_artifact",
          f"model_init classified ({r['kind']}/{r['reproducible']})")

    # 2. scheduling: violating thread read INIT value.
    trace_sched = """Error: Safety violation!
	(2, 1): Rrlx (flag, 0) [INIT] model.c:7
	(2, 2): ERROR model.c:8"""
    r = classify_violation(trace_sched)
    check(r["kind"] == "scheduling" and r["reproducible"] == "scheduler",
          f"scheduling classified ({r['kind']}/{r['reproducible']})")

    # 3. race: non-atomic access in trace (TSan reproducible).
    trace_race = """	(2, 1): Rrlx (child, 9223372036854776052) [(1, 2)] model_mut.c:25
	(2, 2): Rna (leaf.data, 42) [(1, 1)] model_mut.c:27
*** Verification unsuccesful."""
    r = classify_violation(trace_race)
    check(r["kind"] == "race" and r["reproducible"] == "tsan",
          f"race classified ({r['kind']}/{r['reproducible']})")

    # 4. weak_memory: relaxed accesses, no Rna, no INIT read.
    trace_weak = """	(1, 1): Wrlx (data, 42) model.c:9
	(1, 2): Wrel (ptr, 16851490) model.c:10
	(2, 1): Rrlx (ptr, 16851490) [(1, 2)] model.c:13
	(2, 2): Rrlx (data, 0) [(0, 4)] model.c:14
	(2, 3): ERROR model.c:15
*** Verification unsuccesful."""
    r = classify_violation(trace_weak)
    check(r["kind"] == "weak_memory" and r["reproducible"] == "model_only",
          f"weak_memory classified ({r['kind']}/{r['reproducible']})")

    # 5. no violation.
    r = classify_violation("No errors were detected.")
    check(r["kind"] == "unknown", "no-violation handled")

    if failures:
        print(f"\n{len(failures)} assertion(s) failed")
        return 1
    print("\nAll violation-classifier assertions passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
