"""Manual test for weak-memory result injection on real code.

x86 TSO cannot reproduce weak-memory violations; the injection tool instead
derives the stale observation from a GenMC trace and injects it into real
code, checking whether the contract assertion breaks:

  - inject the stale value -> REAL code fails (the model violation is a
    real risk on weak-memory hardware);
  - inject the correct value -> REAL code passes (control).

Run:  uv run python test/concurrency/test_weakmem_inject.py
"""

import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.concurrency.violation_classifier import classify_violation  # noqa: E402
from tools.scheduler.weakmem_inject import (  # noqa: E402
    extract_injection_spec,
    inject_into_source,
)
from tools.scheduler.run_real_drive import _build_driver, _compile, run_rounds  # noqa: E402

failures = []


def check(cond, label):
    if cond:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}")


WEAK_TRACE = """	(1, 1): Wrlx (data, 42) model.c:9
	(1, 2): Wrel (ptr, 16851490) model.c:10
	(2, 1): Rrlx (ptr, 16851490) [(1, 2)] model.c:13
	(2, 2): Rrlx (data, 0) [(0, 4)] model.c:14
	(2, 3): ERROR model.c:15
*** Verification unsuccesful."""

RTREE_SRC = """#include <pthread.h>
#include <stdbool.h>
#include "jemalloc/internal/jemalloc_preamble.h"
#include "jemalloc/internal/atomic.h"
typedef struct { int data; } rtree_leaf_t;
typedef struct { atomic_p_t child; } rtree_node_elm_t;
static rtree_node_elm_t g_elm;
static rtree_leaf_t g_leaf;
void rtree_slice_init(void) {
    g_leaf.data = 0;
    atomic_store_p(&g_elm.child, NULL, ATOMIC_RELAXED);
}
void rtree_leaf_publish(void) {
    g_leaf.data = 42;
    atomic_store_p(&g_elm.child, &g_leaf, ATOMIC_RELEASE);
}
int rtree_child_read_data(void) {
    rtree_leaf_t *p = (rtree_leaf_t *)atomic_load_p(&g_elm.child, ATOMIC_ACQUIRE);
    if (p != NULL) {
        return p->data;
    }
    return -1;
}
"""

SLOTS = {
    "shared_state": "static int g_fail = 0;\nstatic int g_read = -1;",
    "thread_functions": (
        "static void *writer_t(void *arg) {\n"
        "    (void)arg;\n"
        "    rtree_leaf_publish();\n"
        "    return NULL;\n"
        "}\n"
        "static void *reader_t(void *arg) {\n"
        "    (void)arg;\n"
        "    g_read = rtree_child_read_data();\n"
        "    if (g_read != -1 && g_read != 42) {\n"
        "        g_fail = 1;\n"
        "    }\n"
        "    return NULL;\n"
        "}\n"
    ),
    "init": "rtree_slice_init();\ng_fail = 0;\ng_read = -1;",
    "assertions": "assert(!g_fail);\nassert(g_read == -1 || g_read == 42);",
    "thread_entries": ["writer_t", "reader_t"],
}

INCLUDES = [os.path.join("third", "jemalloc", "include")]
CFLAGS = ["-DJEMALLOC_NO_PRIVATE_NAMESPACE"]


def main():
    # 1. classifier: this is a pure weak-memory violation.
    r = classify_violation(WEAK_TRACE)
    check(r["kind"] == "weak_memory" and r["reproducible"] == "model_only",
          f"weak-memory classified ({r['kind']})")

    # 2. trace -> injection spec.
    spec = extract_injection_spec(WEAK_TRACE)
    check(spec == {"variable": "data", "stale_value": "0"},
          f"injection spec derived ({spec})")

    # 3. inject stale value -> real code must FAIL.
    work = tempfile.mkdtemp(prefix="fm_wm_test_")
    src_path = os.path.join(work, "rtree.c")
    with open(src_path, "w") as f:
        f.write(RTREE_SRC)
    # Driver uses only extern declarations (no unit include -> no redefinition).
    driver = _build_driver(SLOTS, None)
    driver = driver.replace(
        "/* ==== shared state ==== */",
        "void rtree_slice_init(void);\n"
        "void rtree_leaf_publish(void);\n"
        "int rtree_child_read_data(void);\n"
        "/* ==== shared state ==== */")
    driver_path = os.path.join(work, "driver.c")
    with open(driver_path, "w") as f:
        f.write(driver)

    inj_src = inject_into_source(RTREE_SRC, spec)
    inj_path = os.path.join(work, "rtree_inj.c")
    with open(inj_path, "w") as f:
        f.write(inj_src)

    binary = os.path.join(work, "driver")
    check(_compile(None, [src_path], driver_path, binary, INCLUDES, CFLAGS, False),
          "baseline build")
    res = run_rounds(binary, 5)
    check(res["fail"] == 0, f"baseline passes ({res['ok']}/5)")

    binary_inj = os.path.join(work, "driver_inj")
    check(_compile(None, [inj_path], driver_path, binary_inj, INCLUDES, CFLAGS, False),
          "injected build")
    res = run_rounds(binary_inj, 5)
    check(res["fail"] > 0,
          f"stale-value injection breaks real code ({res['fail']}/5 fail)")

    # 4. control: inject the CORRECT value -> must pass.
    spec_ok = {"variable": "data", "stale_value": "42"}
    inj_ok = inject_into_source(RTREE_SRC, spec_ok)
    inj_ok_path = os.path.join(work, "rtree_ok.c")
    with open(inj_ok_path, "w") as f:
        f.write(inj_ok)
    binary_ok = os.path.join(work, "driver_ok")
    check(_compile(None, [inj_ok_path], driver_path, binary_ok, INCLUDES, CFLAGS, False),
          "control build")
    res = run_rounds(binary_ok, 5)
    check(res["fail"] == 0, f"correct-value injection passes ({res['ok']}/5)")

    shutil.rmtree(work, ignore_errors=True)
    if failures:
        print(f"\n{len(failures)} assertion(s) failed")
        return 1
    print("\nAll weak-memory injection assertions passed.")
    return 0


def test_pipeline_integration():
    """Pipeline wiring: _tier2_guided_repro classifies a weak-memory
    violation and attaches an injection verification to the MISMATCH."""
    import src.verification as V
    from src.genmc import GenMCResult

    trace = WEAK_TRACE
    r = GenMCResult(enabled=True, status="failure", source="model.c",
                    stdout=trace)
    spec = ("// [SPEC]\n// Unit: src/rtree.c\n//\n// Concurrency-contract:\n"
            "//   Shared-state:\n//     - g_leaf.data: int; writer stores then publishes\n"
            "//   Thread-roles:\n//     - writer: publishes\n//     - reader: reads\n"
            "//   Atomicity-invariant:\n//     - reader sees 42\n"
            "//   Synchronization:\n//     - release/acquire\n// [SPEC]\n")
    proj = os.path.join(REPO, "third", "jemalloc")
    out = V._tier2_guided_repro("func.c", spec, proj, r)
    check(out.get("classification") == "weak_memory",
          "pipeline: weak_memory classified")
    wm = out.get("weakmem_injection") or {}
    check(wm.get("spec") == {"variable": "data", "stale_value": "0"},
          f"pipeline: injection spec derived ({wm.get('spec')})")
    check(wm.get("verdict") in ("injected", "unavailable"),
          f"pipeline: injection verdict ({wm.get('verdict')})")


if __name__ == "__main__":
    REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if main() != 0:
        raise SystemExit(1)
    test_pipeline_integration()
    if failures:
        print(f"\n{len(failures)} assertion(s) failed")
        raise SystemExit(1)
    print("\nAll weak-memory injection + pipeline assertions passed.")
    raise SystemExit(0)
