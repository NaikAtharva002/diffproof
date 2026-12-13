"""End-to-end CLI tests for diffproof subcommands."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

from diffproof.cli import main


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def _create_mini_repo(root: Path) -> None:
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.name", "Tester")
    _git(root, "config", "user.email", "tester@example.com")

    (root / "src").mkdir()
    (root / "tests").mkdir()
    (root / "src" / "math_ops.py").write_text(
        "def discount_price(amount, vip):\n"
        "    if amount >= 100 and vip:\n"
        "        return amount - 15\n"
        "    if amount > 50:\n"
        "        return amount - 5\n"
        "    return amount\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_math_ops.py").write_text(
        "from src.math_ops import discount_price\n\n"
        "def test_discount_boundaries():\n"
        "    assert discount_price(50, False) == 50\n"
        "    assert discount_price(51, False) == 46\n"
        "    assert discount_price(100, False) == 95\n"
        "    assert discount_price(100, True) == 85\n"
        "    assert discount_price(99, True) == 94\n",
        encoding="utf-8",
    )
    _git(root, "add", ".")
    _git(root, "commit", "-m", "initial")


def test_cli_check_smells_history_and_init_hook(tmp_path: Path, capsys) -> None:
    _create_mini_repo(tmp_path)

    out_html = tmp_path / "out" / "report.html"
    rc = main([
        "check",
        str(tmp_path),
        "--mutate-all",
        "--min-score",
        "85",
        "--format",
        "html",
        "--out",
        str(out_html),
    ])
    assert rc == 0
    assert out_html.is_file()
    assert "diffproof Confidence Report" in out_html.read_text(encoding="utf-8")

    # History subcommand should show the recorded run
    rc_hist = main(["history", str(tmp_path), "--format", "json"])
    assert rc_hist == 0
    hist_out = capsys.readouterr().out
    hist_rows = json.loads(hist_out)
    assert len(hist_rows) == 1
    assert hist_rows[0]["score"] >= 85

    # Smells subcommand with JSON format
    rc_smells = main(["smells", str(tmp_path), "--format", "json"])
    assert rc_smells == 0
    smells_data = json.loads(capsys.readouterr().out)
    assert smells_data["smells"] == []

    # init-hook creates hook and refuses overwrite without --force
    rc_hook = main(["init-hook", str(tmp_path), "--min-score", "75"])
    assert rc_hook == 0
    hook_file = tmp_path / ".git" / "hooks" / "pre-push"
    assert hook_file.is_file()
    assert "--min-score 75" in hook_file.read_text(encoding="utf-8")

    rc_hook_dup = main(["init-hook", str(tmp_path)])
    assert rc_hook_dup == 2

    rc_hook_force = main(["init-hook", str(tmp_path), "--min-score", "80", "--force"])
    assert rc_hook_force == 0
    assert "--min-score 80" in hook_file.read_text(encoding="utf-8")


def test_cli_working_tree_diff_json_output(tmp_path: Path, capsys) -> None:
    _create_mini_repo(tmp_path)
    (tmp_path / "src" / "math_ops.py").write_text(
        "def discount_price(amount, vip):\n"
        "    if amount >= 100 and vip:\n"
        "        return amount - 15\n"
        "    if amount > 50:\n"
        "        return amount - 5\n"
        "    if amount < 0:\n"
        "        return 0\n"
        "    return amount\n",
        encoding="utf-8",
    )
    rc = main(["check", str(tmp_path), "--format", "json", "--no-history"])
    assert rc == 1  # New < 0 branch is untested, so diff mutant survives
    payload = json.loads(capsys.readouterr().out)
    assert payload["base_ref"] == "working-tree"
    assert any(m["status"] == "survived" for m in payload["mutants"])


def test_cli_missing_path_returns_exit_2() -> None:
    rc = main(["check", "C:/this/path/definitely/does/not/exist"])
    assert rc == 2
