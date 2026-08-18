"""Extract focused LLVM comparison branches and branch-exclusive direct calls."""

from __future__ import annotations

import argparse
import json
import re
import shutil
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from src.concurrency.atomic_events import _CALL_RE, _DEFINE_RE, _read_ir, _unquote
from src.concurrency.slice_ranker import canonical_function


_BLOCK_RE = re.compile(r"^(?P<label>[-A-Za-z$._0-9]+):")
_ICMP_RE = re.compile(
    r"^\s*(?P<result>%[-A-Za-z$._0-9]+)\s*=\s*icmp\s+"
    r"(?P<predicate>\w+)\s+(?P<operand_type>\S+)\s+"
    r"(?P<lhs>.+?),\s*(?P<rhs>.+?)(?:,\s*!dbg\s*!\d+)?\s*$"
)
_COND_BRANCH_RE = re.compile(
    r"\bbr\s+i1\s+(?P<condition>%[-A-Za-z$._0-9]+),\s*"
    r"label\s+%(?P<true>[-A-Za-z$._0-9]+),\s*"
    r"label\s+%(?P<false>[-A-Za-z$._0-9]+)"
)
_BRANCH_RE = re.compile(r"\bbr\s+label\s+%(?P<target>[-A-Za-z$._0-9]+)")
_DBG_RE = re.compile(r"!dbg\s*!(?P<id>\d+)")
_RESULT_RE = re.compile(r"^\s*(?P<result>%[-A-Za-z$._0-9]+)\s*=\s*(?P<body>.+)$")
_LOAD_RE = re.compile(
    r"^load(?:\s+atomic)?\s+\S+,\s+ptr\s+(?P<address>[%@][-A-Za-z$._0-9]+)"
)
_STORE_RE = re.compile(
    r"^store(?:\s+atomic)?\s+\S+\s+(?P<value>[^,\s]+),\s+"
    r"ptr\s+(?P<address>[%@][-A-Za-z$._0-9]+)"
)
_CALL_BODY_RE = re.compile(r"^call\b.*?@(?P<name>[^\s(]+)\(")


def _reachable(start: str, successors: dict[str, set[str]]) -> set[str]:
    reached = set()
    queue = deque([start])
    while queue:
        block = queue.popleft()
        if block in reached:
            continue
        reached.add(block)
        queue.extend(sorted(successors.get(block) or []))
    return reached


def _constant_kind(value: str) -> str:
    value = value.strip()
    if value == "null":
        return "null"
    if value in {"true", "false"}:
        return "boolean"
    if re.fullmatch(r"-?\d+", value):
        return "integer"
    if value.startswith("%"):
        return "ssa"
    if value.startswith("@"):
        return "global"
    return "other"


def _trace_value(
    value: str,
    use_line: int,
    definitions: dict[str, dict[str, Any]],
    stores: dict[str, list[dict[str, Any]]],
    symbol_prefixes: list[str],
    visited: set[str] | None = None,
) -> dict[str, Any]:
    """Trace a local SSA value through a straight-line alloca spill chain."""

    visited = set(visited or ())
    if value in visited:
        return {"value": value, "steps": [], "accessors": [], "complete": False}
    visited.add(value)
    definition = definitions.get(value)
    if definition is None:
        return {
            "value": value,
            "steps": [{"kind": "unresolved", "value": value}],
            "accessors": [],
            "complete": False,
        }
    kind = definition["kind"]
    step = {
        key: item
        for key, item in definition.items()
        if key in {"kind", "result", "address", "callee", "ir_line"}
    }
    if kind == "call":
        accessor = canonical_function(definition["callee"], symbol_prefixes)
        step["canonical_callee"] = accessor
        return {
            "value": value,
            "steps": [step],
            "accessors": [accessor],
            "complete": True,
        }
    if kind != "load":
        return {"value": value, "steps": [step], "accessors": [], "complete": False}
    address = definition["address"]
    if (definitions.get(address) or {}).get("kind") != "alloca":
        return {"value": value, "steps": [step], "accessors": [], "complete": False}
    candidates = [item for item in stores.get(address) or [] if item["ir_line"] < use_line]
    if not candidates:
        return {"value": value, "steps": [step], "accessors": [], "complete": False}
    store = max(candidates, key=lambda item: item["ir_line"])
    store_step = {
        "kind": "store",
        "value": store["value"],
        "address": address,
        "ir_line": store["ir_line"],
    }
    parent = _trace_value(
        store["value"],
        store["ir_line"],
        definitions,
        stores,
        symbol_prefixes,
        visited,
    )
    return {
        "value": value,
        "steps": [step, store_step, *parent["steps"]],
        "accessors": parent["accessors"],
        "complete": parent["complete"],
    }


def parse_control_flow(
    ir_text: str, *, roots: list[str], symbol_prefixes: list[str]
) -> list[dict[str, Any]]:
    functions: dict[str, dict[str, Any]] = {}
    current_function: str | None = None
    current_block = "entry"
    for ir_line, raw_line in enumerate(ir_text.splitlines(), 1):
        if match := _DEFINE_RE.match(raw_line):
            current_function = _unquote(match.group("name"))
            current_block = "entry"
            functions[current_function] = {
                "blocks": defaultdict(lambda: {"calls": set(), "successors": set()}),
                "comparisons": {},
                "branches": [],
                "definitions": {},
                "stores": defaultdict(list),
            }
            continue
        if current_function is None:
            continue
        if raw_line == "}":
            current_function = None
            continue
        function = functions[current_function]
        if match := _BLOCK_RE.match(raw_line):
            current_block = match.group("label")
            continue
        block = function["blocks"][current_block]
        stripped = raw_line.strip()
        if result_match := _RESULT_RE.match(raw_line):
            result = result_match.group("result")
            body = result_match.group("body")
            if body.startswith("alloca "):
                function["definitions"][result] = {
                    "kind": "alloca",
                    "result": result,
                    "ir_line": ir_line,
                }
            elif load_match := _LOAD_RE.match(body):
                function["definitions"][result] = {
                    "kind": "load",
                    "result": result,
                    "address": load_match.group("address"),
                    "ir_line": ir_line,
                }
            elif call_match := _CALL_BODY_RE.match(body):
                function["definitions"][result] = {
                    "kind": "call",
                    "result": result,
                    "callee": _unquote(call_match.group("name")),
                    "ir_line": ir_line,
                }
        if store_match := _STORE_RE.match(stripped):
            function["stores"][store_match.group("address")].append(
                {
                    "value": store_match.group("value"),
                    "ir_line": ir_line,
                    "block": current_block,
                }
            )
        for call_match in _CALL_RE.finditer(raw_line):
            callee = _unquote(call_match.group("name"))
            if not callee.startswith("llvm."):
                block["calls"].add(callee)
        if match := _ICMP_RE.match(raw_line):
            debug = _DBG_RE.search(raw_line)
            function["comparisons"][match.group("result")] = {
                "predicate": match.group("predicate"),
                "operand_type": match.group("operand_type"),
                "lhs": match.group("lhs").strip(),
                "rhs": match.group("rhs").strip(),
                "rhs_kind": _constant_kind(match.group("rhs")),
                "ir_line": ir_line,
                "debug_id": int(debug.group("id")) if debug else None,
                "block": current_block,
            }
        if match := _COND_BRANCH_RE.search(raw_line):
            block["successors"].update((match.group("true"), match.group("false")))
            function["branches"].append(
                {
                    "condition": match.group("condition"),
                    "true": match.group("true"),
                    "false": match.group("false"),
                    "block": current_block,
                    "ir_line": ir_line,
                }
            )
        elif match := _BRANCH_RE.search(raw_line):
            block["successors"].add(match.group("target"))

    root_set = {canonical_function(root, symbol_prefixes) for root in roots}
    results = []
    for function_name in sorted(functions):
        canonical = canonical_function(function_name, symbol_prefixes)
        if root_set and canonical not in root_set:
            continue
        function = functions[function_name]
        successors = {
            block: set(data["successors"])
            for block, data in function["blocks"].items()
        }
        for branch in function["branches"]:
            comparison = function["comparisons"].get(branch["condition"])
            if comparison is None:
                continue
            true_reachable = _reachable(branch["true"], successors)
            false_reachable = _reachable(branch["false"], successors)
            comparison = dict(comparison)
            comparison["lhs_provenance"] = _trace_value(
                comparison["lhs"],
                comparison["ir_line"],
                function["definitions"],
                function["stores"],
                symbol_prefixes,
            )

            def calls_in(blocks: set[str]) -> list[str]:
                return sorted(
                    {
                        canonical_function(call, symbol_prefixes)
                        for block in blocks
                        for call in function["blocks"].get(
                            block, {"calls": set()}
                        )["calls"]
                    }
                )

            results.append(
                {
                    "function": function_name,
                    "canonical_function": canonical,
                    "comparison": comparison,
                    "branch": {
                        "ir_line": branch["ir_line"],
                        "true_label": branch["true"],
                        "false_label": branch["false"],
                    },
                    "true_only_calls": calls_in(true_reachable - false_reachable),
                    "false_only_calls": calls_in(false_reachable - true_reachable),
                }
            )
    return sorted(
        results,
        key=lambda item: (
            item["canonical_function"],
            item["comparison"]["ir_line"],
        ),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="LLVM bitcode (.bc) or textual IR (.ll)")
    parser.add_argument("--scenario", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--llvm-dis", default=shutil.which("llvm-dis") or "llvm-dis")
    args = parser.parse_args()

    scenario = json.loads(args.scenario.read_text())
    roots = scenario.get("control_roots") or scenario.get("focus_functions") or []
    predicates = parse_control_flow(
        _read_ir(args.input, args.llvm_dis),
        roots=roots,
        symbol_prefixes=scenario.get("symbol_prefixes") or [],
    )
    output = {
        "schema_version": 1,
        "bitcode": str(args.input),
        "scenario": scenario.get("name"),
        "control_roots": roots,
        "summary": {"predicate_count": len(predicates)},
        "predicates": predicates,
        "limitations": [
            "Only direct calls in branch-exclusive CFG blocks are reported.",
            "Switches, exception edges, indirect calls, and memory-to-SSA value provenance are not resolved.",
        ],
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.out.with_suffix(args.out.suffix + ".tmp")
    temporary.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(args.out)
    print(
        json.dumps(
            {"ok": True, "out": str(args.out), **output["summary"]}, indent=2
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
