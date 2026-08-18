"""Extract property-focused LLVM atomic event families and call-chain evidence."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from src.concurrency.slice_ranker import canonical_function, normalize_source_seeds


_DEFINE_RE = re.compile(r"^define\b.*?@(?P<name>[^\s(]+)\(")
_CALL_RE = re.compile(r"\b(?:call|invoke)\b.*?@(?P<name>[^\s(]+)\(")
_ORDER_RE = re.compile(r"\b(unordered|monotonic|acquire|release|acq_rel|seq_cst)\b")
_DBG_RE = re.compile(r"!dbg !(?P<id>\d+)")
_ATOMIC_RMW_RE = re.compile(r"\batomicrmw\s+(?P<op>\w+)\b")
_CMPXCHG_RE = re.compile(r"\bcmpxchg\b")
_INTEGER_ARGUMENT_RE = re.compile(
    r"^\s*i(?P<bits>\d+)\s+"
    r"(?:(?:noundef|zeroext|signext|immarg)\s+)*"
    r"(?P<value>-?\d+|true|false)\s*$"
)


def _unquote(name: str) -> str:
    return name[1:-1] if name.startswith('"') and name.endswith('"') else name


def _atomic_kind(line: str) -> tuple[str, str | None] | None:
    if match := _ATOMIC_RMW_RE.search(line):
        return "atomicrmw", match.group("op")
    if _CMPXCHG_RE.search(line):
        return "cmpxchg", None
    if re.search(r"\bload\s+atomic\b", line):
        return "load", None
    if re.search(r"\bstore\s+atomic\b", line):
        return "store", None
    return None


def _call_arguments(line: str, call_match: re.Match[str]) -> list[dict[str, Any]]:
    """Extract position-aware constant integer arguments from one LLVM call."""

    start = call_match.end()
    depth = 0
    end = None
    for index in range(start, len(line)):
        character = line[index]
        if character == "(":
            depth += 1
        elif character == ")":
            if depth == 0:
                end = index
                break
            depth -= 1
    if end is None:
        return []
    arguments = []
    current = []
    depth = 0
    for character in line[start:end] + ",":
        if character in "([{<":
            depth += 1
        elif character in ")]}>" and depth:
            depth -= 1
        if character == "," and depth == 0:
            arguments.append("".join(current).strip())
            current = []
        else:
            current.append(character)
    constants = []
    for position, argument in enumerate(arguments):
        match = _INTEGER_ARGUMENT_RE.match(argument)
        if not match:
            continue
        raw_value = match.group("value")
        value: int | bool
        if raw_value == "true":
            value = True
        elif raw_value == "false":
            value = False
        else:
            value = int(raw_value)
        constants.append(
            {
                "index": position,
                "bit_width": int(match.group("bits")),
                "value": value,
            }
        )
    return constants


def parse_ir(
    ir_text: str, order_values: dict[int, str] | None = None
) -> tuple[
    dict[str, set[str]],
    dict[tuple[str, str], list[dict[str, Any]]],
    dict[str, list[dict[str, Any]]],
]:
    """Parse the deliberately small LLVM IR surface needed for this prototype."""

    calls: dict[str, set[str]] = defaultdict(set)
    call_sites: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    events: dict[str, list[dict[str, Any]]] = defaultdict(list)
    current: str | None = None
    for ir_line, raw_line in enumerate(ir_text.splitlines(), 1):
        if match := _DEFINE_RE.match(raw_line):
            current = _unquote(match.group("name"))
            continue
        if current is None:
            continue
        if raw_line == "}":
            current = None
            continue
        for match in _CALL_RE.finditer(raw_line):
            callee = _unquote(match.group("name"))
            if not callee.startswith("llvm."):
                calls[current].add(callee)
                constants = _call_arguments(raw_line, match)
                order_argument = constants[-1] if constants else None
                order_value = order_argument["value"] if order_argument else None
                if isinstance(order_value, bool) or order_value not in (order_values or {}):
                    order_value = None
                call_sites[(current, callee)].append(
                    {
                        "ir_line": ir_line,
                        "constant_arguments": constants,
                        "requested_order_value": order_value,
                        "requested_order": (order_values or {}).get(order_value),
                        "instruction": raw_line.strip(),
                    }
                )
        atomic = _atomic_kind(raw_line)
        if atomic is None:
            continue
        kind, operation = atomic
        orders = _ORDER_RE.findall(raw_line)
        debug = _DBG_RE.search(raw_line)
        events[current].append(
            {
                "kind": kind,
                "operation": operation,
                "orderings": orders,
                "ir_line": ir_line,
                "debug_id": int(debug.group("id")) if debug else None,
                "instruction": raw_line.strip(),
            }
        )
    return calls, call_sites, events


def _event_families(raw_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str | None], list[dict[str, Any]]] = defaultdict(list)
    for event in raw_events:
        grouped[(event["kind"], event["operation"])].append(event)
    families = []
    for (kind, operation), members in sorted(grouped.items()):
        families.append(
            {
                "kind": kind,
                "operation": operation,
                "lowered_order_alternatives": sorted(
                    {order for member in members for order in member["orderings"]}
                ),
                "instruction_count": len(members),
                "instructions": sorted(members, key=lambda item: item["ir_line"]),
            }
        )
    return families


def _call_site_payload(
    item: tuple[Any, ...],
    symbol_prefixes: list[str],
    order_values: dict[int, str],
    *,
    is_cmpxchg: bool,
) -> dict[str, Any]:
    constants = json.loads(item[4])
    payload = {
        "caller": item[0],
        "canonical_caller": canonical_function(item[0], symbol_prefixes),
        "ir_line": item[1],
        "requested_order_value": item[2],
        "requested_order": item[3],
        "constant_arguments": constants,
        "instruction": item[5],
    }
    if is_cmpxchg:
        order_arguments = [
            argument
            for argument in constants
            if not isinstance(argument["value"], bool)
            and argument["value"] in order_values
        ]
        if len(order_arguments) >= 2:
            success, failure = order_arguments[-2:]
            payload.update(
                {
                    "requested_success_order_value": success["value"],
                    "requested_success_order": order_values[success["value"]],
                    "requested_failure_order_value": failure["value"],
                    "requested_failure_order": order_values[failure["value"]],
                }
            )
    return payload


def extract_atomic_events(
    ir_text: str, scenario: dict[str, Any], bitcode: str, max_depth: int
) -> dict[str, Any]:
    order_values = {
        int(value): order
        for value, order in (scenario.get("atomic_order_values") or {}).items()
    }
    calls, call_sites, events = parse_ir(ir_text, order_values)
    symbol_prefixes = scenario.get("symbol_prefixes") or []
    decoder_functions = {
        canonical_function(function, symbol_prefixes)
        for function in scenario.get("atomic_order_decoder_functions") or []
    }
    roots = scenario.get("atomic_roots") or []
    if not roots:
        roots = [seed["function"] for seed in normalize_source_seeds(scenario)]
    canonical_roots = sorted(
        {canonical_function(root, symbol_prefixes) for root in roots}
    )
    actual_roots = sorted(
        function
        for function in set(calls) | set(events)
        if canonical_function(function, symbol_prefixes) in canonical_roots
    )

    reachable: dict[str, list[list[str]]] = defaultdict(list)
    for root in actual_roots:
        queue = deque([(root, [root])])
        best_depth: dict[str, int] = {root: 0}
        while queue:
            function, path = queue.popleft()
            if function in events:
                reachable[function].append(path)
            depth = len(path) - 1
            if depth >= max_depth:
                continue
            for callee in sorted(calls.get(function) or []):
                next_depth = depth + 1
                if next_depth > best_depth.get(callee, max_depth + 1):
                    continue
                best_depth[callee] = next_depth
                queue.append((callee, path + [callee]))

    families = []
    for function in sorted(reachable):
        paths = sorted({tuple(path) for path in reachable[function]})
        function_families = _event_families(events[function])
        is_cmpxchg = any(family["kind"] == "cmpxchg" for family in function_families)
        local_order_evidence = {
            (
                callee,
                site["ir_line"],
                site["requested_order_value"],
                site["requested_order"],
                json.dumps(site["constant_arguments"], sort_keys=True),
                site["instruction"],
            )
            for (caller, callee), sites in call_sites.items()
            if caller == function
            and canonical_function(callee, symbol_prefixes) in decoder_functions
            for site in sites
            if site["requested_order"] is not None
        }
        incoming_order_evidence = {
            (
                path[-2],
                site["ir_line"],
                site["requested_order_value"],
                site["requested_order"],
                json.dumps(site["constant_arguments"], sort_keys=True),
                site["instruction"],
            )
            for path in paths
            if len(path) >= 2
            for site in call_sites.get((path[-2], function), [])
        }
        families.append(
            {
                "function": function,
                "canonical_function": canonical_function(function, symbol_prefixes),
                "call_chains": [list(path) for path in paths],
                "canonical_call_chains": [
                    [canonical_function(item, symbol_prefixes) for item in path]
                    for path in paths
                ],
                "call_site_order_evidence": [
                    _call_site_payload(
                        item,
                        symbol_prefixes,
                        order_values,
                        is_cmpxchg=is_cmpxchg,
                    )
                    for item in sorted(
                        incoming_order_evidence,
                        key=lambda item: (item[0], item[1], item[2] or -1),
                    )
                ],
                "local_order_decoder_evidence": [
                    {
                        "decoder": item[0],
                        "canonical_decoder": canonical_function(
                            item[0], symbol_prefixes
                        ),
                        "ir_line": item[1],
                        "requested_order_value": item[2],
                        "requested_order": item[3],
                        "constant_arguments": json.loads(item[4]),
                        "instruction": item[5],
                    }
                    for item in sorted(
                        local_order_evidence,
                        key=lambda item: (item[0], item[1], item[2]),
                    )
                ],
                "families": function_families,
            }
        )
    return {
        "schema_version": 1,
        "bitcode": bitcode,
        "scenario": scenario.get("name"),
        "atomic_roots": canonical_roots,
        "max_call_depth": max_depth,
        "summary": {
            "actual_root_count": len(actual_roots),
            "event_function_count": len(families),
            "event_family_count": sum(len(item["families"]) for item in families),
            "lowered_instruction_count": sum(
                family["instruction_count"]
                for item in families
                for family in item["families"]
            ),
        },
        "actual_roots": actual_roots,
        "event_functions": families,
        "limitations": [
            "Requested orders are recovered only from direct constant integer wrapper arguments; non-constant arguments remain null.",
            "Configured local order-decoder calls are reported as evidence for inlined generic atomic implementations, but are not path-correlated to a particular lowered instruction branch.",
            "For cmpxchg wrappers, the final two recognized order arguments are interpreted as success and failure order respectively.",
            "Lowered order alternatives include every branch retained in unoptimized generic wrappers.",
            "Call-chain reachability is syntactic and bounded; it is not an interprocedural path-feasibility proof.",
            "Indirect calls are not resolved in this prototype.",
        ],
    }


def _read_ir(source: Path, llvm_dis: str) -> str:
    if source.suffix == ".ll":
        return source.read_text(errors="replace")
    with tempfile.TemporaryDirectory(prefix="fm-atomic-events-") as tmp_dir:
        output = Path(tmp_dir) / "module.ll"
        subprocess.run(
            [llvm_dis, str(source), "-o", str(output)],
            check=True,
            text=True,
            capture_output=True,
        )
        return output.read_text(errors="replace")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="LLVM bitcode (.bc) or textual IR (.ll)")
    parser.add_argument("--scenario", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--max-depth", type=int, default=3)
    parser.add_argument("--llvm-dis", default=shutil.which("llvm-dis") or "llvm-dis")
    args = parser.parse_args()
    if args.max_depth < 0:
        parser.error("--max-depth must be non-negative")

    scenario = json.loads(args.scenario.read_text())
    output = extract_atomic_events(
        _read_ir(args.input, args.llvm_dis), scenario, str(args.input), args.max_depth
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(args.out.suffix + ".tmp")
    tmp.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(args.out)
    print(json.dumps({"ok": True, "out": str(args.out), **output["summary"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
