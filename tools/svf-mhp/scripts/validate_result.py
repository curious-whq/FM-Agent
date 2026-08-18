#!/usr/bin/env python3
"""Validate the evidence needed from an fm-svf-mhp baseline result."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("--expect-thread-entry", action="append", default=[])
    parser.add_argument(
        "--allow-empty-candidates",
        action="store_true",
        help=(
            "Allow a thread-topology/protocol result with zero unprotected race "
            "candidates (for example, when all MHP+alias pairs are stack-only)"
        ),
    )
    parser.add_argument(
        "--max-missing-location-ratio",
        type=float,
        default=0.40,
        help="Maximum missing source locations across both sides of all candidates",
    )
    args = parser.parse_args()

    payload = json.loads(args.result.read_text())
    edges = payload.get("thread_edges") or []
    candidates = payload.get("race_candidates") or []
    failures: list[str] = []

    actual_entries = {edge.get("thread_entry") for edge in edges}
    for expected in args.expect_thread_entry:
        if expected not in actual_entries:
            failures.append(f"missing expected thread entry: {expected}")

    missing_functions = sum(
        not access.get("function")
        for pair in candidates
        for access in (pair.get("store") or {}, pair.get("load") or {})
    )
    missing_locations = sum(
        not access.get("source_loc")
        for pair in candidates
        for access in (pair.get("store") or {}, pair.get("load") or {})
    )
    access_count = 2 * len(candidates)
    missing_location_ratio = missing_locations / access_count if access_count else 0.0

    if not candidates and not args.allow_empty_candidates:
        failures.append("no race candidates were emitted")
    if missing_functions:
        failures.append(f"{missing_functions} candidate accesses have no function name")
    if missing_location_ratio > args.max_missing_location_ratio:
        failures.append(
            "missing source-location ratio "
            f"{missing_location_ratio:.3f} exceeds {args.max_missing_location_ratio:.3f}"
        )

    report = {
        "ok": not failures,
        "thread_edge_count": len(edges),
        "thread_entries": sorted(entry for entry in actual_entries if entry),
        "candidate_count": len(candidates),
        "empty_candidates_allowed": args.allow_empty_candidates,
        "location_check_applied": bool(access_count),
        "missing_function_count": missing_functions,
        "missing_location_count": missing_locations,
        "missing_location_ratio": round(missing_location_ratio, 4),
        "truncated": bool((payload.get("summary_extra") or {}).get("truncated")),
        "failures": failures,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
