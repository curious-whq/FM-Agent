from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from src.function_mhp import run_function_mhp


REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = REPO_ROOT / "tools" / "svf-mhp" / "examples"


@unittest.skipUnless(
    os.environ.get("FM_FUNCTION_MHP") and shutil.which("clang"),
    "set FM_FUNCTION_MHP and install clang to run SVF integration tests",
)
class FunctionMHPIntegrationTest(unittest.TestCase):
    def compile(self, source: str, output: Path) -> None:
        subprocess.run(
            [
                "clang",
                "-g",
                "-O0",
                "-emit-llvm",
                "-c",
                str(EXAMPLES / source),
                "-o",
                str(output),
            ],
            check=True,
        )

    def test_application_and_open_world_library(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            application_bc = root / "application.bc"
            library_bc = root / "library.bc"
            self.compile("application.c", application_bc)
            self.compile("library.c", library_bc)

            application = run_function_mhp(
                [application_bc], root / "application.json", mode="application"
            )
            application_pairs = {
                (item["left"], item["right"]) for item in application["pairs"]
            }
            self.assertIn(
                ("left_worker", "right_worker"), application_pairs
            )
            self.assertIn(("left_leaf", "right_leaf"), application_pairs)
            self.assertNotIn(("left_worker", "left_worker"), application_pairs)

            library = run_function_mhp(
                [library_bc], root / "library.json", mode="library"
            )
            self.assertEqual(
                library["public_apis"], ["public_read", "public_write"]
            )
            library_pairs = {
                (item["left"], item["right"]) for item in library["pairs"]
            }
            self.assertIn(("public_read", "public_read"), library_pairs)
            self.assertIn(
                ("internal_helper", "public_write"), library_pairs
            )


if __name__ == "__main__":
    unittest.main()
