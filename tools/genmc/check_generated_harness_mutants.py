#!/usr/bin/env python3
"""Run target-configured mutation checks against a generated GenMC harness."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.genmc import run_genmc


_MARKER_RE = re.compile(r"/\* FM_EVENT: (?P<id>[a-z][a-z0-9_]*) \*/")


def _event_segment(lines: list[str], event_id: str) -> tuple[int, int]:
    starts = [
        index
        for index, line in enumerate(lines)
        if (match := _MARKER_RE.search(line)) and match.group("id") == event_id
    ]
    if len(starts) != 1:
        raise ValueError(f"expected exactly one marker for {event_id}, found {len(starts)}")
    start = starts[0]
    end = next(
        (
            index
            for index in range(start + 1, len(lines))
            if _MARKER_RE.search(lines[index]) or lines[index].strip() == ""
        ),
        len(lines),
    )
    return start, end


def apply_mutation(source: str, mutation: dict) -> str:
    lines = source.splitlines()
    start, end = _event_segment(lines, mutation["event"])
    operator = mutation["operator"]
    if operator == "omit_event_body":
        indentation = lines[start][: len(lines[start]) - len(lines[start].lstrip())]
        lines[start + 1 : end] = [f"{indentation}/* MUTANT: event body omitted. */"]
    elif operator == "replace_in_event":
        segment = "\n".join(lines[start + 1 : end])
        old = mutation["old"]
        occurrences = segment.count(old)
        if occurrences != 1:
            raise ValueError(
                f"mutation {mutation['name']} expected one {old!r} in event body, "
                f"found {occurrences}"
            )
        lines[start + 1 : end] = segment.replace(old, mutation["new"], 1).splitlines()
    elif operator == "replace_all_in_event":
        segment = "\n".join(lines[start + 1 : end])
        old = mutation["old"]
        occurrences = segment.count(old)
        expected = mutation.get("occurrences", 1)
        if occurrences != expected:
            raise ValueError(
                f"mutation {mutation['name']} expected {expected} occurrences of "
                f"{old!r} in event body, found {occurrences}"
            )
        lines[start + 1 : end] = segment.replace(old, mutation["new"]).splitlines()
    elif operator == "swap_event_bodies":
        other_start, other_end = _event_segment(lines, mutation["other_event"])
        if start == other_start:
            raise ValueError("cannot swap an event body with itself")
        if other_start < start:
            start, end, other_start, other_end = (
                other_start,
                other_end,
                start,
                end,
            )
        first_body = lines[start + 1 : end]
        second_body = lines[other_start + 1 : other_end]
        lines = [
            *lines[: start + 1],
            *second_body,
            *lines[end : other_start + 1],
            *first_body,
            *lines[other_end:],
        ]
    else:
        raise ValueError(f"unsupported mutation operator: {operator}")
    return "\n".join(lines) + "\n"


def _run(source: Path, timeout: int) -> dict:
    result = run_genmc(
        str(source), timeout_sec=timeout, memory_model="rc11", cwd=str(source.parent)
    )
    output = f"{result.stdout}\n{result.stderr}"
    diagnostic = next(
        (
            line.strip()
            for line in output.splitlines()
            if any(
                marker in line.lower()
                for marker in ("violation", "error detected", "non-atomic race")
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
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("harness", type=Path)
    parser.add_argument("--mutations", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()

    source = args.harness.resolve().read_text()
    mutation_config = json.loads(args.mutations.read_text())
    report = {
        "schema_version": 1,
        "harness": str(args.harness),
        "mutation_config": str(args.mutations),
        "memory_model": "rc11",
        "expected": {"baseline": "success", "mutants": "failure"},
        "baseline": _run(args.harness.resolve(), args.timeout),
        "mutants": [],
    }
    with tempfile.TemporaryDirectory(prefix="fm-generated-mutants-") as tmp:
        tmp_dir = Path(tmp)
        for mutation in mutation_config["mutations"]:
            mutant_path = tmp_dir / f"{mutation['name']}.c"
            mutant_path.write_text(apply_mutation(source, mutation))
            report["mutants"].append(
                {"name": mutation["name"], "result": _run(mutant_path, args.timeout)}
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
