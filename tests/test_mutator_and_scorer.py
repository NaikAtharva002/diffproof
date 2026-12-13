"""Tests for AST micro-mutation engine and confidence score computation."""

from __future__ import annotations

from pathlib import Path

from diffproof.models import MutantResult, SmellFinding, TestMetrics
from diffproof.mutator import (
    build_mutated_source,
    collect_mutation_candidates,
    run_diff_mutations,
)
from diffproof.scorer import compute_confidence_score


def test_collect_and_build_mutations_skips_asserts_and_strings(tmp_path: Path) -> None:
    mod = tmp_path / "logic.py"
    source = (
        "def is_eligible(age, active):\n"
        "    label = 'a' + 'b'\n"
        "    assert age >= 0\n"
        "    if age >= 18 and active:\n"
        "        return True\n"
        "    return False\n"
    )
    mod.write_text(source, encoding="utf-8")

    candidates = collect_mutation_candidates(mod, "logic.py", target_lines={2, 3, 4, 5, 6})
    ops = [c.operator for c in candidates]
    # String '+' and 'assert age >= 0' must NOT be collected
    assert not any("Add->Sub" in op for op in ops)
    assert all(c.line >= 4 for c in candidates)
    assert any("CompareFlip(GtE->Gt)" in op for op in ops)
    assert any("BoolOpFlip(And->Or)" in op for op in ops)
    assert any("ReturnBoolFlip(True->False)" in op for op in ops)

    mutated = build_mutated_source(source, candidates[0])
    assert mutated is not None
    mut_src, before_snip, after_snip = mutated
    assert mut_src != source
    assert before_snip != after_snip


def test_run_diff_mutations_distinguishes_killed_vs_survived(tmp_path: Path) -> None:
    (tmp_path / "calc.py").write_text(
        "def apply_fee(amount):\n"
        "    if amount > 100:\n"
        "        return amount + 5\n"
        "    return amount\n",
        encoding="utf-8",
    )
    test_file = tmp_path / "test_calc.py"
    # Weak test: only checks > 0, so `amount > 100` -> `amount >= 100` survives,
    # and `amount + 5` -> `amount - 5` ALSO survives because 200 - 5 > 0!
    test_file.write_text(
        "from calc import apply_fee\n\n"
        "def test_weak():\n"
        "    assert apply_fee(200) > 0\n",
        encoding="utf-8",
    )

    mutants, ok, err, _ = run_diff_mutations(
        repo_root=tmp_path,
        changed_py_lines={"calc.py": {2, 3}},
        mapped_test_files=[test_file],
        max_mutants=10,
    )
    assert ok is True
    assert err is None
    assert len(mutants) >= 2
    assert any(m.status == "survived" for m in mutants)

    # Now strengthen the test to pin exact boundary and arithmetic
    test_file.write_text(
        "from calc import apply_fee\n\n"
        "def test_strong():\n"
        "    assert apply_fee(100) == 100\n"
        "    assert apply_fee(101) == 106\n",
        encoding="utf-8",
    )
    strong_mutants, ok2, err2, _ = run_diff_mutations(
        repo_root=tmp_path,
        changed_py_lines={"calc.py": {2, 3}},
        mapped_test_files=[test_file],
        max_mutants=10,
    )
    assert ok2 is True
    assert err2 is None
    assert all(m.status == "killed" for m in strong_mutants)


def test_run_diff_mutations_stops_on_baseline_failure(tmp_path: Path) -> None:
    (tmp_path / "mod.py").write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
    test_file = tmp_path / "test_mod.py"
    test_file.write_text("from mod import f\n\ndef test_fail():\n    assert f(1) == 999\n", encoding="utf-8")

    mutants, ok, err, reason = run_diff_mutations(
        repo_root=tmp_path,
        changed_py_lines={"mod.py": {2}},
        mapped_test_files=[test_file],
    )
    assert ok is False
    assert mutants == []
    assert err is not None
    assert reason == "Baseline tests failed."


def test_compute_confidence_score_grades_and_penalties() -> None:
    clean_metric = TestMetrics("tests/test_ok.py", "python", 4, 6, 0, 6)
    killed = [
        MutantResult("M001", "a.py", 10, "fn", "CompareFlip", "x > 1", "x >= 1", "killed", 50),
        MutantResult("M002", "a.py", 11, "fn", "BinOpFlip", "x + 1", "x - 1", "killed", 50),
    ]
    score, grade, bd = compute_confidence_score([clean_metric], [], killed, baseline_ok=True)
    assert score == 100
    assert grade == "A"
    assert bd["mutation_score"] == 100.0

    smell = SmellFinding("DP001", "error", "python", "tests/t.py", 1, "test_x", "msg", "fix")
    low_score, low_grade, _ = compute_confidence_score([clean_metric], [smell], killed, baseline_ok=False)
    assert low_score <= 35
    assert low_grade == "F"
