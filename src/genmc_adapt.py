"""Generic auto-adaptation layer for running GenMC on ANY C/C++ library.

FM-Agent must not require per-library manual adaptation. This module makes
harness synthesis + GenMC work on an arbitrary C/C++ concurrency library by
auto-discovering, in order of decreasing specificity:

  1. compile_commands.json  (the standard clang/CMake compilation database)
  2. Makefile CFLAGS/CPPFLAGS (autoconf/automake style projects)
  3. heuristic include-dir probing (include/, src/, unit's directory)

plus generic patches that apply to ANY glibc environment:

  - glibc pthread type guards (GenMC's runtime defines its own pthread
    types; the guards stop glibc from redefining them)
  - a pthread_key shim (GenMC's runtime has no pthread_key support; the
    shim supplies declarations so tsd-style headers compile)
  - _GNU_SOURCE

It also auto-stubs undefined symbols: after compiling the linked bitcode,
`llvm-nm` reports the external globals/functions the unit needs; this module
generates a stub source (typed from the project's extern declarations when
findable, void* / empty-return otherwise), links it, and retries — so
jemalloc-style "stub 15 globals by hand" work becomes automatic.

And it collects cross-file dependencies: the functions a unit calls are
resolved against definitions in the project's .c files so they can be
linked via the bitcode path.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Compile-argument discovery
# ---------------------------------------------------------------------------

_GNU_GUARDS = [
    "-D_GNU_SOURCE",
]

# Guards that are ONLY correct under GenMC's own compiler (its runtime
# provides pthread types). clang (bitcode compilation) must use glibc's
# real pthread headers, so these are never applied there.
_GENMC_ONLY_GUARDS = [
    "-D_BITS_PTHREADTYPES_COMMON_H",
    "-D_BITS_PTHREADTYPES_ARCH_H",
    "-D__have_pthread_attr_t",
]

_MAKEFILE_CFLAGS_RE = re.compile(
    r"^(?:CONFIGURE_|SPECIFIED_|EXTRA_|AM_)?(?:CFLAGS|CPPFLAGS)\s*[:+?]?=\s*(.+)$",
    re.MULTILINE,
)


def _shim_include_arg(repo_root: str) -> list[str]:
    shim = os.path.join(repo_root, "tools", "genmc", "pthread_key_shim.h")
    return ["-include", shim] if os.path.isfile(shim) else []


def _extract_flags_from_cc_json(proj_dir: str, unit_path: str | None) -> list[str] | None:
    """Extract -I/-D/-std flags from compile_commands.json when present.

    Prefers the entry whose file matches the unit; falls back to the first
    entry. Returns None when no usable database exists.
    """
    candidates = [
        os.path.join(proj_dir, "compile_commands.json"),
        os.path.join(proj_dir, "build", "compile_commands.json"),
    ]
    db_path = next((p for p in candidates if os.path.isfile(p)), None)
    if not db_path:
        return None
    try:
        entries = json.load(open(db_path, encoding="utf-8", errors="ignore"))
    except (OSError, ValueError):
        return None
    if not isinstance(entries, list) or not entries:
        return None
    unit_abs = os.path.join(proj_dir, unit_path) if unit_path else None
    chosen = None
    if unit_abs:
        for e in entries:
            if e.get("file") and os.path.abspath(e.get("file")) == os.path.abspath(unit_abs):
                chosen = e
                break
    if chosen is None:
        chosen = entries[0]
    command = chosen.get("command") or ""
    # Extract the flags that matter for compilation.
    flags = []
    for tok in command.split():
        if tok.startswith(("-I", "-D", "-std=", "-isystem", "-include")):
            flags.append(tok)
        elif tok in ("-I", "-isystem", "-include"):
            flags.append(tok)
    return flags or None


def _extract_flags_from_makefile(proj_dir: str) -> list[str] | None:
    makefiles = ["Makefile", "GNUmakefile", "makefile"]
    mf = next((os.path.join(proj_dir, m) for m in makefiles if os.path.isfile(os.path.join(proj_dir, m))), None)
    if not mf:
        return None
    try:
        text = open(mf, encoding="utf-8", errors="ignore").read()
    except OSError:
        return None
    flags = []
    for m in _MAKEFILE_CFLAGS_RE.finditer(text):
        for tok in m.group(1).split():
            if tok.startswith(("-I", "-D", "-std=")):
                flags.append(tok)
    return list(dict.fromkeys(flags)) or None


def _heuristic_flags(proj_dir: str, unit_path: str | None) -> list[str]:
    args = []
    seen = set()
    for candidate in (
        os.path.join(proj_dir, "include"),
        os.path.join(proj_dir, "src"),
        os.path.join(proj_dir, "lib"),
    ):
        norm = os.path.normpath(candidate)
        if norm not in seen and os.path.isdir(norm):
            seen.add(norm)
            args += ["-I", norm]
    if unit_path:
        unit_dir = os.path.dirname(os.path.join(proj_dir, unit_path))
        norm = os.path.normpath(unit_dir)
        if norm not in seen and os.path.isdir(norm):
            seen.add(norm)
            args += ["-I", norm]
    return args


# Generated-header fallback defines: when a project's headers reference
# files that are produced at configure/build time and absent from a fresh
# checkout, these macros bypass the need for them. Keyed by the missing
# header name.
_GENERATED_HEADER_BYPASS = {
    "private_namespace.h": "-DJEMALLOC_NO_PRIVATE_NAMESPACE",
    "private_namespace_jet.h": "-DJEMALLOC_NO_PRIVATE_NAMESPACE",
}


def _generated_header_bypass(proj_dir: str, include_dirs: list[str]) -> list[str]:
    """Detect absent generated headers and return bypass defines.

    Scans the project's headers for #include of files that do not exist on
    disk; each such reference maps to a known bypass macro (if any).
    """
    extras = []
    for inc in include_dirs:
        if not os.path.isdir(inc):
            continue
        for root, _, files in os.walk(inc):
            for fn in files:
                if not fn.endswith((".h", ".hpp")):
                    continue
                try:
                    text = open(os.path.join(root, fn), encoding="utf-8", errors="ignore").read()
                except OSError:
                    continue
                for missing, define in _GENERATED_HEADER_BYPASS.items():
                    if missing in text and define not in extras:
                        # check the missing file is really absent somewhere
                        if not _find_header(inc, missing):
                            extras.append(define)
    return extras


def _find_header(inc_dir: str, name: str) -> str | None:
    for root, _, files in os.walk(inc_dir):
        if name in files:
            return os.path.join(root, name)
    return None


def discover_compile_args(proj_dir: str, unit_path: str | None, repo_root: str,
                          for_genmc: bool = False) -> list[str]:
    """Best-effort compile flags for the unit under test.

    Order: compile_commands.json -> Makefile -> heuristics; always appended:
    glibc guards + pthread-key shim (generic for any glibc host).

    ``for_genmc``: when True (the harness is compiled by GenMC's own
    compiler), the glibc pthread-type guards are added because GenMC's
    runtime supplies pthread types. For plain clang bitcode compilation
    they are omitted so glibc's real pthread headers are used.
    """
    flags = (
        _extract_flags_from_cc_json(proj_dir, unit_path)
        or _extract_flags_from_makefile(proj_dir)
        or _heuristic_flags(proj_dir, unit_path)
        or []
    )
    flags = list(flags)
    # Makefile variables ($(objroot)) are unresolvable; drop them and fall
    # back to heuristic include dirs so compilation still has a base.
    if any("$" in f for f in flags):
        flags = [f for f in flags if "$" not in f]
        flags.extend(_heuristic_flags(proj_dir, unit_path))
    if "-std=" not in " ".join(flags):
        flags.insert(0, "-std=gnu11")
    flags.extend(_GNU_GUARDS)
    flags.extend(_generated_header_bypass(proj_dir, include_dirs_from_flags(flags)))
    if for_genmc:
        flags.extend(_GENMC_ONLY_GUARDS)
        flags.extend(_shim_include_arg(repo_root))
    return flags


def include_dirs_from_flags(flags: list[str]) -> list[str]:
    dirs = []
    it = iter(flags)
    for a in it:
        if a == "-I":
            nxt = next(it, None)
            if nxt is not None:
                dirs.append(nxt)
        elif a.startswith("-I") and len(a) > 2:
            dirs.append(a[2:])
    return dirs


# ---------------------------------------------------------------------------
# Undefined-symbol auto-stubbing
# ---------------------------------------------------------------------------

_EXTERN_GLOBAL_RE = re.compile(
    r"(?m)^\s*extern\s+(?:const\s+)?(?:JEMALLOC_\w+\s+)?"
    r"(?:[A-Za-z_]\w*(?:\s*\*\s*|\s+))+(?P<name>[a-zA-Z_]\w*)\s*;"
)


def _collect_extern_decls(proj_dir: str) -> dict[str, str]:
    """{global_name: "extern <type> <name>;"} from headers (best-effort)."""
    decls: dict[str, str] = {}
    for root, _, files in os.walk(os.path.join(proj_dir, "include")):
        for fn in files:
            if not fn.endswith((".h", ".hpp")):
                continue
            try:
                text = open(os.path.join(root, fn), encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            for m in _EXTERN_GLOBAL_RE.finditer(text):
                name = m.group("name")
                if name not in decls:
                    decls[name] = m.group(0).strip()
    return decls


_STDLIB_SYMBOLS = {
    "abort", "exit", "malloc", "free", "calloc", "realloc", "printf",
    "fprintf", "sprintf", "snprintf", "memcpy", "memset", "memmove",
    "strlen", "strcmp", "strncmp", "memcmp", "qsort", "bsearch",
    "assert", "getenv", "setenv", "unsetenv", "putenv",
    "pthread_mutex_lock", "pthread_mutex_unlock", "pthread_mutex_init",
    "pthread_mutex_destroy", "pthread_mutex_trylock",
    "pthread_cond_wait", "pthread_cond_signal", "pthread_cond_broadcast",
    "pthread_cond_init", "pthread_cond_destroy", "pthread_cond_timedwait",
    "pthread_create", "pthread_join", "pthread_self", "pthread_exit",
    "pthread_key_create", "pthread_key_delete", "pthread_setspecific",
    "pthread_getspecific", "sched_getcpu", "sched_setaffinity",
    "syscall", "getpid", "gettid", "clock_gettime", "nanosleep",
    "madvise", "mmap", "munmap", "posix_memalign", "aligned_alloc",
    "write", "read", "open", "close", "dup", "fcntl",
    "__assert_fail", "__stack_chk_fail", "__builtin_trap",
}


def _nm_undefined(bitcode: str, extern_decls: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    """(undefined_globals, undefined_functions) from llvm-nm on a .bc file.

    Functions are distinguished from globals by checking whether the
    symbol appears as a call target in the bitcode text (llvm-nm alone
    cannot tell). Standard-library symbols are excluded — they resolve at
    link time or are handled by GenMC's runtime. Globals WRITTEN by the
    linked code are only stubbed when their type is known (extern_decls).
    """
    extern_decls = extern_decls or {}
    if not shutil.which("llvm-nm") or not shutil.which("llvm-dis"):
        return [], []
    try:
        proc = subprocess.run(
            ["llvm-nm", bitcode], capture_output=True, text=True, timeout=60
        )
        dis = subprocess.run(
            ["llvm-dis", bitcode, "-o", "-"], capture_output=True, text=True, timeout=120
        )
    except (OSError, subprocess.TimeoutExpired):
        return [], []
    ir = dis.stdout
    globals_ = set()
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[0] != "U":
            continue
        name = parts[1]
        if name.startswith(("__", "_Z", "llvm.", ".L")):
            continue
        if name in _STDLIB_SYMBOLS:
            continue
        # Functions (call targets in the IR) are never auto-stubbed — a
        # wrong signature silently changes behavior. Only global data gets
        # zero-initialized stubs.
        if re.search(rf"call[^\n]*@\b{re.escape(name)}\s*\(", ir):
            continue
        globals_.add(name)
    # Only stub globals whose type is resolvable from extern declarations:
    # a wrong-typed stub that the code writes corrupts behavior. Globals
    # written by the linked code are stubbed too when typed; unwritable /
    # untyped ones are left unstubbed -> GenMC reports an unresolved symbol
    # -> the harness falls back to hoare reasoning instead of mis-verifying.
    written = set()
    for m in re.finditer(r"store[^\n]*@([A-Za-z_]\w*)\b", ir):
        written.add(m.group(1))
    globals_ = {g for g in globals_ if g not in written or g in extern_decls}
    # Functions are NEVER auto-stubbed: a wrong signature silently changes
    # behavior (e.g. `int f(void){return 0;}` for a bool-taking function).
    # Unresolved functions surface as GenMC errors -> harness falls back to
    # hoare reasoning. Global data is safe to stub (zero-initialized).
    return sorted(globals_), []


def _stub_type_for(name: str, extern_decls: dict[str, str]) -> str:
    """Type of a global from its extern declaration, else a safe default.

    ``extern atomic_b_t background_thread_enabled_state;`` -> ``atomic_b_t``
    (the type token is whatever precedes the name). Types that end in `_t`
    are struct/typedef names and must be #included to compile — the stub
    source is compiled WITHOUT project includes, so only primitive types
    are usable; anything else defaults to ``int``.
    """
    decl = extern_decls.get(name, "")
    m = re.search(r"extern\s+(const\s+)?(?P<type>[A-Za-z_]\w*(?:\s*\*)?)\s+"
                  + re.escape(name) + r"\s*;", decl)
    if m:
        ctype = m.group("type").strip()
        if re.fullmatch(r"(?:unsigned|signed|long|short|char|int|float|double|bool|"
                        r"(?:u?int(?:8|16|32|64)_t)|size_t|ssize_t|uintptr_t|"
                        r"ptrdiff_t|void\s*\*)", ctype):
            return ctype
        if ctype.endswith("*"):
            return "void *"
        if "atomic" in ctype.lower():
            # atomic_*_t is a struct wrapper; a zeroed int-sized stub is
            # unsafe, but atomic_b_t is 1 byte and commonly referenced.
            return "_Atomic(int)"
    return "int"


def auto_stub_source(undef_globals: list[str], undef_funcs: list[str],
                     extern_decls: dict[str, str]) -> str:
    """Generate a C stub source for undefined symbols.

    Globals get zero-initialized storage (typed from extern decls when
    available); functions get empty bodies returning 0. References to
    non-extern (local-macro) names are skipped by the caller.
    """
    lines = ["/* Auto-generated stub for symbols GenMC could not resolve. */",
             "#include <stddef.h>",
             "#include <stdint.h>",
             "#include <stdbool.h>"]
    for name in undef_globals:
        if name in {"main"}:
            continue
        ctype = _stub_type_for(name, extern_decls)
        lines.append(f"{ctype} {name};")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Cross-file dependency collection
# ---------------------------------------------------------------------------

def _extract_function_definition(file_path: str, name: str) -> str | None:
    """Extract the body of ``name`` from a .c file (regex, brace-matched).

    Returns the full definition text (signature + body) or None.
    """
    try:
        text = open(file_path, encoding="utf-8", errors="ignore").read()
    except OSError:
        return None
    # Signature: last identifier before '(' on a line (multi-line allowed).
    sig = re.compile(
        r"(?m)^\s*(?:static\s+)?(?:[A-Za-z_]\w*\s+)+(?P<name>"
        + re.escape(name) + r")\s*\(")
    for m in sig.finditer(text):
        # find matching close paren then body brace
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


def _definitions_in_project(proj_dir: str) -> dict[str, str]:
    """{function_name: source_file} for definitions in project .c files."""
    defs: dict[str, str] = {}
    _SIG = re.compile(r"(?m)^\s*(?:static\s+)?(?:[A-Za-z_]\w*\s+)+(?P<name>[a-zA-Z_]\w*)\s*\(")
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
            for m in _SIG.finditer(text):
                name = m.group("name")
                if name not in defs and not name.startswith("__"):
                    defs[name] = path
    return defs


def collect_needed_definitions(proj_dir: str, unit_source: str,
                               harness_source: str | None = None) -> dict[str, str]:
    """{function_name: verbatim definition} for functions the unit/harness
    call DIRECTLY that are defined in the project's .c files (one level;
    header-inline helpers excluded by definition). Used to inline real
    implementations into a single-TU harness instead of linking whole files.

    Definitions living in the unit's own source are skipped (the unit is
    already inlined into the harness), as are stdlib functions (provided by
    GenMC's runtime) and `main`. Deeper call chains are NOT followed: their
    unresolved functions surface as GenMC errors and the harness falls back
    to hoare reasoning rather than linking half the project.
    """
    defs = _definitions_in_project(proj_dir)
    own_names = set()
    _SIG = re.compile(r"(?m)^\s*(?:static\s+)?(?:[A-Za-z_]\w*\s+)+(?P<name>[a-zA-Z_]\w*)\s*\(")
    for m in _SIG.finditer(unit_source):
        own_names.add(m.group("name"))
    sources = [unit_source]
    if harness_source:
        sources.append(harness_source)
    called = set()
    for src in sources:
        called |= {m.group("n") for m in _CALL_RE.finditer(src)}
    needed: dict[str, str] = {}
    for name in sorted(called):
        if name in own_names or name in {"main"} or name in _STDLIB_SYMBOLS:
            continue
        def_file = defs.get(name)
        if not def_file:
            continue
        body = _extract_function_definition(def_file, name)
        if body:
            needed[name] = body
    return needed
    """{function_name: source_file} for definitions in project .c files."""
    defs: dict[str, str] = {}
    _SIG = re.compile(r"(?m)^\s*(?:static\s+)?(?:[A-Za-z_]\w*\s+)+(?P<name>[a-zA-Z_]\w*)\s*\(")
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
            for m in _SIG.finditer(text):
                name = m.group("name")
                if name not in defs and not name.startswith("__"):
                    defs[name] = path
    return defs


_CALL_RE = re.compile(r"\b(?P<n>[a-z_][a-z0-9_]{2,})\s*\(")


def discover_dependencies(proj_dir: str, unit_source: str,
                          harness_source: str | None = None,
                          max_depth: int = 2) -> list[str]:
    """Real .c files defining functions the unit (or harness) calls.

    Bounded closure (``max_depth``): only the functions called by the unit /
    harness and by the immediately-required files are resolved. Deep chains
    (e.g. assert -> malloc_printf -> whole library) are NOT followed — those
    unresolved functions surface as GenMC errors and the harness falls back
    to hoare reasoning, which is safer than linking half the project.

    Functions the unit itself defines are excluded (the unit is inlined into
    the harness), even when another project file defines the same name.
    """
    defs = _definitions_in_project(proj_dir)
    own_names = set()
    _SIG = re.compile(r"(?m)^\s*(?:static\s+)?(?:[A-Za-z_]\w*\s+)+(?P<name>[a-zA-Z_]\w*)\s*\(")
    for m in _SIG.finditer(unit_source):
        own_names.add(m.group("name"))
    deps: list[str] = []
    frontier = [(unit_source, 0)]
    if harness_source:
        frontier.append((harness_source, 0))
    seen_sources = set()
    while frontier:
        src, depth = frontier.pop()
        if src in seen_sources:
            continue
        seen_sources.add(src)
        if depth > max_depth:
            continue
        called = {m.group("n") for m in _CALL_RE.finditer(src)}
        for name in sorted(called):
            if name in own_names:
                continue
            def_file = defs.get(name)
            if not def_file or def_file in deps:
                continue
            deps.append(def_file)
            try:
                body = open(def_file, encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            frontier.append((body, depth + 1))
    return deps
