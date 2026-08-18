"""Strict GenMC backend for linked LLVM bitcode."""

from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
import os, re, shutil, subprocess, time
from typing import Iterable


class GenMCStatus(str, Enum):
    SAFE = "SAFE"
    VIOLATION = "VIOLATION"
    TIMEOUT = "TIMEOUT"
    ERROR = "ERROR"
    UNAVAILABLE = "UNAVAILABLE"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class GenMCResult:
    status: GenMCStatus
    command: tuple[str, ...]
    returncode: int | None
    stdout: str
    stderr: str
    elapsed_sec: float | None
    executions: int | None
    summary: str


_VIOLATION_MARKERS = (
    "safety violation", "error detected", "errors detected",
    "verification unsuccessful", "verification unsuccesful",
    "data race", "non-atomic race", "invalid access",
    "liveness violation", "reachable error",
)
_SAFE_MARKERS = ("no errors were detected", "verification successful")
_EXECUTIONS_RE = re.compile(r"(?P<count>\d+)\s+complete executions explored", re.I)


def resolve_genmc_binary(explicit: str | None = None) -> str | None:
    candidates = []
    if explicit:
        candidates.append(explicit)
    if os.environ.get("GENMC_BIN"):
        candidates.append(os.environ["GENMC_BIN"])
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    candidates += [
        os.path.join(repo_root, "tools", "genmc", "bin", "genmc"),
        os.path.join(repo_root, "tools", "genmc", "bin", "genmc", "genmc"),
        os.path.join(repo_root, "tools", "genmc", "genmc"),
    ]
    if shutil.which("genmc"):
        candidates.append(shutil.which("genmc"))
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return os.path.abspath(c)
    return None


def classify_genmc_output(*, returncode: int, stdout: str, stderr: str):
    output = f"{stdout}\n{stderr}".lower()
    if any(m in output for m in _VIOLATION_MARKERS):
        return GenMCStatus.VIOLATION, "GenMC reported a reachable violation."
    if returncode != 0:
        return GenMCStatus.ERROR, "GenMC exited non-zero without a recognized verification result."
    if any(m in output for m in _SAFE_MARKERS):
        return GenMCStatus.SAFE, "GenMC completed and explicitly reported no errors."
    return GenMCStatus.UNKNOWN, (
        "GenMC exited successfully but its output did not contain a recognized success marker."
    )


def _execution_count(text: str):
    m = _EXECUTIONS_RE.search(text)
    return int(m.group("count")) if m else None


def run_genmc_bitcode(
    bitcode_path: str,
    *,
    binary: str | None = None,
    memory_model: str = "rc11",
    timeout_sec: int = 300,
    extra_args: Iterable[str] = (),
) -> GenMCResult:
    resolved = resolve_genmc_binary(binary)
    if not resolved:
        return GenMCResult(GenMCStatus.UNAVAILABLE, (), None, "", "", None, None,
                           "GenMC executable was not found.")
    model_arg = memory_model if memory_model.startswith("-") else f"-{memory_model}"
    command = [resolved, model_arg, "-disable-estimation", *list(extra_args), "--",
               os.path.abspath(bitcode_path)]
    started = time.monotonic()
    try:
        cp = subprocess.run(command, capture_output=True, text=True,
                            timeout=timeout_sec, check=False)
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return GenMCResult(GenMCStatus.TIMEOUT, tuple(command), None, stdout, stderr,
                           round(time.monotonic() - started, 3),
                           _execution_count(stdout + "\n" + stderr),
                           f"GenMC timed out after {timeout_sec} seconds.")
    except OSError as exc:
        return GenMCResult(GenMCStatus.ERROR, tuple(command), None, "", str(exc),
                           round(time.monotonic() - started, 3), None,
                           f"Failed to execute GenMC: {exc}")
    status, summary = classify_genmc_output(
        returncode=cp.returncode, stdout=cp.stdout, stderr=cp.stderr
    )
    return GenMCResult(status, tuple(command), cp.returncode, cp.stdout, cp.stderr,
                       round(time.monotonic() - started, 3),
                       _execution_count(cp.stdout + "\n" + cp.stderr), summary)
