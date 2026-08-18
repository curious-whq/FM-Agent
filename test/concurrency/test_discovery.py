import json
from pathlib import Path
import shutil
import tempfile
import unittest

from src.concurrency.discovery import TargetNotFound, discover_concurrency


@unittest.skipUnless(shutil.which("clang"), "requires clang")
class DiscoveryIntegrationTests(unittest.TestCase):
    def make_project(self, source_text: str):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        (root / "src").mkdir()
        source = root / "src" / "sample.c"
        source.write_text(source_text)
        db = [{
            "directory": str(root),
            "file": "src/sample.c",
            "arguments": [
                "gcc", "-std=gnu11", "-pthread",
                "-c", "src/sample.c", "-o", "sample.o",
            ],
        }]
        (root / "compile_commands.json").write_text(json.dumps(db))
        return tmp, root

    def test_spawn_interval_and_shared_global_find_peer(self):
        tmp, root = self.make_project("""
#include <pthread.h>
int shared_counter;
int unrelated;

static void *worker(void *arg) {
    (void)arg;
    shared_counter++;
    return 0;
}

static void during_worker(void) {
    shared_counter = 7;
}

static void after_join(void) {
    unrelated = 1;
}

void orchestrator(void) {
    pthread_t t;
    pthread_create(&t, 0, worker, 0);
    during_worker();
    pthread_join(t, 0);
    after_join();
}
""")
        self.addCleanup(tmp.cleanup)
        report = discover_concurrency(str(root), "during_worker")
        peers = {c.peer.name: c for c in report.candidates}
        self.assertIn("worker", peers)
        self.assertIn("active-spawn-interval", peers["worker"].mhp_bases)
        self.assertTrue(any(
            x.object == "global:shared_counter"
            for x in peers["worker"].shared_objects
        ))
        self.assertNotIn("after_join", peers)

    def test_field_name_overapprox_finds_pointer_struct_conflict(self):
        tmp, root = self.make_project("""
#include <pthread.h>
struct arena { int nthreads; int other; };

static void *worker(void *arg) {
    struct arena *a = (struct arena *)arg;
    a->nthreads++;
    return 0;
}

static void inspect(struct arena *a) {
    a->nthreads = 3;
}

void run(struct arena *a) {
    pthread_t t;
    pthread_create(&t, 0, worker, a);
    inspect(a);
    pthread_join(t, 0);
}
""")
        self.addCleanup(tmp.cleanup)
        report = discover_concurrency(str(root), "inspect")
        worker = next(c for c in report.candidates if c.peer.name == "worker")
        field = next(x for x in worker.shared_objects if x.object == "field:nthreads")
        self.assertEqual(field.basis, "field-name-overapprox")

    def test_read_read_only_is_filtered(self):
        tmp, root = self.make_project("""
#include <pthread.h>
int shared_value;

static void *reader(void *arg) {
    (void)arg;
    return (void *)(long)shared_value;
}

static int another_reader(void) {
    return shared_value;
}

void run(void) {
    pthread_t t;
    pthread_create(&t, 0, reader, 0);
    (void)another_reader();
    pthread_join(t, 0);
}
""")
        self.addCleanup(tmp.cleanup)
        report = discover_concurrency(str(root), "another_reader")
        self.assertFalse(any(c.peer.name == "reader" for c in report.candidates))

    def test_external_entry_self_parallel(self):
        tmp, root = self.make_project("""
int state;
void public_api(void) {
    state++;
}
""")
        self.addCleanup(tmp.cleanup)
        report = discover_concurrency(str(root), "public_api")
        candidate = next(c for c in report.candidates if c.peer.name == "public_api")
        self.assertIn("external-callers", candidate.mhp_bases)
        self.assertTrue(any(x.object == "global:state" for x in candidate.shared_objects))

    def test_target_not_found(self):
        tmp, root = self.make_project("int f(void) { return 0; }\n")
        self.addCleanup(tmp.cleanup)
        with self.assertRaises(TargetNotFound):
            discover_concurrency(str(root), "missing")


if __name__ == "__main__":
    unittest.main()
