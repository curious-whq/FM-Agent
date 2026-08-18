"""Compile real source to LLVM bitcode, link it, and verify it with GenMC.

Stage 2 adds an optional BuildAdapter path driven by compile_commands.json.
Manual compiler_args remain available for small standalone tests.
"""

from __future__ import annotations
import argparse, json, os
from dataclasses import dataclass
from pathlib import Path
import shutil, subprocess, tempfile
from typing import Iterable

from .build_adapter import BuildAdapter, BuildAdapterError
from .genmc_backend import GenMCResult, GenMCStatus, run_genmc_bitcode
from .runner import VerificationResult, make_result
from .verdict import CheckStatus, EvidenceKind


_GENMC_RUNTIME_PREFIXES = ("__VERIFIER_",)


@dataclass(frozen=True, slots=True)
class CommandResult:
    command: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True, slots=True)
class RealSourceRun:
    verification: VerificationResult
    genmc: GenMCResult | None
    compile_commands: tuple[tuple[str, ...], ...]
    compile_cwds: tuple[str, ...]
    link_command: tuple[str, ...]
    nm_command: tuple[str, ...]
    linked_bitcode: str | None

    def to_dict(self) -> dict:
        return {
            "verification": self.verification.to_dict(),
            "genmc": None if self.genmc is None else {
                "status": self.genmc.status.value,
                "command": list(self.genmc.command),
                "returncode": self.genmc.returncode,
                "stdout": self.genmc.stdout,
                "stderr": self.genmc.stderr,
                "elapsed_sec": self.genmc.elapsed_sec,
                "executions": self.genmc.executions,
                "summary": self.genmc.summary,
            },
            "compile_commands": [list(x) for x in self.compile_commands],
            "compile_cwds": list(self.compile_cwds),
            "link_command": list(self.link_command),
            "nm_command": list(self.nm_command),
            "linked_bitcode": self.linked_bitcode,
        }


def _resolve_tool(explicit: str | None, default_name: str) -> str | None:
    if explicit:
        if os.path.isfile(explicit) and os.access(explicit, os.X_OK):
            return os.path.abspath(explicit)
        return shutil.which(explicit)
    return shutil.which(default_name)


def _run_command(command: list[str], *, cwd: str | None = None, timeout_sec: int = 120):
    cp = subprocess.run(command, cwd=cwd, capture_output=True, text=True,
                        timeout=timeout_sec, check=False)
    return CommandResult(tuple(command), cp.returncode, cp.stdout, cp.stderr)


def _parse_undefined_symbols(text: str) -> tuple[str, ...]:
    out, seen = [], set()
    for line in text.splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        symbol = parts[-1]
        if symbol in {"U", "w", "v"} or symbol.startswith(_GENMC_RUNTIME_PREFIXES):
            continue
        if symbol not in seen:
            seen.add(symbol)
            out.append(symbol)
    return tuple(out)


def _status_from_genmc(status: GenMCStatus) -> CheckStatus:
    if status == GenMCStatus.SAFE:
        return CheckStatus.SAFE
    if status == GenMCStatus.VIOLATION:
        return CheckStatus.VIOLATION
    return CheckStatus.INCONCLUSIVE


def _inconclusive(
    *,
    source_files: list[str],
    summary: str,
    compile_commands=(),
    compile_cwds=(),
    link_command=(),
    nm_command=(),
    linked_bitcode=None,
    unresolved_symbols=(),
    genmc=None,
):
    vr = make_result(
        evidence_kind=EvidenceKind.REAL_SOURCE_BITCODE,
        check_status=CheckStatus.INCONCLUSIVE,
        backend="genmc-real-bitcode",
        summary=summary,
        source_files=source_files,
        unresolved_symbols=unresolved_symbols,
        executions=None if genmc is None else genmc.executions,
    )
    return RealSourceRun(vr, genmc, tuple(compile_commands), tuple(compile_cwds),
                         tuple(link_command), tuple(nm_command), linked_bitcode)


def run_real_source(
    *,
    source_files: Iterable[str],
    harness: str,
    compiler_args: Iterable[str] = (),
    project_dir: str | None = None,
    compile_db_path: str | None = None,
    harness_template_source: str | None = None,
    memory_model: str = "rc11",
    timeout_sec: int = 300,
    out_dir: str | None = None,
    clang: str | None = None,
    clangxx: str | None = None,
    llvm_link: str | None = None,
    llvm_nm: str | None = None,
    genmc_binary: str | None = None,
    genmc_extra_args: Iterable[str] = (),
) -> RealSourceRun:
    sources = [os.path.abspath(x) for x in source_files]
    harness_path = os.path.abspath(harness)
    if not sources:
        raise ValueError("source_files must contain at least one real source file")

    missing = [p for p in [*sources, harness_path] if not os.path.isfile(p)]
    if missing:
        return _inconclusive(
            source_files=sources,
            summary="Input source/harness does not exist: " + ", ".join(missing),
        )

    link_bin = _resolve_tool(llvm_link, "llvm-link")
    nm_bin = _resolve_tool(llvm_nm, "llvm-nm")
    if not link_bin or not nm_bin:
        missing_tools = [
            name for name, value in (("llvm-link", link_bin), ("llvm-nm", nm_bin))
            if not value
        ]
        return _inconclusive(
            source_files=sources,
            summary="Required LLVM tool(s) not found: " + ", ".join(missing_tools),
        )

    adapter = None
    if project_dir is not None:
        try:
            adapter = BuildAdapter(
                project_dir,
                compile_db_path=compile_db_path,
                clang=clang,
                clangxx=clangxx,
            )
        except BuildAdapterError as exc:
            return _inconclusive(
                source_files=sources,
                summary=f"BuildAdapter setup failed: {exc}",
            )
    else:
        clang_bin = _resolve_tool(clang, "clang")
        if not clang_bin:
            return _inconclusive(
                source_files=sources,
                summary="clang was not found",
            )

    owns = out_dir is None
    work = tempfile.mkdtemp(prefix="fmagent_real_bc_") if owns else os.path.abspath(out_dir)
    os.makedirs(work, exist_ok=True)

    compile_commands, compile_cwds, bc_files = [], [], []

    try:
        for index, source in enumerate([*sources, harness_path]):
            out_bc = os.path.join(work, f"{index:03d}_{Path(source).stem}.bc")
            if adapter is not None:
                template = None
                if source == harness_path:
                    template = os.path.abspath(harness_template_source or sources[0])
                try:
                    cr = adapter.compile_to_bitcode(
                        source, out_bc, template_source=template
                    )
                except BuildAdapterError as exc:
                    return _inconclusive(
                        source_files=sources,
                        summary=f"BuildAdapter failed for {source}: {exc}",
                        compile_commands=compile_commands,
                        compile_cwds=compile_cwds,
                    )
                compile_commands.append(cr.command)
                compile_cwds.append(cr.cwd)
                if cr.returncode != 0 or not os.path.isfile(out_bc):
                    detail = (cr.stderr or cr.stdout).strip()
                    return _inconclusive(
                        source_files=sources,
                        summary=f"bitcode compile failed for {source}"
                        + (f": {detail[-1200:]}" if detail else ""),
                        compile_commands=compile_commands,
                        compile_cwds=compile_cwds,
                    )
            else:
                command = [
                    clang_bin, "-emit-llvm", "-c", source, "-o", out_bc,
                    *list(compiler_args)
                ]
                try:
                    cr = _run_command(command)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    return _inconclusive(
                        source_files=sources,
                        summary=f"clang execution failed for {source}: {exc}",
                        compile_commands=compile_commands,
                        compile_cwds=compile_cwds,
                    )
                compile_commands.append(cr.command)
                compile_cwds.append(os.getcwd())
                if cr.returncode != 0 or not os.path.isfile(out_bc):
                    detail = (cr.stderr or cr.stdout).strip()
                    return _inconclusive(
                        source_files=sources,
                        summary=f"clang failed for {source}"
                        + (f": {detail[-1200:]}" if detail else ""),
                        compile_commands=compile_commands,
                        compile_cwds=compile_cwds,
                    )
            bc_files.append(out_bc)

        link_cmd = [link_bin, *bc_files, "-o", os.path.join(work, "whole_program.bc")]
        linked = link_cmd[-1]
        try:
            lr = _run_command(link_cmd)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return _inconclusive(
                source_files=sources, summary=f"llvm-link execution failed: {exc}",
                compile_commands=compile_commands, compile_cwds=compile_cwds,
            )
        if lr.returncode != 0 or not os.path.isfile(linked):
            return _inconclusive(
                source_files=sources,
                summary="llvm-link failed: " + (lr.stderr or lr.stdout)[-1200:],
                compile_commands=compile_commands, compile_cwds=compile_cwds,
                link_command=lr.command,
            )

        nm_cmd = [nm_bin, "--undefined-only", linked]
        nr = _run_command(nm_cmd)
        if nr.returncode != 0:
            return _inconclusive(
                source_files=sources,
                summary="llvm-nm failed: " + (nr.stderr or nr.stdout)[-1200:],
                compile_commands=compile_commands, compile_cwds=compile_cwds,
                link_command=lr.command, nm_command=nr.command,
                linked_bitcode=linked if not owns else None,
            )
        unresolved = _parse_undefined_symbols(nr.stdout)
        if unresolved:
            return _inconclusive(
                source_files=sources,
                summary="Linked bitcode is not closed; unresolved project symbols remain.",
                compile_commands=compile_commands, compile_cwds=compile_cwds,
                link_command=lr.command, nm_command=nr.command,
                linked_bitcode=linked if not owns else None,
                unresolved_symbols=unresolved,
            )

        gm = run_genmc_bitcode(
            linked, binary=genmc_binary, memory_model=memory_model,
            timeout_sec=timeout_sec, extra_args=genmc_extra_args,
        )
        vr = make_result(
            evidence_kind=EvidenceKind.REAL_SOURCE_BITCODE,
            check_status=_status_from_genmc(gm.status),
            backend="genmc-real-bitcode",
            summary=gm.summary,
            source_files=sources,
            unresolved_symbols=(),
            executions=gm.executions,
        )
        return RealSourceRun(vr, gm, tuple(compile_commands), tuple(compile_cwds),
                             lr.command, nr.command, linked if not owns else None)
    finally:
        if owns:
            shutil.rmtree(work, ignore_errors=True)


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--source", action="append", required=True)
    p.add_argument("--harness", required=True)
    p.add_argument("--project", default=None)
    p.add_argument("--compile-db", default=None)
    p.add_argument("--cc-arg", action="append", default=[])
    p.add_argument("--out-dir", default=None)
    p.add_argument("--genmc-bin", default=None)
    p.add_argument("--memory-model", default="rc11")
    p.add_argument("--timeout", type=int, default=300)
    args = p.parse_args(argv)
    result = run_real_source(
        source_files=args.source,
        harness=args.harness,
        compiler_args=args.cc_arg,
        project_dir=args.project,
        compile_db_path=args.compile_db,
        out_dir=args.out_dir,
        genmc_binary=args.genmc_bin,
        memory_model=args.memory_model,
        timeout_sec=args.timeout,
    )
    print(json.dumps(result.to_dict(), indent=2))
    return 0 if result.verification.has_source_level_conclusion else 2


if __name__ == "__main__":
    raise SystemExit(main())
