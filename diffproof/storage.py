"""SQLite history ledger for tracking Diff Confidence Score across commits and runs."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from diffproof.models import AuditReport

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    base_ref TEXT NOT NULL,
    score INTEGER NOT NULL,
    grade TEXT NOT NULL,
    smell_errors INTEGER NOT NULL,
    smell_warnings INTEGER NOT NULL,
    mutants_total INTEGER NOT NULL,
    mutants_killed INTEGER NOT NULL,
    mutants_survived INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL,
    report_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_created_at ON runs(created_at DESC);
"""


def resolve_db_path(repo_root: Path, override: str | None = None) -> Path:
    """Resolve the SQLite database path from override, env var, or repo default."""
    env_override = override or os.environ.get("DIFFPROOF_DB_PATH", "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve()
    return repo_root / ".diffproof" / "history.db"


class HistoryStore:
    """Manages local SQLite persistence for diffproof runs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def record_run(self, report: AuditReport) -> int:
        """Persist an AuditReport and return the inserted row ID."""
        smell_errors = sum(1 for s in report.smells if s.severity == "error")
        smell_warnings = sum(1 for s in report.smells if s.severity == "warning")
        mutants_killed = sum(1 for m in report.mutants if m.status == "killed")
        mutants_survived = sum(1 for m in report.mutants if m.status == "survived")

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO runs (
                    created_at, commit_sha, base_ref, score, grade,
                    smell_errors, smell_warnings, mutants_total,
                    mutants_killed, mutants_survived, duration_ms, report_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.timestamp,
                    report.commit_sha,
                    report.base_ref,
                    report.score,
                    report.grade,
                    smell_errors,
                    smell_warnings,
                    len(report.mutants),
                    mutants_killed,
                    mutants_survived,
                    report.duration_ms,
                    json.dumps(report.to_dict()),
                ),
            )
            return int(cursor.lastrowid or 0)

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        """Fetch recent audit runs ordered newest first."""
        safe_limit = max(1, min(limit, 500))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at, commit_sha, base_ref, score, grade,
                       smell_errors, smell_warnings, mutants_total,
                       mutants_killed, mutants_survived, duration_ms
                FROM runs
                ORDER BY id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        """Return a single stored run including full parsed report_json."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["report"] = json.loads(data.pop("report_json"))
        return data
