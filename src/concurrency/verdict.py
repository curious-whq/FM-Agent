"""Trust policy for concurrency verification verdicts."""

from __future__ import annotations
from enum import Enum


class Verdict(str, Enum):
    BOUNDED_SAFE = "BOUNDED_SAFE"
    SOURCE_VIOLATION = "SOURCE_VIOLATION"
    INCONCLUSIVE = "INCONCLUSIVE"
    MODEL_ONLY = "MODEL_ONLY"


class EvidenceKind(str, Enum):
    REAL_SOURCE_BITCODE = "REAL_SOURCE_BITCODE"
    MODEL_ONLY = "MODEL_ONLY"


class CheckStatus(str, Enum):
    SAFE = "SAFE"
    VIOLATION = "VIOLATION"
    INCONCLUSIVE = "INCONCLUSIVE"


def classify_verdict(evidence: EvidenceKind, status: CheckStatus) -> Verdict:
    if status == CheckStatus.INCONCLUSIVE:
        return Verdict.INCONCLUSIVE
    if evidence == EvidenceKind.MODEL_ONLY:
        return Verdict.MODEL_ONLY
    if evidence == EvidenceKind.REAL_SOURCE_BITCODE:
        if status == CheckStatus.SAFE:
            return Verdict.BOUNDED_SAFE
        if status == CheckStatus.VIOLATION:
            return Verdict.SOURCE_VIOLATION
    raise ValueError(
        f"unsupported verdict classification: evidence={evidence!r}, status={status!r}"
    )
