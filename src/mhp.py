"""Tier-1 static may-happen-in-parallel (MHP) engine for FM-Agent.

Stage 0a of the concurrency extension. Deterministic and auditable: every
parallel claim carries an evidence chain (thread-create site -> call path ->
shared-object access). Pure-regex extraction with optional codegraph reuse
when a `.codegraph/codegraph.db` index exists.

Design rules (see docs/concurrency/research_plan.md, Tier 1):
- Rule A: the transitive closure of a thread entry function may run in
  parallel with code executed by the creating thread after the create site.
- Rule B: functions that access the same shared object and belong to
  different parallel partitions may run in parallel.
- Over-approximate on purpose (may-happen), never under-approximate:
  a missed parallel pair is a missed bug; a spurious pair is filtered by
  later stages (GenMC non-vacuity checks, LLM refinement).

Usage:
    python -m src.mhp <proj_dir> [--out fm_agent/mhp_evidence.json]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Iterable

from .trace_writer import (
    new_event_id,
    record_trace_event,
    utc_now_iso,
)

# ---------------------------------------------------------------------------
# Regex extraction (fast, rough, line-anchored to avoid pathological backtracking)
# ---------------------------------------------------------------------------

_SIG1 = re.compile(
    r'(?m)^\s*(?:(?P<static>static)\s+)?(?:JEMALLOC_\w+\s+)?'
    r'(?:[A-Za-z_]\w*\s+)+(?P<name>[a-zA-Z_]\w*)\s*\('
)
_SIG2 = re.compile(r'(?m)^\s*(?P<name>[a-z_][a-z0-9_]{2,})\s*\(')
_CALL_PAT = re.compile(r'\b(?P<n>[a-z_][a-z0-9_]{2,})\s*\(')
_EXTERN_GLOBAL = re.compile(
    r'(?m)^\s*(?:extern|JEMALLOC_DATA)\s+(?:const\s+)?(?:JEMALLOC_\w+\s+)?'
    r'(?:[A-Za-z_]\w*(?:\s*\*\s*|\s+))+(?P<name>[a-zA-Z_]\w*)\s*;'
)
_MAIN_RE = re.compile(r'\b(?:int\s+)?main\s*\(')
_KEYWORDS = {
    "if", "for", "while", "switch", "return", "sizeof", "assert", "likely",
    "unlikely", "expect", "malloc_printf", "not_reached", "NOT_REACHED",
    "unreachable", "else",
}
_SOURCE_EXTS = {".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh"}
# Regex extraction is restricted to implementation files: header "functions"
# (inline definitions, macro-shaped noise) inflate the call graph and blow up
# closure sizes. Headers are still scanned for extern global declarations.
_DEF_EXTS = {".c", ".cc", ".cpp", ".cxx"}

# Thread-create families. Entry argument captured from the site.
# - pthread_create(thread, attr, start_routine, arg): entry is arg #3
# - pthread_create_wrapper(...): jemalloc-style interposition, same shape
# - thrd_create(thread, start_routine, arg): entry is arg #2
# - std::thread fn(args) / std::thread(fn, ...): entry is the callable
_CREATE_PATTERNS = [
    (
        "pthread_create",
        re.compile(r'pthread_create\s*\((?:[^()]*?,){2}\s*[&]?(?P<entry>[A-Za-z_]\w*)\s*[,)]'),
    ),
    (
        "pthread_create_wrapper",
        re.compile(r'pthread_create_wrapper\s*\((?:[^()]*?,){2}\s*[&]?(?P<entry>[A-Za-z_]\w*)\s*[,)]'),
    ),
    (
        "thrd_create",
        re.compile(r'thrd_create\s*\([^()]*?,\s*[&]?(?P<entry>[A-Za-z_]\w*)\s*[,)]'),
    ),
    (
        "std::thread",
        re.compile(r'std::thread\s+[A-Za-z_]\w*\s*\(\s*[&]?(?P<entry>[A-Za-z_]\w*)\s*\('),
    ),
    (
        "std::thread",
        re.compile(r'std::thread\s*\(\s*[&]?(?P<entry>[A-Za-z_]\w*)\s*\('),
    ),
]


@dataclass
class DefRecord:
    file: str
    start: int
    end: int
    body: str
    is_static: bool = False
    is_bare: bool = False


def _find_def_at(defs: dict[str, DefRecord], file_path: str, pos: int) -> str | None:
    """Name of the function whose span contains ``pos`` in ``file_path``."""
    best, best_start = None, -1
    for name, rec in defs.items():
        if rec.file == file_path and rec.start <= pos < rec.end:
            if rec.start > best_start:
                best, best_start = name, rec.start
    return best


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _mask_comments(text: str) -> str:
    """Replace comment content with spaces, preserving length and newlines.

    Regex scans of the masked text keep positions and line numbers valid while
    ignoring comment payloads — important because real call sites embed
    comments inside argument lists (e.g. `/* NOLINTNEXTLINE(...) */`), and
    their parentheses would otherwise break ``[^()]*`` argument matching.
    String/char literals are skipped so their ``//`` and ``/*`` don't confuse
    the state machine.
    """
    out = list(text)
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            j = n if j == -1 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif ch == '"' or ch == "'":
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == ch:
                    i += 1
                    break
                i += 1
        else:
            i += 1
    return "".join(out)


def _extract_defs_regex(src_files: Iterable[str]) -> dict[str, DefRecord]:
    """Extract function definitions from C/C++ sources via regex.

    Two signature shapes are accepted: a type-prefixed signature on one line
    (``static bool foo(...)``) and the common multi-line shape where the
    function name sits alone on its own line. Bodies are matched by brace
    depth with a bounded scan; unbalanced candidates are dropped.
    """
    defs: dict[str, DefRecord] = {}
    for file_path in src_files:
        if os.path.splitext(file_path)[1].lower() not in _DEF_EXTS:
            continue
        try:
            text = open(file_path, "r", encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        text = _mask_comments(text)
        for pat in (_SIG1, _SIG2):
            for m in pat.finditer(text):
                name = m.group("name")
                if name in _KEYWORDS or name in defs:
                    continue
                # Track paren depth to the real closing paren of the argument
                # list — signatures contain nested parens (e.g.
                # `void *(*start_routine)(void *)`), so the FIRST ')' is not
                # the end of the parameter list.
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
                depth, i = 0, j
                while i < len(text) and i - j < 30000:
                    if text[i] == "{":
                        depth += 1
                    elif text[i] == "}":
                        depth -= 1
                        if depth == 0:
                            break
                    i += 1
                if depth != 0:
                    continue
                defs[name] = DefRecord(
                    file=file_path,
                    start=j,
                    end=i + 1,
                    body=text[j:i + 1],
                    is_static=m.groupdict().get("static") is not None,
                    is_bare=pat is _SIG2,
                )
    return defs


def _extract_calls_regex(defs: dict[str, DefRecord]) -> dict[str, set[str]]:
    """Build {caller: {callee, ...}} from def bodies.

    Keys keep the caller's def key (FQN for codegraph, bare for regex).
    Callee resolution matches bare names against def keys by FQN suffix, so
    the graph resolves through codegraph FQNs while still capturing indirect
    calls the codegraph index missed.
    """
    def resolve(name: str) -> str | None:
        if name in defs:
            return name
        fqns = [k for k in defs if k.endswith("::" + name)]
        return fqns[0] if len(fqns) == 1 else None

    calls: dict[str, set[str]] = defaultdict(set)
    for name, rec in defs.items():
        for c in _CALL_PAT.finditer(rec.body):
            callee = resolve(c.group("n"))
            if callee and callee != name:
                calls[name].add(callee)
    return dict(calls)


def _try_codegraph(proj_dir: str, lang_key: str = "c"):
    """Reuse a codegraph index if present. Returns (defs, calls) or (None, None).

    Defs are keyed by codegraph FQN (``dir::base-ext::name``) so that call
    edges resolved by node id keep their precise identity. Entry names found
    in source are matched by FQN suffix later.
    """
    try:
        from .languages.codegraph import CodeGraphExtractor

        extractor = CodeGraphExtractor.from_proj_dir(proj_dir)
        if extractor is None:
            return None, None
        funcs_by_file = extractor.get_functions_by_file(lang_key, proj_dir)
        edges = extractor.get_call_edges(lang_key)
    except Exception:
        return None, None

    def _fqn(file_path: str, name: str) -> str:
        norm = file_path.replace(os.sep, "/")
        d = os.path.dirname(norm)
        base = os.path.basename(norm)
        last_dot = base.rfind(".")
        dashed = base[:last_dot] + "-" + base[last_dot + 1:] if last_dot > 0 else base
        parts = [p for p in d.split("/") if p]
        parts += [dashed, name]
        return "::".join(parts)

    defs: dict[str, DefRecord] = {}
    for file_path, funcs in (funcs_by_file or {}).items():
        for name, body in funcs:
            fqn = _fqn(file_path, name)
            defs[fqn] = DefRecord(file=file_path, start=0, end=len(body), body=body)
    return defs, {k: set(v) for k, v in (edges or {}).items()}


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------


def _closure(entry: str, calls: dict[str, set[str]]) -> set[str]:
    seen, stack = set(), [entry]
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        # calls keys may be FQNs (codegraph) or bare names (regex); a bare
        # edge key resolves to any FQN ending with ::<name>.
        keys = [k for k in calls if k == n or k.endswith("::" + n)]
        for k in keys:
            stack.extend(calls.get(k, ()))
    return seen


def _upward_closure(entry: str, reverse_calls: dict[str, set[str]]) -> set[str]:
    seen, stack = set(), [entry]
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        keys = [k for k in reverse_calls if k == n or k.endswith("::" + n)]
        for k in keys:
            stack.extend(reverse_calls.get(k, ()))
    return seen


def _resolve_entry(entry: str, defs: dict[str, DefRecord]) -> list[str]:
    """Map a raw thread-entry name to def keys (FQN or bare name)."""
    if entry in defs:
        return [entry]
    return sorted(k for k in defs if k.endswith(f"::{entry}"))


def _create_site_pattern(name: str, arg_index: int) -> re.Pattern:
    """Call-site pattern for ``name(..., <entry>, ...)`` with the entry at
    ``arg_index`` (0-based). ``[^()]*`` spans newlines, so multi-line call
    sites are matched; nesting is not handled (fast-but-rough)."""
    return re.compile(
        r"\b" + re.escape(name) + r"\s*\("
        + r"(?:[^()]*?,){" + str(arg_index) + r"}"
        + r"\s*[&]?(?P<entry>[A-Za-z_]\w*)\s*[,)]"
    )


_PRIMITIVE_CALL_IN_BODY = [
    re.compile(r"\bpthread_create\w*\s*\("),
    re.compile(r"\bthrd_create\w*\s*\("),
    re.compile(r"std::thread\b"),
]


def _discover_wrappers(defs: dict[str, DefRecord]) -> list[tuple[str, int, str]]:
    """Find interposition wrappers: functions whose body calls a thread-create
    primitive (including dlsym-resolved variants like ``pthread_create_fptr``
    or ``pthread_create_wrapper``). Returns (wrapper_name, entry_arg_index,
    primitive_kind). The wrapper is assumed to forward the entry argument at
    the same position as the primitive it calls — the standard interposition
    pattern (e.g. jemalloc's pthread_create_wrapper).
    """
    wrappers: list[tuple[str, int, str]] = []
    for name, rec in defs.items():
        for pattern, idx, kind in (
            (_PRIMITIVE_CALL_IN_BODY[0], 2, "pthread_create"),
            (_PRIMITIVE_CALL_IN_BODY[1], 1, "thrd_create"),
            (_PRIMITIVE_CALL_IN_BODY[2], 0, "std::thread"),
        ):
            if pattern.search(rec.body):
                wrappers.append((name, idx, kind))
                break
    return wrappers


def find_thread_entries(
    proj_dir: str,
    src_files: list[str],
    defs: dict[str, DefRecord],
    wrapper_depth: int = 4,
) -> list[dict]:
    """Locate thread-create sites and resolve their entry functions.

    Follows interposition chains: when a create-like call passes a parameter
    name instead of a concrete entry (e.g. jemalloc's ``pthread_create_wrapper``
    forwarding ``start_routine``), the containing function is treated as a
    wrapper and its own call sites are scanned at the same argument position,
    up to ``wrapper_depth`` hops.

    Returns a list of:
        {name, kind, site_file, site_line, site_text, creator, def_names,
         indirect}
    where ``def_names`` resolves the entry against extracted defs (FQN or bare
    name) and ``indirect`` marks entries threaded through wrappers. Entries
    that resolve to no definition are kept as ``def_names=[]`` candidates for
    the LLM refinement stage (Tier 2), not silently dropped.
    """
    primitives = [
        ("pthread_create", 2, "pthread_create"),
        ("thrd_create", 1, "thrd_create"),
        ("std::thread", 0, "std::thread"),
    ]
    # Interposition wrappers discovered by scanning def bodies for calls to a
    # create primitive (covers dlsym-resolved variants such as
    # pthread_create_fptr that have no literal primitive call site).
    wrappers = _discover_wrappers(defs)
    # Codegraph def keys are FQNs; call sites use the bare name.
    wrappers = [
        (name.rsplit("::", 1)[-1], idx, kind) for name, idx, kind in wrappers
    ]
    # Wrapper functions seen as pure pass-through at some arg index.
    seen_wrappers: set[str] = {name for name, _, _ in wrappers}
    entries: list[dict] = []
    seen_sites: set = set()

    file_texts: dict[str, str] = {}
    for file_path in src_files:
        try:
            file_texts[file_path] = _mask_comments(open(
                file_path, "r", encoding="utf-8", errors="ignore"
            ).read())
        except OSError:
            continue

    queue: list[tuple[str, int, str, str]] = [
        (name, idx, kind, "direct") for name, idx, kind in primitives
    ]
    queue.extend(
        (name, idx, kind, "wrapper-discovery") for name, idx, kind in wrappers
    )
    for _ in range(wrapper_depth + 1):
        next_queue: list[tuple[str, int, str, str]] = []
        for name, arg_index, kind, provenance in queue:
            pattern = _create_site_pattern(name, arg_index)
            for file_path, text in file_texts.items():
                for m in pattern.finditer(text):
                    entry = m.group("entry")
                    site_key = (file_path, m.start())
                    if site_key in seen_sites:
                        continue
                    seen_sites.add(site_key)
                    resolved = _resolve_entry(entry, defs)
                    containing = _find_def_at(defs, file_path, m.start())
                    if not resolved and containing:
                        # The argument is a parameter, not a concrete entry:
                        # the containing function forwards it — scan ITS call
                        # sites at the same position. Do NOT record this site
                        # as an entry: the concrete entry appears at the
                        # caller's site. Call sites use the bare name, so a
                        # codegraph FQN (dir::file-ext::name) must be reduced.
                        bare = containing.rsplit("::", 1)[-1]
                        if containing not in seen_wrappers:
                            seen_wrappers.add(containing)
                            next_queue.append(
                                (bare, arg_index, kind, f"wrapper:{name}")
                            )
                        continue
                    site_line = _line_of(text, m.start())
                    site_start = max(0, text.rfind("\n", 0, m.start()) + 1)
                    site_end = text.find("\n", m.end())
                    site_text = text[site_start: site_end if site_end != -1 else len(text)].strip()
                    entries.append({
                        "name": entry,
                        "kind": kind,
                        "site_file": os.path.relpath(file_path, proj_dir),
                        "site_line": site_line,
                        "site_text": site_text[:160],
                        "creator": containing,
                        "def_names": resolved,
                        "indirect": provenance,
                    })
        queue = next_queue

    # Deduplicate identical (name, kind, site) discoveries from overlapping
    # patterns and wrapper hops.
    seen: set = set()
    unique = []
    for e in entries:
        key = (e["name"], e["kind"], e["site_file"], e["site_line"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(e)
    return unique


def _collect_source_files(proj_dir: str) -> list[str]:
    files = []
    skip = {"fm_agent", ".codegraph", ".git", "build", "dist", "node_modules",
            ".venv", "test", "tests", "third_party", "third"}
    for root, dirs, names in os.walk(proj_dir):
        dirs[:] = sorted(
            d for d in dirs
            if d not in skip and not d.endswith(".jet") and not d.startswith(".")
        )
        for name in names:
            if os.path.splitext(name)[1].lower() in _SOURCE_EXTS:
                files.append(os.path.join(root, name))
    return sorted(files)


def _collect_header_dirs(proj_dir: str) -> list[str]:
    dirs = []
    for root, dirs_, names in os.walk(proj_dir):
        if "fm_agent" in root or ".codegraph" in root or ".git" in root:
            continue
        if any(n.endswith(".h") for n in names):
            dirs.append(root)
    return sorted(dirs)


def _collect_extern_globals(header_dirs: list[str]) -> dict[str, str]:
    """{global_name: declaring_header} via extern declarations in headers."""
    found: dict[str, str] = {}
    for d in header_dirs:
        for name in sorted(os.listdir(d)):
            if not name.endswith(".h"):
                continue
            path = os.path.join(d, name)
            try:
                text = _mask_comments(open(
                    path, "r", encoding="utf-8", errors="ignore"
                ).read())
            except OSError:
                continue
            for m in _EXTERN_GLOBAL.finditer(text):
                gname = m.group("name")
                if gname not in found:
                    found[gname] = os.path.relpath(path, os.path.dirname(d))
    return found


def _has_main(defs: dict[str, DefRecord], src_files: list[str]) -> bool:
    if any(name == "main" for name in defs):
        return True
    for file_path in src_files:
        try:
            text = _mask_comments(open(
                file_path, "r", encoding="utf-8", errors="ignore"
            ).read())
        except OSError:
            continue
        if _MAIN_RE.search(text):
            return True
    return False


def run_mhp_static(proj_dir: str, trace_dir: str | None = None) -> dict:
    """Run the Tier-1 static MHP analysis. Returns the evidence dict."""
    started = utc_now_iso()
    src_files = _collect_source_files(proj_dir)
    defs, calls = _try_codegraph(proj_dir, "c")
    backend = "codegraph"
    if defs is None:
        defs = _extract_defs_regex(src_files)
        calls = _extract_calls_regex(defs)
        backend = "regex"
    else:
        # codegraph resolves the call graph precisely but misses indirect
        # calls (function-pointer thread entries). Re-extract call edges from
        # the extracted function bodies so entry closures stay complete.
        calls = _extract_calls_regex(defs)

    entries = find_thread_entries(proj_dir, src_files, defs)

    # Entries with a resolvable definition feed partitions; external entries
    # (routines defined outside the project) are surfaced for the LLM
    # refinement stage without participating in closure analysis.
    resolved_entries = [e for e in entries if e.get("def_names")]
    external_entries = [e for e in entries if not e.get("def_names")]

    reverse_calls: dict[str, set[str]] = defaultdict(set)
    for caller, callees in calls.items():
        for callee in callees:
            reverse_calls[callee].add(caller)

    partitions: list[dict] = []
    seen_partitions: set[str] = set()
    for e in resolved_entries:
        for key in e["def_names"]:
            if key in seen_partitions:
                break  # entry already partitioned via an earlier create site
            closure = _closure(key, calls)
            partitions.append({
                "id": f"thread:{e['name']}",
                "entry": e["name"],
                "entry_def": key,
                "kind": e["kind"],
                "creator": e["creator"],
                "site_file": e["site_file"],
                "site_line": e["site_line"],
                "size": len(closure),
                "functions": sorted(closure),
            })
            seen_partitions.add(key)
            break  # one partition per raw entry; entry_def is the canonical one

    # Application / creator side: code that runs on other threads.
    app_side: set[str] = set()
    if _has_main(defs, src_files):
        app_side |= _closure("main", calls)
    for e in resolved_entries:
        if e.get("creator"):
            app_side |= _upward_closure(e["creator"], reverse_calls)
    # Library case: non-static functions are callable from any application
    # thread (jemalloc's public API surface).
    app_side |= {
        name for name, rec in defs.items()
        if not rec.is_static and not rec.is_bare
    }
    entry_closures = set().union(
        *(set(p["functions"]) for p in partitions), set()
    )
    app_side = app_side - entry_closures
    if app_side:
        partitions.append({
            "id": "application",
            "entry": None,
            "kind": "application_threads",
            "creator": None,
            "site_file": None,
            "site_line": None,
            "size": len(app_side),
            "functions": sorted(app_side),
        })

    # Shared objects: extern globals referenced from more than one partition.
    header_dirs = _collect_header_dirs(proj_dir)
    externs = _collect_extern_globals(header_dirs)
    shared_objects: list[dict] = []
    for gname, header in sorted(externs.items()):
        pattern = re.compile(r"\b" + re.escape(gname) + r"\b")
        accessed_by: dict[str, list[str]] = {}
        for p in partitions:
            # Skip functions without extracted defs (e.g. main defined in a
            # header, or extern-only entries) — nothing to search for refs.
            refs = sorted(
                f for f in p["functions"]
                if f in defs and pattern.search(defs[f].body)
            )
            if refs:
                accessed_by[p["id"]] = refs
        if len(accessed_by) >= 2:
            shared_objects.append({
                "name": gname,
                "kind": "extern_global",
                "declaring_header": header,
                "accessed_by": accessed_by,
            })

    # MHP pairs: (partition1, partition2, shared object, witness functions).
    mhp_pairs: list[dict] = []
    for obj in shared_objects:
        accessors = obj["accessed_by"]
        ids = sorted(accessors)
        for i, p1 in enumerate(ids):
            for p2 in ids[i:]:
                f1 = accessors[p1]
                f2 = accessors[p2]
                mhp_pairs.append({
                    "partition1": p1,
                    "partition2": p2,
                    "shared_object": obj["name"],
                    "f1_count": len(f1),
                    "f2_count": len(f2),
                    "f1": f1,
                    "f2": f2,
                })

    evidence = {
        "schema_version": 1,
        "project": os.path.basename(os.path.abspath(proj_dir)),
        "backend": backend,
        "stats": {
            "functions": len(defs),
            "call_edges": sum(len(v) for v in calls.values()),
            "source_files": len(src_files),
            "thread_entries": len(resolved_entries),
            "external_entries": len(external_entries),
            "partitions": len(partitions),
            "shared_objects": len(shared_objects),
            "mhp_pairs": len(mhp_pairs),
        },
        "thread_entries": [
            {k: e[k] for k in ("name", "kind", "site_file", "site_line",
                               "site_text", "creator", "indirect")}
            for e in resolved_entries
        ],
        "external_entries": [
            {k: e[k] for k in ("name", "kind", "site_file", "site_line",
                               "site_text", "creator", "indirect")}
            for e in external_entries
        ],
        "partitions": partitions,
        "shared_objects": shared_objects,
        "mhp_pairs": mhp_pairs,
    }

    if trace_dir:
        try:
            record_trace_event(trace_dir, {
                "event_id": new_event_id("mhp"),
                "type": "analysis",
                "stage": "concurrency_units_discovery",
                "status": "success",
                "start_time": started,
                "end_time": utc_now_iso(),
                "summary": (
                    f"Static MHP analysis ({backend}): {len(partitions)} partitions, "
                    f"{len(shared_objects)} shared objects, {len(mhp_pairs)} pairs"
                ),
                "metadata": {
                    "backend": backend,
                    "stats": evidence["stats"],
                    "thread_entries": [
                        f"{e['name']} @ {e['site_file']}:{e['site_line']}"
                        for e in resolved_entries
                    ],
                },
            })
        except Exception:
            pass
    return evidence


# ---------------------------------------------------------------------------
# Deterministic CU seed construction (fallback for the LLM refinement step)
# ---------------------------------------------------------------------------


def candidate_cus_from_evidence(evidence: dict) -> list[dict]:
    """Merge shared objects that the same partition pair accesses into one
    concurrency-unit seed. Used when the LLM refinement (Stage 0b) is
    unavailable or fails, so the pipeline still has concrete units to work
    with — marked with confidence "static".
    """
    by_pair: dict[tuple, dict] = {}
    for pair in evidence.get("mhp_pairs", []):
        key = (pair["partition1"], pair["partition2"])
        group = by_pair.setdefault(key, {
            "id": None,
            "name": None,
            "shared_objects": [],
            "threads": {},
            "evidence": [],
            "confidence": "static",
            "refinement": "fallback_static",
        })
        group["shared_objects"].append(pair["shared_object"])
        group["threads"].setdefault(pair["partition1"], {"role": "unknown", "functions": pair["f1"]})
        group["threads"].setdefault(pair["partition2"], {"role": "unknown", "functions": pair["f2"]})

    units = []
    for idx, ((p1, p2), group) in enumerate(sorted(by_pair.items())):
        group["id"] = f"cu_{idx:03d}"
        group["name"] = f"{evidence['project']}:{p1}__{p2}"
        units.append(group)
    return units


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run FM-Agent Tier-1 static MHP analysis (Stage 0a)."
    )
    parser.add_argument("proj_dir", help="project directory to analyze")
    parser.add_argument(
        "--out", default=None,
        help="path to write mhp_evidence.json (default: <proj_dir>/fm_agent/mhp_evidence.json)",
    )
    parser.add_argument(
        "--cus", default=None,
        help="also write deterministic CU seeds to this path",
    )
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = parser.parse_args(argv)

    proj_dir = os.path.abspath(args.proj_dir)
    if not os.path.isdir(proj_dir):
        print(f"ERROR: {proj_dir} is not a directory", file=sys.stderr)
        return 1
    evidence = run_mhp_static(proj_dir)

    out_path = args.out or os.path.join(proj_dir, "fm_agent", "mhp_evidence.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(evidence, f, indent=2, ensure_ascii=False)
    if args.cus:
        cus = candidate_cus_from_evidence(evidence)
        with open(args.cus, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 1, "units": cus}, f, indent=2, ensure_ascii=False)

    if args.json:
        print(json.dumps(evidence, indent=2, ensure_ascii=False))
    else:
        s = evidence["stats"]
        print(f"MHP analysis ({evidence['backend']}):")
        print(f"  functions={s['functions']}  call_edges={s['call_edges']}  files={s['source_files']}")
        print(f"  thread_entries={s['thread_entries']}  partitions={s['partitions']}")
        print(f"  shared_objects={s['shared_objects']}  mhp_pairs={s['mhp_pairs']}")
        for e in evidence["thread_entries"]:
            print(f"  entry {e['name']} ({e['kind']}) @ {e['site_file']}:{e['site_line']}"
                  f" creator={e['creator']}")
        print(f"evidence written to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
