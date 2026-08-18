"""Manual test for the Stage 1 Concurrency-contract spec parsing.

Run:  uv run python test/concurrency/test_parser_contract.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.parser import (  # noqa: E402
    parse_concurrency_contract,
    parse_input_function,
    spec_has_concurrency_contract,
)
from src.reasoner import _parse_spec_conditions  # noqa: E402

failures = []


def check(cond, label):
    if cond:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}")


SPEC_WITH_CONTRACT = """// [SPEC]
// Unit: src/smoke.c
//
// read_counter() -> int
//
// Pre-condition:
//   - none
//
// Post-condition:
//   - returns the current value of g_counter
//
// Concurrency-contract:
//   Shared-state:
//     - g_counter: int; accessed by worker, wrapped_worker (write), read_counter (read)
//   Thread-roles:
//     - application_api: read_counter; reads g_counter without holding g_lock
//     - background_worker: worker, wrapped_worker; increment under g_lock
//   Atomicity-invariant:
//     - after any interleaving of worker/wrapped_worker, g_counter == 3 * completed_increments
//   Synchronization:
//     - writes to g_counter must hold g_lock
// [SPEC]
"""

SPEC_NO_CONTRACT = """// [SPEC]
// Unit: src/add.c
//
// add(int, int) -> int
//
// Pre-condition:
//   - none
//
// Post-condition:
//   - returns the sum of its arguments
// [SPEC]
"""


def main():
    print("== parse_concurrency_contract ==")
    contract = parse_concurrency_contract(SPEC_WITH_CONTRACT)
    check(contract is not None, "contract extracted from spec")
    if contract:
        for section in ("Shared-state", "Thread-roles",
                        "Atomicity-invariant", "Synchronization"):
            check(section in contract and contract[section], f"section {section} present")
        check(len(contract["Shared-state"]) == 1, "shared-state entries parsed")
        check(
            contract["Shared-state"][0].startswith("g_counter:"),
            "shared-state entry content preserved",
        )
    check(parse_concurrency_contract(SPEC_NO_CONTRACT) is None, "no contract for sequential spec")
    check(spec_has_concurrency_contract(SPEC_WITH_CONTRACT), "has-contract predicate")
    check(not spec_has_concurrency_contract(SPEC_NO_CONTRACT), "no-contract predicate")

    print("== Post-condition cutoff (reasoner) ==")
    pre, post = _parse_spec_conditions(SPEC_WITH_CONTRACT)
    check(pre == "- none", "pre-condition parsed")
    check(
        post is not None and "Concurrency-contract" not in post
        and "Shared-state" not in post,
        "post-condition stops before Concurrency-contract",
    )
    check("- returns the current value of g_counter" in post, "post-condition content intact")

    print("== parse_input_function round trip ==")
    with tempfile.NamedTemporaryFile("w", suffix=".c", delete=False) as f:
        f.write(SPEC_WITH_CONTRACT + "int read_counter(void) { return g_counter; }\n")
        path = f.name
    try:
        func, nl_spec, knowledge = parse_input_function(path)
        check("Concurrency-contract" in nl_spec, "full spec text carries the contract")
        check("int read_counter" in func, "function body extracted")
        check("Line 1:" in func, "function body line-numbered")
    finally:
        os.unlink(path)

    if failures:
        print(f"\n{len(failures)} assertion(s) failed")
        return 1
    print("\nAll Concurrency-contract parser assertions passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
