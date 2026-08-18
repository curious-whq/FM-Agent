import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.concurrency.genmc_backend import GenMCResult, GenMCStatus
from src.concurrency.real_source import (
    CommandResult,
    _parse_undefined_symbols,
    run_real_source,
)
from src.concurrency.verdict import Verdict


class RealSourceRunnerTests(unittest.TestCase):
    def test_verifier_runtime_symbols_are_not_project_unresolved(self):
        text = """
                 U __VERIFIER_thread_create
                 U __VERIFIER_thread_join
                 U missing_project_symbol
        """
        self.assertEqual(
            _parse_undefined_symbols(text),
            ("missing_project_symbol",),
        )

    @patch("src.concurrency.real_source.run_genmc_bitcode")
    @patch("src.concurrency.real_source._resolve_tool")
    @patch("src.concurrency.real_source._run_command")
    def test_closed_safe_bitcode_becomes_bounded_safe(
        self, run_command, resolve_tool, run_genmc
    ):
        resolve_tool.side_effect = lambda explicit, default: f"/usr/bin/{default}"

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "counter.c"
            harness = Path(tmp) / "harness.c"
            src.write_text("int counter(void) { return 0; }\n")
            harness.write_text("int main(void) { return 0; }\n")
            out = Path(tmp) / "out"

            def command_side_effect(command, **kwargs):
                if "-o" in command:
                    output = Path(command[command.index("-o") + 1])
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_bytes(b"fake-bc")
                if "--undefined-only" in command:
                    stdout = " U __VERIFIER_thread_create\n"
                else:
                    stdout = ""
                return CommandResult(
                    command=tuple(command),
                    returncode=0,
                    stdout=stdout,
                    stderr="",
                )

            run_command.side_effect = command_side_effect
            run_genmc.return_value = GenMCResult(
                status=GenMCStatus.SAFE,
                command=("genmc",),
                returncode=0,
                stdout="No errors were detected\n24 complete executions explored",
                stderr="",
                elapsed_sec=0.1,
                executions=24,
                summary="safe",
            )

            result = run_real_source(
                source_files=[str(src)],
                harness=str(harness),
                out_dir=str(out),
            )

            self.assertEqual(
                result.verification.verdict,
                Verdict.BOUNDED_SAFE,
            )
            self.assertEqual(result.verification.executions, 24)
            run_genmc.assert_called_once()

    @patch("src.concurrency.real_source.run_genmc_bitcode")
    @patch("src.concurrency.real_source._resolve_tool")
    @patch("src.concurrency.real_source._run_command")
    def test_closed_violation_becomes_source_violation(
        self, run_command, resolve_tool, run_genmc
    ):
        resolve_tool.side_effect = lambda explicit, default: f"/usr/bin/{default}"

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "counter.c"
            harness = Path(tmp) / "harness.c"
            src.write_text("int counter(void) { return 0; }\n")
            harness.write_text("int main(void) { return 0; }\n")
            out = Path(tmp) / "out"

            def command_side_effect(command, **kwargs):
                if "-o" in command:
                    output = Path(command[command.index("-o") + 1])
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_bytes(b"fake-bc")
                stdout = "" if "--undefined-only" not in command else ""
                return CommandResult(
                    command=tuple(command),
                    returncode=0,
                    stdout=stdout,
                    stderr="",
                )

            run_command.side_effect = command_side_effect
            run_genmc.return_value = GenMCResult(
                status=GenMCStatus.VIOLATION,
                command=("genmc",),
                returncode=1,
                stdout="Safety violation detected",
                stderr="",
                elapsed_sec=0.1,
                executions=3,
                summary="violation",
            )

            result = run_real_source(
                source_files=[str(src)],
                harness=str(harness),
                out_dir=str(out),
            )

            self.assertEqual(
                result.verification.verdict,
                Verdict.SOURCE_VIOLATION,
            )

    @patch("src.concurrency.real_source.run_genmc_bitcode")
    @patch("src.concurrency.real_source._resolve_tool")
    @patch("src.concurrency.real_source._run_command")
    def test_unresolved_project_symbol_stops_before_genmc(
        self, run_command, resolve_tool, run_genmc
    ):
        resolve_tool.side_effect = lambda explicit, default: f"/usr/bin/{default}"

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "counter.c"
            harness = Path(tmp) / "harness.c"
            src.write_text("int counter(void) { return 0; }\n")
            harness.write_text("int main(void) { return 0; }\n")
            out = Path(tmp) / "out"

            def command_side_effect(command, **kwargs):
                if "-o" in command:
                    output = Path(command[command.index("-o") + 1])
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_bytes(b"fake-bc")
                stdout = (
                    " U missing_project_symbol\n"
                    if "--undefined-only" in command
                    else ""
                )
                return CommandResult(
                    command=tuple(command),
                    returncode=0,
                    stdout=stdout,
                    stderr="",
                )

            run_command.side_effect = command_side_effect

            result = run_real_source(
                source_files=[str(src)],
                harness=str(harness),
                out_dir=str(out),
            )

            self.assertEqual(
                result.verification.verdict,
                Verdict.INCONCLUSIVE,
            )
            self.assertEqual(
                result.verification.unresolved_symbols,
                ("missing_project_symbol",),
            )
            run_genmc.assert_not_called()

    @patch("src.concurrency.real_source._resolve_tool")
    def test_missing_llvm_tool_is_inconclusive(self, resolve_tool):
        resolve_tool.return_value = None

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "counter.c"
            harness = Path(tmp) / "harness.c"
            src.write_text("int counter(void) { return 0; }\n")
            harness.write_text("int main(void) { return 0; }\n")

            result = run_real_source(
                source_files=[str(src)],
                harness=str(harness),
            )
            self.assertEqual(
                result.verification.verdict,
                Verdict.INCONCLUSIVE,
            )


if __name__ == "__main__":
    unittest.main()
