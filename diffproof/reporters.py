"""Output formatters for terminal text, JSON, SARIF 2.1.0, and standalone HTML."""

from __future__ import annotations

import html
import json
from typing import Any

from diffproof import __version__
from diffproof.models import AuditReport

RULE_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "DP000": ("Test file syntax error", "error"),
    "DP001": ("Zero-assertion test function", "error"),
    "DP002": ("Over-mocked unit test", "warning"),
    "DP003": ("Mock-only or mock-echo assertion", "warning"),
    "DP004": ("Swallowed exception in test", "error"),
    "DP005": ("Trivial constant assertion", "warning"),
    "DP901": ("Survived micro-mutant in changed code", "warning"),
}


def render_text(report: AuditReport) -> str:
    """Render a crisp, human-readable terminal report."""
    lines: list[str] = []
    lines.append(f"diffproof v{__version__} — Diff Confidence Report")
    lines.append("=" * 60)
    lines.append(
        f"Score: {report.score}/100 (Grade {report.grade})  |  "
        f"Scope: {report.base_ref} ({report.commit_sha})  |  "
        f"Time: {report.duration_ms}ms"
    )

    bd = report.breakdown
    mut_str = (
        f"{bd['mutation_score']}% ({bd['mutants_killed']}/{bd['mutants_evaluated']} killed)"
        if bd.get("mutation_score") is not None
        else "N/A"
    )
    lines.append(
        f"Smell Hygiene: {bd.get('smell_score', 100.0)}/100  |  "
        f"Mutation Kill Rate: {mut_str}  |  "
        f"Tests Scanned: {bd.get('total_tests', 0)}  |  "
        f"Mock Ratio: {bd.get('avg_mock_ratio', 0.0):.0%}"
    )

    if not report.baseline_ok:
        lines.append("")
        lines.append("[BASELINE FAILED] Existing tests failed before mutation:")
        if report.baseline_error:
            lines.append(f"  {report.baseline_error}")

    if report.mutation_skipped_reason and report.baseline_ok:
        lines.append(f"Mutation note: {report.mutation_skipped_reason}")

    if report.changed_symbols:
        lines.append("")
        lines.append(f"Changed Symbols ({len(report.changed_symbols)}):")
        for sym in report.changed_symbols[:15]:
            lines.append(f"  - {sym.file_path}:{sym.start_line}  {sym.qualname}")
        if len(report.changed_symbols) > 15:
            lines.append(f"  ... and {len(report.changed_symbols) - 15} more")

    lines.append("")
    if report.smells:
        lines.append(f"Test Smells & Mock Blindspots ({len(report.smells)}):")
        for smell in report.smells:
            tag = "ERR " if smell.severity == "error" else "WARN"
            lines.append(f"  [{tag}] {smell.rule_id} {smell.file_path}:{smell.line} ({smell.test_name})")
            lines.append(f"         {smell.message}")
            lines.append(f"         Fix: {smell.suggestion}")
    else:
        lines.append("Test Smells & Mock Blindspots: None detected.")

    survived = [m for m in report.mutants if m.status == "survived"]
    killed = [m for m in report.mutants if m.status == "killed"]
    timeouts = [m for m in report.mutants if m.status == "timeout"]

    if report.mutants:
        lines.append("")
        lines.append(
            f"Micro-Mutation Summary: {len(killed)} killed, "
            f"{len(survived)} survived, {len(timeouts)} timeout"
        )
        if survived:
            lines.append("Survived Mutants (tests still passed when logic changed):")
            for m in survived:
                lines.append(f"  [SURVIVED] {m.mutant_id} {m.file_path}:{m.line} in {m.symbol} [{m.operator}]")
                lines.append(f"             - {m.before_snippet}")
                lines.append(f"             + {m.after_snippet}")

    return "\n".join(lines) + "\n"


def render_json(report: AuditReport) -> str:
    """Render report as formatted JSON."""
    return json.dumps(report.to_dict(), indent=2) + "\n"


def render_sarif(report: AuditReport) -> str:
    """Render smells and survived mutants in SARIF 2.1.0 format."""
    rules_meta = [
        {
            "id": rule_id,
            "name": desc,
            "shortDescription": {"text": desc},
            "defaultConfiguration": {"level": "error" if sev == "error" else "warning"},
        }
        for rule_id, (desc, sev) in RULE_DESCRIPTIONS.items()
    ]

    results: list[dict[str, Any]] = []
    for smell in report.smells:
        results.append({
            "ruleId": smell.rule_id,
            "level": "error" if smell.severity == "error" else "warning",
            "message": {"text": f"{smell.message} Suggestion: {smell.suggestion}"},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": smell.file_path},
                    "region": {"startLine": max(1, smell.line)},
                }
            }],
        })

    for mut in report.mutants:
        if mut.status != "survived":
            continue
        results.append({
            "ruleId": "DP901",
            "level": "warning",
            "message": {
                "text": (
                    f"Mutant {mut.mutant_id} survived in '{mut.symbol}' ({mut.operator}): "
                    f"`{mut.before_snippet}` -> `{mut.after_snippet}`."
                )
            },
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": mut.file_path},
                    "region": {"startLine": max(1, mut.line)},
                }
            }],
        })

    sarif = {
        "$schema": "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/main/sarif-2.1/schema/sarif-schema-2.1.0.json",
        "version": "2.1.0",
        "runs": [{
            "tool": {
                "driver": {
                    "name": "diffproof",
                    "version": __version__,
                    "rules": rules_meta,
                }
            },
            "results": results,
        }],
    }
    return json.dumps(sarif, indent=2) + "\n"


def render_html(report: AuditReport, history: list[dict[str, Any]] | None = None) -> str:
    """Render a self-contained single-file interactive HTML report."""
    bd = report.breakdown
    score_color = "#22c55e" if report.score >= 75 else ("#f59e0b" if report.score >= 60 else "#ef4444")

    smell_rows = []
    for s in report.smells:
        sev_cls = "sev-err" if s.severity == "error" else "sev-warn"
        smell_rows.append(
            f"<tr data-rule='{html.escape(s.rule_id)}'>"
            f"<td><span class='badge {sev_cls}'>{html.escape(s.rule_id)}</span></td>"
            f"<td><code>{html.escape(s.file_path)}:{s.line}</code></td>"
            f"<td>{html.escape(s.test_name)}</td>"
            f"<td>{html.escape(s.message)}<div class='hint'>{html.escape(s.suggestion)}</div></td>"
            "</tr>"
        )

    mutant_rows = []
    for m in report.mutants:
        st_cls = {
            "killed": "st-killed",
            "survived": "st-survived",
            "timeout": "st-timeout",
        }.get(m.status, "st-timeout")
        mutant_rows.append(
            f"<tr data-status='{html.escape(m.status)}'>"
            f"<td><code>{html.escape(m.mutant_id)}</code></td>"
            f"<td><span class='badge {st_cls}'>{html.escape(m.status.upper())}</span></td>"
            f"<td><code>{html.escape(m.file_path)}:{m.line}</code><div class='hint'>{html.escape(m.symbol)}</div></td>"
            f"<td><div class='diff-before'>- {html.escape(m.before_snippet)}</div>"
            f"<div class='diff-after'>+ {html.escape(m.after_snippet)}</div></td>"
            f"<td>{m.duration_ms}ms</td>"
            "</tr>"
        )

    hist_rows = []
    for h in (history or [])[:12]:
        hist_rows.append(
            f"<tr><td>#{h['id']}</td><td><code>{html.escape(str(h['commit_sha']))}</code></td>"
            f"<td>{html.escape(str(h['base_ref']))}</td>"
            f"<td><strong>{h['score']}</strong> ({html.escape(str(h['grade']))})</td>"
            f"<td>{h['mutants_killed']}/{h['mutants_total']}</td></tr>"
        )

    mut_label = f"{bd['mutation_score']}%" if bd.get("mutation_score") is not None else "N/A"
    smell_table_body = "\n".join(smell_rows) or "<tr><td colspan='4' class='empty'>No test smells detected.</td></tr>"
    mutant_table_body = "\n".join(mutant_rows) or "<tr><td colspan='5' class='empty'>No mutants evaluated.</td></tr>"
    history_section = (
        "<section class='card'><h2>Recent Confidence History</h2>"
        "<table><thead><tr><th>Run</th><th>Commit</th><th>Scope</th><th>Score</th><th>Mutants Killed</th></tr></thead>"
        f"<tbody>{''.join(hist_rows)}</tbody></table></section>"
        if hist_rows
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>diffproof Report — {html.escape(report.commit_sha)}</title>
  <style>
    :root {{
      --bg: #0b1020; --card: #121a2f; --border: #23304f;
      --text: #e2e8f0; --muted: #94a3b8; --accent: #38bdf8;
    }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }}
    .wrap {{ max-width: 1120px; margin: 0 auto; padding: 28px 20px 60px; }}
    header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 16px; margin-bottom: 24px; }}
    h1 {{ margin: 0; font-size: 1.5rem; letter-spacing: -0.02em; }}
    .meta {{ color: var(--muted); font-size: 0.9rem; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px; margin-bottom: 22px; }}
    .stat {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }}
    .stat-label {{ font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); }}
    .stat-val {{ font-size: 1.85rem; font-weight: 700; margin-top: 4px; }}
    .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 18px; margin-bottom: 20px; overflow-x: auto; }}
    h2 {{ margin: 0 0 12px; font-size: 1.05rem; }}
    .toolbar {{ display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }}
    button {{ background: #1a2540; color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 6px 12px; cursor: pointer; font-size: 0.84rem; }}
    button.active {{ border-color: var(--accent); color: var(--accent); }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
    th, td {{ text-align: left; padding: 10px 8px; border-bottom: 1px solid var(--border); vertical-align: top; }}
    th {{ color: var(--muted); font-weight: 600; font-size: 0.78rem; text-transform: uppercase; }}
    code {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.83rem; }}
    .hint {{ color: var(--muted); font-size: 0.82rem; margin-top: 4px; }}
    .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.74rem; font-weight: 700; }}
    .sev-err, .st-survived {{ background: rgba(239, 68, 68, 0.16); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.35); }}
    .sev-warn, .st-timeout {{ background: rgba(245, 158, 11, 0.16); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.35); }}
    .st-killed {{ background: rgba(34, 197, 94, 0.16); color: #86efac; border: 1px solid rgba(34, 197, 94, 0.35); }}
    .diff-before {{ color: #fca5a5; font-family: ui-monospace, monospace; font-size: 0.82rem; }}
    .diff-after {{ color: #86efac; font-family: ui-monospace, monospace; font-size: 0.82rem; }}
    .empty {{ text-align: center; color: var(--muted); padding: 20px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>diffproof Confidence Report</h1>
        <div class="meta">Scope: <code>{html.escape(report.base_ref)}</code> · Commit: <code>{html.escape(report.commit_sha)}</code> · {html.escape(report.timestamp)}</div>
      </div>
    </header>
    <div class="grid">
      <div class="stat"><div class="stat-label">Confidence Score</div><div class="stat-val" style="color:{score_color}">{report.score}/100 ({html.escape(report.grade)})</div></div>
      <div class="stat"><div class="stat-label">Smell Hygiene</div><div class="stat-val">{bd.get('smell_score', 100.0)}</div></div>
      <div class="stat"><div class="stat-label">Mutation Kill Rate</div><div class="stat-val">{mut_label}</div></div>
      <div class="stat"><div class="stat-label">Mock Ratio</div><div class="stat-val">{bd.get('avg_mock_ratio', 0.0):.0%}</div></div>
    </div>
    <section class="card">
      <h2>Micro-Mutation Results</h2>
      <div class="toolbar">
        <button class="active" onclick="filterMutants('all', this)">All ({len(report.mutants)})</button>
        <button onclick="filterMutants('survived', this)">Survived ({bd.get('mutants_survived', 0)})</button>
        <button onclick="filterMutants('killed', this)">Killed ({bd.get('mutants_killed', 0)})</button>
      </div>
      <table id="mutants-table">
        <thead><tr><th>ID</th><th>Status</th><th>Location</th><th>Mutation Diff</th><th>Time</th></tr></thead>
        <tbody>{mutant_table_body}</tbody>
      </table>
    </section>
    <section class="card">
      <h2>Test Smells &amp; Mock Blindspots ({len(report.smells)})</h2>
      <table id="smells-table">
        <thead><tr><th>Rule</th><th>Location</th><th>Test</th><th>Details</th></tr></thead>
        <tbody>{smell_table_body}</tbody>
      </table>
    </section>
    {history_section}
  </div>
  <script>
    function filterMutants(status, btn) {{
      btn.parentElement.querySelectorAll('button').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      document.querySelectorAll('#mutants-table tbody tr[data-status]').forEach(row => {{
        row.style.display = (status === 'all' || row.dataset.status === status) ? '' : 'none';
      }});
    }}
  </script>
</body>
</html>
"""
