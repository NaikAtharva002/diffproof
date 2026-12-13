"""Tests for git diff parsing, symbol mapping, and test discovery."""

from __future__ import annotations

from pathlib import Path
import subprocess

from diffproof.git_diff import (
    collect_diff_hunks,
    discover_test_files,
    map_changed_sources_to_tests,
    map_lines_to_python_symbols,
    parse_unified_diff,
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def test_parse_unified_diff_handles_hunks_and_deletions() -> None:
    diff_text = (
        "diff --git a/pkg/calc.py b/pkg/calc.py\n"
        "--- a/pkg/calc.py\n"
        "+++ b/pkg/calc.py\n"
        "@@ -10 +10 @@ def add(a, b):\n"
        "+    return a + b\n"
        "@@ -20,2 +20,0 @@ def dead():\n"
        "-    pass\n"
        "diff --git a/removed.py b/removed.py\n"
        "--- a/removed.py\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
    )
    hunks = parse_unified_diff(diff_text)
    assert len(hunks) == 2
    assert hunks[0].file_path == "pkg/calc.py"
    assert hunks[0].added_lines == [10]
    assert hunks[1].file_path == "pkg/calc.py"
    assert hunks[1].added_lines == [20]


def test_map_lines_to_python_symbols_resolves_innermost_scope(tmp_path: Path) -> None:
    src = tmp_path / "billing.py"
    src.write_text(
        "class Invoice:\n"
        "    def total(self, price, qty):\n"
        "        subtotal = price * qty\n"
        "        return subtotal\n\n"
        "def helper():\n"
        "    return 1\n",
        encoding="utf-8",
    )
    symbols = map_lines_to_python_symbols(src, "billing.py", {3, 7})
    names = [s.qualname for s in symbols]
    assert names == ["Invoice.total", "helper"]
    assert symbols[0].changed_lines == [3]
    assert symbols[1].changed_lines == [7]


def test_collect_diff_hunks_and_test_mapping(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Tester")
    _git(tmp_path, "config", "user.email", "tester@example.com")

    (tmp_path / "app").mkdir()
    (tmp_path / "tests").mkdir()
    mod = tmp_path / "app" / "pricing.py"
    mod.write_text("def discount(price):\n    return price\n", encoding="utf-8")
    t1 = tmp_path / "tests" / "test_pricing.py"
    t1.write_text("from app.pricing import discount\n\ndef test_p():\n    assert discount(10) == 10\n", encoding="utf-8")
    t2 = tmp_path / "tests" / "test_other.py"
    t2.write_text("def test_other():\n    assert 1 == 1\n", encoding="utf-8")

    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "initial")

    mod.write_text("def discount(price):\n    if price > 100:\n        return price - 10\n    return price\n", encoding="utf-8")

    hunks, ref = collect_diff_hunks(tmp_path)
    assert ref == "working-tree"
    assert any(h.file_path == "app/pricing.py" for h in hunks)

    py_tests, _ = discover_test_files(tmp_path)
    mapped = map_changed_sources_to_tests(tmp_path, ["app/pricing.py"], py_tests)
    assert [p.name for p in mapped] == ["test_pricing.py"]

    _git(tmp_path, "add", "app/pricing.py")
    staged_hunks, staged_ref = collect_diff_hunks(tmp_path, staged=True)
    assert staged_ref == "staged"
    assert any(h.file_path == "app/pricing.py" for h in staged_hunks)
