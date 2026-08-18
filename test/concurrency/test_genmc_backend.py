import subprocess
import unittest
from unittest.mock import patch

from src.concurrency.genmc_backend import (
    GenMCStatus,
    classify_genmc_output,
    run_genmc_bitcode,
)


class GenMCBackendTests(unittest.TestCase):
    def test_explicit_success_is_safe(self):
        status, _ = classify_genmc_output(
            returncode=0,
            stdout="No errors were detected\n24 complete executions explored",
            stderr="",
        )
        self.assertEqual(status, GenMCStatus.SAFE)

    def test_violation_marker_wins(self):
        status, _ = classify_genmc_output(
            returncode=1,
            stdout="Safety violation detected",
            stderr="",
        )
        self.assertEqual(status, GenMCStatus.VIOLATION)

    def test_zero_exit_without_success_marker_is_unknown(self):
        status, _ = classify_genmc_output(
            returncode=0,
            stdout="GenMC finished",
            stderr="",
        )
        self.assertEqual(status, GenMCStatus.UNKNOWN)

    def test_nonzero_unknown_output_is_error(self):
        status, _ = classify_genmc_output(
            returncode=2,
            stdout="",
            stderr="bad command line",
        )
        self.assertEqual(status, GenMCStatus.ERROR)

    @patch("src.concurrency.genmc_backend.resolve_genmc_binary")
    def test_missing_genmc_is_unavailable(self, resolve):
        resolve.return_value = None
        result = run_genmc_bitcode("/tmp/not-needed.bc")
        self.assertEqual(result.status, GenMCStatus.UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
