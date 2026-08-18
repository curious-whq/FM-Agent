"""LLM end-to-end calibration: contract -> LLM slots -> template -> GenMC.

Runs the REAL LLM harness synthesis (src.harness.synthesize_and_run_harness)
on each jemalloc calibration case, including the compile-error fix-up round,
and records compile+verify success per case. Requires an API key.

Run:  uv run python test/concurrency/run_llm_harness_e2e.py
"""

import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.harness import synthesize_and_run_harness  # noqa: E402

CASES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jemalloc_cases")


def run_case(case: str) -> dict:
    case_dir = os.path.join(CASES, case)
    with open(os.path.join(case_dir, "spec.txt"), encoding="utf-8") as f:
        spec = f.read()
    with open(os.path.join(case_dir, "unit.c"), encoding="utf-8") as f:
        unit = f.read()

    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "unit.c"), "w", encoding="utf-8") as f:
            f.write(unit)
        # Stand-in for the extracted function file: unit.c + spec comments.
        extracted = os.path.join(tmp, "func.c")
        with open(extracted, "w", encoding="utf-8") as f:
            f.write(spec + "\n" + unit)

        result = synthesize_and_run_harness(
            extracted,
            spec,
            "",
            proj_dir=tmp,
            original_unit_path="unit.c",
        )
        return {
            "case": case,
            "status": result.status,
            "reason": result.reason or "",
            "summary": result.summary or "",
            "elapsed_sec": result.elapsed_sec,
        }


def main():
    cases = sorted(
        name for name in os.listdir(CASES)
        if os.path.isdir(os.path.join(CASES, name))
    )
    results = []
    for case in cases:
        print(f"[{case}] synthesizing harness via LLM ...", flush=True)
        r = run_case(case)
        results.append(r)
        print(f"[{case}] -> {r['status']} ({r['summary']})", flush=True)

    ok = sum(1 for r in results if r["status"] == "success")
    out = {
        "total": len(results),
        "success": ok,
        "success_rate": round(ok / len(results), 3) if results else None,
        "results": results,
    }
    out_path = os.path.join(CASES, "llm_e2e_summary.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
    print(f"\nLLM harness synthesis success: {ok}/{len(results)}")
    print(f"written to {out_path}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
