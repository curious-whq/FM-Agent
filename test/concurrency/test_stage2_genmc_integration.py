import json
from pathlib import Path
import shutil
import tempfile
import unittest

from src.concurrency.genmc_backend import resolve_genmc_binary
from src.concurrency.real_source import run_real_source
from src.concurrency.verdict import Verdict


REQUIRED = all(shutil.which(x) for x in ("clang", "llvm-link", "llvm-nm"))
GENMC = resolve_genmc_binary()


@unittest.skipUnless(REQUIRED and GENMC, "requires LLVM tools and GenMC")
class Stage2GenMCIntegrationTests(unittest.TestCase):
    def _run_case(self, broken: bool):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            source = root / "src" / "counter.c"
            if broken:
                source.write_text(
                    "#include <stdatomic.h>\n"
                    "static _Atomic int c;\n"
                    "void reset(void){atomic_store(&c,0);}\n"
                    "void inc(void){int x=atomic_load(&c);atomic_store(&c,x+1);}\n"
                    "int readc(void){return atomic_load(&c);}\n"
                )
            else:
                source.write_text(
                    "#include <stdatomic.h>\n"
                    "static _Atomic int c;\n"
                    "void reset(void){atomic_store(&c,0);}\n"
                    "void inc(void){atomic_fetch_add(&c,1);}\n"
                    "int readc(void){return atomic_load(&c);}\n"
                )
            harness = root / "harness.c"
            harness.write_text(
                "typedef void *(*fn_t)(void *);\n"
                "extern int __VERIFIER_thread_create(const void*,fn_t,void*);\n"
                "extern void *__VERIFIER_thread_join(unsigned long);\n"
                "extern void __VERIFIER_assert_fail(const char*,const char*,int);\n"
                "extern void reset(void); extern void inc(void); extern int readc(void);\n"
                "static void *w(void *x){(void)x;inc();return 0;}\n"
                "int main(void){unsigned long a,b;reset();"
                "a=__VERIFIER_thread_create(0,w,0);"
                "b=__VERIFIER_thread_create(0,w,0);"
                "__VERIFIER_thread_join(a);__VERIFIER_thread_join(b);"
                "if(readc()!=2)__VERIFIER_assert_fail(\"readc()==2\",__FILE__,__LINE__);"
                "return 0;}\n"
            )
            db = [{
                "directory": str(root),
                "file": "src/counter.c",
                "arguments": ["gcc", "-std=gnu11", "-c", "src/counter.c", "-o", "counter.o"],
            }]
            (root / "compile_commands.json").write_text(json.dumps(db))
            return run_real_source(
                source_files=[str(source)],
                harness=str(harness),
                project_dir=str(root),
                out_dir=str(root / "out"),
                genmc_binary=GENMC,
            )

    def test_compile_database_safe_and_buggy(self):
        self.assertEqual(self._run_case(False).verification.verdict, Verdict.BOUNDED_SAFE)
        self.assertEqual(self._run_case(True).verification.verdict, Verdict.SOURCE_VIOLATION)


if __name__ == "__main__":
    unittest.main()
