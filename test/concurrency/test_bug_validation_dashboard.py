"""Manual test for Stage 4: bug-validation GenMC context + dashboard backends.

Covers, without any LLM:
  1. _model_checking_context: GenMC evidence is handed to the bug validator;
  2. dashboard State.scan_verification: per-backend verdict counting from
     logic_verification_results/;
  3. dashboard render_bugs: backend summary lines appear in the panel;
  4. dashboard genmc_runs counting from trace tool_call events.

Run:  uv run python test/concurrency/test_bug_validation_dashboard.py
"""

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.verification import _model_checking_context  # noqa: E402

failures = []


def check(cond, label):
    if cond:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}")


def main():
    print("== bug-validation GenMC context ==")
    with tempfile.TemporaryDirectory() as tmp:
        proj = Path(tmp)
        result_rel = "fm_agent/logic_verification_results/mod/func.json"
        result_abs = proj / result_rel
        result_abs.parent.mkdir(parents=True)
        genmc_payload = {
            "verdict": "MISMATCH",
            "verification_backend": "genmc",
            "genmc": {
                "status": "failure",
                "summary": "GenMC reported a reachable violation.",
                "reason": "synthesized_harness:failure",
                "elapsed_sec": 0.4,
                "stdout_tail": "error detected: assertion `x == 1` failed",
            },
        }
        with open(result_abs, "w") as f:
            json.dump(genmc_payload, f)

        ctx = _model_checking_context(result_rel, str(proj))
        check("GenMC model checker" in ctx, "genmc context mentions the model checker")
        check("error detected: assertion" in ctx, "genmc tool output embedded")
        check("verification_backend=genmc" in ctx, "backend tag embedded")

        hoare_payload = {"verdict": "MISMATCH", "verification_backend": "hoare"}
        with open(result_abs, "w") as f:
            json.dump(hoare_payload, f)
        check(_model_checking_context(result_rel, str(proj)) == "",
              "no genmc context for hoare mismatch")
        os.unlink(result_abs)
        check(_model_checking_context(result_rel, str(proj)) == "",
              "no genmc context when result missing")

    print("== dashboard backend accounting ==")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import dashboard

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        results = work / "logic_verification_results"
        (results / "sub").mkdir(parents=True)
        results_json = [
            ("sub/a.json", {"verdict": "MATCH", "verification_backend": "genmc"}),
            ("sub/b.json", {"verdict": "MISMATCH", "verification_backend": "genmc"}),
            ("c.json", {"verdict": "MATCH", "verification_backend": "hoare"}),
            ("d.json", {"verdict": "MATCH", "verification_backend": "hoare_fallback"}),
            ("e.json", {"verdict": "MATCH"}),  # legacy: no backend field
        ]
        for rel, payload in results_json:
            with open(results / rel, "w") as f:
                json.dump(payload, f)

        # trace event: genmc tool_call
        trace = work / "trace"
        trace.mkdir()
        event = {
            "event_id": "genmc_x",
            "type": "tool_call",
            "stage": "model_checking",
            "status": "failure",
        }
        with open(trace / "events.jsonl", "w") as f:
            f.write(json.dumps(event) + "\n")

        state = dashboard.State(str(work))
        state.tail_events()
        state.scan_verification()

        b = state.verification_backends
        check(b["genmc"]["MATCH"] == 1 and b["genmc"]["MISMATCH"] == 1,
              "genmc verdicts counted")
        # c.json (hoare) + e.json (legacy, no backend field -> hoare)
        check(b["hoare"]["MATCH"] == 2, "hoare verdicts counted (incl. legacy)")
        check(b["hoare_fallback"]["MATCH"] == 1, "hoare_fallback verdicts counted")
        check(state.genmc_runs["failure"] == 1, "genmc tool_call runs counted")

        panel_text = str(dashboard.render_bugs(state).renderable.renderable)
        check("MATCH=1, MISMATCH=1" in panel_text, "render_bugs shows genmc backend line")
        check("genmc-runs" in panel_text, "render_bugs shows genmc runs line")

    if failures:
        print(f"\n{len(failures)} assertion(s) failed")
        return 1
    print("\nAll bug-validation/dashboard assertions passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
