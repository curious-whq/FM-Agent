"""Conservative C/C++ concurrency discovery for FM-Agent concurrency-v2.

This is a discovery analysis, not a verifier. It uses compile_commands.json
through BuildAdapter, clang JSON AST, direct call reachability, pthread
create/join intervals, and conservative shared-state summaries.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from enum import Enum
import json
import os
import subprocess

from .build_adapter import BuildAdapter, BuildAdapterError, CompileCommand


class DiscoveryError(RuntimeError):
    pass


class TargetNotFound(DiscoveryError):
    pass


class AmbiguousTarget(DiscoveryError):
    pass


class AccessMode(str, Enum):
    READ = "read"
    WRITE = "write"
    READ_WRITE = "read_write"


@dataclass(frozen=True, slots=True)
class FunctionKey:
    file: str
    name: str

    @property
    def display(self) -> str:
        return f"{self.file}::{self.name}"


@dataclass(frozen=True, slots=True)
class Access:
    object: str
    mode: AccessMode
    basis: str


@dataclass(frozen=True, slots=True)
class FunctionEvent:
    offset: int
    kind: str  # spawn | join | call
    callee_name: str | None = None
    thread_root_name: str | None = None
    handle: str | None = None


@dataclass(slots=True)
class FunctionInfo:
    key: FunctionKey
    storage_class: str | None
    direct_calls: set[FunctionKey] = field(default_factory=set)
    direct_accesses: dict[str, Access] = field(default_factory=dict)
    events: list[FunctionEvent] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ThreadSpawn:
    owner: FunctionKey
    root: FunctionKey
    handle: str
    offset: int

    def to_dict(self) -> dict:
        return {
            "owner": self.owner.display,
            "root": self.root.display,
            "handle": self.handle,
            "offset": self.offset,
        }


@dataclass(frozen=True, slots=True)
class SharedConflict:
    object: str
    target_mode: AccessMode
    peer_mode: AccessMode
    basis: str

    def to_dict(self) -> dict:
        return {
            "object": self.object,
            "target_access": self.target_mode.value,
            "peer_access": self.peer_mode.value,
            "basis": self.basis,
        }


@dataclass(frozen=True, slots=True)
class ConcurrencyCandidate:
    target: FunctionKey
    peer: FunctionKey
    shared_objects: tuple[SharedConflict, ...]
    mhp_bases: tuple[str, ...]
    target_roots: tuple[str, ...]
    peer_roots: tuple[str, ...]
    score: float

    def to_dict(self) -> dict:
        return {
            "target": self.target.display,
            "peer": self.peer.display,
            "mhp": True,
            "mhp_bases": list(self.mhp_bases),
            "target_thread_roots": list(self.target_roots),
            "peer_thread_roots": list(self.peer_roots),
            "shared_objects": [x.to_dict() for x in self.shared_objects],
            "score": self.score,
        }


@dataclass(frozen=True, slots=True)
class DiscoveryReport:
    target: FunctionKey
    candidates: tuple[ConcurrencyCandidate, ...]
    thread_spawns: tuple[ThreadSpawn, ...]
    external_roots: tuple[FunctionKey, ...]
    function_count: int
    warnings: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "target": self.target.display,
            "candidate_count": len(self.candidates),
            "candidates": [x.to_dict() for x in self.candidates],
            "thread_spawns": [x.to_dict() for x in self.thread_spawns],
            "external_roots": [x.display for x in self.external_roots],
            "function_count": self.function_count,
            "warnings": list(self.warnings),
        }


def _children(node: dict) -> list[dict]:
    inner = node.get("inner", [])
    return inner if isinstance(inner, list) else []


def _walk(node: dict):
    yield node
    for child in _children(node):
        yield from _walk(child)


def _contains(root: dict, target: dict) -> bool:
    if root is target:
        return True
    return any(_contains(c, target) for c in _children(root))


def _decl_ref(node: dict, kind: str | None = None):
    if node.get("kind") == "DeclRefExpr":
        ref = node.get("referencedDecl") or {}
        if kind is None or ref.get("kind") == kind:
            return ref
    for child in _children(node):
        found = _decl_ref(child, kind)
        if found:
            return found
    return None


def _callee_name(call: dict) -> str | None:
    items = _children(call)
    if not items:
        return None
    ref = _decl_ref(items[0], "FunctionDecl")
    return str(ref.get("name")) if ref and ref.get("name") else None


def _offset(node: dict) -> int:
    return int((((node.get("range") or {}).get("begin") or {}).get("offset", -1)))


def _handle_name(arg: dict) -> str:
    ref = _decl_ref(arg, "VarDecl")
    return str(ref.get("name")) if ref and ref.get("name") else f"<unknown:{_offset(arg)}>"


def _thread_root_name(arg: dict) -> str | None:
    ref = _decl_ref(arg, "FunctionDecl")
    return str(ref.get("name")) if ref and ref.get("name") else None


def _mode_join(a: AccessMode, b: AccessMode) -> AccessMode:
    return a if a == b else AccessMode.READ_WRITE


def _is_write(mode: AccessMode) -> bool:
    return mode in {AccessMode.WRITE, AccessMode.READ_WRITE}


def _atomic_mode(callee: str | None) -> AccessMode | None:
    if not callee:
        return None
    name = callee.lower()
    if name.startswith("pthread_"):
        return None
    if "compare_exchange" in name or "fetch_" in name or "exchange" in name:
        return AccessMode.READ_WRITE
    if name.startswith("atomic_fetch") or "atomic_add" in name or "atomic_sub" in name:
        return AccessMode.READ_WRITE
    if "store" in name and ("atomic" in name or name.startswith("__atomic")):
        return AccessMode.WRITE
    if "load" in name and ("atomic" in name or name.startswith("__atomic")):
        return AccessMode.READ
    return None


def _classify_access(node: dict, ancestors: list[dict]) -> AccessMode:
    for parent in reversed(ancestors):
        kind = parent.get("kind")
        if kind == "UnaryOperator" and parent.get("opcode") in {"++", "--"}:
            return AccessMode.READ_WRITE
        if kind in {"BinaryOperator", "CompoundAssignOperator"}:
            kids = _children(parent)
            if kids and _contains(kids[0], node):
                if kind == "CompoundAssignOperator" or parent.get("opcode") != "=":
                    return AccessMode.READ_WRITE
                return AccessMode.WRITE
        if kind == "CallExpr":
            mode = _atomic_mode(_callee_name(parent))
            args = _children(parent)[1:]
            if mode is not None and args and _contains(args[0], node):
                return mode
    return AccessMode.READ


def _access_object(node: dict, global_ids: dict[str, str]):
    if node.get("kind") == "MemberExpr" and node.get("name"):
        return f"field:{node['name']}", "field-name-overapprox"
    if node.get("kind") == "DeclRefExpr":
        ref = node.get("referencedDecl") or {}
        if ref.get("kind") == "VarDecl" and ref.get("id") in global_ids:
            return f"global:{global_ids[ref['id']]}", "exact-global"
    return None


def _collect_accesses(body: dict, global_ids: dict[str, str]) -> dict[str, Access]:
    result: dict[str, Access] = {}

    def visit(node: dict, ancestors: list[dict]):
        obj = _access_object(node, global_ids)
        if obj:
            object_name, basis = obj
            mode = _classify_access(node, ancestors)
            old = result.get(object_name)
            result[object_name] = (
                Access(object_name, mode, basis)
                if old is None
                else Access(object_name, _mode_join(old.mode, mode), old.basis)
            )
        for child in _children(node):
            visit(child, [*ancestors, node])

    visit(body, [])
    return result


def _source_top_level(node: dict) -> bool:
    return "includedFrom" not in (node.get("loc") or {})


@dataclass(slots=True)
class _ParsedTU:
    file: str
    functions: dict[str, tuple[dict, FunctionInfo]]


def _parse_translation_unit(ast: dict, source_file: str) -> _ParsedTU:
    source_abs = os.path.realpath(source_file)
    global_ids: dict[str, str] = {}
    functions: dict[str, tuple[dict, FunctionInfo]] = {}

    for node in _children(ast):
        if not _source_top_level(node):
            continue
        if node.get("kind") == "VarDecl" and node.get("name") and node.get("id"):
            global_ids[str(node["id"])] = str(node["name"])
        if node.get("kind") == "FunctionDecl" and node.get("name"):
            body = next((x for x in _children(node) if x.get("kind") == "CompoundStmt"), None)
            if body is None:
                continue
            key = FunctionKey(source_abs, str(node["name"]))
            functions[key.name] = (
                body,
                FunctionInfo(key=key, storage_class=node.get("storageClass")),
            )

    for body, info in functions.values():
        info.direct_accesses = _collect_accesses(body, global_ids)
        events: list[FunctionEvent] = []
        for node in _walk(body):
            if node.get("kind") != "CallExpr":
                continue
            callee = _callee_name(node)
            if not callee:
                continue
            args = _children(node)[1:]
            if callee == "pthread_create" and len(args) >= 3:
                events.append(FunctionEvent(
                    _offset(node), "spawn", callee,
                    _thread_root_name(args[2]), _handle_name(args[0])
                ))
            elif callee == "pthread_join" and args:
                events.append(FunctionEvent(
                    _offset(node), "join", callee, None, _handle_name(args[0])
                ))
            else:
                events.append(FunctionEvent(_offset(node), "call", callee))
        info.events = sorted(events, key=lambda e: e.offset)

    return _ParsedTU(source_abs, functions)


def _run_ast(adapter: BuildAdapter, entry: CompileCommand, timeout_sec: int) -> dict:
    command, cwd, _ = adapter.ast_command(entry.file)
    try:
        cp = subprocess.run(
            command, cwd=cwd, capture_output=True, text=True,
            timeout=timeout_sec, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DiscoveryError(f"clang AST extraction failed for {entry.file}: {exc}") from exc
    if cp.returncode != 0:
        raise DiscoveryError(
            f"clang AST extraction failed for {entry.file}: "
            + (cp.stderr or cp.stdout)[-2000:]
        )
    try:
        return json.loads(cp.stdout)
    except json.JSONDecodeError as exc:
        raise DiscoveryError(f"invalid clang AST JSON for {entry.file}: {exc}") from exc


def _resolve_name(
    name: str,
    caller_file: str,
    by_name: dict[str, list[FunctionKey]],
    warnings: list[str],
) -> FunctionKey | None:
    options = by_name.get(name, [])
    if not options:
        return None
    if len(options) == 1:
        return options[0]
    same_file = [x for x in options if x.file == caller_file]
    if len(same_file) == 1:
        return same_file[0]
    warnings.append(f"ambiguous direct call '{name}' from {caller_file}; edge omitted")
    return None


def _closure(start: FunctionKey, functions: dict[FunctionKey, FunctionInfo]) -> set[FunctionKey]:
    seen: set[FunctionKey] = set()
    stack = [start]
    while stack:
        current = stack.pop()
        if current in seen or current not in functions:
            continue
        seen.add(current)
        stack.extend(functions[current].direct_calls - seen)
    return seen


def _merge_accesses(dst: dict[str, Access], src: dict[str, Access]) -> None:
    for obj, access in src.items():
        old = dst.get(obj)
        if old is None:
            dst[obj] = access
        else:
            dst[obj] = Access(
                obj, _mode_join(old.mode, access.mode),
                old.basis if old.basis == access.basis else "mixed"
            )


def _transitive_accesses(
    key: FunctionKey,
    functions: dict[FunctionKey, FunctionInfo],
    memo: dict[FunctionKey, dict[str, Access]],
    active: set[FunctionKey] | None = None,
) -> dict[str, Access]:
    if key in memo:
        return memo[key]
    active = set(active or ())
    if key in active:
        return dict(functions[key].direct_accesses)
    active.add(key)
    result = dict(functions[key].direct_accesses)
    for callee in functions[key].direct_calls:
        _merge_accesses(result, _transitive_accesses(callee, functions, memo, active))
    memo[key] = result
    return result


def _conflicts(a: dict[str, Access], b: dict[str, Access]) -> tuple[SharedConflict, ...]:
    out = []
    for obj in sorted(set(a) & set(b)):
        aa, bb = a[obj], b[obj]
        if not (_is_write(aa.mode) or _is_write(bb.mode)):
            continue
        basis = aa.basis if aa.basis == bb.basis else "mixed"
        out.append(SharedConflict(obj, aa.mode, bb.mode, basis))
    return tuple(out)


def _score(conflicts: tuple[SharedConflict, ...], bases: set[str]) -> float:
    score = 0.50
    if "active-spawn-interval" in bases:
        score += 0.20
    if any(x.basis == "exact-global" for x in conflicts):
        score += 0.15
    if any(x.basis == "field-name-overapprox" for x in conflicts):
        score += 0.05
    if any(x.target_mode == AccessMode.READ_WRITE or x.peer_mode == AccessMode.READ_WRITE for x in conflicts):
        score += 0.05
    return round(min(score, 0.99), 2)


def discover_concurrency(
    project_dir: str,
    target: str,
    *,
    compile_db_path: str | None = None,
    clang: str | None = None,
    clangxx: str | None = None,
    timeout_sec: int = 120,
) -> DiscoveryReport:
    adapter = BuildAdapter(
        project_dir, compile_db_path=compile_db_path, clang=clang, clangxx=clangxx
    )
    warnings: list[str] = []
    parsed: list[_ParsedTU] = []
    seen_files: set[str] = set()

    for entry in adapter.commands:
        source = os.path.realpath(entry.file)
        if source in seen_files:
            continue
        seen_files.add(source)
        parsed.append(_parse_translation_unit(_run_ast(adapter, entry, timeout_sec), source))

    functions: dict[FunctionKey, FunctionInfo] = {}
    by_name: dict[str, list[FunctionKey]] = {}
    for tu in parsed:
        for _, info in tu.functions.values():
            functions[info.key] = info
            by_name.setdefault(info.key.name, []).append(info.key)

    # Resolve direct project call edges.
    for info in functions.values():
        for event in info.events:
            if event.kind == "call" and event.callee_name:
                callee = _resolve_name(event.callee_name, info.key.file, by_name, warnings)
                if callee:
                    info.direct_calls.add(callee)
            elif event.kind == "spawn" and event.thread_root_name:
                root = _resolve_name(event.thread_root_name, info.key.file, by_name, warnings)
                if root:
                    info.direct_calls.add(root)

    if "::" in target:
        file_part, name_part = target.rsplit("::", 1)
        target_file = os.path.realpath(os.path.abspath(file_part))
        matches = [k for k in functions if k.file == target_file and k.name == name_part]
    else:
        matches = list(by_name.get(target, []))
    if not matches:
        raise TargetNotFound(f"target function not found: {target}")
    if len(matches) > 1:
        raise AmbiguousTarget(
            f"target '{target}' has multiple definitions: "
            + ", ".join(k.display for k in matches)
        )
    target_key = matches[0]

    callers = {key: set() for key in functions}
    for caller, info in functions.items():
        for callee in info.direct_calls:
            if callee in callers:
                callers[callee].add(caller)

    # Non-static functions with no project caller are conservative external entry roots.
    external_roots = tuple(sorted(
        (k for k, info in functions.items() if info.storage_class != "static" and not callers[k]),
        key=lambda k: k.display,
    ))

    spawns: list[ThreadSpawn] = []
    spawn_counts: dict[FunctionKey, int] = {}
    for owner, info in functions.items():
        for event in info.events:
            if event.kind != "spawn" or not event.thread_root_name:
                continue
            root = _resolve_name(event.thread_root_name, owner.file, by_name, warnings)
            if not root:
                warnings.append(
                    f"pthread_create in {owner.display} has unresolved start routine "
                    f"'{event.thread_root_name}'"
                )
                continue
            spawns.append(ThreadSpawn(owner, root, event.handle or f"<spawn:{event.offset}>", event.offset))
            spawn_counts[root] = spawn_counts.get(root, 0) + 1

    thread_roots = sorted(spawn_counts, key=lambda k: k.display)
    root_closure = {root: _closure(root, functions) for root in thread_roots}
    external_closure = {root: _closure(root, functions) for root in external_roots}

    mhp: dict[tuple[FunctionKey, FunctionKey], set[str]] = {}
    roots_for = {key: set() for key in functions}

    def add_pair(a: FunctionKey, b: FunctionKey, basis: str, aroot: str, broot: str):
        if a not in functions or b not in functions:
            return
        mhp.setdefault((a, b), set()).add(basis)
        roots_for[a].add(aroot)
        roots_for[b].add(broot)

    # Distinct internal thread roots.
    for i, left in enumerate(thread_roots):
        for right in thread_roots[i + 1:]:
            for a in root_closure[left]:
                for b in root_closure[right]:
                    add_pair(a, b, "different-thread-roots", f"thread:{left.display}", f"thread:{right.display}")
                    add_pair(b, a, "different-thread-roots", f"thread:{right.display}", f"thread:{left.display}")

    # Same thread root spawned multiple times.
    for root, count in spawn_counts.items():
        if count >= 2:
            for a in root_closure[root]:
                for b in root_closure[root]:
                    add_pair(a, b, "repeated-thread-root", f"thread:{root.display}", f"thread:{root.display}")

    # Independent external callers may overlap, including self-parallel APIs.
    for i, left in enumerate(external_roots):
        for right in external_roots[i:]:
            for a in external_closure[left]:
                for b in external_closure[right]:
                    add_pair(a, b, "external-callers", f"external:{left.display}", f"external:{right.display}")
                    if a != b:
                        add_pair(b, a, "external-callers", f"external:{right.display}", f"external:{left.display}")

    # External API vs internal/background thread.
    for ext in external_roots:
        for thread in thread_roots:
            for a in external_closure[ext]:
                for b in root_closure[thread]:
                    add_pair(a, b, "external-vs-thread-root", f"external:{ext.display}", f"thread:{thread.display}")
                    add_pair(b, a, "external-vs-thread-root", f"thread:{thread.display}", f"external:{ext.display}")

    # Precise local evidence: ordinary calls between create and matching join.
    for owner, info in functions.items():
        active: dict[str, FunctionKey] = {}
        for event in info.events:
            if event.kind == "spawn" and event.thread_root_name:
                root = _resolve_name(event.thread_root_name, owner.file, by_name, warnings)
                if root:
                    active[event.handle or f"<spawn:{event.offset}>"] = root
            elif event.kind == "join" and event.handle:
                active.pop(event.handle, None)
            elif event.kind == "call" and event.callee_name and active:
                callee = _resolve_name(event.callee_name, owner.file, by_name, warnings)
                if not callee:
                    continue
                for thread in active.values():
                    for a in _closure(callee, functions):
                        for b in root_closure.get(thread, _closure(thread, functions)):
                            add_pair(a, b, "active-spawn-interval", f"call:{owner.display}", f"thread:{thread.display}")
                            add_pair(b, a, "active-spawn-interval", f"thread:{thread.display}", f"call:{owner.display}")

    access_memo: dict[FunctionKey, dict[str, Access]] = {}
    target_access = _transitive_accesses(target_key, functions, access_memo)
    peers = {b for (a, b) in mhp if a == target_key}
    candidates: list[ConcurrencyCandidate] = []

    for peer in peers:
        shared = _conflicts(target_access, _transitive_accesses(peer, functions, access_memo))
        if not shared:
            continue
        bases = mhp[(target_key, peer)]
        candidates.append(ConcurrencyCandidate(
            target=target_key,
            peer=peer,
            shared_objects=shared,
            mhp_bases=tuple(sorted(bases)),
            target_roots=tuple(sorted(roots_for[target_key])),
            peer_roots=tuple(sorted(roots_for[peer])),
            score=_score(shared, bases),
        ))

    candidates.sort(key=lambda c: (-c.score, c.peer.display))
    warnings.extend([
        "v1 resolves only direct project call targets; unresolved function pointers are not expanded yet",
        "field accesses are matched by field name as a conservative alias over-approximation until pointer analysis/SVF is added",
        "discovery candidates are not verification verdicts; GenMC remains the source-level decision backend",
    ])

    return DiscoveryReport(
        target=target_key,
        candidates=tuple(candidates),
        thread_spawns=tuple(sorted(spawns, key=lambda s: (s.owner.display, s.offset))),
        external_roots=external_roots,
        function_count=len(functions),
        warnings=tuple(dict.fromkeys(warnings)),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Discover possible parallel/conflicting peers for a C/C++ function."
    )
    parser.add_argument("--project", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--compile-db", default=None)
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args(argv)
    try:
        report = discover_concurrency(
            args.project, args.target,
            compile_db_path=args.compile_db, timeout_sec=args.timeout,
        )
    except (BuildAdapterError, DiscoveryError) as exc:
        print(json.dumps({"status": "INCONCLUSIVE", "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(report.to_dict(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
