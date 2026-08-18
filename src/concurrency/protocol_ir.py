"""Validate the generic concurrent Protocol IR and its evidence fidelity."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator


DEFAULT_SCHEMA = (
    Path(__file__).resolve().parents[2]
    / "tools"
    / "genmc"
    / "schema"
    / "protocol_ir.schema.json"
)


def _duplicates(values: list[str]) -> list[str]:
    return sorted(value for value, count in Counter(values).items() if count > 1)


def _expression_refs(expression: dict[str, Any]) -> tuple[set[str], set[str]]:
    objects: set[str] = set()
    variables: set[str] = set()
    if "object" in expression:
        objects.add(expression["object"])
    elif "variable" in expression:
        variables.add(expression["variable"])
    for argument in expression.get("args") or []:
        child_objects, child_variables = _expression_refs(argument)
        objects.update(child_objects)
        variables.update(child_variables)
    return objects, variables


def _normalized_operation(operation: str | None) -> str | None:
    return {"xchg": "exchange"}.get(operation, operation)


def _expression_nodes(expression: dict[str, Any]):
    yield expression
    for argument in expression.get("args") or []:
        yield from _expression_nodes(argument)


def _order_evidence_sites(function: dict[str, Any]) -> list[dict[str, Any]]:
    """Combine wrapper-call and configured in-function order-decoder evidence."""

    return [
        *(function.get("call_site_order_evidence") or []),
        *(function.get("local_order_decoder_evidence") or []),
    ]


def _atomic_evidence_keys(payload: dict[str, Any]) -> set[tuple[Any, ...]]:
    keys = set()
    for function in payload.get("event_functions") or []:
        for family in function.get("families") or []:
            direct_orders = family.get("lowered_order_alternatives") or []
            if family.get("kind") != "cmpxchg" and len(direct_orders) == 1:
                keys.add(
                    (
                        function.get("canonical_function"),
                        family.get("kind"),
                        family.get("operation"),
                        direct_orders[0],
                        None,
                    )
                )
            for site in _order_evidence_sites(function):
                if family.get("kind") == "cmpxchg":
                    order = site.get("requested_success_order")
                    failure_order = site.get("requested_failure_order")
                else:
                    order = site.get("requested_order")
                    failure_order = None
                if not order or (family.get("kind") == "cmpxchg" and not failure_order):
                    continue
                keys.add(
                    (
                        function.get("canonical_function"),
                        family.get("kind"),
                        family.get("operation"),
                        order,
                        failure_order,
                    )
                )
    return keys


def _atomic_evidence_chains(
    payload: dict[str, Any],
) -> dict[tuple[Any, ...], set[str]]:
    chains: dict[tuple[Any, ...], set[str]] = {}
    for function in payload.get("event_functions") or []:
        chain_functions = {
            item
            for chain in function.get("canonical_call_chains") or []
            for item in chain
        }
        for family in function.get("families") or []:
            direct_orders = family.get("lowered_order_alternatives") or []
            if family.get("kind") != "cmpxchg" and len(direct_orders) == 1:
                key = (
                    function.get("canonical_function"),
                    family.get("kind"),
                    family.get("operation"),
                    direct_orders[0],
                    None,
                )
                chains.setdefault(key, set()).update(chain_functions)
            for site in _order_evidence_sites(function):
                if family.get("kind") == "cmpxchg":
                    order = site.get("requested_success_order")
                    failure_order = site.get("requested_failure_order")
                else:
                    order = site.get("requested_order")
                    failure_order = None
                if not order or (family.get("kind") == "cmpxchg" and not failure_order):
                    continue
                key = (
                    function.get("canonical_function"),
                    family.get("kind"),
                    family.get("operation"),
                    order,
                    failure_order,
                )
                chains.setdefault(key, set()).update(chain_functions)
    return chains


def _atomic_evidence_sites(
    payload: dict[str, Any],
) -> dict[tuple[Any, ...], list[dict[str, Any]]]:
    sites: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for function in payload.get("event_functions") or []:
        for family in function.get("families") or []:
            for site in _order_evidence_sites(function):
                if family.get("kind") == "cmpxchg":
                    order = site.get("requested_success_order")
                    failure_order = site.get("requested_failure_order")
                else:
                    order = site.get("requested_order")
                    failure_order = None
                if not order or (family.get("kind") == "cmpxchg" and not failure_order):
                    continue
                key = (
                    function.get("canonical_function"),
                    family.get("kind"),
                    family.get("operation"),
                    order,
                    failure_order,
                )
                sites.setdefault(key, []).append(site)
    return sites


def _load_evidence(ir_path: Path, protocol: dict[str, Any]) -> tuple[dict, dict]:
    base = ir_path.resolve().parent
    inputs = protocol["evidence_inputs"]
    concurrency_slice = json.loads((base / inputs["concurrency_slice"]).read_text())
    atomic_paths = inputs["atomic_events"]
    if isinstance(atomic_paths, str):
        atomic_paths = [atomic_paths]
    atomic_payloads = [json.loads((base / path).read_text()) for path in atomic_paths]
    atomic_events = {
        "schema_version": 1,
        "evidence_inputs": list(atomic_paths),
        "event_functions": [
            function
            for payload in atomic_payloads
            for function in payload.get("event_functions") or []
        ],
    }
    return concurrency_slice, atomic_events


def _load_control_flow(ir_path: Path, protocol: dict[str, Any]) -> dict[str, Any]:
    control_path = protocol["evidence_inputs"].get("control_flow")
    if not control_path:
        return {}
    return json.loads((ir_path.resolve().parent / control_path).read_text())


def validate_protocol(
    protocol: dict[str, Any],
    concurrency_slice: dict[str, Any],
    atomic_events: dict[str, Any],
    control_flow: dict[str, Any] | None = None,
) -> list[str]:
    errors: list[str] = []
    objects = {item["id"]: item for item in protocol["objects"]}
    threads = {item["id"]: item for item in protocol["threads"]}
    events = {item["id"]: item for item in protocol["events"]}

    for object_id, item in objects.items():
        if item["data_type"] != "sequence":
            continue
        values = item.get("values") or []
        if item.get("initial") is not None:
            errors.append(f"sequence object {object_id} must use null as its empty initial value")
        if any(not isinstance(value, str) for value in values):
            errors.append(f"sequence object {object_id} values must be symbolic strings")
        if len(values) != len(set(values)):
            errors.append(f"sequence object {object_id} has duplicate values")
        if len(values) > item["capacity"]:
            errors.append(f"sequence object {object_id} has more values than its capacity")

    for label, identifiers in (
        ("object", [item["id"] for item in protocol["objects"]]),
        ("thread", [item["id"] for item in protocol["threads"]]),
        ("event", [item["id"] for item in protocol["events"]]),
        ("property", [item["id"] for item in protocol["properties"]]),
    ):
        for duplicate in _duplicates(identifiers):
            errors.append(f"duplicate {label} id: {duplicate}")

    scheduled = [event for thread in protocol["threads"] for event in thread["events"]]
    for duplicate in _duplicates(scheduled):
        errors.append(f"event is scheduled by more than one thread: {duplicate}")
    for missing in sorted(set(events) - set(scheduled)):
        errors.append(f"event is not scheduled by any thread: {missing}")
    for unknown in sorted(set(scheduled) - set(events)):
        errors.append(f"thread schedule references unknown event: {unknown}")

    source_keys = {
        (seed.get("function"), seed.get("file"), seed.get("line"))
        for seed in concurrency_slice.get("protocol_seeds") or []
    }
    edge_keys = {
        (edge.get("creator"), edge.get("thread_entry"), edge.get("via"))
        for edge in (concurrency_slice.get("selection") or {}).get("thread_edges") or []
    }
    atomic_keys = _atomic_evidence_keys(atomic_events)
    atomic_chains = _atomic_evidence_chains(atomic_events)
    atomic_sites = _atomic_evidence_sites(atomic_events)
    scenario_properties = concurrency_slice.get("properties") or []
    scenario_assumptions = concurrency_slice.get("assumptions") or []
    control_keys = {
        (
            item.get("canonical_function"),
            (item.get("comparison") or {}).get("predicate"),
            (item.get("comparison") or {}).get("operand_type"),
            (item.get("comparison") or {}).get("rhs"),
            (item.get("comparison") or {}).get("rhs_kind"),
            branch,
            call,
            accessor,
        )
        for item in (control_flow or {}).get("predicates") or []
        for provenance in [
            ((item.get("comparison") or {}).get("lhs_provenance") or {})
        ]
        if provenance.get("complete")
        for accessor in (provenance.get("accessors") or [])
        for branch, calls in (
            ("true", item.get("true_only_calls") or []),
            ("false", item.get("false_only_calls") or []),
        )
        for call in calls
    }

    def check_evidence(owner: str, evidence_items: list[dict[str, Any]]) -> None:
        for evidence in evidence_items:
            kind = evidence["kind"]
            if kind == "source":
                key = (evidence["function"], evidence["file"], evidence["line"])
                if key not in source_keys:
                    errors.append(f"{owner} has unsupported source evidence: {key}")
            elif kind == "thread_edge":
                key = (evidence["creator"], evidence["thread_entry"], evidence["via"])
                if key not in edge_keys:
                    errors.append(f"{owner} has unsupported thread-edge evidence: {key}")
            elif kind == "atomic_event":
                order = evidence.get("success_memory_order", evidence.get("memory_order"))
                key = (
                    evidence["function"],
                    evidence["event_kind"],
                    evidence.get("operation"),
                    order,
                    evidence.get("failure_memory_order"),
                )
                if key not in atomic_keys:
                    errors.append(f"{owner} has unsupported atomic-event evidence: {key}")
            elif kind == "scenario_property":
                if evidence["property_index"] >= len(scenario_properties):
                    errors.append(
                        f"{owner} references missing scenario property: "
                        f"{evidence['property_index']}"
                    )
            elif kind == "scenario_assumption":
                if evidence["assumption_index"] >= len(scenario_assumptions):
                    errors.append(
                        f"{owner} references missing scenario assumption: "
                        f"{evidence['assumption_index']}"
                    )
            elif kind == "control_predicate":
                key = (
                    evidence["function"],
                    evidence["predicate"],
                    evidence["operand_type"],
                    evidence["rhs"],
                    evidence["rhs_kind"],
                    evidence["branch"],
                    evidence["guarded_call"],
                    evidence["accessor"],
                )
                if key not in control_keys:
                    errors.append(f"{owner} has unsupported control-predicate evidence: {key}")

    for thread_id, thread in threads.items():
        check_evidence(f"thread {thread_id}", thread.get("evidence") or [])
        bound_variables: set[str] = set()
        for event_id in thread["events"]:
            if event_id not in events:
                continue
            event = events[event_id]
            if event["thread"] != thread_id:
                errors.append(
                    f"event {event_id} declares thread {event['thread']} but is scheduled by {thread_id}"
                )
            object_id = event.get("object")
            if object_id and object_id not in objects:
                errors.append(f"event {event_id} references unknown object: {object_id}")
            target_thread = event.get("target_thread")
            if target_thread and target_thread not in threads:
                errors.append(
                    f"event {event_id} references unknown target thread: {target_thread}"
                )
            target_sequence = event.get("target_sequence")
            if target_sequence:
                target_object = objects.get(target_sequence)
                if target_object is None:
                    errors.append(
                        f"event {event_id} references unknown target sequence: {target_sequence}"
                    )
                elif target_object["data_type"] != "sequence" or target_object["atomic"]:
                    errors.append(
                        f"event {event_id} target {target_sequence} is not a plain sequence"
                    )
            if event["kind"].startswith("atomic_") and object_id in objects:
                if not objects[object_id]["atomic"]:
                    errors.append(f"atomic event {event_id} targets non-atomic object {object_id}")
                order = event.get("memory_order")
                legal_orders = {
                    "atomic_load": {"relaxed", "consume", "acquire", "seq_cst"},
                    "atomic_wait": {"relaxed", "consume", "acquire", "seq_cst"},
                    "atomic_store": {"relaxed", "release", "seq_cst"},
                    "atomic_rmw": {"relaxed", "acquire", "release", "acq_rel", "seq_cst"},
                }.get(event["kind"])
                if legal_orders is not None and order not in legal_orders:
                    errors.append(
                        f"atomic event {event_id} uses illegal {event['kind']} "
                        f"memory order: {order}"
                    )
            if event["kind"] in {"atomic_sequence_prepend", "atomic_sequence_drain"}:
                if object_id in objects and objects[object_id]["data_type"] != "sequence":
                    errors.append(
                        f"atomic sequence event {event_id} targets non-sequence object {object_id}"
                    )
            if event["kind"].startswith("plain_") and object_id in objects:
                if objects[object_id]["atomic"]:
                    errors.append(f"plain event {event_id} targets atomic object {object_id}")
            atomic_evidence = [
                item for item in event["evidence"] if item["kind"] == "atomic_event"
            ]
            assumption_evidence = [
                item
                for item in event["evidence"]
                if item["kind"] == "scenario_assumption"
            ]
            source_evidence = [
                item for item in event["evidence"] if item["kind"] == "source"
            ]
            environment_atomic = bool(
                event["kind"].startswith("atomic_")
                and object_id in objects
                and objects[object_id]["storage"] == "environment"
            )
            if (
                event["kind"].startswith("atomic_")
                and not atomic_evidence
                and not environment_atomic
            ):
                errors.append(f"atomic event {event_id} has no atomic-event evidence")
            if environment_atomic and not assumption_evidence:
                errors.append(
                    f"environment atomic event {event_id} has no scenario-assumption evidence"
                )
            if event["kind"].startswith("atomic_") and not source_evidence:
                errors.append(f"atomic event {event_id} has no source evidence")
            expected_kind = {
                "atomic_load": "load",
                "atomic_wait": "load",
                "atomic_store": "store",
                "atomic_rmw": "atomicrmw",
                "atomic_compare_exchange": "cmpxchg",
                "atomic_sequence_prepend": "cmpxchg",
                "atomic_sequence_drain": "atomicrmw",
            }.get(event["kind"])
            for evidence in atomic_evidence:
                if evidence["event_kind"] != expected_kind:
                    errors.append(f"atomic kind mismatch for event {event_id}")
                if event["kind"] in {
                    "atomic_compare_exchange",
                    "atomic_sequence_prepend",
                }:
                    if evidence.get("success_memory_order") != event.get("success_memory_order"):
                        errors.append(f"success memory-order mismatch for event {event_id}")
                    if evidence.get("failure_memory_order") != event.get("failure_memory_order"):
                        errors.append(f"failure memory-order mismatch for event {event_id}")
                elif evidence["memory_order"] != event.get("memory_order"):
                    errors.append(f"memory-order mismatch for event {event_id}")
                if _normalized_operation(evidence.get("operation")) != event.get("operation"):
                    errors.append(f"atomic operation mismatch for event {event_id}")
                order = evidence.get("success_memory_order", evidence.get("memory_order"))
                key = (
                    evidence["function"],
                    evidence["event_kind"],
                    evidence.get("operation"),
                    order,
                    evidence.get("failure_memory_order"),
                )
                source_functions = {item["function"] for item in source_evidence}
                if source_functions and not source_functions.intersection(
                    atomic_chains.get(key) or set()
                ):
                    errors.append(
                        f"atomic call-chain mismatch for event {event_id}: "
                        f"none of {sorted(source_functions)} reaches {evidence['function']}"
                    )
                expected_arguments = evidence.get("arguments") or []
                if expected_arguments:
                    matching_site = False
                    for site in atomic_sites.get(key) or []:
                        actual_by_index = {
                            item["index"]: (item.get("bit_width"), item.get("value"))
                            for item in site.get("constant_arguments") or []
                        }
                        if all(
                            actual_by_index.get(item["index"])
                            == (item["bit_width"], item["value"])
                            for item in expected_arguments
                        ):
                            matching_site = True
                            break
                    if not matching_site:
                        errors.append(
                            f"atomic argument mismatch for event {event_id}: "
                            f"{expected_arguments}"
                        )
            if (
                event["kind"] == "atomic_rmw"
                and event.get("operation") != "exchange"
                and atomic_evidence
            ):
                operand_evidence = [
                    argument
                    for evidence in atomic_evidence
                    for argument in evidence.get("arguments") or []
                    if argument["role"] == "operand"
                ]
                if not operand_evidence:
                    errors.append(f"atomic RMW event {event_id} has no operand evidence")
                elif not any(item["value"] == event.get("value") for item in operand_evidence):
                    errors.append(f"atomic RMW operand mismatch for event {event_id}")
            if event["kind"] in {
                "atomic_compare_exchange",
                "atomic_sequence_prepend",
            } and atomic_evidence:
                order_roles = {
                    argument["role"]
                    for evidence in atomic_evidence
                    for argument in evidence.get("arguments") or []
                }
                for role in ("success_order", "failure_order"):
                    if role not in order_roles:
                        errors.append(
                            f"atomic compare-exchange event {event_id} has no {role} argument evidence"
                        )
            if event["kind"] == "thread_create" and not any(
                item["kind"] == "thread_edge" for item in event["evidence"]
            ):
                errors.append(f"thread-create event {event_id} has no thread-edge evidence")
            if event["kind"] == "assert" and not any(
                item["kind"] == "scenario_property" for item in event["evidence"]
            ):
                errors.append(f"assertion event {event_id} has no property evidence")
            for expression_label in ("guard", "expression", "expected"):
                expression = event.get(expression_label)
                if not expression:
                    continue
                expression_objects, variables = _expression_refs(expression)
                for unknown_object in sorted(expression_objects - set(objects)):
                    errors.append(
                        f"event {event_id} {expression_label} references unknown object: "
                        f"{unknown_object}"
                    )
                for atomic_object in sorted(
                    object_id
                    for object_id in expression_objects.intersection(objects)
                    if objects[object_id]["atomic"]
                ):
                    errors.append(
                        f"event {event_id} {expression_label} directly references atomic "
                        f"object {atomic_object}; bind an explicit atomic load instead"
                    )
                for unbound in sorted(variables - bound_variables):
                    errors.append(
                        f"event {event_id} {expression_label} references unbound variable: "
                        f"{unbound}"
                    )
                for node in _expression_nodes(expression):
                    if node.get("op") not in {
                        "length",
                        "contains",
                        "all_unique",
                        "before",
                    }:
                        continue
                    first_argument = (node.get("args") or [{}])[0]
                    sequence_id = first_argument.get("object")
                    sequence_object = objects.get(sequence_id)
                    if (
                        sequence_object is None
                        or sequence_object["data_type"] != "sequence"
                        or sequence_object["atomic"]
                    ):
                        errors.append(
                            f"event {event_id} sequence expression targets invalid object: "
                            f"{sequence_id}"
                        )
            if event.get("guard") and event.get("bind"):
                errors.append(
                    f"guarded event {event_id} cannot bind a variable outside its conditional scope"
                )
            if event["kind"] in {
                "atomic_compare_exchange",
                "atomic_sequence_prepend",
            } and event.get("retry") and event.get("bind"):
                errors.append(
                    f"retrying compare-exchange event {event_id} cannot bind a result"
                )
            if event.get("guard"):
                control_evidence = [
                    item
                    for item in event["evidence"]
                    if item["kind"] == "control_predicate"
                ]
                if not control_evidence and not assumption_evidence:
                    errors.append(
                        f"guarded event {event_id} has neither control-predicate "
                        "nor scenario-assumption evidence"
                    )
                for evidence in control_evidence:
                    if evidence["abstract_guard"] != event["guard"]:
                        errors.append(
                            f"abstract guard mismatch for event {event_id}"
                        )
                    abstract_object = evidence["abstract_object"]
                    guard_objects, _ = _expression_refs(event["guard"])
                    if abstract_object not in guard_objects:
                        errors.append(
                            f"control evidence object mismatch for event {event_id}: "
                            f"{abstract_object}"
                        )
                    if evidence["rhs_kind"] == "null" and abstract_object in objects:
                        encoding = objects[abstract_object].get("concrete_values")
                        if not encoding:
                            errors.append(
                                f"null guard event {event_id} has no concrete value encoding "
                                f"for {abstract_object}"
                            )
                        else:
                            predicate_true_for_non_null = evidence["predicate"] == "ne"
                            selected_true_branch = evidence["branch"] == "true"
                            non_null_selected = (
                                predicate_true_for_non_null == selected_true_branch
                            )
                            expected_value = encoding[
                                "non_null" if non_null_selected else "null"
                            ]
                            expected_guard = {
                                "op": "eq",
                                "args": [
                                    {"object": abstract_object},
                                    {"const": expected_value},
                                ],
                            }
                            if event["guard"] != expected_guard:
                                errors.append(
                                    f"concrete nullness mapping mismatch for event {event_id}"
                                )
            if event.get("bind"):
                if event["bind"] in bound_variables:
                    errors.append(
                        f"event {event_id} rebinds variable: {event['bind']}"
                    )
                bound_variables.add(event["bind"])
            check_evidence(f"event {event_id}", event["evidence"])

    for property_item in protocol["properties"]:
        assertion_id = property_item["assertion_event"]
        if assertion_id not in events:
            errors.append(
                f"property {property_item['id']} references unknown assertion: {assertion_id}"
            )
        elif events[assertion_id]["kind"] != "assert":
            errors.append(
                f"property {property_item['id']} references non-assert event: {assertion_id}"
            )
        check_evidence(f"property {property_item['id']}", property_item["evidence"])

    release_orders = {"release", "acq_rel", "seq_cst"}
    acquire_orders = {"acquire", "acq_rel", "seq_cst"}
    for relation in protocol.get("relations") or []:
        source = events.get(relation["from"])
        target = events.get(relation["to"])
        if source is None or target is None:
            errors.append(
                f"relation references unknown event: {relation['from']} -> {relation['to']}"
            )
            continue
        for object_id in relation.get("objects") or []:
            if object_id not in objects:
                errors.append(f"relation references unknown object: {object_id}")
        if relation["kind"] == "synchronizes_with":
            source_order = source.get("success_memory_order", source.get("memory_order"))
            target_order = target.get("success_memory_order", target.get("memory_order"))
            if source_order not in release_orders:
                errors.append(f"synchronizes_with source is not release-capable: {source['id']}")
            if target_order not in acquire_orders:
                errors.append(f"synchronizes_with target is not acquire-capable: {target['id']}")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("protocol", type=Path)
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    protocol = json.loads(args.protocol.read_text())
    schema = json.loads(args.schema.read_text())
    schema_errors = sorted(
        Draft202012Validator(schema).iter_errors(protocol),
        key=lambda error: list(error.absolute_path),
    )
    errors = [
        f"schema {'.'.join(map(str, error.absolute_path)) or '<root>'}: {error.message}"
        for error in schema_errors
    ]
    if not errors:
        concurrency_slice, atomic_events = _load_evidence(args.protocol, protocol)
        control_flow = _load_control_flow(args.protocol, protocol)
        errors.extend(
            validate_protocol(protocol, concurrency_slice, atomic_events, control_flow)
        )
    report = {
        "ok": not errors,
        "protocol": str(args.protocol),
        "object_count": len(protocol.get("objects") or []),
        "thread_count": len(protocol.get("threads") or []),
        "event_count": len(protocol.get("events") or []),
        "property_count": len(protocol.get("properties") or []),
        "errors": errors,
    }
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print("Protocol IR valid." if report["ok"] else "Protocol IR invalid.")
        for error in errors:
            print(f"- {error}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
