"""Shared-state realism assessment for Tier-2 scenarios.

Tier-2 guided scheduling reproduces whatever the scenario's real code does —
but if the scenario accesses state that real jemalloc does NOT share across
threads (e.g. thread-local tcache fields), the reproduced "bug" is an
artifact of the slice, not a real fault. This module checks a candidate
shared object against the static MHP evidence and the project's locking
patterns so scenarios stay faithful.

Checks:
  1. MHP evidence: the object must appear in fm_agent/mhp_evidence.json with
     accesses from >= 2 partitions (or the caller's accessing functions must
     be reachable from >= 2 thread roles).
  2. Locking: every accessing function should hold a mutex (pthread_mutex_*
     / malloc_mutex_*) OR the object access must be atomic. Objects that are
     read-only after boot (no stores anywhere) are also realistic.
  3. Writes: the object must be WRITTEN by at least one accessing function —
     a read-only object races nothing.

Returns a report with per-check verdicts and an overall "realistic" flag.
"""

from __future__ import annotations

import json
import os
import re

_LOCK_CALLS = re.compile(
    r"\b(?:pthread_mutex_lock|pthread_mutex_unlock|pthread_rwlock_rdlock|"
    r"pthread_rwlock_wrlock|pthread_rwlock_unlock|malloc_mutex_lock|"
    r"malloc_mutex_unlock)\s*\("
)
_ATOMIC_CALLS = re.compile(
    r"\b(?:atomic_(?:load|store|fetch|exchange|compare_exchange|add|sub)_\w+|"
    r"__atomic_(?:load|store|exchange|fetch_add|fetch_sub))\s*\("
)
_STORE_PATTERN = re.compile(r"\b(?:atomic_store|__atomic_store)")


def _load_evidence(proj_dir: str) -> dict:
    path = os.path.join(proj_dir, "fm_agent", "mhp_evidence.json")
    if os.path.isfile(path):
        try:
            return json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    return {}


def _function_body(proj_dir: str, func: str) -> str | None:
    """Find the function's definition text in the project's .c files."""
    sig = re.compile(
        r"(?m)^\s*(?:static\s+)?(?:[A-Za-z_]\w*\s+)+" + re.escape(func) + r"\s*\(")
    for root, _, files in os.walk(proj_dir):
        if any(x in root for x in ("fm_agent", ".codegraph", ".git", "test")):
            continue
        for fn in files:
            if not fn.endswith((".c", ".cc", ".cpp")):
                continue
            path = os.path.join(root, fn)
            try:
                text = open(path, encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            for m in sig.finditer(text):
                depth, i, limit = 1, m.end(), m.end() + 400
                while i < len(text) and i < limit:
                    if text[i] == "(":
                        depth += 1
                    elif text[i] == ")":
                        depth -= 1
                        if depth == 0:
                            break
                    i += 1
                if depth != 0:
                    continue
                j = i + 1
                while j < len(text) and text[j] in " \t\r\n":
                    j += 1
                if j >= len(text) or text[j] != "{":
                    continue
                depth, k = 0, j
                while k < len(text) and k - j < 20000:
                    if text[k] == "{":
                        depth += 1
                    elif text[k] == "}":
                        depth -= 1
                        if depth == 0:
                            break
                    k += 1
                if depth != 0:
                    continue
                return text[m.start():k + 1]
    return None


def assess_shared_realism(proj_dir: str, object_name: str,
                          accessing_functions: list[str]) -> dict:
    """Assess whether a Tier-2 scenario's shared object is realistically
    shared across threads in the target project."""
    report = {
        "object": object_name,
        "accessing_functions": accessing_functions,
        "checks": {},
        "realistic": None,
    }
    evidence = _load_evidence(proj_dir)

    # Check 1: MHP evidence.
    ev_obj = next((o for o in evidence.get("shared_objects", [])
                   if o["name"] == object_name), None)
    if ev_obj:
        report["checks"]["mhp_evidence"] = {
            "ok": len(ev_obj.get("accessed_by", {})) >= 2,
            "partitions": len(ev_obj.get("accessed_by", {})),
        }
    else:
        report["checks"]["mhp_evidence"] = {
            "ok": False,
            "note": "object not in mhp_evidence.json",
        }

    # Check 2: locking / atomicity in each accessing function.
    lock_ok, atom_ok, bodies = True, True, []
    for func in accessing_functions:
        body = _function_body(proj_dir, func)
        if body is None:
            lock_ok = False
            bodies.append({"function": func, "body": None,
                           "note": "definition not found"})
            continue
        bodies.append({
            "function": func,
            "has_lock": bool(_LOCK_CALLS.search(body)),
            "has_atomic": bool(_ATOMIC_CALLS.search(body)),
        })
        if not _LOCK_CALLS.search(body) and not _ATOMIC_CALLS.search(body):
            lock_ok = False
    report["checks"]["locking"] = {
        "ok": lock_ok,
        "detail": bodies,
    }

    # Check 3: the object is actually written somewhere (read-only after
    # boot races nothing). Locks themselves are exempt: they are used, not
    # written as data.
    if re.search(r"(?:lock|mtx|mutex)$", object_name):
        written = True
        report["checks"]["written"] = {
            "ok": True, "note": "object is a lock; exemption applied"}
    else:
        ref_pattern = re.compile(r"\b" + re.escape(object_name) + r"\b")
        written = False
        for root, _, files in os.walk(proj_dir):
            if any(x in root for x in ("fm_agent", ".codegraph", ".git")):
                continue
            for fn in files:
                if not fn.endswith((".c", ".cc", ".cpp")):
                    continue
                try:
                    text = open(os.path.join(root, fn), encoding="utf-8",
                                errors="ignore").read()
                except OSError:
                    continue
                if not ref_pattern.search(text):
                    continue
                if re.search(
                    rf"(?:{_STORE_PATTERN.pattern})[^\n]*{re.escape(object_name)}",
                    text,
                ):
                    written = True
                    break
                if re.search(
                    rf"{re.escape(object_name)}\s*=",
                    "\n".join(l for l in text.splitlines()
                              if not l.strip().startswith("//")),
                ):
                    written = True
                    break
        report["checks"]["written"] = {"ok": written}

    report["realistic"] = (
        report["checks"]["mhp_evidence"].get("ok", False)
        and report["checks"]["locking"].get("ok", False)
        and report["checks"]["written"].get("ok", False)
    )
    return report
