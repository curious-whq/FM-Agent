"""Result construction for the trusted concurrency-verification core."""

from __future__ import annotations
from dataclasses import asdict, dataclass
from typing import Iterable

from .verdict import CheckStatus, EvidenceKind, Verdict, classify_verdict


@dataclass(frozen=True, slots=True)
class VerificationResult:
    verdict: Verdict
    evidence_kind: EvidenceKind
    check_status: CheckStatus
    backend: str
    summary: str
    source_files: tuple[str, ...]
    abstractions: tuple[str, ...]
    unresolved_symbols: tuple[str, ...]
    executions: int | None = None

    @property
    def has_source_level_conclusion(self) -> bool:
        return self.verdict in {Verdict.BOUNDED_SAFE, Verdict.SOURCE_VIOLATION}

    def to_dict(self) -> dict:
        data = asdict(self)
        data["verdict"] = self.verdict.value
        data["evidence_kind"] = self.evidence_kind.value
        data["check_status"] = self.check_status.value
        data["source_files"] = list(self.source_files)
        data["abstractions"] = list(self.abstractions)
        data["unresolved_symbols"] = list(self.unresolved_symbols)
        return data


def _stable_tuple(values: Iterable[str] | None) -> tuple[str, ...]:
    if values is None:
        return ()
    out, seen = [], set()
    for value in values:
        item = str(value).strip()
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def make_result(
    *,
    evidence_kind: EvidenceKind,
    check_status: CheckStatus,
    backend: str,
    summary: str = "",
    source_files: Iterable[str] | None = None,
    abstractions: Iterable[str] | None = None,
    unresolved_symbols: Iterable[str] | None = None,
    executions: int | None = None,
) -> VerificationResult:
    backend = backend.strip()
    if not backend:
        raise ValueError("backend must be a non-empty string")
    if executions is not None and executions < 0:
        raise ValueError("executions must be non-negative")

    sources = _stable_tuple(source_files)
    abstractions = _stable_tuple(abstractions)
    unresolved = _stable_tuple(unresolved_symbols)
    effective_status = check_status
    reasons = []

    if evidence_kind == EvidenceKind.REAL_SOURCE_BITCODE:
        if check_status != CheckStatus.INCONCLUSIVE and not sources:
            effective_status = CheckStatus.INCONCLUSIVE
            reasons.append("real-source evidence has no source provenance")
        if unresolved:
            effective_status = CheckStatus.INCONCLUSIVE
            reasons.append("real-source capsule contains unresolved project symbols")

    verdict = classify_verdict(evidence_kind, effective_status)
    final_summary = summary.strip()
    if reasons:
        suffix = "; ".join(reasons)
        final_summary = f"{final_summary} [{suffix}]" if final_summary else suffix

    return VerificationResult(
        verdict=verdict,
        evidence_kind=evidence_kind,
        check_status=effective_status,
        backend=backend,
        summary=final_summary,
        source_files=sources,
        abstractions=abstractions,
        unresolved_symbols=unresolved,
        executions=executions,
    )
