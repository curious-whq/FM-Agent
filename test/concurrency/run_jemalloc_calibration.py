"""P3 calibration runner: jemalloc concurrency-unit cases through the new
template-based harness pipeline with real GenMC.

For each case in test/concurrency/jemalloc_cases/:
  1. slots.json is validated (per-slot rules) and instantiated into the
     contract-driven template, #including the case's unit.c (the function
     under test, a faithful jemalloc protocol model);
  2. GenMC runs the baseline harness — must SUCCEED (no false positive);
  3. each mutant (mutants.json textual mutation of unit.c) is run — must
     FAIL (killed);
  4. results are aggregated into a calibration summary JSON.

No LLM required: the slots are the deterministic reference payloads that the
LLM synthesis is expected to produce; measuring the LLM's compile-success
rate separately needs an API key.

Run:  uv run python test/concurrency/run_jemalloc_calibration.py
"""

import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.harness import _instantiate_harness, _validate_slots  # noqa: E402
from src.genmc import run_genmc, resolve_genmc_binary  # noqa: E402

CASES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jemalloc_cases")

failures = []


def check(cond, label):
    if cond:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}")


def apply_mutation(unit_source: str, mutant: dict) -> str | None:
    old = mutant["old"]
    new = mutant.get("new", "")
    if old not in unit_source:
        return None
    if mutant.get("all"):
        return unit_source.replace(old, new)
    return unit_source.replace(old, new, 1)


def run_case(case_name: str, summary: dict, llm: bool = False) -> None:
    case_dir = os.path.join(CASES, case_name)
    unit_path = os.path.join(case_dir, "unit.c")
    slots_path = os.path.join(case_dir, "slots.json")
    if not os.path.exists(unit_path) or not os.path.exists(slots_path):
        # e.g. real_migration_slice: real jemalloc code with its own
        # compile recipe, verified separately (see its README).
        print(f"  SKIP  {case_name}: no unit.c/slots.json pair "
              f"(special compile recipe)")
        return
    with open(unit_path, encoding="utf-8") as f:
        unit_source = f.read()
    with open(slots_path, encoding="utf-8") as f:
        slots = json.load(f)
    with open(os.path.join(case_dir, "mutants.json"), encoding="utf-8") as f:
        mutants = json.load(f)["mutants"]

    if llm:
        from src.harness import _synthesize_slots
        with open(os.path.join(case_dir, "spec.txt"), encoding="utf-8") as f:
            spec = f.read()
        print(f"  [llm] synthesizing harness slots ...", flush=True)
        slots, _ = _synthesize_slots(
            spec, unit_source, "unit.c",
            trace_dir=None, trace_metadata=None, retries=1,
        )
        if not slots:
            check(False, f"[{case_name}] LLM slot synthesis failed")
            return
        check(True, f"[{case_name}] LLM slot synthesis OK")

    slot_errors = _validate_slots(slots)
    check(not slot_errors, f"[{case_name}] slots pass validation")
    if slot_errors:
        return

    harness_code = _instantiate_harness(slots, unit_path="unit.c")
    case_result = {"case": case_name, "baseline": None, "mutants": [], "killed": 0}

    with tempfile.TemporaryDirectory() as tmp:
        harness_path = os.path.join(tmp, "harness.c")
        with open(harness_path, "w", encoding="utf-8") as f:
            f.write(harness_code)
        tmp_unit = os.path.join(tmp, "unit.c")

        with open(tmp_unit, "w", encoding="utf-8") as f:
            f.write(unit_source)
        baseline = run_genmc(harness_path, cwd=tmp)
        case_result["baseline"] = baseline.status
        check(
            baseline.status == "success",
            f"[{case_name}] baseline verified by GenMC (status={baseline.status})",
        )
        if baseline.status != "success":
            print("      stderr:", (baseline.stderr or "")[-400:])

        for mutant in mutants:
            mutated = apply_mutation(unit_source, mutant)
            name = mutant["name"]
            if mutated is None:
                check(False, f"[{case_name}] mutant {name}: mutation pattern not found")
                case_result["mutants"].append({"name": name, "status": "not_applied"})
                continue
            with open(tmp_unit, "w", encoding="utf-8") as f:
                f.write(mutated)
            result = run_genmc(harness_path, cwd=tmp)
            killed = result.status == "failure"
            case_result["mutants"].append({
                "name": name,
                "desc": mutant.get("desc", ""),
                "status": result.status,
                "killed": killed,
            })
            if killed:
                case_result["killed"] += 1
            check(
                killed,
                f"[{case_name}] mutant {name} killed (status={result.status})",
            )
            if not killed:
                print("      stderr:", (result.stderr or "")[-400:])

        # restore baseline unit
        with open(tmp_unit, "w", encoding="utf-8") as f:
            f.write(unit_source)

    summary["cases"].append(case_result)


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--llm", action="store_true",
        help="synthesize harness slots via the real LLM instead of the "
        "reference slots.json payloads (needs an API key)",
    )
    args = parser.parse_args()

    if not resolve_genmc_binary():
        print("GenMC binary not found — cannot run calibration.")
        return 1

    summary = {"cases": []}
    case_dirs = sorted(
        name for name in os.listdir(CASES)
        if os.path.isdir(os.path.join(CASES, name))
    )
    print(f"Calibrating {len(case_dirs)} jemalloc concurrency cases "
          f"(slots={'LLM' if args.llm else 'reference'}) ...")
    for case_name in case_dirs:
        print(f"\n== {case_name} ==")
        run_case(case_name, summary, llm=args.llm)

    total_mutants = sum(len(c["mutants"]) for c in summary["cases"])
    killed = sum(c["killed"] for c in summary["cases"])
    baseline_ok = sum(1 for c in summary["cases"] if c["baseline"] == "success")
    summary["total_cases"] = len(summary["cases"])
    summary["baseline_ok"] = baseline_ok
    summary["total_mutants"] = total_mutants
    summary["mutants_killed"] = killed
    summary["detection_rate"] = (
        round(killed / total_mutants, 3) if total_mutants else None
    )

    out_path = os.path.join(CASES, "calibration_summary.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)

    print(f"\nCalibration summary: {baseline_ok}/{len(summary['cases'])} baselines OK, "
          f"{killed}/{total_mutants} mutants killed (rate={summary['detection_rate']})")
    print(f"written to {out_path}")

    if failures:
        print(f"\n{len(failures)} assertion(s) failed")
        return 1
    print("\nAll calibration assertions passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
