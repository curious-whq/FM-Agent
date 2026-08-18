"""SVF-backed MHP runner.

This module intentionally keeps SVF out of FM-Agent's Python dependency graph.
SVF is a heavyweight external LLVM toolchain; FM-Agent shells out to either our
JSON adapter (`fm-svf-mhp`) or, as a smoke-test fallback, SVF's stock `mta`
binary.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_TIMEOUT_SEC = int(os.environ.get("SVF_MHP_TIMEOUT_SEC", "900"))


def _as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value


@dataclass
class SVFMHPResult:
    enabled: bool
    ok: bool
    backend: str
    bitcode: str
    command: list[str] = field(default_factory=list)
    output_json: str | None = None
    returncode: int | None = None
    duration_sec: float | None = None
    race_pair_count: int = 0
    stdout: str = ""
    stderr: str = ""
    reason: str | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False)


def _candidate_bins(name: str) -> list[Path]:
    candidates: list[Path] = []

    env_specific = os.environ.get(f"SVF_{name.upper().replace('-', '_')}_BIN")
    if env_specific:
        candidates.append(Path(env_specific))

    svf_home = os.environ.get("SVF_HOME")
    if svf_home:
        root = Path(svf_home)
        candidates.extend(
            [
                root / "Release-build" / "bin" / name,
                root / "Debug-build" / "bin" / name,
                root / "build" / "bin" / name,
                root / "bin" / name,
            ]
        )

    found = shutil.which(name)
    if found:
        candidates.append(Path(found))

    return candidates


def resolve_svf_binary(prefer_adapter: bool = True) -> tuple[str | None, str | None]:
    names = ["fm-svf-mhp", "mta"] if prefer_adapter else ["mta", "fm-svf-mhp"]
    for name in names:
        for candidate in _candidate_bins(name):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate), name
    return None, None


def resolve_extapi(binary: str) -> str | None:
    """Find the extapi.bc belonging to an fm-svf-mhp build.

    An uninstalled CMake build places the executable in ``bin/`` and extapi in
    ``lib/``.  Installed SVF layouts use the same relationship.  Keeping this
    lookup beside binary resolution prevents a run from silently depending on
    the caller's working directory.
    """

    configured = os.environ.get("SVF_EXTAPI_BC")
    candidates = [Path(configured)] if configured else []
    binary_path = Path(binary).resolve()
    candidates.extend(
        [
            binary_path.parent.parent / "lib" / "extapi.bc",
            binary_path.parent / "extapi.bc",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _parse_stock_mta_races(stdout: str, stderr: str) -> int:
    text = stdout + "\n" + stderr
    return text.count("race pair(")


def run_svf_mhp(
    bitcode: str | os.PathLike[str],
    *,
    output_json: str | os.PathLike[str] | None = None,
    binary: str | None = None,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    prefer_adapter: bool = True,
    extra_args: list[str] | None = None,
    max_pairs: int | None = None,
    focus: list[str] | None = None,
) -> SVFMHPResult:
    bitcode_path = Path(bitcode)
    if not bitcode_path.is_file():
        return SVFMHPResult(
            enabled=True,
            ok=False,
            backend="svf",
            bitcode=str(bitcode_path),
            reason=f"bitcode file not found: {bitcode_path}",
        )

    backend_name: str | None
    if binary:
        resolved = binary
        backend_name = Path(binary).name
    else:
        resolved, backend_name = resolve_svf_binary(prefer_adapter=prefer_adapter)

    if not resolved or not backend_name:
        return SVFMHPResult(
            enabled=False,
            ok=False,
            backend="svf",
            bitcode=str(bitcode_path),
            reason=(
                "SVF binary not found. Set SVF_HOME, SVF_FM_SVF_MHP_BIN, "
                "or SVF_MTA_BIN; see tools/svf-mhp/README.md."
            ),
        )

    requested_output = Path(output_json) if output_json else None
    adapter_output: Path | None = None
    if backend_name == "fm-svf-mhp" and requested_output:
        requested_output.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            prefix=requested_output.name + ".tmp.",
            dir=requested_output.parent,
            delete=False,
        )
        handle.close()
        adapter_output = Path(handle.name)

    cmd = [resolved]
    if backend_name == "fm-svf-mhp" and output_json:
        cmd.extend(["--fm-json", str(adapter_output)])
    if backend_name == "fm-svf-mhp":
        if max_pairs is not None:
            cmd.extend(["--fm-max-pairs", str(max_pairs)])
        for pattern in focus or []:
            cmd.extend(["--fm-focus", pattern])
        has_extapi_arg = any(arg.startswith("-extapi") for arg in (extra_args or []))
        extapi = resolve_extapi(resolved)
        if extapi and not has_extapi_arg:
            cmd.append(f"-extapi={extapi}")
    if extra_args:
        cmd.extend(extra_args)
    cmd.append(str(bitcode_path))

    started = time.time()
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired as exc:
        if adapter_output:
            adapter_output.unlink(missing_ok=True)
        return SVFMHPResult(
            enabled=True,
            ok=False,
            backend=backend_name,
            bitcode=str(bitcode_path),
            command=cmd,
            output_json=str(output_json) if output_json else None,
            duration_sec=time.time() - started,
            stdout=_as_text(exc.stdout),
            stderr=_as_text(exc.stderr),
            reason=f"SVF MHP timed out after {timeout_sec} seconds",
        )
    except BaseException:
        if adapter_output:
            adapter_output.unlink(missing_ok=True)
        raise

    duration = time.time() - started
    race_count = 0
    output_error: str | None = None
    if backend_name == "mta":
        race_count = _parse_stock_mta_races(completed.stdout, completed.stderr)
    elif requested_output and adapter_output and adapter_output.is_file():
        try:
            payload: dict[str, Any] = json.loads(adapter_output.read_text())
            race_count = len(payload.get("race_candidates") or [])
            if completed.returncode == 0:
                os.replace(adapter_output, requested_output)
            else:
                adapter_output.unlink(missing_ok=True)
        except (OSError, json.JSONDecodeError) as exc:
            adapter_output.unlink(missing_ok=True)
            output_error = f"adapter produced invalid JSON: {exc}"
    elif requested_output and backend_name == "fm-svf-mhp":
        output_error = "adapter did not produce its JSON artifact"

    return SVFMHPResult(
        enabled=True,
        ok=completed.returncode == 0 and output_error is None,
        backend=backend_name,
        bitcode=str(bitcode_path),
        command=cmd,
        output_json=str(output_json) if output_json else None,
        returncode=completed.returncode,
        duration_sec=duration,
        race_pair_count=race_count,
        stdout=completed.stdout,
        stderr=completed.stderr,
        reason=output_error,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run SVF MHP on LLVM bitcode")
    parser.add_argument("bitcode", help="LLVM bitcode file")
    parser.add_argument("--out", default=None, help="Output JSON path for fm-svf-mhp")
    parser.add_argument("--bin", dest="binary", default=None, help="SVF binary path")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SEC)
    parser.add_argument(
        "--max-pairs",
        type=int,
        default=1000,
        help="Maximum unprotected candidates emitted by fm-svf-mhp; 0 means unlimited",
    )
    parser.add_argument(
        "--focus",
        action="append",
        default=[],
        help="Only query pairs where either access matches this function/source substring",
    )
    parser.add_argument(
        "--stock-mta",
        action="store_true",
        help="Prefer SVF's stock mta binary over the FM-Agent JSON adapter",
    )
    parser.add_argument("--arg", action="append", default=[], help="Extra arg for SVF")
    args = parser.parse_args()

    result = run_svf_mhp(
        args.bitcode,
        output_json=args.out,
        binary=args.binary,
        timeout_sec=args.timeout,
        prefer_adapter=not args.stock_mta,
        extra_args=args.arg,
        max_pairs=args.max_pairs,
        focus=args.focus,
    )
    print(result.to_json())
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
