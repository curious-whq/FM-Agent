import json
from pathlib import Path
import shutil
import tempfile
import unittest

from src.concurrency.build_adapter import (
    AmbiguousCompileCommand,
    BuildAdapter,
    CompileCommandNotFound,
)


class BuildAdapterTests(unittest.TestCase):
    def _project(self):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        (root / "src").mkdir()
        (root / "include dir").mkdir()
        source = root / "src" / "unit.c"
        source.write_text("int f(void) { return VALUE; }\n")
        return tmp, root, source

    def test_arguments_entry_is_replayed(self):
        tmp, root, source = self._project()
        self.addCleanup(tmp.cleanup)
        db = [{
            "directory": str(root),
            "file": "src/unit.c",
            "arguments": [
                "gcc", "-Iinclude dir", "-DVALUE=7", "-std=gnu11",
                "-MMD", "-MF", "unit.d", "-c", "src/unit.c",
                "-o", "unit.o",
            ],
        }]
        (root / "compile_commands.json").write_text(json.dumps(db))
        adapter = BuildAdapter(str(root), clang="clang")
        cmd, cwd, entry = adapter.bitcode_command(
            str(source), str(root / "unit.bc")
        )
        self.assertEqual(cwd, str(root))
        self.assertIn("-Iinclude dir", cmd)
        self.assertIn("-DVALUE=7", cmd)
        self.assertIn("-std=gnu11", cmd)
        self.assertIn("-emit-llvm", cmd)
        self.assertNotIn("-MMD", cmd)
        self.assertNotIn("-MF", cmd)
        self.assertNotIn("unit.d", cmd)
        self.assertNotIn("unit.o", cmd)
        self.assertEqual(cmd[-2], "-o")
        self.assertTrue(cmd[-1].endswith("unit.bc"))

    def test_command_string_uses_shlex_not_plain_split(self):
        tmp, root, source = self._project()
        self.addCleanup(tmp.cleanup)
        db = [{
            "directory": str(root),
            "file": "src/unit.c",
            "command": 'gcc -I"include dir" -DNAME="hello world" -c src/unit.c -o unit.o',
        }]
        (root / "compile_commands.json").write_text(json.dumps(db))
        adapter = BuildAdapter(str(root), clang="clang")
        entry = adapter.command_for(str(source))
        self.assertIn("-Iinclude dir", entry.arguments)
        self.assertIn("-DNAME=hello world", entry.arguments)

    def test_missing_source_entry_is_error(self):
        tmp, root, source = self._project()
        self.addCleanup(tmp.cleanup)
        (root / "compile_commands.json").write_text("[]")
        adapter = BuildAdapter(str(root), clang="clang")
        with self.assertRaises(CompileCommandNotFound):
            adapter.command_for(str(source))

    def test_distinct_duplicate_entries_are_ambiguous(self):
        tmp, root, source = self._project()
        self.addCleanup(tmp.cleanup)
        db = [
            {
                "directory": str(root),
                "file": "src/unit.c",
                "arguments": ["gcc", "-DVALUE=1", "-c", "src/unit.c", "-o", "a.o"],
            },
            {
                "directory": str(root),
                "file": "src/unit.c",
                "arguments": ["gcc", "-DVALUE=2", "-c", "src/unit.c", "-o", "b.o"],
            },
        ]
        (root / "compile_commands.json").write_text(json.dumps(db))
        adapter = BuildAdapter(str(root), clang="clang")
        with self.assertRaises(AmbiguousCompileCommand):
            adapter.command_for(str(source))

    @unittest.skipUnless(shutil.which("clang"), "requires clang")
    def test_real_bitcode_compile_uses_database_flags(self):
        tmp, root, source = self._project()
        self.addCleanup(tmp.cleanup)
        header = root / "include dir" / "config.h"
        header.write_text("#define EXTRA 5\n")
        source.write_text(
            '#include "config.h"\n'
            '#ifndef VALUE\n#error VALUE missing\n#endif\n'
            'int f(void) { return VALUE + EXTRA; }\n'
        )
        db = [{
            "directory": str(root),
            "file": "src/unit.c",
            "arguments": [
                "gcc", "-Iinclude dir", "-DVALUE=7", "-std=gnu11",
                "-c", "src/unit.c", "-o", "unit.o",
            ],
        }]
        (root / "compile_commands.json").write_text(json.dumps(db))
        adapter = BuildAdapter(str(root))
        out = root / "unit.bc"
        result = adapter.compile_to_bitcode(str(source), str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(out.is_file())


if __name__ == "__main__":
    unittest.main()
