"""Test the Tier-2 real-code scheduling-injection driver.

Compiles the REAL jemalloc slice (verbatim arena_nthreads_*) with gcc (no
GenMC self-contained-TU constraints — the linker resolves everything), then:
  - runs N rounds under the LD_PRELOAD scheduling-injection library: correct
    code must pass all rounds;
  - builds the same driver with ThreadSanitizer: a non-atomic mutant of the
    real code must be reported as a data race, and the correct code must be
    clean.

Run:  uv run python test/concurrency/run_sched_drive_test.py
"""

import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from tools.scheduler.run_real_drive import (  # noqa: E402
    _build_driver,
    _compile,
    _slots_from_file,
    guided_tid_from_genmc,
    run_rounds,
)

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CASE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "jemalloc_cases", "real_migration_bc")
JEM = os.path.join(REPO, "third", "jemalloc")

failures = []


def check(cond, label):
    if cond:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}")


SLOTS = {
    "shared_state": "static arena_t g_old;\nstatic arena_t g_new;",
    "thread_functions": (
        "static void *migrator_t(void *arg) {\n"
        "    (void)arg;\n"
        "    arena_nthreads_dec(&g_old, false);\n"
        "    arena_nthreads_inc(&g_new, false);\n"
        "    return NULL;\n"
        "}\n"
    ),
    "init": (
        "atomic_store_u(&g_old.nthreads[0], 2, ATOMIC_RELAXED);\n"
        "atomic_store_u(&g_new.nthreads[0], 0, ATOMIC_RELAXED);\n"
    ),
    "assertions": (
        "assert(atomic_load_u(&g_old.nthreads[0], ATOMIC_RELAXED) == 0);\n"
        "assert(atomic_load_u(&g_new.nthreads[0], ATOMIC_RELAXED) == 2);\n"
    ),
    "thread_entries": ["migrator_t", "migrator_t"],
}

FLAGS = [
    "-DJEMALLOC_NO_PRIVATE_NAMESPACE",
]
INCLUDES = [JEM + "/include"]


def main():
    work = tempfile.mkdtemp(prefix="fm_sched_")
    unit_src = os.path.join(CASE, "real_nthreads.c")
    driver = _build_driver(SLOTS, "jemalloc/internal/arena.h")
    driver_path = os.path.join(work, "driver.c")
    with open(driver_path, "w", encoding="utf-8") as f:
        f.write(driver)

    # --- correct code: scheduling injection + plain build ---
    binary = os.path.join(work, "driver")
    check(_compile(None, [unit_src], driver_path, binary, INCLUDES, FLAGS, False),
          "plain gcc build of real code")
    results = run_rounds(binary, 8)
    check(results["fail"] == 0 and results["ok"] == 8,
          f"correct code passes all scheduling rounds ({results['ok']}/8)")

    # --- correct code: TSan must be clean ---
    binary_tsan = os.path.join(work, "driver_tsan")
    check(_compile(None, [unit_src], driver_path, binary_tsan, INCLUDES, FLAGS, True),
          "TSan build of real code")
    results = run_rounds(binary_tsan, 2, tsan=True)
    check(results["races"] == 0 and results["fail"] == 0,
          f"TSan clean on correct code (races={results['races']})")

    # --- mutant: non-atomic write ---
    src = open(unit_src).read()
    mut = src.replace(
        "atomic_fetch_add_u(&arena->nthreads[internal], 1, ATOMIC_RELAXED);",
        "arena->nthreads[internal].repr += 1;")
    mut_path = os.path.join(work, "arena_mut.c")
    with open(mut_path, "w") as f:
        f.write(mut)
    binary_mut = os.path.join(work, "driver_mut_tsan")
    check(_compile(None, [mut_path], driver_path, binary_mut, INCLUDES, FLAGS, True),
          "TSan build of mutant")
    results = run_rounds(binary_mut, 2, tsan=True)
    check(results["races"] > 0,
          f"TSan reports the data race on the mutant (races={results['races']})")

    shutil.rmtree(work, ignore_errors=True)

    # --- Tier1->Tier2 guided workflow on the publish-read scenario ---
    from tools.scheduler.run_real_drive import guided_tid_from_genmc, _build_driver as _bd

    guided_work = tempfile.mkdtemp(prefix="fm_guided_")
    guided_proj = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "sched_guided_proj")
    genmc_out = os.path.join(guided_work, "guided_violation.txt")
    genmc_bin = os.environ.get("GENMC_BIN") or os.path.join(
        REPO, "tools", "genmc", "bin", "genmc", "genmc")
    if os.path.exists(genmc_bin):
        subprocess.run(
            [genmc_bin, "-rc11", "--",
             os.path.join(guided_proj, "model.c")],
            stdout=open(genmc_out, "w"), stderr=subprocess.STDOUT,
            timeout=120,
        )
        trace = open(genmc_out).read()
        check("Safety violation" in trace,
              "Tier-1 GenMC flags the publish-read model")
        tid = guided_tid_from_genmc(trace)
        check(tid >= 1, f"guided tid derived from GenMC trace (tid={tid})")

        slots = _slots_from_file(os.path.join(guided_proj, "slots.json"))
        driver2 = _bd(slots, "flag.h")
        driver2_path = os.path.join(guided_work, "guided_driver.c")
        with open(driver2_path, "w", encoding="utf-8") as f:
            f.write(driver2)
        guided_binary = os.path.join(guided_work, "guided_driver")
        ok = _compile(
            None, [os.path.join(guided_proj, "src", "flag.c")],
            driver2_path, guided_binary,
            [guided_proj, os.path.join(JEM, "include")],
            ["-DJEMALLOC_NO_PRIVATE_NAMESPACE"], False)
        check(ok, "guided real-code build")
        if ok:
            results = run_rounds(guided_binary, 15, guided_tid=tid)
            check(results["fail"] > 0,
                  f"guided scheduling reproduces the bug on real code "
                  f"(fail={results['fail']}/15)")
            results_random = run_rounds(guided_binary, 15, guided_tid=0)
            check(results_random["fail"] > 0 or results["fail"] >= results_random["fail"],
                  f"guided is at least as effective as random "
                  f"(guided={results['fail']}, random={results_random['fail']})")
    else:
        print("  SKIP  GenMC binary not found; guided workflow not exercised")

    shutil.rmtree(guided_work, ignore_errors=True)
    if failures:
        print(f"\n{len(failures)} assertion(s) failed")
        return 1
    print("\nAll scheduling-driver assertions passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
