import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from src.concurrency.genmc_backend import GenMCResult, GenMCStatus
from src.concurrency.real_source import run_real_source
from src.concurrency.verdict import Verdict


@unittest.skipUnless(
    shutil.which("clang") and shutil.which("llvm-link") and shutil.which("llvm-nm"),
    "requires clang, llvm-link and llvm-nm",
)
class BuildAdapterRealSourceTests(unittest.TestCase):
    @patch("src.concurrency.real_source.run_genmc_bitcode")
    def test_real_source_runner_uses_compile_database_for_source_and_harness(self, run_genmc):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "include").mkdir()
            (root / "include" / "cfg.h").write_text("#define REQUIRED_VALUE 11\n")
            source = root / "src" / "lib.c"
            source.write_text(
                '#include "cfg.h"\n'
                'int real_value(void) { return REQUIRED_VALUE; }\n'
            )
            harness = root / "harness.c"
            harness.write_text(
                '#include "cfg.h"\n'
                'extern int real_value(void);\n'
                'int main(void) { return real_value() == REQUIRED_VALUE ? 0 : 1; }\n'
            )
            db = [{
                "directory": str(root),
                "file": "src/lib.c",
                "arguments": [
                    "gcc", "-Iinclude", "-std=gnu11",
                    "-c", "src/lib.c", "-o", "lib.o",
                ],
            }]
            (root / "compile_commands.json").write_text(json.dumps(db))
            run_genmc.return_value = GenMCResult(
                status=GenMCStatus.SAFE,
                command=("genmc",),
                returncode=0,
                stdout="No errors were detected",
                stderr="",
                elapsed_sec=0.01,
                executions=1,
                summary="safe",
            )
            result = run_real_source(
                source_files=[str(source)],
                harness=str(harness),
                project_dir=str(root),
                out_dir=str(root / "out"),
            )
            self.assertEqual(result.verification.verdict, Verdict.BOUNDED_SAFE)
            self.assertEqual(len(result.compile_commands), 2)
            self.assertTrue(all("-Iinclude" in cmd for cmd in result.compile_commands))


if __name__ == "__main__":
    unittest.main()
