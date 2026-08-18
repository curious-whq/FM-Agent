"""Real-code concurrency driver: slots -> real pthread program -> run with
lightweight scheduling injection.

Step 2 of the two-tier approach:
  Tier 1 (GenMC): a concise MODEL program from the contract is model-checked
    exhaustively for protocol-level faults.
  Tier 2 (this): a REAL driver (normal gcc compile+link of the project's
    real sources — no GenMC self-contained-TU constraints) runs under the
    LD_PRELOAD scheduling-injection library across many rounds, each with a
    different schedule seed, checking the contract's assertions on real code.

Compiling real sources with gcc sidesteps every GenMC adaptation problem
(glibc type clashes, missing symbols, dependency closure) because the
linker handles resolution; the scheduler injects interleavings instead.

Usage:
    uv run python tools/scheduler/run_real_drive.py \
        --slots slots.json \
        --unit src/arena.c --unit-src test/.../real_nthreads.c \
        --include third/jemalloc/include \
        --rounds 20
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.genmc_adapt import discover_compile_args, include_dirs_from_flags  # noqa: E402


def _slots_from_file(path: str) -> dict:
    import json

    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _build_driver(slots: dict, unit_header: str | None) -> str:
    """Driver source: real pthread program from the slot payload.

    Unlike the GenMC template, this uses REAL pthread_create/join (glibc),
    asserts via the contract, and compiles against the project normally.
    The unit is compiled as a separate translation unit and linked; the
    driver only includes the project's public header (if given) so symbol
    declarations come from one place (no double-definition of inlines).
    """
    entries = ", ".join(slots["thread_entries"])
    includes = ""
    if unit_header:
        includes = f'#include "{unit_header}"\n'
    driver = f"""/* FM-Agent real-code driver (Tier 2 scheduling test). */
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

{includes}

/* ==== shared state ==== */
{slots.get("shared_state", "")}

/* ==== thread functions ==== */
{slots.get("thread_functions", "")}

int
main(void) {{
    {slots.get("init", "")}

    pthread_t fm_threads[{len(slots['thread_entries'])}];
    void *(*fm_entries[{len(slots['thread_entries'])}])(void *) = {{ {entries} }};
    for (int i = 0; i < {len(slots['thread_entries'])}; i++) {{
        if (pthread_create(&fm_threads[i], NULL, fm_entries[i], NULL) != 0) {{
            fprintf(stderr, "pthread_create failed\\n");
            return 2;
        }}
    }}
    for (int i = 0; i < {len(slots['thread_entries'])}; i++) {{
        pthread_join(fm_threads[i], NULL);
    }}

    {slots.get("assertions", "")}
    return 0;
}}
"""
    return driver


def _compile(proj_dir: str, srcs: list[str], driver_path: str, out: str,
             include_dirs: list[str], cflags: list[str], with_tsan: bool) -> bool:
    cc = os.environ.get("CC", "gcc")
    cmd = [cc, "-O1", "-g", "-pthread", "-o", out, driver_path, *srcs]
    for d in include_dirs:
        cmd += ["-I", d]
    cmd += cflags
    if with_tsan:
        cmd += ["-fsanitize=thread"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        print("compile failed:")
        print(proc.stderr[-2000:])
        return False
    return True


def run_rounds(binary: str, rounds: int, rounds_seed_base: int = 1,
               tsan: bool = False, guided_tid: int = 0) -> dict:
    """Run the binary under scheduling injection for `rounds` rounds.

    ``guided_tid`` > 0 enables guided mode: only the thread created in that
    order yields at every sync point (1st child = 1, 2nd = 2, ...), so the
    scheduler reproduces the interleaving GenMC flagged on the model (e.g.
    "thread 2 must run first" -> guided_tid=1 slows thread 1, letting
    thread 2 race ahead).
    """
    results = {"total": rounds, "ok": 0, "fail": 0, "crashes": 0,
               "races": 0, "failures": []}
    lib = os.path.join(REPO_ROOT, "tools", "scheduler", "libfmsched.so")
    if not os.path.isfile(lib):
        subprocess.run(
            ["gcc", "-shared", "-fPIC", "-O2",
             os.path.join(REPO_ROOT, "tools", "scheduler", "sched_inject.c"),
             "-o", lib, "-lpthread", "-ldl"],
            check=True, capture_output=True,
        )
    env = dict(os.environ)
    env["LD_PRELOAD"] = lib
    env["FM_SCHED_MODE"] = "guided" if guided_tid > 0 else "random"
    if guided_tid > 0:
        env["FM_SCHED_GUIDED_TID"] = str(guided_tid)
        # yield() on a same-priority thread often resumes the same thread;
        # a short nanosleep makes the guided switch deterministic.
        env.setdefault("FM_SCHED_NANO", "1000")
        env.setdefault("FM_SCHED_YIELD", "0")
    # TSan on some kernels needs ASLR disabled (unexpected memory mapping);
    # use setarch -R when available.
    runner = ["setarch", "-R", binary] if tsan and shutil.which("setarch") else [binary]
    for r in range(1, rounds + 1):
        env["FM_SCHED_SEED"] = str(rounds_seed_base + r)
        try:
            proc = subprocess.run(
                runner, capture_output=True, text=True,
                env=env, timeout=120,
            )
        except subprocess.TimeoutExpired:
            results["fail"] += 1
            results["failures"].append({"round": r, "kind": "timeout"})
            continue
        stderr = proc.stderr or ""
        race = "data race" in stderr or "ThreadSanitizer" in stderr and \
               "SUMMARY" in stderr
        if race:
            results["races"] += 1
            results["fail"] += 1
            results["failures"].append({
                "round": r, "kind": "tsan_race", "code": proc.returncode,
                "stderr": stderr[-500:],
            })
            continue
        if proc.returncode != 0:
            results["fail"] += 1
            results["failures"].append({
                "round": r,
                "kind": "exit",
                "code": proc.returncode,
                "stdout": proc.stdout[-400:],
                "stderr": stderr[-400:],
            })
            if "AddressSanitizer" in stderr or (
                    tsan and "ThreadSanitizer" in stderr):
                results["crashes"] += 1
        else:
            results["ok"] += 1
    return results


def guided_tid_from_genmc(genmc_output: str) -> int:
    """Derive a guided scheduling target from a GenMC violation trace.

    The trace shows which thread (creation order) performed the action that
    led to the safety violation. Returns 0 when no guidance can be derived
    (fall back to random scheduling).
    """
    # GenMC trace lines: "\t(2, 1): Rrlx (...)" — the first number is the
    # thread id (0 = main). The violating thread is the one in the ERROR
    # event: "Event (2, 2) in graph:" or "\t(2, 2): ERROR".
    import re

    violator = None
    for m in re.finditer(r"Event\s*\((\d+),\s*\d+\)\s*in graph", genmc_output):
        tid = int(m.group(1))
        violator = tid if violator is None else violator
    if violator is None:
        for m in re.finditer(r"^\s*\((\d+),\s*\d+\):\s*ERROR", genmc_output, re.MULTILINE):
            violator = int(m.group(1))
            break
    if violator is None:
        return 0
    if violator <= 0:
        # Main thread violated: slow the first child so children run first.
        return 1
    # The violating thread must run FIRST to reproduce the bad order: slow
    # every OTHER thread by targeting the FIRST child's pace... Guided mode
    # slows the targeted thread; to make `violator` run first we slow the
    # threads created before it (ids 1..violator-1). Choose the first child
    # as the "slowed" proxy when possible.
    if violator >= 2:
        return 1
    return violator


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--slots", required=True, help="slot payload JSON")
    ap.add_argument("--unit", default=None, help="unit path relative to proj root (driver #includes it)")
    ap.add_argument("--unit-src", action="append", default=[],
                    help="real project .c files to compile+link")
    ap.add_argument("--include", action="append", default=[], help="include dirs")
    ap.add_argument("--cflags", action="append", default=[], help="extra compile flags")
    ap.add_argument("--rounds", type=int, default=20)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--tsan", action="store_true", help="build with ThreadSanitizer")
    ap.add_argument("--guided-tid", type=int, default=0,
                    help="guided scheduling: only this thread (by creation "
                         "order, 1st child = 1) yields at sync points")
    ap.add_argument("--genmc-trace", default=None,
                    help="path to GenMC violation output; derive --guided-tid "
                         "from the trace automatically")
    ap.add_argument("--keep", action="store_true", help="keep build artifacts")
    args = ap.parse_args()

    guided_tid = args.guided_tid
    if args.genmc_trace and guided_tid == 0:
        try:
            trace = open(args.genmc_trace, encoding="utf-8", errors="ignore").read()
        except OSError:
            trace = ""
        guided_tid = guided_tid_from_genmc(trace)
        if guided_tid:
            print(f"[guided] derived from GenMC trace: slow thread {guided_tid}")

    slots = _slots_from_file(args.slots)
    driver = _build_driver(slots, args.unit)

    work = tempfile.mkdtemp(prefix="fm_drive_")
    driver_path = os.path.join(work, "driver.c")
    with open(driver_path, "w", encoding="utf-8") as f:
        f.write(driver)
    binary = os.path.join(work, "driver")

    ok = _compile(args.unit_src[0] if args.unit_src else "",
                  args.unit_src, driver_path, binary,
                  args.include, args.cflags, args.tsan)
    if not ok:
        return 1

    print(f"running {args.rounds} rounds with scheduling injection "
          f"(tsan={args.tsan}, guided_tid={guided_tid})...")
    results = run_rounds(binary, args.rounds, args.seed, tsan=args.tsan,
                         guided_tid=guided_tid)
    print(f"ok={results['ok']}  fail={results['fail']}  "
          f"races={results['races']}  crashes={results['crashes']}  "
          f"/ {results['total']}")
    for failure in results["failures"][:3]:
        print(f"  round {failure['round']}: {failure['kind']} "
              f"(code={failure.get('code', '-')})")
        if failure.get("stderr"):
            print("    stderr:", failure["stderr"][-200:].replace("\n", " | "))
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    return 0 if results["fail"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
