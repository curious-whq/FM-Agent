import unittest

from src.concurrency.runner import make_result
from src.concurrency.verdict import CheckStatus, EvidenceKind, Verdict


class RunnerTrustBoundaryTests(unittest.TestCase):
    def test_real_source_violation_with_provenance_is_trusted(self):
        result = make_result(
            evidence_kind=EvidenceKind.REAL_SOURCE_BITCODE,
            check_status=CheckStatus.VIOLATION,
            backend="genmc",
            source_files=["src/arena.c"],
        )
        self.assertEqual(result.verdict, Verdict.SOURCE_VIOLATION)

    def test_unresolved_symbols_force_inconclusive(self):
        result = make_result(
            evidence_kind=EvidenceKind.REAL_SOURCE_BITCODE,
            check_status=CheckStatus.SAFE,
            backend="genmc",
            source_files=["src/arena.c"],
            unresolved_symbols=["arena_decay"],
        )
        self.assertEqual(result.verdict, Verdict.INCONCLUSIVE)

    def test_model_violation_cannot_be_promoted(self):
        result = make_result(
            evidence_kind=EvidenceKind.MODEL_ONLY,
            check_status=CheckStatus.VIOLATION,
            backend="genmc-model",
        )
        self.assertEqual(result.verdict, Verdict.MODEL_ONLY)


if __name__ == "__main__":
    unittest.main()
