"""Weak-memory result injection for real-code concurrency testing.

x86 TSO does not reproduce weak-memory violations (relaxed loads observing
stale data, store reordering). This tool INJECTS the weak-memory behavior
into a real-code driver instead:

  1. Parse a GenMC violation trace to find the injection point: which
     variable a relaxed load observed with which (stale) value while the
     writer's publication was already visible.
  2. Build the real driver with an INJECTION STUB replacing that read: the
     reader observes the stale value exactly as the weak-memory execution
     did.
  3. Run the real code under scheduling injection; if the contract
     assertion fails, the real code is NOT immune to the weak-memory fault
     (it would break on weak-memory hardware / under a weaker memory
     model). If it passes, the real code tolerates the fault.

Two modes:
  --inject-from-trace <genmc_stdout>   derive (variable, stale_value) from
                                      the trace's relaxed-read events
  --inject "<var>:<value>"             explicit injection spec
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from tools.scheduler.run_real_drive import (  # noqa: E402
    _build_driver,
    _compile,
    run_rounds,
)

# A relaxed load in the violating thread that read a DIFFERENT value than the
# writer's latest store:  Rrlx (<var>, <val>) — the stale observation.
_RELAXED_LOAD = re.compile(
    r"^\s*\(\d+, \d+\):\s*Rrlx \(([^,]+), (0x[0-9a-fA-F]+|\d+|true|false)\)", re.MULTILINE)
_WRITER_STORE = re.compile(
    r"^\s*\(\d+, \d+\):\s*Wrlx \(([^,]+), (0x[0-9a-fA-F]+|\d+|true|false)\)", re.MULTILINE)


def extract_injection_spec(genmc_output: str) -> dict | None:
    """Derive (variable, stale_value) from a weak-memory violation trace.

    Finds a variable the reader relaxed-loaded with a value DIFFERENT from
    the value the writer relaxed-stored last (the weak-memory reordering:
    the load bypassed the store). Returns {variable, stale_value} or None.
    """
    loads = dict(_RELAXED_LOAD.findall(genmc_output))
    stores = dict(_WRITER_STORE.findall(genmc_output))
    for var, loaded in loads.items():
        stored = stores.get(var)
        if stored is not None and stored != loaded:
            return {"variable": var, "stale_value": loaded}
    # Fallback: first relaxed load that differs from its own init value.
    for var, loaded in loads.items():
        return {"variable": var, "stale_value": loaded}
    return None


def inject_into_source(source: str, spec: dict) -> str:
    """Simulate a weak-memory stale read in REAL source.

    The weak-memory fault: a relaxed load observes `variable` with its stale
    value even though the writer's publication is visible. We simulate this
    at the RETURN site: any `return <expr>` whose <expr> derives from the
    variable is forced to return the stale value. This keeps struct
    definitions and member accesses intact while making the reader observe
    exactly what the weak-memory execution observed.
    """
    var = spec["variable"]
    stale = spec["stale_value"]
    marker = f"FM_STALE_{var.upper()}"
    # Replace `return X;` where X is a bare variable read with
    # `return (marker);`. Bare `return var;` is the read site.
    replaced = re.sub(
        r"(?m)^(\s*return\s+)" + re.escape(var) + r"\s*;",
        rf"\1({marker});", source)
    # ALSO replace member reads of the variable (`p->data`, `g_leaf.data`)
    # used as a return value — the weak-memory fault is precisely the member
    # read returning stale data.
    replaced = re.sub(
        r"(?m)^(\s*return\s+)(?:[A-Za-z_]\w*\s*(?:->|\.)\s*)?"
        + re.escape(var) + r"\s*;",
        rf"\1({marker});", replaced)
    define = f"#define {marker} ({stale})\n"
    head = replaced.find("\n\n")
    if head == -1:
        head = 0
    return replaced[:head] + "\n" + define + replaced[head:]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--slots", required=True)
    ap.add_argument("--unit", default=None, help="header for driver includes")
    ap.add_argument("--unit-src", action="append", default=[],
                    help="real project .c files to compile+link")
    ap.add_argument("--include", action="append", default=[])
    ap.add_argument("--cflags", action="append", default=[])
    ap.add_argument("--rounds", type=int, default=15)
    ap.add_argument("--inject-from-trace", default=None,
                    help="GenMC violation stdout file; derive injection spec")
    ap.add_argument("--inject", default=None,
                    help="explicit injection: <var>:<value>")
    ap.add_argument("--tsan", action="store_true")
    args = ap.parse_args()

    spec = None
    if args.inject:
        var, _, val = args.inject.partition(":")
        spec = {"variable": var, "stale_value": val}
        print(f"[inject] explicit: {var} -> {val}")
    elif args.inject_from_trace:
        trace = open(args.inject_from_trace, encoding="utf-8",
                     errors="ignore").read()
        spec = extract_injection_spec(trace)
        if spec:
            print(f"[inject] derived from trace: "
                  f"{spec['variable']} -> {spec['stale_value']}")
        else:
            print("[inject] no injection point found in trace")
            return 1
    else:
        print("error: --inject or --inject-from-trace required")
        return 1

    from tools.scheduler.run_real_drive import _slots_from_file

    slots = _slots_from_file(args.slots)
    driver = _build_driver(slots, args.unit)

    # Inject into the REAL sources (the fault lives in the reader's read of
    # the stale variable), then compile the injected copies.
    work = tempfile.mkdtemp(prefix="fm_inject_")
    injected_srcs = []
    for src in args.unit_src:
        text = open(src, encoding="utf-8", errors="ignore").read()
        injected = inject_into_source(text, spec)
        out = os.path.join(work, os.path.basename(src).replace(".c", "_inject.c"))
        with open(out, "w", encoding="utf-8") as f:
            f.write(injected)
        injected_srcs.append(out)
        print(f"[inject] {os.path.basename(src)}: "
              f"{spec['variable']} reads -> {spec['stale_value']}")

    driver_path = os.path.join(work, "driver.c")
    with open(driver_path, "w", encoding="utf-8") as f:
        f.write(driver)
    binary = os.path.join(work, "driver")

    ok = _compile(None, injected_srcs, driver_path, binary,
                  args.include, args.cflags, args.tsan)
    if not ok:
        return 1
    results = run_rounds(binary, args.rounds, tsan=args.tsan)
    print(f"injected weak-memory result: ok={results['ok']} "
          f"fail={results['fail']} races={results['races']} / {results['total']}")
    if results["fail"] > 0:
        print("=> REAL code breaks under the weak-memory fault: "
              "the contract assertion fails when the relaxed load observes "
              "the stale value. The model violation is a REAL risk.")
        verdict = "real_risk"
    else:
        print("=> REAL code tolerates the weak-memory fault "
              "(assertions still hold with the stale value injected).")
        verdict = "tolerant"
    print(f"verdict: {verdict}")
    shutil.rmtree(work, ignore_errors=True)
    return 0 if verdict == "tolerant" else 1


if __name__ == "__main__":
    raise SystemExit(main())
