"""Replay compile_commands.json entries as LLVM bitcode compilation commands.

Stage 2 rule: use the real compilation database, make the smallest possible
transformation, and fail explicitly when the build configuration is missing or
ambiguous.  No project-specific flag guessing is performed.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
from typing import Iterable


class BuildAdapterError(RuntimeError):
    pass


class CompileDatabaseNotFound(BuildAdapterError):
    pass


class CompileCommandNotFound(BuildAdapterError):
    pass


class AmbiguousCompileCommand(BuildAdapterError):
    pass


class UnsupportedCompileCommand(BuildAdapterError):
    pass


@dataclass(frozen=True, slots=True)
class CompileCommand:
    directory: str
    file: str
    arguments: tuple[str, ...]
    database_path: str

    def to_dict(self) -> dict:
        return {
            "directory": self.directory,
            "file": self.file,
            "arguments": list(self.arguments),
            "database_path": self.database_path,
        }


@dataclass(frozen=True, slots=True)
class BitcodeCompileResult:
    source: str
    output: str
    command: tuple[str, ...]
    cwd: str
    returncode: int
    stdout: str
    stderr: str
    compile_entry: CompileCommand


def discover_compile_database(project_dir: str, explicit: str | None = None) -> str:
    project = os.path.abspath(project_dir)
    if explicit:
        path = os.path.abspath(explicit)
        if not os.path.isfile(path):
            raise CompileDatabaseNotFound(path)
        return path

    candidates = [
        os.path.join(project, "compile_commands.json"),
        os.path.join(project, "build", "compile_commands.json"),
    ]
    existing = [p for p in candidates if os.path.isfile(p)]
    if not existing:
        raise CompileDatabaseNotFound(
            f"no compile_commands.json found in {project} or {project}/build"
        )
    if len(existing) > 1:
        raise AmbiguousCompileCommand(
            "multiple compile databases found; pass compile_db_path explicitly: "
            + ", ".join(existing)
        )
    return existing[0]


def _entry_arguments(entry: dict) -> tuple[str, ...]:
    args = entry.get("arguments")
    if isinstance(args, list) and args and all(isinstance(x, str) for x in args):
        return tuple(args)

    command = entry.get("command")
    if isinstance(command, str) and command.strip():
        # POSIX compile databases use shell-like quoting.  shlex preserves
        # quoted include paths and macro values; plain str.split() does not.
        return tuple(shlex.split(command, posix=True))

    raise UnsupportedCompileCommand(
        "compile database entry has neither usable 'arguments' nor 'command'"
    )


def _normalize_entry_file(entry_file: str, directory: str) -> str:
    if os.path.isabs(entry_file):
        return os.path.realpath(entry_file)
    return os.path.realpath(os.path.join(directory, entry_file))


class BuildAdapter:
    def __init__(
        self,
        project_dir: str,
        *,
        compile_db_path: str | None = None,
        clang: str | None = None,
        clangxx: str | None = None,
    ) -> None:
        self.project_dir = os.path.abspath(project_dir)
        self.compile_db_path = discover_compile_database(
            self.project_dir, compile_db_path
        )
        self.clang = clang
        self.clangxx = clangxx
        self._commands = self._load()

    @property
    def commands(self) -> tuple[CompileCommand, ...]:
        """Return all compilation-database entries as a read-only tuple."""
        return self._commands

    def _load(self) -> tuple[CompileCommand, ...]:
        try:
            data = json.loads(Path(self.compile_db_path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BuildAdapterError(
                f"cannot read compile database {self.compile_db_path}: {exc}"
            ) from exc
        if not isinstance(data, list):
            raise BuildAdapterError("compile_commands.json root must be a JSON array")

        commands = []
        for index, raw in enumerate(data):
            if not isinstance(raw, dict):
                raise BuildAdapterError(f"compile database entry {index} is not an object")
            directory = raw.get("directory")
            file_value = raw.get("file")
            if not isinstance(directory, str) or not isinstance(file_value, str):
                raise BuildAdapterError(
                    f"compile database entry {index} lacks string directory/file"
                )
            directory_abs = os.path.abspath(directory)
            file_abs = _normalize_entry_file(file_value, directory_abs)
            commands.append(
                CompileCommand(
                    directory=directory_abs,
                    file=file_abs,
                    arguments=_entry_arguments(raw),
                    database_path=self.compile_db_path,
                )
            )
        return tuple(commands)

    def command_for(self, source_file: str) -> CompileCommand:
        target = os.path.realpath(os.path.abspath(source_file))
        matches = [entry for entry in self._commands if entry.file == target]
        if not matches:
            raise CompileCommandNotFound(
                f"no compile_commands.json entry for {target}"
            )
        if len(matches) == 1:
            return matches[0]

        # Multiple identical entries are harmless; distinct build variants are not.
        fingerprints = {
            (entry.directory, entry.arguments)
            for entry in matches
        }
        if len(fingerprints) == 1:
            return matches[0]

        raise AmbiguousCompileCommand(
            f"{target} has {len(matches)} distinct compile commands; "
            "selecting one silently could change program semantics"
        )

    @staticmethod
    def _is_cxx(entry: CompileCommand) -> bool:
        ext = os.path.splitext(entry.file)[1].lower()
        compiler = os.path.basename(entry.arguments[0]) if entry.arguments else ""
        return ext in {".cc", ".cpp", ".cxx", ".c++", ".cp"} or "++" in compiler

    def _resolve_llvm_compiler(self, entry: CompileCommand) -> str:
        explicit = self.clangxx if self._is_cxx(entry) else self.clang
        name = "clang++" if self._is_cxx(entry) else "clang"
        if explicit:
            resolved = explicit if os.path.isabs(explicit) else shutil.which(explicit)
            if resolved and os.path.isfile(resolved):
                return os.path.abspath(resolved)
            raise BuildAdapterError(f"requested compiler not found: {explicit}")
        resolved = shutil.which(name)
        if not resolved:
            raise BuildAdapterError(f"{name} was not found")
        return resolved

    @staticmethod
    def _compiler_index(arguments: tuple[str, ...]) -> int:
        if not arguments:
            raise UnsupportedCompileCommand("empty compile command")
        base0 = os.path.basename(arguments[0])
        if base0 in {"ccache", "sccache"}:
            if len(arguments) < 2:
                raise UnsupportedCompileCommand(f"{base0} command has no compiler")
            return 1
        if base0 == "env":
            # Supporting arbitrary env wrappers requires preserving environment
            # assignments separately. Refuse rather than guess.
            raise UnsupportedCompileCommand(
                "'env ... compiler' wrappers are not supported yet"
            )
        return 0

    @staticmethod
    def _same_source_token(token: str, entry: CompileCommand) -> bool:
        if token.startswith("-"):
            return False
        candidate = token if os.path.isabs(token) else os.path.join(entry.directory, token)
        return os.path.realpath(candidate) == entry.file

    def bitcode_command(
        self,
        source_file: str,
        output_bc: str,
        *,
        template_source: str | None = None,
    ) -> tuple[tuple[str, ...], str, CompileCommand]:
        """Return (argv, cwd, compile_entry).

        If template_source is provided, its compile entry is reused while the
        actual compiled input is source_file.  This is intended for harness.c,
        which is not normally present in compile_commands.json.
        """
        source_abs = os.path.abspath(source_file)
        template = template_source or source_abs
        entry = self.command_for(template)
        compiler_index = self._compiler_index(entry.arguments)
        llvm_compiler = self._resolve_llvm_compiler(entry)

        args = list(entry.arguments)
        prefix = args[:compiler_index]
        body = args[compiler_index + 1:]

        # ccache/sccache are intentionally dropped: we are replacing the real
        # compiler with clang/clang++ and only replaying semantic compile flags.
        if prefix and os.path.basename(prefix[0]) in {"ccache", "sccache"}:
            prefix = []

        rewritten: list[str] = []
        i = 0
        while i < len(body):
            token = body[i]

            if token in {"-c", "-S", "-E"}:
                i += 1
                continue

            if token == "-o":
                i += 2
                continue
            if token.startswith("-o") and token != "-o":
                i += 1
                continue

            # Dependency-file side effects do not affect compiled semantics.
            if token in {"-MD", "-MMD", "-MP"}:
                i += 1
                continue
            if token in {"-MF", "-MT", "-MQ"}:
                i += 2
                continue
            if token.startswith(("-MF", "-MT", "-MQ")):
                i += 1
                continue

            if self._same_source_token(token, entry):
                i += 1
                continue

            rewritten.append(token)
            i += 1

        command = (
            llvm_compiler,
            *rewritten,
            "-emit-llvm",
            "-c",
            source_abs,
            "-o",
            os.path.abspath(output_bc),
        )
        return tuple(command), entry.directory, entry

    def ast_command(
        self,
        source_file: str,
    ) -> tuple[tuple[str, ...], str, CompileCommand]:
        """Replay the real compile flags while asking clang for a JSON AST."""
        source_abs = os.path.abspath(source_file)
        entry = self.command_for(source_abs)
        llvm_compiler = self._resolve_llvm_compiler(entry)
        compiler_index = self._compiler_index(entry.arguments)
        body = list(entry.arguments[compiler_index + 1:])
        rewritten: list[str] = []
        i = 0
        while i < len(body):
            token = body[i]
            if token in {"-c", "-S", "-E"}:
                i += 1
                continue
            if token == "-o":
                i += 2
                continue
            if token.startswith("-o") and token != "-o":
                i += 1
                continue
            if token in {"-MD", "-MMD", "-MP"}:
                i += 1
                continue
            if token in {"-MF", "-MT", "-MQ"}:
                i += 2
                continue
            if token.startswith(("-MF", "-MT", "-MQ")):
                i += 1
                continue
            if self._same_source_token(token, entry):
                i += 1
                continue
            rewritten.append(token)
            i += 1
        command = (
            llvm_compiler,
            *rewritten,
            "-Xclang",
            "-ast-dump=json",
            "-fsyntax-only",
            source_abs,
        )
        return tuple(command), entry.directory, entry

    def compile_to_bitcode(
        self,
        source_file: str,
        output_bc: str,
        *,
        template_source: str | None = None,
        timeout_sec: int = 120,
    ) -> BitcodeCompileResult:
        command, cwd, entry = self.bitcode_command(
            source_file, output_bc, template_source=template_source
        )
        os.makedirs(os.path.dirname(os.path.abspath(output_bc)), exist_ok=True)
        try:
            cp = subprocess.run(
                command,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise BuildAdapterError(
                f"bitcode compilation timed out for {source_file}"
            ) from exc
        except OSError as exc:
            raise BuildAdapterError(
                f"failed to execute compiler for {source_file}: {exc}"
            ) from exc

        return BitcodeCompileResult(
            source=os.path.abspath(source_file),
            output=os.path.abspath(output_bc),
            command=tuple(command),
            cwd=cwd,
            returncode=cp.returncode,
            stdout=cp.stdout,
            stderr=cp.stderr,
            compile_entry=entry,
        )
