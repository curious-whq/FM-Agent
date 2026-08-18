import unittest

from src.concurrency.verdict import (
    CheckStatus,
    EvidenceKind,
    Verdict,
    classify_verdict,
)


class VerdictPolicyTests(unittest.TestCase):
    def test_real_source_safe_is_bounded_safe(self):
        self.assertEqual(
            classify_verdict(
                EvidenceKind.REAL_SOURCE_BITCODE,
                CheckStatus.SAFE,
            ),
            Verdict.BOUNDED_SAFE,
        )

    def test_real_source_violation_is_source_violation(self):
        self.assertEqual(
            classify_verdict(
                EvidenceKind.REAL_SOURCE_BITCODE,
                CheckStatus.VIOLATION,
            ),
            Verdict.SOURCE_VIOLATION,
        )

    def test_model_violation_never_becomes_source_violation(self):
        verdict = classify_verdict(
            EvidenceKind.MODEL_ONLY,
            CheckStatus.VIOLATION,
        )
        self.assertEqual(verdict, Verdict.MODEL_ONLY)
        self.assertNotEqual(verdict, Verdict.SOURCE_VIOLATION)


if __name__ == "__main__":
    unittest.main()
