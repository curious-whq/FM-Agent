#!/usr/bin/env python3
"""Run non-vacuity mutation checks for the arena-migration GenMC harness."""

from __future__ import annotations

import argparse
import json
import re
import tempfile
from pathlib import Path

from src.genmc import run_genmc


MUTATIONS = {
    "skip_new_arena_increment": (
        "\tatomic_fetch_add_explicit(\n"
        "\t    &new_arena.nthreads, 1, memory_order_relaxed);",
        "\t/* MUTANT: omitted new_arena.nthreads increment. */",
    ),
    "skip_tcache_reassociation": (
        "\ttcache_arena_reassociate_model();",
        "\t/* MUTANT: omitted active tcache reassociation. */",
    ),
    "relaxed_done_publication": (
        "\tatomic_store_explicit(&migrate_done, true, memory_order_release);",
        "\tatomic_store_explicit(&migrate_done, true, memory_order_relaxed);",
    ),
}


def _run(source: Path, timeout: int) -> dict:
    result = run_genmc(
        str(source), timeout_sec=timeout, memory_model="rc11", cwd=str(source.parent)
    )
    output = f"{result.stdout}\n{result.stderr}"
    diagnostic = next(
        (
            line.strip()
            for line in output.splitlines()
            if "violation" in line.lower() or "error detected" in line.lower()
        ),
        None,
    )
    executions = re.search(r"Number of complete executions explored:\s*(\d+)", output)
    return {
        "status": result.status,
        "returncode": result.returncode,
        "summary": result.summary,
        "diagnostic": diagnostic,
        "complete_executions": int(executions.group(1)) if executions else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("harness", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()

    original = args.harness.resolve().read_text()
    report = {
        "schema_version": 1,
        "harness": str(args.harness),
        "memory_model": "rc11",
        "expected": {"baseline": "success", "mutants": "failure"},
        "baseline": _run(args.harness.resolve(), args.timeout),
        "mutants": [],
    }
    with tempfile.TemporaryDirectory(prefix="fm-genmc-mutants-") as tmp:
        tmp_dir = Path(tmp)
        for name, (needle, replacement) in MUTATIONS.items():
            occurrences = original.count(needle)
            if occurrences != 1:
                raise ValueError(
                    f"mutation {name} expected one source match, found {occurrences}"
                )
            mutant = tmp_dir / f"{name}.c"
            mutant.write_text(original.replace(needle, replacement, 1))
            report["mutants"].append(
                {"name": name, "result": _run(mutant, args.timeout)}
            )

    failures = []
    if report["baseline"]["status"] != "success":
        failures.append("baseline did not verify successfully")
    for mutant in report["mutants"]:
        if mutant["result"]["status"] != "failure":
            failures.append(
                f"mutant {mutant['name']} was not detected: "
                f"{mutant['result']['status']}"
            )
    report["ok"] = not failures
    report["failures"] = failures

    rendered = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        temporary = args.out.with_suffix(args.out.suffix + ".tmp")
        temporary.write_text(rendered)
        temporary.replace(args.out)
    print(rendered, end="")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
