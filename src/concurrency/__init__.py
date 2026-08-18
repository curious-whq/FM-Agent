"""Trusted concurrency-verification and discovery core."""

from .build_adapter import (
    AmbiguousCompileCommand,
    BuildAdapter,
    BuildAdapterError,
    CompileCommand,
    CompileCommandNotFound,
    CompileDatabaseNotFound,
)
from .discovery import (
    AccessMode,
    AmbiguousTarget,
    ConcurrencyCandidate,
    DiscoveryError,
    DiscoveryReport,
    TargetNotFound,
    discover_concurrency,
)
from .genmc_backend import GenMCResult, GenMCStatus, resolve_genmc_binary, run_genmc_bitcode
from .real_source import RealSourceRun, run_real_source
from .runner import VerificationResult, make_result
from .verdict import CheckStatus, EvidenceKind, Verdict, classify_verdict

__all__ = [
    "AccessMode",
    "AmbiguousCompileCommand",
    "AmbiguousTarget",
    "BuildAdapter",
    "BuildAdapterError",
    "CheckStatus",
    "CompileCommand",
    "CompileCommandNotFound",
    "CompileDatabaseNotFound",
    "ConcurrencyCandidate",
    "DiscoveryError",
    "DiscoveryReport",
    "EvidenceKind",
    "GenMCResult",
    "GenMCStatus",
    "RealSourceRun",
    "TargetNotFound",
    "Verdict",
    "VerificationResult",
    "classify_verdict",
    "discover_concurrency",
    "make_result",
    "resolve_genmc_binary",
    "run_genmc_bitcode",
    "run_real_source",
]
