#!/usr/bin/env python3
"""Run GenMC baseline and compile-flag mutants from a target-owned config."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.genmc import run_genmc


def _run(
    source: Path,
    *,
    cwd: Path,
    memory_model: str,
    genmc_args: list[str],
    compiler_args: list[str],
    timeout: int,
) -> dict:
    result = run_genmc(
        str(source),
        timeout_sec=timeout,
        memory_model=memory_model,
        extra_args=genmc_args,
        compiler_args=compiler_args,
        cwd=str(cwd),
    )
    output = f"{result.stdout}\n{result.stderr}"
    diagnostic = next(
        (
            line.strip()
            for line in output.splitlines()
            if any(
                marker in line.lower()
                for marker in (
                    "non-atomic race",
                    "safety violation",
                    "liveness violation",
                    "error detected",
                )
            )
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
        "command": result.command,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("harness", type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()

    harness = args.harness.resolve()
    config_path = args.config.resolve()
    config = json.loads(config_path.read_text())
    cwd = config_path.parent
    base_compiler_args = config.get("compiler_args") or []
    common = {
        "source": harness,
        "cwd": cwd,
        "memory_model": config.get("memory_model", "rc11"),
        "genmc_args": config.get("genmc_args") or [],
        "timeout": args.timeout,
    }
    report = {
        "schema_version": 1,
        "harness": str(args.harness),
        "config": str(args.config),
        "memory_model": common["memory_model"],
        "expected": {"baseline": "success", "mutants": "failure"},
        "baseline": _run(compiler_args=base_compiler_args, **common),
        "mutants": [],
    }
    for mutation in config["mutations"]:
        result = _run(
            compiler_args=base_compiler_args + (mutation.get("compiler_args") or []),
            **common,
        )
        report["mutants"].append(
            {"name": mutation["name"], "description": mutation["description"], "result": result}
        )

    failures = []
    if report["baseline"]["status"] != "success":
        failures.append("baseline did not verify successfully")
    for mutant in report["mutants"]:
        if mutant["result"]["status"] != "failure":
            failures.append(
                f"mutant {mutant['name']} was not detected: {mutant['result']['status']}"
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
