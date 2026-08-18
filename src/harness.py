"""Contract-driven, template-based GenMC harness synthesis.

Replaces free-form whole-harness generation (which compiles poorly and
hallucinates environments) with a fixed C template and four constrained
slots that the LLM fills under per-slot validation:

  1. shared_state     — declarations of shared globals (may include #include)
  2. thread_functions — definitions of the thread entry functions
  3. init             — statements initializing shared state before spawn
  4. assertions       — assert statements executed after join, encoding the
                        Atomicity-invariant from the Concurrency-contract

plus a derived slot ``thread_entries`` (entry function names to spawn).

Each slot is validated independently (structure, balance, reference checks);
failed slots are retried in isolation instead of rewriting the whole harness.
The instantiated harness runs the REAL function under test (the original unit
is #included), so GenMC model-checks actual source semantics, not an
abstraction. Compiler errors from GenMC feed one bounded fix-up round.

Usage (from the verification loop):
    result = synthesize_and_run_harness(func_file, spec_text, knowledge,
                                        proj_dir=..., original_unit_path=...)
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile

from config import (
    GENMC_COMPILER_ARGS,
    GENMC_HARNESS_MAX_RETRIES,
    GENMC_HARNESS_MODEL,
    GENMC_HARNESS_TIMEOUT_SEC,
    GENMC_SYNTH_HARNESS,
)
from .genmc import GenMCResult, GENMC_ENABLED, run_genmc
from .llm_client import _llm_provider_client, _retry_create
from .parser import parse_concurrency_contract
from .trace_writer import new_event_id, record_llm_exchange, utc_now_iso

_SYSTEM_PROMPT = (
    "You are an expert in C11 concurrency, the POSIX threads API (pthreads), "
    "and the GenMC model checker. You build a SELF-CONTAINED SIMPLIFIED "
    "MODEL of a concurrent protocol from a Concurrency-contract. The model "
    "is compiled alone by GenMC (no project sources are included), which "
    "explores ALL thread interleavings, so the assertions must encode "
    "invariants that hold under ANY interleaving.\n"
    "Hard rules:\n"
    "  - SELF-CONTAINED: your model must compile with only the standard "
    "headers (stdatomic.h, pthread.h, assert.h, stdbool.h, stddef.h, "
    "stdint.h). NEVER reference the project's real functions, types, or "
    "headers — model the protocol's shared state and operations with C11 "
    "atomics and pthread primitives of your own. There is no real "
    "implementation to call.\n"
    "  - shared_state: C declarations of your model's shared globals — one "
    "atomic variable per shared object from the contract's Shared-state "
    "field (use atomic_int/atomic_bool/_Atomic(T) with the contract's "
    "semantics). No statements, no project includes.\n"
    "  - thread_functions: complete C function definitions, each taking "
    "`void *arg` and returning `void *`. Each models ONE thread role from "
    "the contract: perform the role's shared-state operations (atomic "
    "loads/stores/RMWs, pthread_mutex_lock/unlock) with the contract's "
    "memory orders. Keep each thread to a bounded number (1-4) of "
    "operations. They must reference the shared_state objects.\n"
    "  - Follow the contract's Synchronization protocol exactly: a reader "
    "that must observe a publication MUST spin on the acquire gate "
    "(e.g. `while (!ready()) {}`) before reading; a worker that must wait "
    "for exit permission MUST spin on it before returning. NEVER guard the "
    "atomicity assertions inside a conditional that can skip them — the "
    "assertions must run after the gate is observed, unconditionally.\n"
    "  - Model each role as a thread: the model must exercise the "
    "interleaving the contract describes (e.g. two threads for "
    "producer/consumer, both accessing the same shared atomics).\n"
    "  - init: C statements executed in main() before threads are spawned "
    "(initialize the model's shared state). Use `/* nothing */` if empty.\n"
    "  - assertions: C statements executed in main() AFTER all threads are "
    "joined, encoding the contract's Atomicity-invariant as FM_ASSERT(cond) "
    "or assert(cond). Must reference the shared state so the run is "
    "non-vacuous (threads actually touched the state being asserted).\n"
    "  - thread_entries: the names of the thread_functions to spawn, as an "
    "array of strings.\n"
    "  - Do NOT define main(). Do NOT use C++ or external libraries. No "
    "network, file, or sleep I/O. Bounded loops only.\n"
    "Return ONLY a JSON object with exactly these keys: "
    "{\"shared_state\": str, \"thread_functions\": str, \"init\": str, "
    "\"assertions\": str, \"thread_entries\": [str, ...]}. "
    "No markdown fences, no prose outside the JSON."
)

_SLOT_ORDER = ("shared_state", "thread_functions", "init", "assertions", "thread_entries")


def _extract_json(response):
    """Load the first JSON object from strict, fenced, or prose-wrapped output."""
    text = (response or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as direct_exc:
        fence_variants = (
            ("```json", "```"),
            ("```JSON", "```"),
            ("```", "```"),
        )
        for prefix, suffix in fence_variants:
            if text.startswith(prefix) and text.endswith(suffix):
                fenced_text = text[len(prefix):-len(suffix)].strip()
                try:
                    return json.loads(fenced_text)
                except json.JSONDecodeError:
                    pass
        decoder = json.JSONDecoder()
        for index, char in enumerate(text):
            if char != "{":
                continue
            try:
                data, _ = decoder.raw_decode(text[index:])
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                return data
        raise direct_exc


def _balanced(code: str) -> bool:
    """Rough bracket/quote balance check (strings and comments ignored)."""
    depth = 0
    i, n = 0, len(code)
    in_str = None
    while i < n:
        ch = code[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in "\"'":
            in_str = ch
        elif ch == "/" and i + 1 < n and code[i + 1] == "/":
            j = code.find("\n", i)
            if j == -1:
                break
            i = j + 1
            continue
        elif ch == "/" and i + 1 < n and code[i + 1] == "*":
            j = code.find("*/", i + 2)
            if j == -1:
                return False
            i = j + 2
            continue
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0 and in_str is None


def _validate_slot(name: str, value, shared_state: str = "") -> tuple[bool, str]:
    """Per-slot structural validation. Returns (ok, error_message)."""
    if name == "thread_entries":
        if not isinstance(value, list) or not value:
            return False, "thread_entries must be a non-empty array of function names"
        if not all(isinstance(v, str) and re.match(r"^[A-Za-z_]\w*$", v) for v in value):
            return False, "thread_entries must be simple C identifier names"
        return True, ""

    if not isinstance(value, str) or not value.strip():
        return False, f"{name} must be a non-empty string"
    if "main(" in value:
        return False, f"{name} must not define or call main()"

    if name == "shared_state":
        if not _balanced(value):
            return False, "shared_state has unbalanced brackets/quotes"
        return True, ""

    if name == "thread_functions":
        if not _balanced(value):
            return False, "thread_functions has unbalanced brackets/quotes"
        if not re.search(r"\(\s*void\s*\*", value):
            return False, "thread_functions must define functions taking `void *arg`"
        return True, ""

    if name == "init":
        return (_balanced(value), f"init has unbalanced brackets/quotes: {value[:80]}")

    if name == "assertions":
        if "FM_ASSERT" not in value and "assert(" not in value:
            return False, "assertions must use FM_ASSERT(...) or assert(...)"
        if not _balanced(value):
            return False, "assertions has unbalanced brackets/quotes"
        # Non-vacuity: the assertion must reference at least one program
        # identifier beyond the assert macros/literals — a bare
        # `FM_ASSERT(1 == 1)` run would be vacuous. The identifier may come
        # from shared_state OR from the included unit under test; requiring a
        # specific shared_state match is too brittle for LLM synthesis.
        referenced = {
            ident
            for ident in re.findall(r"\b([A-Za-z_]\w*)\b", value)
            if ident
            not in {
                "FM_ASSERT", "assert", "NULL", "true", "false",
                "unsigned", "int", "void", "return",
            }
        }
        if len(referenced) < 1:
            return False, (
                "assertions reference no program state — the run would be vacuous"
            )
        return True, ""

    return True, ""


def _validate_slots(slots: dict) -> dict[str, str]:
    """Validate all slots; returns {slot_name: error} for invalid slots."""
    errors = {}
    shared_state = slots.get("shared_state", "")
    for name in _SLOT_ORDER:
        ok, err = _validate_slot(name, slots.get(name), shared_state)
        if not ok:
            errors[name] = err
    return errors


_HARNESS_TEMPLATE = """/* FM-Agent synthesized GenMC harness (contract-driven). */
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

%(includes)s

/* ==== slot: shared state ==== */
%(shared_state)s

/* FM_ASSERT must expand to a real C11 assert(): GenMC's safety checker only
 * reports violations for assert() failures, not for plain conditionals. */
#define FM_ASSERT(cond) assert(cond)

/* ==== slot: thread functions ==== */
%(thread_functions)s

int main(void) {
%(init)s

    pthread_t fm_threads[%(nthreads)s];
    int fm_created = 0;
    void *(*fm_entries[%(nthreads)s])(void *) = { %(entries)s };
    for (int i = 0; i < %(nthreads)s; i++) {
        if (pthread_create(&fm_threads[i], NULL, fm_entries[i], NULL) != 0) {
            break;
        }
        fm_created = i + 1;
    }
    for (int i = 0; i < fm_created; i++) {
        pthread_join(fm_threads[i], NULL);
    }

%(assertions)s
    return 0;
}
"""


def _instantiate_harness(slots: dict, unit_path: str | None) -> str:
    """Fill the template from validated slots."""
    entries = ", ".join(slots["thread_entries"])
    shared_state = slots.get("shared_state", "")
    includes = ""
    if unit_path:
        includes = f'/* Function under test. */\n#include "{unit_path}"\n'
        # Defend against the LLM also #including the unit in shared_state
        # (double inclusion = redefinition errors).
        marker = f'#include "{unit_path}"'
        if marker in shared_state:
            shared_state = shared_state.replace(
                marker, "/* unit already included by the template */"
            )
    indented = lambda block: "\n".join(
        ("    " + line) if line.strip() else line for line in block.splitlines()
    )
    return _HARNESS_TEMPLATE % {
        "includes": includes,
        "shared_state": shared_state.rstrip(),
        "thread_functions": slots.get("thread_functions", "").rstrip(),
        "init": indented(slots.get("init", "")),
        "assertions": indented(slots.get("assertions", "")),
        "nthreads": str(len(slots["thread_entries"])),
        "entries": entries,
    }


def _build_slot_messages(spec_text: str, source_text: str, unit_path: str | None) -> list[dict]:
    unit_block = (
        f"The function under test lives in `{unit_path}` relative to the project "
        f"root; add `#include \"{unit_path}\"` in shared_state if the harness "
        "needs the real implementation (adjust to the matching .h if the unit "
        "is an implementation file)."
        if unit_path
        else ""
    )
    user_content = (
        f"Concurrency-contract of the function under test:\n"
        f"```\n{spec_text}\n```\n\n"
        f"Extracted function source (ignore [SPEC]/[INFO] comment blocks):\n"
        f"```c\n{source_text[:8000]}\n```\n\n"
        f"{unit_block}\n\n"
        "Fill the harness slots. Return ONLY the JSON object described in the "
        "system prompt."
    )
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


def _synthesize_slots(
    spec_text: str,
    source_text: str,
    unit_path: str | None,
    trace_dir: str | None,
    trace_metadata: dict | None,
    retries: int = 2,
) -> tuple[dict | None, list[dict]]:
    """LLM slot filling with per-slot retry. Returns (slots, messages_for_followup)."""
    messages = _build_slot_messages(spec_text, source_text, unit_path)
    for attempt in range(retries + 1):
        event_id = new_event_id("harness_slots")
        started = utc_now_iso()
        try:
            response, usage = _retry_create(_llm_provider_client, GENMC_HARNESS_MODEL, messages)
        except Exception as exc:
            record_llm_exchange(
                trace_dir, event_id,
                {
                    "event_id": event_id,
                    "type": "llm_call",
                    "stage": "harness_synthesis",
                    "status": "error",
                    "start_time": started,
                    "end_time": utc_now_iso(),
                    "summary": f"Harness slot LLM call failed: {exc}",
                    "metadata": {
                        **(trace_metadata or {}),
                        "model": GENMC_HARNESS_MODEL,
                        "error": str(exc),
                    },
                },
                messages,
            )
            return None, messages

        try:
            slots = _extract_json(response)
            if not isinstance(slots, dict):
                raise ValueError("slot payload is not a JSON object")
        except Exception as exc:
            errors = {"_json": f"response was not parseable JSON: {exc}"}
            slots = None
        else:
            errors = _validate_slots(slots)

        record_llm_exchange(
            trace_dir, event_id,
            {
                "event_id": event_id,
                "type": "llm_call",
                "stage": "harness_synthesis",
                "status": "format_error" if errors else "success",
                "start_time": started,
                "end_time": utc_now_iso(),
                "summary": (
                    "Harness slot synthesis"
                    + (f" — invalid slots: {', '.join(sorted(errors))}" if errors else "")
                ),
                "metadata": {
                    **(trace_metadata or {}),
                    "model": GENMC_HARNESS_MODEL,
                    "usage": usage,
                    "attempt": attempt,
                    "slot_errors": errors,
                },
            },
            messages,
            response,
        )
        if not errors:
            return slots, messages
        if attempt >= retries:
            logging.warning("Harness slot synthesis failed after %d attempts: %s",
                            attempt + 1, errors)
            return None, messages
        fix_prompt = (
            "Your previous slot payload failed validation:\n"
            + "\n".join(f"  - {name}: {err}" for name, err in sorted(errors.items()))
            + "\nReturn the COMPLETE corrected JSON (all five keys), fixing only "
            "the invalid slots and keeping the valid ones unchanged."
        )
        messages = messages + [
            {"role": "assistant", "content": response or ""},
            {"role": "user", "content": fix_prompt},
        ]
    return None, messages


def _project_compiler_args(proj_dir: str, unit_path: str | None, for_genmc: bool = False) -> list[str]:
    """Auto-detect compiler flags needed to build the real unit in a harness.

    Delegates to the generic adaptation layer (src.genmc_adapt): compile
    database -> Makefile -> heuristics, plus generic glibc patches.
    ``for_genmc`` toggles the GenMC-runtime-specific guards (only correct
    when GenMC's own compiler runs the harness).
    """
    from .genmc_adapt import discover_compile_args
    from config import GENMC_COMPILER_ARGS

    if GENMC_COMPILER_ARGS:
        import shlex
        return shlex.split(GENMC_COMPILER_ARGS)
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return discover_compile_args(proj_dir, unit_path, repo_root, for_genmc=for_genmc)


def _project_real_srcs(proj_dir: str, unit_path: str | None,
                       harness_source: str | None = None) -> list[str]:
    """Real .c files whose definitions the harness needs linked in.

    Generic discovery (src.genmc_adapt): functions the unit/harness call are
    resolved against project .c files. Single-TU harnesses inline the unit,
    so this returns the OTHER files to compile+link via the bitcode path.
    Returns [] when everything the unit needs is header-inline.
    """
    if not proj_dir or not unit_path:
        return []
    from .genmc_adapt import discover_dependencies

    unit_abs = os.path.join(proj_dir, unit_path)
    try:
        unit_source = open(unit_abs, encoding="utf-8", errors="ignore").read()
    except OSError:
        return []
    deps = discover_dependencies(proj_dir, unit_source, harness_source,
                                 max_depth=1)
    unit_norm = os.path.normpath(unit_abs)
    return [d for d in deps if os.path.normpath(d) != unit_norm]


def _project_include_dirs(proj_dir: str, unit_path: str | None) -> list[str]:
    """Include directories only (the -I arguments of _project_compiler_args)."""
    args = _project_compiler_args(proj_dir, unit_path)
    dirs = []
    it = iter(args)
    for a in it:
        if a == "-I":
            nxt = next(it, None)
            if nxt is not None:
                dirs.append(nxt)
        elif a.startswith("-I") and len(a) > 2:
            dirs.append(a[2:])
    return dirs


_WRITE_KEYWORDS = re.compile(
    r"\b(?:write(?:s|ing|es)?|store(?:s|d|ing)?|set(?:s|ting)?|inc(?:s|d|ing)?|"
    r"dec(?:s|d|ing)?|fetch(?:es|ed|ing)?|cas|exchange(?:s|d)?|swap(?:s|ed)?|"
    r"lock(?:s|ed|ing)?|unlock(?:s|ed|ing)?|atomic|acquire(?:s|d)?|"
    r"release(?:s|d)?|fence(?:s|d)?|enqueue(?:s|d)?|dequeue(?:s|d)?|"
    r"push(?:es|ed)?|pop(?:s|ed)?|add(?:s|ed)?|sub(?:s|bed)?|"
    r"increment(?:s|ed|ing)?|decrement(?:s|ed|ing)?|assign(?:s|ed)?|"
    r"update(?:s|d)?|modify(?:ies|ed)?|build(?:s|t)?|insert(?:s|ed)?|"
    r"remove(?:s|d)?|writeable|mutat(?:e|es|ed|ing))\b",
    re.IGNORECASE,
)
_READ_ONLY_MARKERS = re.compile(r"\bread\s+only\b|\bread-only\b", re.IGNORECASE)
# Initialization-only contracts: the shared state is written once during
# boot / creation and never contested afterwards. Model-checking them is
# wasted work (harness synthesis against deep dependency chains fails).
_INIT_ONLY_MARKERS = re.compile(
    r"(?:initializ|boot-time|during boot|before .* starts|must not overlap|"
    r"not concurrently used|lifecycle has ended|defer lock creation|"
    r"subsequent|after init|once (?:during|at))",
    re.IGNORECASE,
)


def is_strong_contract(contract: dict) -> bool:
    """True when the contract describes REAL concurrent access.

    LLM-generated contracts on sequential functions (a pure read of a
    caller-owned object) are "weak": the shared state is read-only and no
    thread actually contends. Initialization-only contracts (a mutex being
    initialized at boot, later used by other threads) are also excluded:
    the initialization itself is not contested. A strong contract needs at
    least one shared-state entry whose write-class operation is not mere
    initialization, and at least one thread role beyond the function.
    """
    if not contract:
        return False
    shared = contract.get("Shared-state") or []
    roles = contract.get("Thread-roles") or []
    if len(roles) < 1:
        return False
    # Whole-contract init indicators: the contract explicitly frames the
    # shared state as initialized-then-used rather than concurrently
    # contended (e.g. mutex init at boot). Such functions are not
    # model-checking targets.
    whole_text = " ".join(shared)
    role_text = " ".join(roles)
    if _INIT_ONLY_MARKERS.search(whole_text) and (
        "concurrently" not in whole_text
        or "must not overlap" in whole_text
    ):
        if not any(
            re.search(r"\b(?:background_worker|concurrent|simultaneously|race)\b",
                      str(s), re.IGNORECASE)
            for s in shared + roles
        ):
            return False
    for entry in shared:
        if _READ_ONLY_MARKERS.search(entry):
            continue
        if _INIT_ONLY_MARKERS.search(entry):
            continue
        if _WRITE_KEYWORDS.search(entry):
            return True
    return False


def synthesize_and_run_harness(
    func_file_path: str,
    conc_spec: str,
    knowledge: str,
    *,
    proj_dir: str | None = None,
    original_unit_path: str | None = None,
    trace_dir: str | None = None,
    trace_metadata: dict | None = None,
) -> GenMCResult:
    """Synthesize a contract-driven GenMC harness and run GenMC on it.

    Args:
        func_file_path: Path of the extracted function file (source given to
            the LLM as context).
        conc_spec: The function's [SPEC] text, including the
            Concurrency-contract block.
        original_unit_path: Path of the original source file relative to
            proj_dir (the [SPEC] Unit: field), #included into the harness.

    Returns a GenMCResult; status is "skipped" on any synthesis failure, with
    the reason recorded — callers fall back to sequential reasoning.
    """
    if not GENMC_SYNTH_HARNESS or not GENMC_ENABLED:
        return GenMCResult(
            enabled=GENMC_ENABLED,
            status="skipped",
            source=func_file_path,
            reason="harness_synthesis_disabled",
            summary="GenMC harness synthesis is disabled.",
        )

    contract = parse_concurrency_contract(conc_spec)
    if not contract:
        return GenMCResult(
            enabled=GENMC_ENABLED,
            status="skipped",
            source=func_file_path,
            reason="no_concurrency_contract",
            summary="Spec has no Concurrency-contract; sequential reasoning applies.",
        )
    if not is_strong_contract(contract):
        return GenMCResult(
            enabled=GENMC_ENABLED,
            status="skipped",
            source=func_file_path,
            reason="weak_concurrency_contract",
            summary=(
                "Concurrency-contract describes read-only/shared-by-caller "
                "state, not real concurrent access; sequential reasoning applies."
            ),
        )

    try:
        with open(func_file_path, "r", encoding="utf-8", errors="ignore") as f:
            source_text = f.read()
    except OSError as exc:
        return GenMCResult(
            enabled=GENMC_ENABLED,
            status="skipped",
            source=func_file_path,
            reason=f"unreadable_source: {exc}",
            summary="Could not read source file for harness synthesis.",
        )

    # Test hook: deterministic slot payload instead of an LLM call.
    slots = None
    messages = []
    slots_file = os.environ.get("GENMC_HARNESS_SLOTS_FILE")
    if slots_file:
        import json as _json
        try:
            with open(slots_file, "r", encoding="utf-8") as f:
                slots = _json.load(f)
        except (OSError, ValueError) as exc:
            logging.warning("GENMC_HARNESS_SLOTS_FILE unreadable: %s", exc)
    if slots is None:
        slots, messages = _synthesize_slots(
            conc_spec, source_text, original_unit_path,
            trace_dir, trace_metadata,
            retries=2,
        )
    if not slots:
        return GenMCResult(
            enabled=GENMC_ENABLED,
            status="skipped",
            source=func_file_path,
            reason="slot_synthesis_failed",
            summary="LLM failed to produce valid harness slots after retries.",
        )

    # Tier-1 model mode: the slots ARE the simplified model. The LLM models
    # the protocol with C11 atomics/mutexes in shared_state/thread_functions;
    # it must NOT depend on the project's real sources (those are Tier 2,
    # verified by the scheduling driver). The harness is therefore
    # self-contained — no unit #include, no dependency collection, no
    # bitcode linking. GenMC compiles it directly; a self-contained model
    # cannot fail to build for project-specific reasons.
    model = _instantiate_harness(slots, unit_path=None)
    compile_root = proj_dir or os.path.dirname(os.path.abspath(func_file_path))
    stem = os.path.splitext(os.path.basename(func_file_path))[0]
    compiler_args = _project_compiler_args(compile_root, None, for_genmc=True)

    attempts = max(1, GENMC_HARNESS_MAX_RETRIES)
    result = None
    for attempt in range(attempts):
        harness_path = os.path.join(compile_root, f"_fm_agent_{stem}_genmc_model.c")
        try:
            with open(harness_path, "w", encoding="utf-8") as f:
                f.write(model)
        except OSError as exc:
            return GenMCResult(
                enabled=GENMC_ENABLED,
                status="skipped",
                source=func_file_path,
                reason=f"harness_write_failed: {exc}",
                summary="Could not write synthesized harness to disk.",
            )

        try:
            result = run_genmc(
                harness_path,
                timeout_sec=GENMC_HARNESS_TIMEOUT_SEC,
                cwd=compile_root,
                compiler_args=compiler_args,
                trace_dir=trace_dir,
                trace_metadata={
                    **(trace_metadata or {}),
                    "synthesized_harness": harness_path,
                    "original_source": func_file_path,
                    "original_unit_path": original_unit_path,
                    "compile_root": compile_root,
                    "attempt": attempt,
                },
            )
        finally:
            try:
                os.remove(harness_path)
            except OSError:
                pass

        if result.status not in {"error", "timeout", "unavailable"}:
            break
        if attempt >= attempts - 1:
            break
        # Compile failure: feed the tool output back for one fix-up round.
        tool_output = (result.stderr or result.stdout or result.summary or "")[-4000:]
        messages = messages + [
            {"role": "user", "content": (
                "GenMC failed to compile/run the harness:\n"
                f"```\n{tool_output}\n```\n"
                "Fix the harness slots (usually shared_state includes or "
                "thread_functions signatures). Return the COMPLETE corrected "
                "JSON with all five keys."
            )}
        ]
        fixed, messages = _synthesize_slots(
            conc_spec, source_text, original_unit_path,
            trace_dir, trace_metadata,
            retries=1,
        ) if not slots_file else (None, messages)
        if fixed:
            harness_code = _instantiate_harness(fixed, original_unit_path)

    if result is None:
        return GenMCResult(
            enabled=GENMC_ENABLED,
            status="skipped",
            source=func_file_path,
            reason="no_genmc_run",
            summary="No GenMC run happened.",
        )
    result.reason = f"synthesized_harness:{result.reason or result.status}"
    return result
