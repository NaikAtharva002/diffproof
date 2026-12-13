"""Composite Diff Confidence Score calculation and grading."""

from __future__ import annotations

from typing import Any

from diffproof.models import MutantResult, SmellFinding, TestMetrics


def grade_for_score(score: int) -> str:
    """Map numeric score (0-100) to letter grade."""
    if score >= 90:
        return "A"
    if score >= 75:
        return "B"
    if score >= 60:
        return "C"
    if score >= 40:
        return "D"
    return "F"


def compute_confidence_score(
    test_metrics: list[TestMetrics],
    smells: list[SmellFinding],
    mutants: list[MutantResult],
    baseline_ok: bool = True,
) -> tuple[int, str, dict[str, Any]]:
    """Compute a 0-100 Diff Confidence Score combining smell hygiene and mutant kills."""
    total_tests = sum(m.test_count for m in test_metrics)
    total_mocks = sum(m.mock_count for m in test_metrics)
    total_real = sum(m.real_call_count for m in test_metrics)
    avg_mock_ratio = (
        round(total_mocks / (total_mocks + total_real), 3)
        if (total_mocks + total_real) > 0
        else 0.0
    )

    error_smells = sum(1 for s in smells if s.severity == "error")
    warning_smells = sum(1 for s in smells if s.severity == "warning")

    # Smell subscore starts at 100 and penalizes per defect proportionally to suite size
    scale = max(1.0, total_tests / 4.0)
    smell_penalty = (error_smells * 14.0 + warning_smells * 6.0) / scale
    if avg_mock_ratio > 0.65 and total_mocks >= 3:
        smell_penalty += min(20.0, (avg_mock_ratio - 0.65) * 60.0)
    smell_score = max(0.0, min(100.0, 100.0 - smell_penalty))

    evaluated_mutants = [m for m in mutants if m.status in {"killed", "survived"}]
    killed_mutants = [m for m in evaluated_mutants if m.status == "killed"]
    survived_mutants = [m for m in evaluated_mutants if m.status == "survived"]
    timeout_mutants = [m for m in mutants if m.status == "timeout"]

    if not baseline_ok:
        # Baseline failure drops confidence sharply regardless of static score
        composite = int(round(min(smell_score * 0.4, 35.0)))
        mutation_score: float | None = 0.0
    elif evaluated_mutants:
        mutation_score = (len(killed_mutants) / len(evaluated_mutants)) * 100.0
        composite = int(round(0.40 * smell_score + 0.60 * mutation_score))
    else:
        mutation_score = None
        composite = int(round(smell_score))

    composite = max(0, min(100, composite))
    breakdown: dict[str, Any] = {
        "smell_score": round(smell_score, 1),
        "mutation_score": round(mutation_score, 1) if mutation_score is not None else None,
        "total_tests": total_tests,
        "error_smells": error_smells,
        "warning_smells": warning_smells,
        "avg_mock_ratio": avg_mock_ratio,
        "mutants_evaluated": len(evaluated_mutants),
        "mutants_killed": len(killed_mutants),
        "mutants_survived": len(survived_mutants),
        "mutants_timeout": len(timeout_mutants),
    }
    return composite, grade_for_score(composite), breakdown
