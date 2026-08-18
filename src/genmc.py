"""Small GenMC integration layer for FM-Agent.

GenMC works best on self-contained C/C++ harnesses. The wrapper below keeps
tool failures separate from FM-Agent's LLM reasoning result so compile errors
or missing harnesses do not mask the regular verification verdict.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass, field
from typing import Iterable

from config import (
    GENMC_BIN,
    GENMC_ENABLED,
    GENMC_MEMORY_MODEL,
    GENMC_REQUIRE_MAIN,
    GENMC_TIMEOUT_SEC,
)
from .trace_writer import (
    new_event_id,
    record_trace_event,
    utc_now_iso,
    write_payload,
)


_C_CPP_EXTS = {".c", ".h", ".cc", ".cpp", ".cxx", ".hpp"}
_CONCURRENCY_RE = re.compile(
    r"\b(?:"
    r"pthread_\w+|thrd_\w+|std::thread\b|std::atomic(?:\b|<)|"
    r"atomic_\w+|atomic<|memory_order_\w+|"
    r"mutex\b|condition_variable\b|futex\b|spinlock\b|"
    r"__atomic_\w+|__sync_\w+|__builtin_atomic_\w+|"
    r"rcu_\w+|smp_\w+|READ_ONCE\b|WRITE_ONCE\b|"
    r"sem_init\b|sem_wait\b|sem_post\b|sem_timedwait\b|sem_trywait\b|sem_destroy\b|"
    r"_Atomic\b"
    r")"
)
_MAIN_RE = re.compile(r"\b(?:int\s+)?main\s*\(")


@dataclass
class GenMCResult:
    enabled: bool
    status: str
    source: str
    command: list[str] = field(default_factory=list)
    returncode: int | None = None
    elapsed_sec: float | None = None
    stdout: str = ""
    stderr: str = ""
    summary: str = ""
    reason: str = ""


def resolve_genmc_binary(explicit: str | None = None) -> str | None:
    candidates = []
    if explicit:
        candidates.append(explicit)
    if GENMC_BIN:
        candidates.append(GENMC_BIN)

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.extend(
        [
            os.path.join(repo_root, "tools", "genmc", "bin", "genmc"),
            os.path.join(repo_root, "tools", "genmc", "bin", "genmc", "genmc"),
            os.path.join(repo_root, "tools", "genmc", "genmc"),
        ]
    )

    on_path = shutil.which("genmc")
    if on_path:
        candidates.append(on_path)

    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def looks_like_concurrent_c_cpp(source_path: str, text: str | None = None) -> bool:
    ext = os.path.splitext(source_path)[1].lower()
    if ext not in _C_CPP_EXTS:
        return False
    if text is None:
        try:
            with open(source_path, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
        except OSError:
            return False
    return _CONCURRENCY_RE.search(text) is not None


def looks_like_standalone_program(text: str) -> bool:
    return _MAIN_RE.search(text) is not None


def should_run_genmc(source_path: str, text: str | None = None) -> tuple[bool, str]:
    if not GENMC_ENABLED:
        return False, "disabled"
    ext = os.path.splitext(source_path)[1].lower()
    if ext not in _C_CPP_EXTS:
        return False, "unsupported_language"
    if text is None:
        try:
            with open(source_path, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
        except OSError as exc:
            return False, f"unreadable_source: {exc}"
    if not looks_like_concurrent_c_cpp(source_path, text):
        return False, "no_concurrency_markers"
    if GENMC_REQUIRE_MAIN and not looks_like_standalone_program(text):
        return False, "not_a_standalone_harness"
    if not resolve_genmc_binary():
        return False, "genmc_not_found"
    return True, "eligible"


def _build_command(
    binary: str,
    source_path: str,
    memory_model: str = "",
    extra_args: Iterable[str] = (),
    compiler_args: Iterable[str] = (),
) -> list[str]:
    command = [binary]
    model = memory_model or GENMC_MEMORY_MODEL
    if model:
        command.append(model if model.startswith("-") else f"-{model}")
    command.extend(extra_args)
    compiler_args = list(compiler_args)
    if compiler_args:
        command.append("--")
        command.extend(compiler_args)
    command.append(source_path)
    return command


def _classify(returncode: int, stdout: str, stderr: str) -> tuple[str, str]:
    output = f"{stdout}\n{stderr}".lower()
    if any(marker in output for marker in (
        "error detected",
        "errors detected",
        "assertion",
        "safety violation",
        "data race",
        "invalid access",
        "verification failed",
        "bug found",
        "bug detected",
        "race condition",
        "non-atomic race",
        "memory violation",
        "reachable error",
        "liveness violation",
        "atomicity violation",
        "verification unsuccesful",
    )):
        return "failure", "GenMC reported a reachable violation."
    if returncode != 0:
        return "error", "GenMC exited with a non-zero status before producing a verification result."
    if any(marker in output for marker in (
        "no errors were detected",
        "verification successful",
        "verified",
        "complete executions",
    )):
        return "success", "GenMC completed without reporting a violation."
    return "success", "GenMC exited successfully."


def _to_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _record_tool_trace(trace_dir: str | None, result: GenMCResult, metadata: dict | None = None) -> None:
    if not trace_dir:
        return
    event_id = new_event_id("genmc")
    children = []
    if result.stdout:
        children.append({
            "type": "tool_output",
            "stream": "stdout",
            "content_ref": write_payload(trace_dir, event_id, "stdout.txt", result.stdout),
        })
    if result.stderr:
        children.append({
            "type": "tool_output",
            "stream": "stderr",
            "content_ref": write_payload(trace_dir, event_id, "stderr.txt", result.stderr),
        })
    record_trace_event(
        trace_dir,
        {
            "event_id": event_id,
            "type": "tool_call",
            "stage": "model_checking",
            "status": result.status,
            "start_time": utc_now_iso(),
            "end_time": utc_now_iso(),
            "summary": result.summary or result.reason,
            "metadata": {
                **(metadata or {}),
                "tool": "genmc",
                "source": result.source,
                "command": result.command,
                "returncode": result.returncode,
                "elapsed_sec": result.elapsed_sec,
            },
            "children": children,
        },
    )


def run_genmc(
    source_path: str,
    *,
    binary: str | None = None,
    timeout_sec: int | None = None,
    memory_model: str = "",
    extra_args: Iterable[str] = (),
    compiler_args: Iterable[str] = (),
    cwd: str | None = None,
    trace_dir: str | None = None,
    trace_metadata: dict | None = None,
) -> GenMCResult:
    resolved = resolve_genmc_binary(binary)
    if not resolved:
        return GenMCResult(
            enabled=GENMC_ENABLED,
            status="unavailable",
            source=source_path,
            reason="genmc executable was not found",
        )

    source_for_command = os.path.abspath(source_path)
    command = _build_command(
        resolved, source_for_command, memory_model, extra_args, compiler_args
    )
    started = utc_now_iso()
    start_clock = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=cwd or os.path.dirname(os.path.abspath(source_path)) or None,
            text=True,
            capture_output=True,
            timeout=timeout_sec or GENMC_TIMEOUT_SEC,
            check=False,
        )
        ended = utc_now_iso()
        stdout = _to_text(completed.stdout)
        stderr = _to_text(completed.stderr)
        status, summary = _classify(completed.returncode, stdout, stderr)
        result = GenMCResult(
            enabled=GENMC_ENABLED,
            status=status,
            source=source_path,
            command=command,
            returncode=completed.returncode,
            stdout=stdout,
            stderr=stderr,
            elapsed_sec=round(time.monotonic() - start_clock, 3),
            summary=summary,
        )
    except subprocess.TimeoutExpired as exc:
        ended = utc_now_iso()
        result = GenMCResult(
            enabled=GENMC_ENABLED,
            status="timeout",
            source=source_path,
            command=command,
            stdout=_to_text(exc.stdout),
            stderr=_to_text(exc.stderr),
            elapsed_sec=round(time.monotonic() - start_clock, 3),
            summary=f"GenMC timed out after {timeout_sec or GENMC_TIMEOUT_SEC} seconds.",
        )

    try:
        _record_tool_trace(
            trace_dir,
            result,
            {
                **(trace_metadata or {}),
                "start_time": started,
                "end_time": ended,
            },
        )
    except Exception:
        pass
    return result


def run_if_applicable(
    source_path: str,
    *,
    text: str | None = None,
    trace_dir: str | None = None,
    trace_metadata: dict | None = None,
) -> GenMCResult:
    eligible, reason = should_run_genmc(source_path, text)
    if not eligible:
        return GenMCResult(
            enabled=GENMC_ENABLED,
            status="skipped",
            source=source_path,
            reason=reason,
            summary=f"GenMC skipped: {reason}",
        )
    return run_genmc(source_path, trace_dir=trace_dir, trace_metadata=trace_metadata)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run GenMC through FM-Agent's wrapper.")
    parser.add_argument("source", help="C/C++ source file or GenMC harness")
    parser.add_argument("--bin", dest="binary", default=None, help="Path to genmc executable")
    parser.add_argument("--timeout", type=int, default=GENMC_TIMEOUT_SEC, help="Timeout in seconds")
    parser.add_argument("--memory-model", default="", help="GenMC memory model, e.g. rc11/ra/tso/sc if supported by the installed GenMC")
    parser.add_argument("--arg", action="append", default=[], help="Extra argument passed to genmc; repeat as needed")
    parser.add_argument(
        "--cc-arg",
        action="append",
        default=[],
        help="Compiler argument passed after GenMC's -- separator; repeat as needed",
    )
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    args = parser.parse_args(argv)

    result = run_genmc(
        args.source,
        binary=args.binary,
        timeout_sec=args.timeout,
        memory_model=args.memory_model,
        extra_args=args.arg,
        compiler_args=args.cc_arg,
    )
    payload = asdict(result)
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(f"GenMC status: {result.status}")
        if result.summary:
            print(result.summary)
        if result.stdout:
            print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
        if result.stderr:
            print(result.stderr, end="" if result.stderr.endswith("\n") else "\n")
    return 1 if result.status in {"failure", "error", "timeout", "unavailable"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
