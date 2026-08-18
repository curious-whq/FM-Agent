"""Rank SVF concurrency candidates and emit property-oriented slice seeds."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any


_SOURCE_LOC_RE = re.compile(
    r'\{\s*"ln"\s*:\s*(?P<line>\d+)\s*,\s*"cl"\s*:\s*(?P<column>\d+)'
    r'\s*,\s*"fl"\s*:\s*"(?P<file>[^"]+)"\s*\}'
)
_CLONE_SUFFIX_RE = re.compile(r"\.\d+$")


def canonical_function(name: str, symbol_prefixes: list[str] | None = None) -> str:
    """Normalize compiler clone suffixes and configured target symbol prefixes."""

    name = _CLONE_SUFFIX_RE.sub("", name or "")
    for prefix in symbol_prefixes or []:
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name


def _source_fields(source_loc: str) -> dict[str, Any]:
    match = _SOURCE_LOC_RE.search(source_loc or "")
    if not match:
        return {"file": None, "line": None, "column": None}
    return {
        "file": match.group("file"),
        "line": int(match.group("line")),
        "column": int(match.group("column")),
    }


def normalize_access(
    access: dict[str, Any], symbol_prefixes: list[str] | None = None
) -> dict[str, Any]:
    source = _source_fields(access.get("source_loc") or "")
    return {
        **access,
        **source,
        "canonical_function": canonical_function(
            access.get("function") or "", symbol_prefixes
        ),
    }


def _matches_file(path: str | None, patterns: list[str]) -> bool:
    if not path:
        return False
    normalized_path = path.replace("\\", "/").rstrip("/")
    for raw_pattern in patterns:
        pattern = str(raw_pattern).replace("\\", "/").rstrip("/")
        if pattern.startswith("./"):
            pattern = pattern[2:]
        if not pattern:
            continue
        if normalized_path == pattern or normalized_path.startswith(pattern + "/"):
            return True
        # Debug locations are commonly absolute even when a portable scenario
        # names files relative to the target root.  Match only at a path-component
        # boundary so, for example, ``src/a.c`` cannot match ``other-src/a.c``.
        suffix = "/" + pattern.lstrip("/")
        if normalized_path.endswith(suffix) or suffix + "/" in normalized_path:
            return True
    return False


def _score_pair(
    store: dict[str, Any], load: dict[str, Any], scenario: dict[str, Any]
) -> tuple[int, list[str]]:
    score = 3
    reasons = ["mhp+alias+unprotected"]
    focus_functions = set(scenario.get("focus_functions") or [])
    thread_entries = set(scenario.get("thread_entries") or [])
    focus_files = scenario.get("focus_files") or []
    infrastructure = scenario.get("infrastructure_files") or []
    keywords = [keyword.lower() for keyword in scenario.get("keywords") or []]

    for role, access in (("store", store), ("load", load)):
        function = access["canonical_function"]
        file = access.get("file")
        if function in focus_functions:
            score += 8
            reasons.append(f"{role}:focus-function:{function}")
        if function in thread_entries:
            score += 6
            reasons.append(f"{role}:thread-entry:{function}")
        if _matches_file(file, focus_files):
            score += 5
            reasons.append(f"{role}:focus-file:{file}")
        if file and file.endswith(".c"):
            score += 2
            reasons.append(f"{role}:implementation-source")
        if _matches_file(file, infrastructure):
            score -= 4
            reasons.append(f"{role}:infrastructure-penalty")
        if not file:
            score -= 1
            reasons.append(f"{role}:missing-source-location")
        target_class = (access.get("memory_targets") or {}).get("classification")
        if target_class == "shared_capable":
            score += 3
            reasons.append(f"{role}:shared-capable-target")
        elif target_class == "stack_only":
            score -= 12
            reasons.append(f"{role}:stack-only-penalty")

        searchable = " ".join(
            str(value).lower()
            for value in (function, file or "", access.get("stmt") or "")
        )
        matches = sorted({keyword for keyword in keywords if keyword in searchable})
        if matches:
            keyword_score = min(6, 2 * len(matches))
            score += keyword_score
            reasons.append(f"{role}:keywords:{','.join(matches)}")

    if store["canonical_function"] != load["canonical_function"]:
        score += 2
        reasons.append("cross-function-conflict")
    else:
        score -= 2
        reasons.append("same-function-penalty")
    if store.get("file") and load.get("file") and store["file"] != load["file"]:
        score += 1
        reasons.append("cross-file-conflict")
    return score, reasons


def _candidate_id(store: dict[str, Any], load: dict[str, Any]) -> str:
    identity = json.dumps(
        {
            "store_stmt_id": store.get("stmt_id"),
            "load_stmt_id": load.get("stmt_id"),
            "store_function": store["canonical_function"],
            "load_function": load["canonical_function"],
        },
        sort_keys=True,
    )
    return hashlib.sha256(identity.encode()).hexdigest()[:16]


def _group_key(candidate: dict[str, Any]) -> tuple[Any, ...]:
    store = candidate["store"]
    load = candidate["load"]
    return (
        store["canonical_function"],
        store.get("file"),
        store.get("line"),
        load["canonical_function"],
        load.get("file"),
        load.get("line"),
    )


def rank_candidates(payload: dict[str, Any], scenario: dict[str, Any]) -> list[dict[str, Any]]:
    ranked = []
    symbol_prefixes = scenario.get("symbol_prefixes") or []
    for candidate in payload.get("race_candidates") or []:
        store = normalize_access(candidate.get("store") or {}, symbol_prefixes)
        load = normalize_access(candidate.get("load") or {}, symbol_prefixes)
        score, reasons = _score_pair(store, load, scenario)
        ranked.append(
            {
                "id": _candidate_id(store, load),
                "score": score,
                "reasons": reasons,
                "store": store,
                "load": load,
                "evidence": {
                    "mhp": bool(candidate.get("mhp")),
                    "alias": bool(candidate.get("alias")),
                    "protected_by_common_lock": bool(
                        candidate.get("protected_by_common_lock")
                    ),
                },
            }
        )
    ranked.sort(
        key=lambda item: (
            -item["score"],
            item["store"].get("stmt_id") or 0,
            item["load"].get("stmt_id") or 0,
            item["id"],
        )
    )
    return ranked


def normalize_source_seeds(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    """Return deterministic, minimally validated property-defined source seeds."""

    seeds = []
    for index, raw_seed in enumerate(scenario.get("source_seeds") or []):
        seed = dict(raw_seed)
        missing = [
            field
            for field in ("function", "file", "line", "role")
            if seed.get(field) in (None, "")
        ]
        if missing:
            raise ValueError(
                f"source_seeds[{index}] is missing required fields: {', '.join(missing)}"
            )
        if not isinstance(seed["line"], int) or seed["line"] < 1:
            raise ValueError(f"source_seeds[{index}].line must be a positive integer")
        seed["function"] = canonical_function(
            str(seed["function"]), scenario.get("symbol_prefixes") or []
        )
        seeds.append(seed)
    return sorted(
        seeds,
        key=lambda seed: (seed["file"], seed["line"], seed["function"], seed["role"]),
    )


def validate_source_seeds(source_root: Path, seeds: list[dict[str, Any]]) -> None:
    """Check that each seed resolves to its named source function or body."""

    root = source_root.resolve()
    for seed in seeds:
        source = (root / seed["file"]).resolve()
        if not source.is_relative_to(root):
            raise ValueError(f"source seed escapes source root: {seed['file']}")
        if not source.is_file():
            raise ValueError(f"source seed file does not exist: {seed['file']}")
        lines = source.read_text(errors="replace").splitlines()
        line_index = seed["line"] - 1
        if line_index >= len(lines):
            raise ValueError(
                f"source seed line is outside {seed['file']}: {seed['line']}"
            )
        nearby = "\n".join(lines[max(0, line_index - 2) : line_index + 3])
        if seed["function"] not in nearby and not _function_contains_line(
            lines, seed["function"], line_index
        ):
            raise ValueError(
                f"source seed does not name {seed['function']} near "
                f"{seed['file']}:{seed['line']}"
            )


def _function_contains_line(lines: list[str], function: str, line_index: int) -> bool:
    """Conservatively recognize a C-like function body containing a source line."""

    declaration = re.compile(rf"\b{re.escape(function)}\s*\(")
    test_macro = re.compile(rf"\bTEST_BEGIN\s*\(\s*{re.escape(function)}\s*\)")
    for start in range(line_index, max(-1, line_index - 1000), -1):
        if not (declaration.search(lines[start]) or test_macro.search(lines[start])):
            continue
        depth = 0
        opened = False
        for current in range(start, line_index + 1):
            depth += lines[current].count("{")
            if lines[current].count("{"):
                opened = True
            depth -= lines[current].count("}")
            if opened and depth <= 0 and current < line_index:
                break
        if opened and depth > 0:
            return True
    return False


def build_slice(
    payload: dict[str, Any],
    scenario: dict[str, Any],
    source_result: str,
    *,
    source_seeds_validated: bool = False,
) -> dict[str, Any]:
    ranked = rank_candidates(payload, scenario)
    protocol_seeds = normalize_source_seeds(scenario)
    summary_extra = payload.get("summary_extra") or {}
    top_k = int(scenario.get("top_k") or 20)
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for candidate in ranked:
        grouped[_group_key(candidate)].append(candidate)
    ordered_groups = sorted(
        grouped.items(),
        key=lambda item: (
            -item[1][0]["score"],
            item[1][0]["store"].get("stmt_id") or 0,
            item[1][0]["load"].get("stmt_id") or 0,
        ),
    )
    max_per_function_pair = int(scenario.get("max_per_function_pair") or 3)
    function_pair_counts: dict[tuple[str, str], int] = defaultdict(int)
    selected_groups = []
    for key, members in ordered_groups:
        function_pair = (key[0], key[3])
        if function_pair_counts[function_pair] >= max_per_function_pair:
            continue
        selected_groups.append((key, members))
        function_pair_counts[function_pair] += 1
        if len(selected_groups) >= top_k:
            break
    selected = [members[0] for _, members in selected_groups]

    functions = sorted(
        {
            access["canonical_function"]
            for candidate in selected
            for access in (candidate["store"], candidate["load"])
            if access["canonical_function"]
        }
        | {seed["function"] for seed in protocol_seeds}
    )
    files = sorted(
        {
            access["file"]
            for candidate in selected
            for access in (candidate["store"], candidate["load"])
            if access.get("file")
        }
        | {seed["file"] for seed in protocol_seeds}
    )
    expected_entries = set(scenario.get("thread_entries") or [])
    thread_edges = [
        edge
        for edge in payload.get("thread_edges") or []
        if not expected_entries or edge.get("thread_entry") in expected_entries
    ]
    return {
        "schema_version": 1,
        "scenario": scenario,
        "properties": scenario.get("properties") or [],
        "protocol_seeds": protocol_seeds,
        "source_result": source_result,
        "input_summary": {
            "candidate_count": len(ranked),
            "mhp_alias_pairs": int(summary_extra.get("mhp_alias_pairs") or 0),
            "stack_local_pairs_filtered": int(
                summary_extra.get("stack_local_pairs_filtered") or 0
            ),
            "thread_edge_count": len(payload.get("thread_edges") or []),
            "protocol_seed_count": len(protocol_seeds),
            "source_seeds_validated": source_seeds_validated,
            "truncated": bool(summary_extra.get("truncated")),
        },
        "selection": {
            "top_k": top_k,
            "selected_count": len(selected),
            "max_per_function_pair": max_per_function_pair,
            "functions": functions,
            "files": files,
            "thread_edges": thread_edges,
            "candidate_ids": [candidate["id"] for candidate in selected],
        },
        "groups": [
            {
                "store_function": key[0],
                "store_file": key[1],
                "store_line": key[2],
                "load_function": key[3],
                "load_file": key[4],
                "load_line": key[5],
                "representative_id": members[0]["id"],
                "candidate_count": len(members),
                "candidate_ids": [candidate["id"] for candidate in members],
            }
            for key, members in selected_groups
        ],
        "ranked_candidates": selected,
        "assumptions": scenario.get("assumptions") or [],
        "limitations": [
            "This is a ranking and slice seed, not a proof of reachability or a bug verdict.",
            "A truncated source result may omit higher-value candidates outside the emitted pool.",
            "Missing LLVM debug locations remain null and are not inferred.",
            "Unprotected race candidates do not represent LLVM atomic load, store, atomicrmw, or cmpxchg events.",
            "Protocol seeds are property-defined source locations; a later extraction stage must lower their atomic events for GenMC.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path, help="fm-svf-mhp JSON result")
    parser.add_argument("--scenario", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--source-root",
        type=Path,
        help="validate scenario source seeds relative to this target source root",
    )
    args = parser.parse_args()

    payload = json.loads(args.result.read_text())
    scenario = json.loads(args.scenario.read_text())
    seeds = normalize_source_seeds(scenario)
    if args.source_root is not None:
        validate_source_seeds(args.source_root, seeds)
    output = build_slice(
        payload,
        scenario,
        str(args.result),
        source_seeds_validated=args.source_root is not None,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(args.out.suffix + ".tmp")
    tmp.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(args.out)
    print(
        json.dumps(
            {
                "ok": True,
                "out": str(args.out),
                "selected": output["selection"]["selected_count"],
                "functions": output["selection"]["functions"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
