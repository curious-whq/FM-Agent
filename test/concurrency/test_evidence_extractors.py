"""Small target-independent regression checks for concurrency evidence tools."""

from __future__ import annotations

import unittest

from src.concurrency.atomic_events import extract_atomic_events
from src.concurrency.slice_ranker import _matches_file
from tools.genmc.check_generated_harness_mutants import apply_mutation


class FilePatternTests(unittest.TestCase):
    def test_relative_scenario_file_matches_absolute_debug_path(self) -> None:
        self.assertTrue(
            _matches_file(
                "/work/target/src/protocol.c",
                ["src/protocol.c"],
            )
        )

    def test_relative_scenario_directory_matches_absolute_debug_path(self) -> None:
        self.assertTrue(
            _matches_file(
                "/work/target/include/concurrency/atomic.h",
                ["include/concurrency"],
            )
        )

    def test_match_requires_a_path_component_boundary(self) -> None:
        self.assertFalse(
            _matches_file(
                "/work/target/other-src/protocol.c",
                ["src/protocol.c"],
            )
        )


class AtomicOrderEvidenceTests(unittest.TestCase):
    def test_local_decoder_preserves_consume_request(self) -> None:
        ir = """
define void @worker() {
entry:
  %order = call i32 @decode_order(i32 1)
  %value = load atomic i32, ptr @shared acquire, align 4
  ret void
}
declare i32 @decode_order(i32)
@shared = global i32 0
"""
        result = extract_atomic_events(
            ir,
            {
                "name": "generic_fixture",
                "atomic_order_values": {"1": "consume"},
                "atomic_order_decoder_functions": ["decode_order"],
                "atomic_roots": ["worker"],
            },
            "fixture.ll",
            0,
        )
        evidence = result["event_functions"][0][
            "local_order_decoder_evidence"
        ]
        self.assertEqual(evidence[0]["requested_order"], "consume")


class GeneratedMutationTests(unittest.TestCase):
    def test_swap_event_bodies_preserves_markers(self) -> None:
        source = """/* FM_EVENT: first */
first_body();

/* FM_EVENT: second */
second_body();

"""
        mutated = apply_mutation(
            source,
            {
                "name": "swap",
                "event": "first",
                "other_event": "second",
                "operator": "swap_event_bodies",
            },
        )
        self.assertIn("/* FM_EVENT: first */\nsecond_body();", mutated)
        self.assertIn("/* FM_EVENT: second */\nfirst_body();", mutated)


if __name__ == "__main__":
    unittest.main()
