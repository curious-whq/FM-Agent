"""Debug helper: dump LLM-synthesized slots for a calibration case."""
import json
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from src.harness import _synthesize_slots, _instantiate_harness, _validate_slots

case = sys.argv[1] if len(sys.argv) > 1 else "arena_migration"
d = f"test/concurrency/jemalloc_cases/{case}"
spec = open(f"{d}/spec.txt").read()
unit = open(f"{d}/unit.c").read()

slots, _ = _synthesize_slots(spec, unit, "unit.c", trace_dir=None, trace_metadata=None, retries=1)
if not slots:
    print("SYNTHESIS FAILED")
    sys.exit(1)
print("=== slots ===")
for k, v in slots.items():
    print(f"--- {k} ---")
    print(v if isinstance(v, str) else v)
print("=== validation errors ===")
print(_validate_slots(slots))
harness = _instantiate_harness(slots, "unit.c")
open(f"/tmp/opencode/{case}_llm_harness.c", "w").write(harness)
print(f"harness written to /tmp/opencode/{case}_llm_harness.c")
