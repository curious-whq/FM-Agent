"""Two-tier concurrency verification, orchestrated end to end.

Tier 1 — model:  genmc -rc11 <model.c>  exhaustively explores interleavings
                 of a clean model of the protocol under test.
Tier 2 — real:   the REAL project sources are gcc-compiled into a pthread
                 driver (slots payload) and run under LD_PRELOAD scheduling
                 injection. If Tier 1 found a violation, the guided mode
                 derives which thread must run first and reproduces the bug
                 on real code; otherwise random scheduling acts as a
                 fallback probe.

Output: a JSON report with Tier-1 verdict, guided derivation, and Tier-2
round results.

Usage:
    uv run python tools/scheduler/run_two_tier.py \
        --name arena_migration \
        --slots test/concurrency/jemalloc_cases/real_migrate_bc/slots.json \
        --model test/.../model.c \
        --unit-src src/arena.c \
        --unit jemalloc/internal/arena.h \
        --include third/jemalloc/include \
        "--cflags=-DJEMALLOC_NO_PRIVATE_NAMESPACE" \
        --rounds 15 [--tsan]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from tools.scheduler.run_real_drive import (  # noqa: E402
    _build_driver,
    _compile,
    _slots_from_file,
    guided_tid_from_genmc,
    run_rounds,
)


def _genmc_bin() -> str:
    env = os.environ.get("GENMC_BIN")
    if env:
        return env
    candidates = [
        os.path.join(REPO_ROOT, "tools", "genmc", "bin", "genmc", "genmc"),
        os.path.join(REPO_ROOT, "tools", "genmc", "bin", "genmc"),
    ]
    for c in candidates:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return shutil.which("genmc") or "genmc"


def run_tier1(model: str) -> dict:
    """Run GenMC on the model. Returns (status, output)."""
    binary = _genmc_bin()
    proc = subprocess.run(
        [binary, "-rc11", "--", model], capture_output=True, text=True,
        timeout=300,
    )
    output = proc.stdout + "\n" + proc.stderr
    violation = "Safety violation" in output or "Verification unsuccesful" in output
    executions = 0
    for line in output.splitlines():
        if "complete executions explored" in line:
            try:
                executions = int(line.split(":")[-1].strip())
            except ValueError:
                pass
    return {
        "binary": binary,
        "violation": violation,
        "executions": executions,
        "output_tail": output[-1500:],
    }


def run_two_tier(name: str, slots_path: str, model: str,
                 unit_header: str | None, unit_srcs: list[str],
                 include_dirs: list[str], cflags: list[str],
                 rounds: int, seed: int, tsan: bool,
                 keep: bool, realism: dict | None = None) -> dict:
    report = {"name": name, "tier1": None, "tier2": None,
              "realism": realism}

    # ---- Tier 1 ----
    if model and os.path.isfile(model):
        report["tier1"] = run_tier1(model)
    else:
        report["tier1"] = {"violation": None,
                           "note": "no model file; Tier 2 ran standalone"}

    # ---- Tier 2 ----
    slots = _slots_from_file(slots_path)
    driver = _build_driver(slots, unit_header)
    work = tempfile.mkdtemp(prefix=f"fm_2tier_{name}_")
    driver_path = os.path.join(work, "driver.c")
    with open(driver_path, "w", encoding="utf-8") as f:
        f.write(driver)
    binary = os.path.join(work, "driver")

    if not _compile(None, unit_srcs, driver_path, binary,
                    include_dirs, cflags, tsan):
        report["tier2"] = {"build": "failed"}
        if not keep:
            shutil.rmtree(work, ignore_errors=True)
        return report

    guided_tid = 0
    if report["tier1"] and report["tier1"].get("violation"):
        guided_tid = guided_tid_from_genmc(report["tier1"]["output_tail"] or "")
    results = run_rounds(binary, rounds, seed, tsan=tsan,
                         guided_tid=guided_tid)
    report["tier2"] = {
        "build": "ok",
        "guided_tid": guided_tid,
        "rounds": results,
        "verdict": (
            "real_bug_reproduced" if results["fail"] > 0
            else "no_real_failure"
        ),
    }

    # Weak-memory violations: x86 scheduling cannot reproduce them, but
    # result injection can — inject the stale observation from the GenMC
    # trace into the real code and check whether the assertions break.
    if report["tier1"] and report["tier1"].get("violation"):
        from src.concurrency.violation_classifier import classify_violation
        from tools.scheduler.weakmem_inject import (
            extract_injection_spec,
            inject_into_source,
        )

        cls = classify_violation(report["tier1"].get("output_tail") or "")
        report["tier1"]["classification"] = cls
        if cls["kind"] == "weak_memory":
            spec = extract_injection_spec(report["tier1"]["output_tail"] or "")
            if spec:
                injected = []
                for src in unit_srcs:
                    text = open(src, encoding="utf-8", errors="ignore").read()
                    inj_path = os.path.join(work, "inj_" +
                                            os.path.basename(src).replace(".c", "_inj.c"))
                    with open(inj_path, "w", encoding="utf-8") as f:
                        f.write(inject_into_source(text, spec))
                    injected.append(inj_path)
                inj_bin = os.path.join(work, "driver_injected")
                if _compile(None, injected, driver_path, inj_bin,
                            include_dirs, cflags, False):
                    inj_results = run_rounds(inj_bin, rounds, seed,
                                             tsan=False, guided_tid=guided_tid)
                    report["tier2"]["weakmem_injection"] = {
                        "spec": spec,
                        "rounds": inj_results,
                        "verdict": (
                            "real_risk" if inj_results["fail"] > 0
                            else "tolerant"
                        ),
                    }

    if not keep:
        shutil.rmtree(work, ignore_errors=True)
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--name", required=True, help="scenario name (report id)")
    ap.add_argument("--slots", required=True, help="slot payload JSON")
    ap.add_argument("--model", default=None, help="Tier-1 GenMC model .c (optional)")
    ap.add_argument("--unit", default=None, help="header for driver includes")
    ap.add_argument("--unit-src", action="append", default=[],
                    help="real project .c files to compile+link")
    ap.add_argument("--include", action="append", default=[], help="include dirs")
    ap.add_argument("--cflags", action="append", default=[], help="extra flags")
    ap.add_argument("--rounds", type=int, default=15)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--tsan", action="store_true")
    ap.add_argument("--out", default=None, help="report JSON path")
    ap.add_argument("--realism-object", default=None,
                    help="shared object name to assess for scenario realism")
    ap.add_argument("--realism-funcs", nargs="+", default=[],
                    help="accessing functions for the realism check")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    realism = None
    if args.realism_object:
        from src.concurrency.realism import assess_shared_realism

        # The realism check runs against the target project (first include
        # dir's parent).
        proj_dir = args.include[0] if args.include else os.getcwd()
        if proj_dir.endswith("include"):
            proj_dir = os.path.dirname(proj_dir)
        realism = assess_shared_realism(proj_dir, args.realism_object,
                                        args.realism_funcs)
        print(f"[realism] {args.realism_object}: "
              f"realistic={realism['realistic']}")

    report = run_two_tier(
        args.name, args.slots, args.model, args.unit, args.unit_src,
        args.include, args.cflags, args.rounds, args.seed, args.tsan,
        args.keep, realism,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
    t2 = report.get("tier2") or {}
    return 0 if t2.get("verdict") != "real_bug_reproduced" else 1


if __name__ == "__main__":
    raise SystemExit(main())
