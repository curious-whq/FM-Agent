import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from src.concurrency.build_adapter import BuildAdapter


@unittest.skipUnless(shutil.which("clang"), "requires clang")
class BuildAdapterStage3Tests(unittest.TestCase):
    def test_ast_command_preserves_real_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            source = root / "src" / "a.c"
            source.write_text(
                "#ifndef VALUE\n#error missing\n#endif\nint f(){return VALUE;}\n"
            )
            db = [{
                "directory": str(root),
                "file": "src/a.c",
                "arguments": [
                    "gcc", "-DVALUE=9", "-std=gnu11",
                    "-c", "src/a.c", "-o", "a.o",
                ],
            }]
            (root / "compile_commands.json").write_text(json.dumps(db))
            adapter = BuildAdapter(str(root))
            command, cwd, _ = adapter.ast_command(str(source))
            self.assertIn("-DVALUE=9", command)
            self.assertIn("-Xclang", command)
            self.assertIn("-ast-dump=json", command)
            self.assertIn("-fsyntax-only", command)
            self.assertNotIn("a.o", command)
            cp = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            self.assertEqual(json.loads(cp.stdout)["kind"], "TranslationUnitDecl")


if __name__ == "__main__":
    unittest.main()
