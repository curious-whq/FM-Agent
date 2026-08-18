"""Test the bitcode-linking GenMC path on REAL jemalloc code.

Compiles verbatim jemalloc arena_nthreads_* (src/arena.c) plus a harness
using GenMC's direct __VERIFIER_* thread API, links them, and model-checks
the result. This is the no-runtime-extension alternative for verifying real
concurrent code (GenMC's runtime lacks condvar timedwait / pthread_key).

Run:  uv run python test/concurrency/run_real_bc_test.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from tools.genmc.run_real_bc import run_bitcode_genmc  # noqa: E402

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CASE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "jemalloc_cases", "real_migration_bc")

failures = []


def check(cond, label):
    if cond:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}")


def main():
    result = run_bitcode_genmc(
        srcs=[os.path.join(CASE, "real_nthreads.c")],
        harness=os.path.join(CASE, "harness.c"),
        include_dirs=[os.path.join(REPO, "third", "jemalloc", "include")],
        cflags=["-DJEMALLOC_NO_PRIVATE_NAMESPACE"],
    )
    check(result["status"] == "success",
          f"real jemalloc bitcode verified (status={result['status']}, "
          f"{result['executions']})")
    if result["status"] != "success":
        print("stdout tail:", result["stdout"][-800:])

    # Real arena_migrate (src/arenas_management.c) driven end-to-end.
    migrate_case = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "jemalloc_cases", "real_migrate_bc")
    migrate_srcs = [
        os.path.join(REPO, "third", "jemalloc", "src", "arenas_management.c"),
        os.path.join(migrate_case, "real_nthreads.c"),
    ]
    migrate_result = run_bitcode_genmc(
        srcs=migrate_srcs,
        harness=os.path.join(migrate_case, "harness.c"),
        include_dirs=[os.path.join(REPO, "third", "jemalloc", "include")],
        cflags=["-DJEMALLOC_NO_PRIVATE_NAMESPACE"],
    )
    check(migrate_result["status"] == "success",
          f"real arena_migrate verified ({migrate_result['status']}, "
          f"{migrate_result['executions']})")
    if migrate_result["status"] != "success":
        print("stdout tail:", migrate_result["stdout"][-800:])

    # Asymmetric 2-thread scenario: migrator + observer (real decay decision).
    asym_case = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "jemalloc_cases", "real_migrate_asym")
    asym_result = run_bitcode_genmc(
        srcs=migrate_srcs,
        harness=os.path.join(asym_case, "harness.c"),
        include_dirs=[os.path.join(REPO, "third", "jemalloc", "include")],
        cflags=["-DJEMALLOC_NO_PRIVATE_NAMESPACE"],
    )
    check(asym_result["status"] == "success",
          f"asymmetric migrate+decay verified ({asym_result['status']}, "
          f"{asym_result['executions']})")
    if asym_result["status"] != "success":
        print("stdout tail:", asym_result["stdout"][-800:])

    # Mutation 1 on the REAL source: drop arena_nthreads_inc — must be caught.
    mut_dir = tempfile.mkdtemp(prefix="fm_mut_")
    real_src = os.path.join(REPO, "third", "jemalloc", "src",
                            "arenas_management.c")
    mutated = open(real_src).read().replace(
        "\tarena_nthreads_inc(newarena, false);",
        "/* MUTANT: new arena registration dropped */")
    mut_path = os.path.join(mut_dir, "arenas_management_mut.c")
    with open(mut_path, "w") as f:
        f.write(mutated)
    mut_result = run_bitcode_genmc(
        srcs=[mut_path, os.path.join(migrate_case, "real_nthreads.c")],
        harness=os.path.join(migrate_case, "harness.c"),
        include_dirs=[os.path.join(REPO, "third", "jemalloc", "include")],
        cflags=["-DJEMALLOC_NO_PRIVATE_NAMESPACE"],
    )
    check(mut_result["status"] == "failure",
          f"real-source mutant (dropped nthreads_inc) killed "
          f"(status={mut_result['status']})")

    # Mutation on the asym scenario: drop dec — final counts must catch it.
    mut_dec = open(real_src).read().replace(
        "\tarena_nthreads_dec(oldarena, false);",
        "/* MUTANT: old arena membership never released */")
    mut_dec_path = os.path.join(mut_dir, "arenas_management_mut_dec.c")
    with open(mut_dec_path, "w") as f:
        f.write(mut_dec)
    mut_dec_result = run_bitcode_genmc(
        srcs=[mut_dec_path, os.path.join(migrate_case, "real_nthreads.c")],
        harness=os.path.join(asym_case, "harness.c"),
        include_dirs=[os.path.join(REPO, "third", "jemalloc", "include")],
        cflags=["-DJEMALLOC_NO_PRIVATE_NAMESPACE"],
    )
    check(mut_dec_result["status"] == "failure",
          f"real-source mutant (dropped nthreads_dec) killed "
          f"(status={mut_dec_result['status']})")

    # A poisoned variant (non-atomic plain counter) must be caught.
    poisoned = os.path.join(CASE, "real_nthreads_poisoned.c")
    if not os.path.exists(poisoned):
        src = open(os.path.join(CASE, "real_nthreads.c")).read()
        src = src.replace("atomic_fetch_add_u(&arena->nthreads[internal], 1, ATOMIC_RELAXED);",
                          "arena->nthreads[internal].repr += 1;")
        with open(poisoned, "w") as f:
            f.write(src)
    result2 = run_bitcode_genmc(
        srcs=[poisoned],
        harness=os.path.join(CASE, "harness.c"),
        include_dirs=[os.path.join(REPO, "third", "jemalloc", "include")],
        cflags=["-DJEMALLOC_NO_PRIVATE_NAMESPACE"],
    )
    check(result2["status"] == "failure",
          f"poisoned (non-atomic) variant caught (status={result2['status']})")

    if failures:
        print(f"\n{len(failures)} assertion(s) failed")
        return 1
    print("\nAll real-bitcode GenMC assertions passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
