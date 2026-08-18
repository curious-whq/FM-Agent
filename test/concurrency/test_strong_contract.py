"""Regression test for is_strong_contract's init-only escape hatch.

The init-only branch previously searched only Shared-state entries for
concurrency evidence, so contracts whose shared state mentions "during
boot" (but whose Thread-roles describe real contention) were wrongly
skipped — a false-negative pool (functions never model-checked).

Fixed: the escape hatch now searches Shared-state AND Thread-roles.

Run:  uv run python test/concurrency/test_strong_contract.py
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.harness import is_strong_contract  # noqa: E402
from src.parser import parse_concurrency_contract  # noqa: E402

failures = []


def check(cond, label):
    if cond:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}")


def contract(shared, roles, invariants=(), sync=()):
    return {
        "Shared-state": shared,
        "Thread-roles": roles,
        "Atomicity-invariant": list(invariants),
        "Synchronization": list(sync),
    }


def main():
    # 1. Real contention with boot-ish wording in Shared-state must stay strong.
    c = contract(
        [
            "mutex->locked: atomic_b_t; read by every contending thread "
            "during the spin check and written true by the acquirer; "
            "relaxed atomic accesses.",
            "mutex->prof_data.n_waiting_thds: atomic_u32_t; incremented by "
            "each thread entering the blocking-wait region via relaxed RMW.",
            "ncpus: extern int global; written once during boot, read-only "
            "thereafter.",
        ],
        [
            "application_api: any malloc/free path that contends on a "
            "shared malloc_mutex_t and enters the slow path.",
            "background_worker: the background thread that contends on "
            "arena mutexes and enters the slow path.",
        ],
    )
    check(is_strong_contract(c),
          "contention with boot wording in shared + roles stays strong")

    # 2. Same, with the contention role named only in Thread-roles.
    c2 = contract(
        [
            "emap->rtree leaf elements (atomic le_bits / le_edata): written "
            "via release stores during registration.",
            "emap->rtree nodes under the rtree init_lock: initialized "
            "during the lookup phase when missing.",
        ],
        [
            "background_worker: decay-driven extent recycling reaches the "
            "registration path.",
            "application_api: arena allocation reaches the same path.",
        ],
    )
    check(is_strong_contract(c2),
          "release-store publish with role-only contention stays strong")

    # 3. Pure boot init (no contention anywhere) stays weak.
    c3 = contract(
        [
            "opt_process_madvise_max_batch: size_t global; read and clamped "
            "at boot by init_process_madvise; read afterwards by the "
            "background purge path.",
        ],
        [
            "application_api: runs init exactly once during boot, strictly "
            "before any other thread is created.",
        ],
    )
    check(not is_strong_contract(c3),
          "pure boot init with no contention stays weak")

    # 4. Read-only shared state stays weak.
    c4 = contract(
        [
            "config.szind2size: read only by this function; written once "
            "during boot.",
        ],
        ["application_api: reads the boot-configured table."],
    )
    check(not is_strong_contract(c4), "read-only shared state stays weak")

    # 5. Parsed jemalloc contract (mutex slow path) is strong end-to-end.
    base = os.path.join(os.path.dirname(__file__), "..", "..",
                        "third", "jemalloc", "fm_agent", "extracted_functions")
    p = os.path.join(base, "src", "mutex-c", "malloc_mutex_lock_slow.c")
    if os.path.isfile(p):
        spec = open(p, encoding="utf-8", errors="ignore").read()
        c5 = parse_concurrency_contract(spec)
        check(is_strong_contract(c5),
              "jemalloc malloc_mutex_lock_slow contract is strong")
    else:
        print("  SKIP  jemalloc fixture absent")

    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
