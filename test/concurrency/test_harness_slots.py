"""Manual test for Stage 2: contract-driven harness slots + dual-channel dispatch.

Covers, without any LLM:
  1. per-slot validation rules;
  2. template instantiation and a REAL GenMC run on a fixed mutex-protected
     counter harness (verifies success);
  3. the dual-channel dispatch in src/verification with patched GenMC results
     (MATCH / MISMATCH / fallback);
  4. Unit: path extraction.

Run:  uv run python test/concurrency/test_harness_slots.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from src.harness import (  # noqa: E402
    _extract_json,
    _instantiate_harness,
    _validate_slots,
    _validate_slot,
)
from src.verification import _unit_path_from_spec, _verify_with_channels  # noqa: E402
import src.verification as verification_mod  # noqa: E402

failures = []


def check(cond, label):
    if cond:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}")


GOOD_SLOTS = {
    "shared_state": (
        "static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;\n"
        "static int g_counter = 0;\n"
    ),
    "thread_functions": (
        "static void *t1(void *arg) {\n"
        "    (void)arg;\n"
        "    pthread_mutex_lock(&g_lock);\n"
        "    g_counter++;\n"
        "    pthread_mutex_unlock(&g_lock);\n"
        "    return NULL;\n"
        "}\n"
        "static void *t2(void *arg) {\n"
        "    (void)arg;\n"
        "    pthread_mutex_lock(&g_lock);\n"
        "    g_counter++;\n"
        "    pthread_mutex_unlock(&g_lock);\n"
        "    return NULL;\n"
        "}\n"
    ),
    "init": "/* nothing */",
    "assertions": "FM_ASSERT(g_counter == 2);",
    "thread_entries": ["t1", "t2"],
}


def main():
    print("== slot validation ==")
    errors = _validate_slots(GOOD_SLOTS)
    check(not errors, "valid slots pass validation")

    check(_validate_slot("thread_entries", ["a", "b"], "")[0], "entries: valid list")
    check(not _validate_slot("thread_entries", "notalist", "")[0], "entries: rejects non-list")
    check(not _validate_slot("thread_entries", ["bad name!"], "")[0], "entries: rejects bad names")

    bad_assert = dict(GOOD_SLOTS, assertions="g_counter = 42;")
    errs = _validate_slots(bad_assert)
    check("assertions" in errs, "assertions: rejects no-assert slot")

    vacuous = dict(GOOD_SLOTS, assertions="FM_ASSERT(1 == 1);")
    errs = _validate_slots(vacuous)
    check("assertions" in errs, "assertions: rejects vacuous assertion (no shared ref)")

    unbalanced = dict(GOOD_SLOTS, shared_state="static int x = {1;\n")
    errs = _validate_slots(unbalanced)
    check("shared_state" in errs, "shared_state: rejects unbalanced brackets")

    bad_fn = dict(GOOD_SLOTS, thread_functions="static void *t1(int arg) { return NULL; }\n")
    errs = _validate_slots(bad_fn)
    check("thread_functions" in errs, "thread_functions: rejects non-void*-arg signature")

    check(_extract_json('```json\n{"a": 1}\n```') == {"a": 1}, "json extraction: fenced")
    check(_extract_json('some prose {"a": 1} tail') == {"a": 1}, "json extraction: embedded")

    print("== template instantiation ==")
    harness = _instantiate_harness(GOOD_SLOTS, unit_path=None)
    check("FM_ASSERT(g_counter == 2);" in harness, "assertions embedded")
    check("void *(*fm_entries[2])(void *) = { t1, t2 };" in harness, "entries array embedded")
    check(harness.count("FM_ASSERT") >= 2, "FM_ASSERT macro defined before use")

    print("== real GenMC run on instantiated harness ==")
    from src.genmc import run_genmc, resolve_genmc_binary

    if resolve_genmc_binary():
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "harness.c")
            with open(path, "w") as f:
                f.write(harness)
            result = run_genmc(path, cwd=tmp)
            check(result.status == "success", f"genmc verifies mutex-protected counter (status={result.status})")
            if result.status != "success":
                print("     stderr:", (result.stderr or "")[-500:])
    else:
        print("  SKIP  genmc binary not found")

    print("== dual-channel dispatch (patched GenMC) ==")
    import src.genmc as genmc_mod
    import src.harness as harness_mod

    SPEC = (
        "// [SPEC]\n// Unit: src/smoke.c\n//\n// read_counter() -> int\n//\n"
        "// Pre-condition:\n//   - none\n//\n// Post-condition:\n//   - x\n//\n"
        "// Concurrency-contract:\n//   Shared-state:\n//     - g_counter: int\n"
        "//   Atomicity-invariant:\n//     - g_counter == 2\n// [SPEC]\n"
    )
    from src.genmc import GenMCResult

    def fake_ok(*a, **k):
        return GenMCResult(enabled=True, status="success", source="x",
                           summary="verified", stdout="no errors were detected")

    def fake_bug(*a, **k):
        return GenMCResult(enabled=True, status="failure", source="x",
                           summary="GenMC reported a reachable violation.",
                           stdout="error detected: assertion")

    def fake_skip(*a, **k):
        return GenMCResult(enabled=True, status="skipped", source="x",
                           reason="no_concurrency_contract", summary="skipped")

    original_synth = harness_mod.synthesize_and_run_harness
    original_should = genmc_mod.should_run_genmc
    original_reasoner = verification_mod.reasoner
    genmc_mod.should_run_genmc = lambda p, t=None: (False, "patched")
    verification_mod.reasoner = lambda *a, **k: "The function passes the verification."
    try:
        harness_mod.synthesize_and_run_harness = fake_ok
        out = _verify_with_channels("/x/read_counter.c", "int f(){}", SPEC, "", "C")
        check(out["verdict"] == "MATCH" and out["verification_backend"] == "genmc",
              "genmc success -> MATCH/genmc")

        harness_mod.synthesize_and_run_harness = fake_bug
        out = _verify_with_channels("/x/read_counter.c", "int f(){}", SPEC, "", "C")
        check(out["verdict"] == "MISMATCH" and out["verification_backend"] == "genmc",
              "genmc violation -> MISMATCH/genmc")
        check(bool(out["gaps"]["code_evidence"]), "genmc mismatch carries evidence")

        harness_mod.synthesize_and_run_harness = fake_skip
        out = _verify_with_channels("/x/read_counter.c", "int f(){}", SPEC, "", "C")
        check(out["verdict"] is None and out["verification_backend"] == "hoare_fallback",
              "genmc skip -> hoare fallback")

        out = _verify_with_channels("/x/f.py", "def f(): pass", "no contract", "", "Python")
        check(out["verification_backend"] == "hoare", "python -> plain hoare channel")
    finally:
        harness_mod.synthesize_and_run_harness = original_synth
        genmc_mod.should_run_genmc = original_should
        verification_mod.reasoner = original_reasoner

    print("== unit path extraction ==")
    check(_unit_path_from_spec(SPEC) == "src/smoke.c", "Unit: path parsed")
    check(_unit_path_from_spec("// no unit here") is None, "missing Unit -> None")

    if failures:
        print(f"\n{len(failures)} assertion(s) failed")
        return 1
    print("\nAll harness-slot and dispatch assertions passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
