import unittest
from src.concurrency.runner import make_result
from src.concurrency.verdict import CheckStatus, EvidenceKind, Verdict

class TrustCoreRegressionTests(unittest.TestCase):
    def test_model_violation_is_never_source_violation(self):
        r = make_result(
            evidence_kind=EvidenceKind.MODEL_ONLY,
            check_status=CheckStatus.VIOLATION,
            backend="model",
        )
        self.assertEqual(r.verdict, Verdict.MODEL_ONLY)

    def test_unresolved_real_source_is_inconclusive(self):
        r = make_result(
            evidence_kind=EvidenceKind.REAL_SOURCE_BITCODE,
            check_status=CheckStatus.SAFE,
            backend="genmc",
            source_files=["x.c"],
            unresolved_symbols=["foo"],
        )
        self.assertEqual(r.verdict, Verdict.INCONCLUSIVE)

if __name__ == "__main__":
    unittest.main()
