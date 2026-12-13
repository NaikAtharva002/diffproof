"""Command-line interface and audit orchestrator for diffproof."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import sys
import time
from typing import Sequence

from diffproof import __version__
from diffproof.git_diff import (
    IGNORED_DIRS,
    collect_diff_hunks,
    detect_repo_root,
    discover_test_files,
    get_commit_sha,
    is_python_test_file,
    map_changed_sources_to_tests,
    map_lines_to_python_symbols,
)
from diffproof.js_smells import analyze_js_test_file
from diffproof.models import AuditReport, ChangedSymbol, MutantResult, SmellFinding, TestMetrics
from diffproof.mutator import run_diff_mutations
from diffproof.py_smells import analyze_python_test_file
from diffproof.reporters import render_html, render_json, render_sarif, render_text
from diffproof.scorer import compute_confidence_score
from diffproof.storage import HistoryStore, resolve_db_path


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _relpath(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return Path(os.path.relpath(path, root)).as_posix()


def _collect_all_py_sources(repo_root: Path, target_path: Path) -> dict[str, set[int] | None]:
    sources: dict[str, set[int] | None] = {}
    if target_path.is_file() and target_path.suffix == ".py" and not is_python_test_file(target_path):
        sources[_relpath(target_path, repo_root)] = None
        return sources

    scan_root = target_path if target_path.is_dir() else repo_root
    for dirpath, dirnames, filenames in os.walk(scan_root):
        dirnames[:] = [d for d in sorted(dirnames) if d not in IGNORED_DIRS and not d.endswith(".egg-info")]
        base = Path(dirpath)
        for fname in sorted(filenames):
            candidate = base / fname
            if candidate.suffix == ".py" and not is_python_test_file(candidate):
                sources[_relpath(candidate, repo_root)] = None
    return sources


def run_smells_scan(repo_root: Path, target_path: Path | None = None) -> tuple[list[TestMetrics], list[SmellFinding]]:
    """Run Python and JS/TS static test-smell analysis across discovered test files."""
    py_tests, js_tests = discover_test_files(repo_root, target_path=target_path)
    metrics: list[TestMetrics] = []
    smells: list[SmellFinding] = []

    for py_file in py_tests:
        rel = _relpath(py_file, repo_root)
        item = analyze_python_test_file(py_file, rel)
        metrics.append(item)
        smells.extend(item.smells)

    for js_file in js_tests:
        rel = _relpath(js_file, repo_root)
        item = analyze_js_test_file(js_file, rel)
        metrics.append(item)
        smells.extend(item.smells)

    return metrics, smells


def execute_check(
    target: Path,
    base_ref: str | None = None,
    staged: bool = False,
    mutate: bool = True,
    mutate_all: bool = False,
    max_mutants: int = 30,
    timeout_seconds: int = 8,
    test_cmd: str | None = None,
    save_history: bool = True,
) -> tuple[AuditReport, list[dict]]:
    """Execute the full diffproof audit pipeline and optionally persist to SQLite."""
    t0 = time.perf_counter()
    resolved_target = target.resolve()
    repo_root = detect_repo_root(resolved_target)
    commit_sha = get_commit_sha(repo_root)

    target_scope = resolved_target if resolved_target != repo_root else None
    py_tests, _ = discover_test_files(repo_root)
    test_metrics, smells = run_smells_scan(repo_root, target_path=target_scope)

    hunks, effective_ref = collect_diff_hunks(repo_root, base_ref=base_ref, staged=staged)
    lines_by_file: dict[str, set[int]] = {}
    for hunk in hunks:
        lines_by_file.setdefault(hunk.file_path, set()).update(hunk.added_lines)

    changed_files = sorted(lines_by_file.keys())
    changed_symbols: list[ChangedSymbol] = []
    for rel_file, lines in sorted(lines_by_file.items()):
        if rel_file.endswith(".py"):
            changed_symbols.extend(map_lines_to_python_symbols(repo_root / rel_file, rel_file, lines))

    mutants: list[MutantResult] = []
    baseline_ok = True
    baseline_error: str | None = None
    skip_reason: str | None = None

    if not mutate:
        skip_reason = "Mutation testing disabled (--no-mutate)."
    else:
        if mutate_all:
            effective_ref = "all-sources"
            mut_scope: dict[str, set[int] | None] = _collect_all_py_sources(repo_root, resolved_target)
            mapped_tests = py_tests
        else:
            mut_scope = {
                rel: lines
                for rel, lines in lines_by_file.items()
                if rel.endswith(".py") and not is_python_test_file(Path(rel))
            }
            mapped_tests = map_changed_sources_to_tests(repo_root, changed_files, py_tests)

        if mut_scope:
            mutants, baseline_ok, baseline_error, skip_reason = run_diff_mutations(
                repo_root=repo_root,
                changed_py_lines=mut_scope,
                mapped_test_files=mapped_tests,
                max_mutants=max_mutants,
                timeout_seconds=timeout_seconds,
                custom_test_cmd=test_cmd,
            )
        else:
            skip_reason = "No changed non-test Python files in diff scope."

    score, grade, breakdown = compute_confidence_score(
        test_metrics=test_metrics,
        smells=smells,
        mutants=mutants,
        baseline_ok=baseline_ok,
    )
    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    report = AuditReport(
        repo_root=str(repo_root),
        commit_sha=commit_sha,
        base_ref=effective_ref,
        timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        changed_files=changed_files,
        changed_symbols=changed_symbols,
        test_metrics=test_metrics,
        smells=smells,
        mutants=mutants,
        score=score,
        grade=grade,
        breakdown=breakdown,
        duration_ms=elapsed_ms,
        baseline_ok=baseline_ok,
        baseline_error=baseline_error,
        mutation_skipped_reason=skip_reason,
    )

    history_rows: list[dict] = []
    if save_history:
        store = HistoryStore(resolve_db_path(repo_root))
        store.record_run(report)
        history_rows = store.list_runs(limit=12)

    return report, history_rows


def _write_output(rendered: str, out_path: str | None) -> None:
    if out_path:
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)


def _format_and_emit(
    report: AuditReport,
    fmt: str,
    out_path: str | None,
    history: list[dict] | None = None,
) -> None:
    if fmt == "json":
        rendered = render_json(report)
    elif fmt == "sarif":
        rendered = render_sarif(report)
    elif fmt == "html":
        rendered = render_html(report, history=history)
    else:
        rendered = render_text(report)
    _write_output(rendered, out_path)


def _handle_init_hook(target: Path, min_score: int, force: bool) -> int:
    repo_root = detect_repo_root(target)
    git_dir = repo_root / ".git"
    if not git_dir.is_dir():
        sys.stderr.write(f"Error: No .git directory found under {repo_root}\n")
        return 2

    hook_path = git_dir / "hooks" / "pre-push"
    if hook_path.exists() and not force:
        sys.stderr.write(f"Error: {hook_path} already exists. Re-run with --force to overwrite.\n")
        return 2

    hook_path.parent.mkdir(parents=True, exist_ok=True)
    hook_script = (
        "#!/usr/bin/env sh\n"
        "# Installed by diffproof init-hook\n"
        f"\"{sys.executable}\" -m diffproof check --min-score {min_score}\n"
    )
    hook_path.write_text(hook_script, encoding="utf-8")
    try:
        mode = hook_path.stat().st_mode
        hook_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass
    sys.stdout.write(f"Installed pre-push hook at {hook_path} (min-score={min_score}).\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Create the diffproof CLI argument parser."""
    default_min = _env_int("DIFFPROOF_MIN_SCORE", 70)
    default_mutants = _env_int("DIFFPROOF_MAX_MUTANTS", 30)
    default_timeout = _env_int("DIFFPROOF_MUTANT_TIMEOUT", 8)

    parser = argparse.ArgumentParser(
        prog="diffproof",
        description="Diff-scoped test confidence, mock-blindspot, and micro-mutation verifier.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Run AST smell audit and diff-scoped micro-mutation check.")
    p_check.add_argument("path", nargs="?", default=".", help="Repository or subdirectory to inspect.")
    p_check.add_argument("--base", default=None, help="Git base ref to diff against (e.g. origin/main).")
    p_check.add_argument("--staged", action="store_true", help="Inspect only staged git changes.")
    p_check.add_argument("--no-mutate", action="store_true", help="Skip micro-mutation testing.")
    p_check.add_argument("--mutate-all", action="store_true", help="Mutate all non-test Python files under path.")
    p_check.add_argument("--max-mutants", type=int, default=default_mutants, help="Max mutants per run.")
    p_check.add_argument("--timeout", type=int, default=default_timeout, help="Per-mutant test timeout (seconds).")
    p_check.add_argument("--test-cmd", default=None, help="Custom test command for mutation runs.")
    p_check.add_argument("--min-score", type=int, default=default_min, help="Minimum passing confidence score.")
    p_check.add_argument("--format", choices=["text", "json", "sarif", "html"], default="text")
    p_check.add_argument("--out", default=None, help="Write report output to file instead of stdout.")
    p_check.add_argument("--no-history", action="store_true", help="Do not record run in SQLite history.")

    p_smells = sub.add_parser("smells", help="Run fast static test-smell & mock-blindspot scan.")
    p_smells.add_argument("path", nargs="?", default=".", help="Path or test file to scan.")
    p_smells.add_argument("--min-score", type=int, default=0, help="Optional minimum passing smell score.")
    p_smells.add_argument("--format", choices=["text", "json", "sarif", "html"], default="text")
    p_smells.add_argument("--out", default=None, help="Write output to file.")

    p_hist = sub.add_parser("history", help="Inspect stored SQLite Diff Confidence history.")
    p_hist.add_argument("path", nargs="?", default=".", help="Repository path.")
    p_hist.add_argument("--limit", type=int, default=20, help="Number of recent runs to display.")
    p_hist.add_argument("--format", choices=["text", "json"], default="text")

    p_hook = sub.add_parser("init-hook", help="Install a git pre-push hook running diffproof check.")
    p_hook.add_argument("path", nargs="?", default=".", help="Git repository path.")
    p_hook.add_argument("--min-score", type=int, default=default_min, help="Minimum passing score for hook.")
    p_hook.add_argument("--force", action="store_true", help="Overwrite existing pre-push hook.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    target = Path(args.path)

    if not target.exists():
        sys.stderr.write(f"Error: Path does not exist: {target}\n")
        return 2

    if args.command == "init-hook":
        return _handle_init_hook(target, min_score=args.min_score, force=args.force)

    if args.command == "history":
        repo_root = detect_repo_root(target)
        db_path = resolve_db_path(repo_root)
        if not db_path.exists():
            if args.format == "json":
                sys.stdout.write("[]\n")
            else:
                sys.stdout.write("No diffproof history recorded yet.\n")
            return 0
        rows = HistoryStore(db_path).list_runs(limit=args.limit)
        if args.format == "json":
            sys.stdout.write(json.dumps(rows, indent=2) + "\n")
        else:
            if not rows:
                sys.stdout.write("No diffproof history recorded yet.\n")
                return 0
            sys.stdout.write("ID   Commit     Scope            Score  Mutants   Timestamp\n")
            sys.stdout.write("-" * 74 + "\n")
            for r in rows:
                muts = f"{r['mutants_killed']}/{r['mutants_total']}"
                sys.stdout.write(
                    f"#{r['id']:<3} {r['commit_sha']:<10} {r['base_ref']:<16} "
                    f"{r['score']:>3}({r['grade']}) {muts:<9} {r['created_at']}\n"
                )
        return 0

    if args.command == "smells":
        t0 = time.perf_counter()
        repo_root = detect_repo_root(target)
        scope = target.resolve() if target.resolve() != repo_root else None
        metrics, smells = run_smells_scan(repo_root, target_path=scope)
        score, grade, breakdown = compute_confidence_score(metrics, smells, [])
        report = AuditReport(
            repo_root=str(repo_root),
            commit_sha=get_commit_sha(repo_root),
            base_ref="static-smells",
            timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            changed_files=[],
            changed_symbols=[],
            test_metrics=metrics,
            smells=smells,
            mutants=[],
            score=score,
            grade=grade,
            breakdown=breakdown,
            duration_ms=int((time.perf_counter() - t0) * 1000),
            mutation_skipped_reason="Static test-smell scan only.",
        )
        _format_and_emit(report, args.format, args.out)
        return 0 if report.score >= args.min_score else 1

    # args.command == "check"
    report, history = execute_check(
        target=target,
        base_ref=args.base,
        staged=args.staged,
        mutate=not args.no_mutate,
        mutate_all=args.mutate_all,
        max_mutants=max(1, args.max_mutants),
        timeout_seconds=max(1, args.timeout),
        test_cmd=args.test_cmd,
        save_history=not args.no_history,
    )
    _format_and_emit(report, args.format, args.out, history=history)
    if not report.baseline_ok or report.score < args.min_score:
        return 1
    return 0
