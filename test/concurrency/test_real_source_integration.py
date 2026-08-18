from pathlib import Path
import shutil
import tempfile
import unittest

from src.concurrency.genmc_backend import resolve_genmc_binary
from src.concurrency.real_source import run_real_source
from src.concurrency.verdict import Verdict


HERE = Path(__file__).resolve().parent
REQUIRED_LLVM = all(
    shutil.which(tool) is not None
    for tool in ("clang", "llvm-link", "llvm-nm")
)
GENMC = resolve_genmc_binary()


@unittest.skipUnless(
    REQUIRED_LLVM and GENMC,
    "requires clang, llvm-link, llvm-nm, and GenMC",
)
class RealSourceIntegrationTests(unittest.TestCase):
    def test_safe_and_buggy_real_source_cases(self):
        safe = HERE / "fixtures" / "real_source_safe"
        buggy = HERE / "fixtures" / "real_source_buggy"

        with tempfile.TemporaryDirectory() as tmp:
            safe_result = run_real_source(
                source_files=[str(safe / "counter.c")],
                harness=str(safe / "harness.c"),
                out_dir=str(Path(tmp) / "safe"),
                genmc_binary=GENMC,
            )
            self.assertEqual(
                safe_result.verification.verdict,
                Verdict.BOUNDED_SAFE,
                safe_result.to_dict(),
            )

            buggy_result = run_real_source(
                source_files=[str(buggy / "counter.c")],
                harness=str(buggy / "harness.c"),
                out_dir=str(Path(tmp) / "buggy"),
                genmc_binary=GENMC,
            )
            self.assertEqual(
                buggy_result.verification.verdict,
                Verdict.SOURCE_VIOLATION,
                buggy_result.to_dict(),
            )


if __name__ == "__main__":
    unittest.main()
