"""Materialize a target-evidence variant while preserving Protocol IR semantics."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator


DEFAULT_VARIANT_SCHEMA = (
    Path(__file__).resolve().parents[2]
    / "tools"
    / "genmc"
    / "schema"
    / "protocol_variant.schema.json"
)

def semantic_shape(protocol: dict[str, Any]) -> dict[str, Any]:
    """Remove target evidence and prose, retaining all executable semantics."""

    shape = copy.deepcopy(protocol)
    for key in (
        "id",
        "description",
        "evidence_inputs",
        "assumptions",
        "abstractions",
    ):
        shape.pop(key, None)
    for thread in shape["threads"]:
        thread.pop("entry", None)
        thread.pop("evidence", None)
    for event in shape["events"]:
        event.pop("evidence", None)
    for property_item in shape["properties"]:
        property_item.pop("description", None)
        property_item.pop("evidence", None)
    return shape


def _rewrite_evidence(
    evidence: dict[str, Any], substitutions: dict[str, str], source_lines: dict[str, int]
) -> None:
    for field in ("function", "thread_entry", "accessor", "creator", "guarded_call"):
        value = evidence.get(field)
        if value in substitutions:
            evidence[field] = substitutions[value]
    if evidence.get("kind") == "source" and evidence.get("function") in source_lines:
        evidence["line"] = source_lines[evidence["function"]]


def materialize_variant(
    base: dict[str, Any], mapping: dict[str, Any]
) -> dict[str, Any]:
    allowed_mapping_fields = {
        "schema_version",
        "id",
        "description",
        "evidence_inputs",
        "symbol_substitutions",
        "source_lines",
        "assumptions",
        "abstractions",
    }
    unknown_fields = sorted(set(mapping) - allowed_mapping_fields)
    if unknown_fields:
        raise ValueError(f"unsupported variant mapping fields: {unknown_fields}")
    variant = copy.deepcopy(base)
    variant["id"] = mapping["id"]
    variant["description"] = mapping.get("description", base["description"])
    variant["evidence_inputs"] = copy.deepcopy(mapping["evidence_inputs"])
    substitutions = mapping.get("symbol_substitutions") or {}
    source_lines = {
        function: int(line) for function, line in (mapping.get("source_lines") or {}).items()
    }

    target_values = [thread["entry"] for thread in base["threads"]]
    for collection in (base["threads"], base["events"], base["properties"]):
        for item in collection:
            for evidence in item.get("evidence") or []:
                target_values.extend(
                    evidence.get(field)
                    for field in (
                        "function",
                        "thread_entry",
                        "accessor",
                        "creator",
                        "guarded_call",
                    )
                    if evidence.get(field)
                )
    unused_substitutions = sorted(set(substitutions) - set(target_values))
    if unused_substitutions:
        raise ValueError(f"unused symbol substitutions: {unused_substitutions}")

    for thread in variant["threads"]:
        if thread["entry"] in substitutions:
            thread["entry"] = substitutions[thread["entry"]]
        for evidence in thread.get("evidence") or []:
            _rewrite_evidence(evidence, substitutions, source_lines)
    for event in variant["events"]:
        for evidence in event.get("evidence") or []:
            _rewrite_evidence(evidence, substitutions, source_lines)
    for property_item in variant["properties"]:
        for evidence in property_item.get("evidence") or []:
            _rewrite_evidence(evidence, substitutions, source_lines)
    for field in ("assumptions", "abstractions"):
        if field in mapping:
            variant[field] = copy.deepcopy(mapping[field])

    used_source_functions = {
        evidence.get("function")
        for collection in (variant["threads"], variant["events"], variant["properties"])
        for item in collection
        for evidence in item.get("evidence") or []
        if evidence.get("kind") == "source"
    }
    unused_source_lines = sorted(set(source_lines) - used_source_functions)
    if unused_source_lines:
        raise ValueError(f"unused source line mappings: {unused_source_lines}")

    if semantic_shape(variant) != semantic_shape(base):
        raise ValueError("variant mapping changed executable Protocol IR semantics")
    return variant


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("--mapping", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--variant-schema", type=Path, default=DEFAULT_VARIANT_SCHEMA)
    args = parser.parse_args()

    base = json.loads(args.base.read_text())
    mapping = json.loads(args.mapping.read_text())
    schema = json.loads(args.variant_schema.read_text())
    Draft202012Validator(schema).validate(mapping)
    variant = materialize_variant(base, mapping)
    rendered = json.dumps(variant, indent=2, ensure_ascii=False) + "\n"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.out.with_suffix(args.out.suffix + ".tmp")
    temporary.write_text(rendered)
    temporary.replace(args.out)
    print(
        json.dumps(
            {
                "ok": True,
                "out": str(args.out),
                "semantic_shape_sha256": hashlib.sha256(
                    json.dumps(semantic_shape(variant), sort_keys=True).encode()
                ).hexdigest(),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
