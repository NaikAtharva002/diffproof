"""Tests for SQLite HistoryStore and multi-format reporters."""

from __future__ import annotations

import json
from pathlib import Path

from diffproof.models import AuditReport, ChangedSymbol, MutantResult, SmellFinding, TestMetrics
from diffproof.reporters import render_html, render_json, render_sarif, render_text
from diffproof.storage import HistoryStore, resolve_db_path


def _sample_report() -> AuditReport:
    smell = SmellFinding(
        rule_id="DP002",
        severity="warning",
        language="python",
        file_path="tests/test_api.py",
        line=12,
        test_name="test_pay",
        message="Over-mocked test <unsafe>",
        suggestion="Call real helper",
    )
    mutant = MutantResult(
        mutant_id="M001",
        file_path="api.py",
        line=25,
        symbol="charge",
        operator="CompareFlip(Gt->GtE)",
        before_snippet="if amount > 0:",
        after_snippet="if amount >= 0:",
        status="survived",
        duration_ms=110,
        test_targets=["tests/test_api.py"],
    )
    return AuditReport(
        repo_root="/repo",
        commit_sha="abc1234",
        base_ref="working-tree",
        timestamp="2026-12-13T12:00:00+00:00",
        changed_files=["api.py"],
        changed_symbols=[ChangedSymbol("api.py", "charge", 20, 30, [25])],
        test_metrics=[TestMetrics("tests/test_api.py", "python", 2, 2, 3, 1, [smell])],
        smells=[smell],
        mutants=[mutant],
        score=57,
        grade="D",
        breakdown={
            "smell_score": 88.0,
            "mutation_score": 0.0,
            "total_tests": 2,
            "error_smells": 0,
            "warning_smells": 1,
            "avg_mock_ratio": 0.75,
            "mutants_evaluated": 1,
            "mutants_killed": 0,
            "mutants_survived": 1,
            "mutants_timeout": 0,
        },
        duration_ms=250,
    )


def test_history_store_roundtrip(tmp_path: Path, monkeypatch) -> None:
    custom_db = tmp_path / "custom" / "runs.db"
    monkeypatch.setenv("DIFFPROOF_DB_PATH", str(custom_db))
    assert resolve_db_path(tmp_path) == custom_db.resolve()

    store = HistoryStore(custom_db)
    report = _sample_report()
    row_id = store.record_run(report)
    assert row_id == 1

    rows = store.list_runs(limit=10)
    assert len(rows) == 1
    assert rows[0]["commit_sha"] == "abc1234"
    assert rows[0]["mutants_survived"] == 1

    fetched = store.get_run(row_id)
    assert fetched is not None
    assert fetched["report"]["score"] == 57


def test_reporters_output_valid_formats() -> None:
    report = _sample_report()

    text = render_text(report)
    assert "Score: 57/100 (Grade D)" in text
    assert "[SURVIVED] M001 api.py:25" in text

    parsed_json = json.loads(render_json(report))
    assert parsed_json["score"] == 57

    parsed_sarif = json.loads(render_sarif(report))
    assert parsed_sarif["version"] == "2.1.0"
    rule_ids = {res["ruleId"] for res in parsed_sarif["runs"][0]["results"]}
    assert rule_ids == {"DP002", "DP901"}

    html_doc = render_html(report, history=[{"id": 1, "commit_sha": "abc1234", "base_ref": "working-tree", "score": 57, "grade": "D", "mutants_killed": 0, "mutants_total": 1}])
    assert "<html" in html_doc
    assert "&lt;unsafe&gt;" in html_doc
    assert "if amount &gt;= 0:" in html_doc
