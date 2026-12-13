"""Shared data models for diffproof analysis and reporting."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class DiffHunk:
    """Represents changed line ranges for a single file in a diff."""

    file_path: str
    start_line: int
    end_line: int
    added_lines: list[int] = field(default_factory=list)


@dataclass(slots=True)
class ChangedSymbol:
    """A function or method touched within a git diff."""

    file_path: str
    qualname: str
    start_line: int
    end_line: int
    changed_lines: list[int] = field(default_factory=list)


@dataclass(slots=True)
class SmellFinding:
    """A detected test-quality anti-pattern or mock blindspot."""

    rule_id: str
    severity: str  # "error" | "warning" | "info"
    language: str  # "python" | "javascript" | "typescript"
    file_path: str
    line: int
    test_name: str
    message: str
    suggestion: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TestMetrics:
    """Per-test-file quantitative test signal metrics."""

    __test__ = False

    file_path: str
    language: str
    test_count: int
    assertion_count: int
    mock_count: int
    real_call_count: int
    smells: list[SmellFinding] = field(default_factory=list)

    @property
    def mock_ratio(self) -> float:
        """Ratio of mock setups/assertions to total calls in the test file."""
        total = self.mock_count + self.real_call_count
        if total == 0:
            return 0.0
        return round(self.mock_count / total, 3)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["mock_ratio"] = self.mock_ratio
        return data


@dataclass(slots=True)
class MutantResult:
    """Outcome of executing mapped tests against a single AST micro-mutant."""

    mutant_id: str
    file_path: str
    line: int
    symbol: str
    operator: str
    before_snippet: str
    after_snippet: str
    status: str  # "killed" | "survived" | "timeout" | "error"
    duration_ms: int
    test_targets: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AuditReport:
    """Complete diffproof audit output."""

    repo_root: str
    commit_sha: str
    base_ref: str
    timestamp: str
    changed_files: list[str]
    changed_symbols: list[ChangedSymbol]
    test_metrics: list[TestMetrics]
    smells: list[SmellFinding]
    mutants: list[MutantResult]
    score: int
    grade: str
    breakdown: dict[str, Any]
    duration_ms: int
    baseline_ok: bool = True
    baseline_error: str | None = None
    mutation_skipped_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo_root": self.repo_root,
            "commit_sha": self.commit_sha,
            "base_ref": self.base_ref,
            "timestamp": self.timestamp,
            "changed_files": self.changed_files,
            "changed_symbols": [asdict(sym) for sym in self.changed_symbols],
            "test_metrics": [metric.to_dict() for metric in self.test_metrics],
            "smells": [smell.to_dict() for smell in self.smells],
            "mutants": [mutant.to_dict() for mutant in self.mutants],
            "score": self.score,
            "grade": self.grade,
            "breakdown": self.breakdown,
            "duration_ms": self.duration_ms,
            "baseline_ok": self.baseline_ok,
            "baseline_error": self.baseline_error,
            "mutation_skipped_reason": self.mutation_skipped_reason,
        }
