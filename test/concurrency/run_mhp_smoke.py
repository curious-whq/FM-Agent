"""Smoke test for FM-Agent Stage 0 (static MHP engine).

Runs the Tier-1 analysis on the synthetic smoke_proj and asserts the
discovered thread topology, partitions, and shared state. No LLM or external
tools required.

Run:  uv run python test/concurrency/run_mhp_smoke.py
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.mhp import run_mhp_static, candidate_cus_from_evidence  # noqa: E402

PROJ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "smoke_proj")

failures = []


def check(cond, label):
    if cond:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}")


def main():
    evidence = run_mhp_static(PROJ)
    stats = evidence["stats"]
    print(f"stats: {json.dumps(stats)}")

    entries = {e["name"] for e in evidence["thread_entries"]}
    check(stats["thread_entries"] == 2, "two thread entries found")
    check("worker" in entries, "direct pthread_create entry (worker) discovered")
    check("wrapped_worker" in entries, "wrapper-chain entry (wrapped_worker) discovered")

    parts = {p["id"]: p for p in evidence["partitions"]}
    check("thread:worker" in parts, "thread partition for worker")
    check("thread:wrapped_worker" in parts, "thread partition for wrapped_worker")
    check("application" in parts, "application partition exists")

    objects = {o["name"]: o for o in evidence["shared_objects"]}
    check("g_counter" in objects, "shared object g_counter detected")
    check("g_lock" in objects, "shared object g_lock detected")
    if "g_counter" in objects:
        ab = objects["g_counter"]["accessed_by"]
        check(len(ab) >= 2, "g_counter accessed from multiple partitions")

    cross_pairs = [
        p for p in evidence["mhp_pairs"]
        if p["shared_object"] == "g_counter"
        and p["partition1"] != p["partition2"]
    ]
    check(len(cross_pairs) >= 1, "cross-partition mhp pair on g_counter")

    cus = candidate_cus_from_evidence(evidence)
    check(len(cus) >= 1, "deterministic CU seeds produced")

    if failures:
        print(f"\n{len(failures)} assertion(s) failed")
        return 1
    print("\nAll Stage 0 smoke assertions passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
