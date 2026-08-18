"""Deterministically lower validated concurrent Protocol IR to a GenMC C harness."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from src.concurrency.protocol_ir import (
    DEFAULT_SCHEMA,
    _expression_refs,
    _load_control_flow,
    _load_evidence,
    validate_protocol,
)


_EVENT_MARKER_RE = re.compile(r"/\* FM_EVENT: (?P<id>[a-z][a-z0-9_]*) \*/")


def _symbol(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_]", "_", value).upper()
    return f"PROTOCOL_VALUE_{normalized}"


def _c_value(value: Any) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return _symbol(value)
    raise ValueError(f"unsupported Protocol IR value: {value!r}")


def _c_type(item: dict[str, Any], *, atomic: bool | None = None) -> str:
    use_atomic = item["atomic"] if atomic is None else atomic
    data_type = item["data_type"]
    if data_type == "sequence":
        return "atomic_uint" if use_atomic else "protocol_sequence_t"
    if use_atomic:
        mapping = {"bool": "atomic_bool", "int": "atomic_int", "uint": "atomic_uint"}
    else:
        mapping = {"bool": "bool", "int": "int", "uint": "unsigned", "enum": "int"}
    if data_type not in mapping:
        raise ValueError(
            f"C lowering does not yet support {data_type!r} with atomic={use_atomic}"
        )
    return mapping[data_type]


def _expression(expression: dict[str, Any]) -> str:
    if "const" in expression:
        return _c_value(expression["const"])
    if "object" in expression:
        return expression["object"]
    if "variable" in expression:
        return expression["variable"]
    operation = expression["op"]
    if operation in {"length", "contains", "all_unique", "before"}:
        raw_arguments = expression["args"]
        expected_arity = {"length": 1, "contains": 2, "all_unique": 1, "before": 3}
        if len(raw_arguments) != expected_arity[operation]:
            raise ValueError(
                f"{operation} expression requires {expected_arity[operation]} arguments"
            )
        sequence = raw_arguments[0].get("object")
        if not sequence:
            raise ValueError(f"{operation} expression requires a sequence object first")
        if operation == "length":
            return f"{sequence}.length"
        if operation == "all_unique":
            return f"protocol_sequence_all_unique(&{sequence})"
        value_arguments = [_expression(argument) for argument in raw_arguments[1:]]
        if operation == "contains":
            return f"protocol_sequence_contains(&{sequence}, {value_arguments[0]})"
        return (
            f"protocol_sequence_before(&{sequence}, {value_arguments[0]}, "
            f"{value_arguments[1]})"
        )
    arguments = [_expression(argument) for argument in expression["args"]]
    operators = {
        "eq": "==",
        "ne": "!=",
        "lt": "<",
        "le": "<=",
        "gt": ">",
        "ge": ">=",
        "add": "+",
        "sub": "-",
        "and": "&&",
        "or": "||",
    }
    if operation == "not":
        if len(arguments) != 1:
            raise ValueError("not expression requires exactly one argument")
        return f"(!({arguments[0]}))"
    if operation not in operators or len(arguments) < 2:
        raise ValueError(f"invalid {operation!r} expression arity")
    return "(" + f" {operators[operation]} ".join(arguments) + ")"


def _condition(expression: dict[str, Any]) -> str:
    rendered = _expression(expression)
    if rendered.startswith("(") and rendered.endswith(")"):
        return rendered
    return f"({rendered})"


def _event_lines(
    event: dict[str, Any], objects: dict[str, dict[str, Any]]
) -> list[str]:
    event_id = event["id"]
    kind = event["kind"]
    lines = [f"/* FM_EVENT: {event_id} */"]
    object_id = event.get("object")
    order = event.get("memory_order")
    if kind == "thread_create":
        target = event["target_thread"]
        lines.append(
            f"assert(pthread_create(&protocol_thread_{target}, NULL, "
            f"protocol_entry_{target}, NULL) == 0);"
        )
    elif kind == "thread_join":
        lines.append(f"assert(pthread_join(protocol_thread_{event['target_thread']}, NULL) == 0);")
    elif kind == "atomic_load":
        c_type = (
            "unsigned"
            if objects[object_id]["data_type"] == "sequence"
            else _c_type(objects[object_id], atomic=False)
        )
        lines.append(
            f"{c_type} {event['bind']} = atomic_load_explicit(&{object_id}, "
            f"memory_order_{order});"
        )
    elif kind == "atomic_store":
        stored = (
            _expression(event["expression"])
            if "expression" in event
            else _c_value(event["value"])
        )
        lines.append(
            f"atomic_store_explicit(&{object_id}, {stored}, "
            f"memory_order_{order});"
        )
    elif kind == "atomic_rmw":
        operation = event["operation"]
        function = {
            "add": "atomic_fetch_add_explicit",
            "sub": "atomic_fetch_sub_explicit",
            "and": "atomic_fetch_and_explicit",
            "or": "atomic_fetch_or_explicit",
            "xor": "atomic_fetch_xor_explicit",
            "exchange": "atomic_exchange_explicit",
        }[operation]
        invocation = (
            f"{function}(&{object_id}, {_c_value(event['value'])}, "
            f"memory_order_{order})"
        )
        if event.get("bind"):
            lines.append(
                f"{_c_type(objects[object_id], atomic=False)} "
                f"{event['bind']} = {invocation};"
            )
        else:
            lines.append(f"(void){invocation};")
    elif kind == "atomic_compare_exchange":
        c_type = _c_type(objects[object_id], atomic=False)
        expected_name = f"protocol_expected_{event_id}"
        function = (
            "atomic_compare_exchange_weak_explicit"
            if event["weak"]
            else "atomic_compare_exchange_strong_explicit"
        )
        lines.append(f"{c_type} {expected_name} = {_expression(event['expected'])};")
        invocation = (
            f"{function}(&{object_id}, &{expected_name}, "
            f"{_c_value(event['desired'])}, "
            f"memory_order_{event['success_memory_order']}, "
            f"memory_order_{event['failure_memory_order']})"
        )
        if event["retry"]:
            lines.extend([f"while (!{invocation}) {{", "}"])
        elif event.get("bind"):
            lines.append(f"bool {event['bind']} = {invocation};")
        else:
            lines.append(f"(void){invocation};")
    elif kind == "atomic_sequence_prepend":
        expected_name = f"protocol_expected_{event_id}"
        desired_name = f"protocol_desired_{event_id}"
        function = (
            "atomic_compare_exchange_weak_explicit"
            if event["weak"]
            else "atomic_compare_exchange_strong_explicit"
        )
        lines.append(f"unsigned {expected_name} = {_expression(event['expected'])};")
        lines.append(
            f"unsigned {desired_name} = {expected_name} * PROTOCOL_SEQUENCE_BASE "
            f"+ (unsigned)({_c_value(event['value'])} + 1);"
        )
        invocation = (
            f"{function}(&{object_id}, &{expected_name}, {desired_name}, "
            f"memory_order_{event['success_memory_order']}, "
            f"memory_order_{event['failure_memory_order']})"
        )
        if event["retry"]:
            lines.extend(
                [
                    f"while (!{invocation}) {{",
                    f"\t{desired_name} = {expected_name} * PROTOCOL_SEQUENCE_BASE "
                    f"+ (unsigned)({_c_value(event['value'])} + 1);",
                    "}",
                ]
            )
        else:
            lines.append(f"(void){invocation};")
    elif kind == "atomic_sequence_drain":
        target = event["target_sequence"]
        encoded = f"protocol_encoded_{event_id}"
        reversed_items = f"protocol_reversed_{event_id}"
        count = f"protocol_count_{event_id}"
        lines.extend(
            [
                f"unsigned {encoded} = atomic_exchange_explicit(&{object_id}, 0, "
                f"memory_order_{order});",
                f"int {reversed_items}[PROTOCOL_SEQUENCE_CAPACITY];",
                f"unsigned {count} = 0;",
                f"while ({encoded} != 0) {{",
                f"\tassert({count} < PROTOCOL_SEQUENCE_CAPACITY);",
                f"\t{reversed_items}[{count}++] = "
                f"(int)({encoded} % PROTOCOL_SEQUENCE_BASE) - 1;",
                f"\t{encoded} /= PROTOCOL_SEQUENCE_BASE;",
                "}",
                f"while ({count} > 0) {{",
                f"\tassert({target}.length < PROTOCOL_SEQUENCE_CAPACITY);",
                f"\t{target}.items[{target}.length++] = {reversed_items}[--{count}];",
                "}",
            ]
        )
    elif kind == "atomic_wait":
        if "expected" in event:
            operator = {
                "eq": "==",
                "ne": "!=",
                "lt": "<",
                "le": "<=",
                "gt": ">",
                "ge": ">=",
            }[event["predicate"]]
            condition = (
                f"atomic_load_explicit(&{object_id}, memory_order_{order}) "
                f"{operator} {_expression(event['expected'])}"
            )
            lines.extend([f"while (!({condition})) {{", "}"])
        else:
            lines.extend(
                [
                    f"while (atomic_load_explicit(&{object_id}, memory_order_{order}) != "
                    f"{_c_value(event['value'])}) {{",
                    "}",
                ]
            )
    elif kind == "plain_read":
        lines.append(f"{_c_type(objects[object_id])} {event['bind']} = {object_id};")
    elif kind == "plain_write":
        stored = (
            _expression(event["expression"])
            if "expression" in event
            else _c_value(event["value"])
        )
        lines.append(f"{object_id} = {stored};")
    elif kind == "assert":
        lines.append(f"assert({_expression(event['expression'])});")
    else:
        raise ValueError(f"unsupported event kind: {kind}")
    if event.get("guard"):
        body = lines[1:]
        lines = [
            lines[0],
            f"if {_condition(event['guard'])} {{",
            *[f"\t{line}" for line in body],
            "}",
        ]
    return lines


def render_harness(protocol: dict[str, Any]) -> str:
    objects = {item["id"]: item for item in protocol["objects"]}
    threads = {item["id"]: item for item in protocol["threads"]}
    events = {item["id"]: item for item in protocol["events"]}
    observers = [item for item in protocol["threads"] if item["role"] == "observer"]
    if len(observers) != 1:
        raise ValueError("C lowering requires exactly one observer thread")
    observer = observers[0]

    symbolic_values = sorted(
        {
            value
            for item in protocol["objects"]
            for value in item.get("values") or []
            if isinstance(value, str)
        }
        | {
            item["initial"]
            for item in protocol["objects"]
            if isinstance(item["initial"], str)
        }
    )
    symbolic_names = [_symbol(value) for value in symbolic_values]
    if len(symbolic_names) != len(set(symbolic_names)):
        raise ValueError("symbolic Protocol IR values collide after C normalization")
    lines = [
        "/* Generated deterministically from FM-Agent Concurrent Protocol IR. */",
        f"/* Protocol: {protocol['id']} */",
        "#include <assert.h>",
        "#include <pthread.h>",
        "#include <stdbool.h>",
        "#include <stdatomic.h>",
        "",
    ]
    sequence_objects = [
        item for item in protocol["objects"] if item["data_type"] == "sequence"
    ]
    if sequence_objects:
        capacity = max(item["capacity"] for item in sequence_objects)
        base = len(symbolic_values) + 1
        lines.extend(
            [
                f"#define PROTOCOL_SEQUENCE_CAPACITY {capacity}",
                f"#define PROTOCOL_SEQUENCE_BASE {base}",
                "typedef struct protocol_sequence {",
                "\tint items[PROTOCOL_SEQUENCE_CAPACITY];",
                "\tunsigned length;",
                "} protocol_sequence_t;",
                "",
                "static bool",
                "protocol_sequence_contains(const protocol_sequence_t *sequence, int value) {",
                "\tfor (unsigned i = 0; i < sequence->length; i++) {",
                "\t\tif (sequence->items[i] == value) {",
                "\t\t\treturn true;",
                "\t\t}",
                "\t}",
                "\treturn false;",
                "}",
                "",
                "static bool",
                "protocol_sequence_all_unique(const protocol_sequence_t *sequence) {",
                "\tfor (unsigned i = 0; i < sequence->length; i++) {",
                "\t\tfor (unsigned j = i + 1; j < sequence->length; j++) {",
                "\t\t\tif (sequence->items[i] == sequence->items[j]) {",
                "\t\t\t\treturn false;",
                "\t\t\t}",
                "\t\t}",
                "\t}",
                "\treturn true;",
                "}",
                "",
                "static bool",
                "protocol_sequence_before(const protocol_sequence_t *sequence, int first, int second) {",
                "\tint first_index = -1;",
                "\tint second_index = -1;",
                "\tfor (unsigned i = 0; i < sequence->length; i++) {",
                "\t\tif (sequence->items[i] == first && first_index < 0) {",
                "\t\t\tfirst_index = (int)i;",
                "\t\t}",
                "\t\tif (sequence->items[i] == second && second_index < 0) {",
                "\t\t\tsecond_index = (int)i;",
                "\t\t}",
                "\t}",
                "\treturn first_index >= 0 && second_index >= 0 && first_index < second_index;",
                "}",
                "",
            ]
        )
    if symbolic_values:
        lines.append("enum protocol_value {")
        for index, value in enumerate(symbolic_values):
            comma = "," if index + 1 < len(symbolic_values) else ""
            lines.append(f"\t{_symbol(value)} = {index}{comma}")
        lines.extend(["};", ""])

    for item in protocol["objects"]:
        if item["storage"] != "thread_local":
            lines.append(f"static {_c_type(item)} {item['id']};")
    non_observers = [thread for thread in protocol["threads"] if thread["id"] != observer["id"]]
    for thread in non_observers:
        lines.append(f"static pthread_t protocol_thread_{thread['id']};")
    lines.append("")
    for thread in non_observers:
        lines.append(f"static void *protocol_entry_{thread['id']}(void *unused);")
    lines.append("")

    def render_thread(thread: dict[str, Any], is_main: bool) -> None:
        if is_main:
            lines.extend(["int", "main(void) {"])
        else:
            lines.extend(
                [
                    "static void *",
                    f"protocol_entry_{thread['id']}(void *unused) {{",
                    "\t(void)unused;",
                ]
            )
        referenced_objects = {
            event.get("object")
            for event_id in thread["events"]
            for event in [events[event_id]]
            if event.get("object")
        }
        for event_id in thread["events"]:
            expression = events[event_id].get("expression")
            if expression:
                expression_objects, _ = _expression_refs(expression)
                referenced_objects.update(expression_objects)
        for item in protocol["objects"]:
            if item["storage"] == "thread_local" and item["id"] in referenced_objects:
                lines.append(
                    f"\t{_c_type(item)} {item['id']} = {_c_value(item['initial'])};"
                )
        if is_main:
            for item in protocol["objects"]:
                if item["storage"] == "thread_local":
                    continue
                if item["atomic"]:
                    lines.append(
                        f"\tatomic_init(&{item['id']}, {_c_value(item['initial'])});"
                    )
                else:
                    if item["data_type"] == "sequence":
                        lines.append(f"\t{item['id']}.length = 0;")
                    else:
                        lines.append(f"\t{item['id']} = {_c_value(item['initial'])};")
        if protocol["objects"]:
            lines.append("")
        for event_id in thread["events"]:
            for event_line in _event_lines(events[event_id], objects):
                lines.append(f"\t{event_line}" if event_line else "")
            lines.append("")
        lines.append("\treturn 0;" if is_main else "\treturn NULL;")
        lines.extend(["}", ""])

    for thread in non_observers:
        render_thread(thread, False)
    render_thread(observer, True)
    return "\n".join(lines).rstrip() + "\n"


def build_mapping(protocol: dict[str, Any], source: str, protocol_path: Path) -> dict[str, Any]:
    event_kinds = {item["id"]: item["kind"] for item in protocol["events"]}
    event_threads = {item["id"]: item["thread"] for item in protocol["events"]}
    mapped = []
    for line_number, line in enumerate(source.splitlines(), 1):
        if match := _EVENT_MARKER_RE.search(line):
            event_id = match.group("id")
            mapped.append(
                {
                    "event": event_id,
                    "kind": event_kinds[event_id],
                    "thread": event_threads[event_id],
                    "line": line_number,
                }
            )
    return {
        "schema_version": 1,
        "protocol": str(protocol_path),
        "protocol_sha256": hashlib.sha256(protocol_path.read_bytes()).hexdigest(),
        "harness_sha256": hashlib.sha256(source.encode()).hexdigest(),
        "event_count": len(mapped),
        "events": mapped,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("protocol", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--map-out", type=Path)
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    args = parser.parse_args()

    protocol = json.loads(args.protocol.read_text())
    schema = json.loads(args.schema.read_text())
    Draft202012Validator(schema).validate(protocol)
    concurrency_slice, atomic_events = _load_evidence(args.protocol, protocol)
    control_flow = _load_control_flow(args.protocol, protocol)
    fidelity_errors = validate_protocol(
        protocol, concurrency_slice, atomic_events, control_flow
    )
    if fidelity_errors:
        raise ValueError("Protocol IR fidelity validation failed:\n- " + "\n- ".join(fidelity_errors))
    source = render_harness(protocol)
    mapping = build_mapping(protocol, source, args.protocol)
    if mapping["event_count"] != len(protocol["events"]):
        raise ValueError("generated harness does not map every Protocol IR event")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.out.with_suffix(args.out.suffix + ".tmp")
    temporary.write_text(source)
    temporary.replace(args.out)
    if args.map_out:
        args.map_out.parent.mkdir(parents=True, exist_ok=True)
        map_tmp = args.map_out.with_suffix(args.map_out.suffix + ".tmp")
        map_tmp.write_text(json.dumps(mapping, indent=2, ensure_ascii=False) + "\n")
        map_tmp.replace(args.map_out)
    print(
        json.dumps(
            {
                "ok": True,
                "out": str(args.out),
                "map_out": str(args.map_out) if args.map_out else None,
                "event_count": mapping["event_count"],
                "harness_sha256": mapping["harness_sha256"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
