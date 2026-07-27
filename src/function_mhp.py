"""Python boundary for the SVF-backed function-level MHP analyzer."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Iterable


_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_TOOL = (
    _REPO_ROOT / "tools" / "svf-mhp" / ".deps" / "install" / "bin"
    / "fm-function-mhp"
)


class FunctionMHPError(RuntimeError):
    """The native MHP analyzer could not produce a valid result."""


def run_function_mhp(
    bitcode_files: Iterable[str | Path],
    output_file: str | Path,
    *,
    mode: str = "auto",
    api_file: str | Path | None = None,
    tool: str | Path | None = None,
) -> dict[str, Any]:
    """Run function-level MHP and return its parsed JSON result.

    Inputs must be LLVM bitcode/IR produced with the same LLVM major version
    used to build SVF.
    """

    inputs = [Path(item).resolve() for item in bitcode_files]
    if not inputs:
        raise ValueError("at least one LLVM bitcode/IR input is required")
    missing = [str(item) for item in inputs if not item.is_file()]
    if missing:
        raise FileNotFoundError(f"MHP input does not exist: {missing[0]}")
    if mode not in {"auto", "application", "library"}:
        raise ValueError(f"invalid MHP mode: {mode}")

    executable = Path(
        tool or os.environ.get("FM_FUNCTION_MHP", _DEFAULT_TOOL)
    ).resolve()
    if not executable.is_file():
        raise FunctionMHPError(
            "fm-function-mhp is not installed; see tools/svf-mhp/README.md"
        )

    output = Path(output_file).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [
        str(executable),
        "--mode",
        mode,
        "--output",
        str(output),
    ]
    if api_file is not None:
        command.extend(["--api-file", str(Path(api_file).resolve())])
    command.extend(str(item) for item in inputs)

    completed = subprocess.run(
        command,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise FunctionMHPError(
            f"function-level MHP failed ({completed.returncode}): {detail}"
        )

    try:
        result = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise FunctionMHPError(f"invalid MHP output: {error}") from error
    if result.get("schema_version") != 1 or not isinstance(
        result.get("pairs"), list
    ):
        raise FunctionMHPError("unsupported or malformed MHP output schema")
    return result
