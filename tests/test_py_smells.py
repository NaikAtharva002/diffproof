"""Tests for Python AST test-smell and mock-blindspot analysis."""

from __future__ import annotations

from pathlib import Path

from diffproof.py_smells import analyze_python_test_file


def test_clean_python_tests_produce_zero_smells(tmp_path: Path) -> None:
    test_file = tmp_path / "test_clean.py"
    test_file.write_text(
        "import pytest\n"
        "from mypkg import compute_tax, parse_port\n\n"
        "def test_tax_calculation():\n"
        "    result = compute_tax(200, 0.1)\n"
        "    assert result == 20\n\n"
        "def test_invalid_port_raises():\n"
        "    with pytest.raises(ValueError):\n"
        "        parse_port('abc')\n",
        encoding="utf-8",
    )
    metrics = analyze_python_test_file(test_file, "tests/test_clean.py")
    assert metrics.test_count == 2
    assert metrics.assertion_count == 2
    assert metrics.smells == []


def test_detects_all_python_smell_rules(tmp_path: Path) -> None:
    test_file = tmp_path / "test_smelly.py"
    test_file.write_text(
        "from unittest.mock import MagicMock, patch\n"
        "import unittest\n\n"
        "def test_no_assertions():\n"
        "    x = sum([1, 2])\n\n"
        "@patch('pkg.fetch')\n"
        "@patch('pkg.save')\n"
        "def test_overmocked_echo(mock_save, mock_fetch):\n"
        "    mock_fetch.return_value = 99\n"
        "    val = mock_fetch()\n"
        "    mock_save.assert_called_with\n"
        "    assert val == 99\n\n"
        "def test_mock_only_assert():\n"
        "    svc = MagicMock()\n"
        "    svc.run()\n"
        "    svc.run.assert_called_once()\n\n"
        "def test_swallows_error():\n"
        "    try:\n"
        "        int('bad')\n"
        "    except Exception:\n"
        "        pass\n"
        "    assert 1 == 1\n\n"
        "class TestLegacy(unittest.TestCase):\n"
        "    def test_trivial(self):\n"
        "        self.assertTrue(True)\n",
        encoding="utf-8",
    )
    metrics = analyze_python_test_file(test_file, "tests/test_smelly.py")
    rule_ids = {s.rule_id for s in metrics.smells}
    assert {"DP001", "DP002", "DP003", "DP004", "DP005"}.issubset(rule_ids)


def test_skipped_tests_and_explicit_fail_are_handled_correctly(tmp_path: Path) -> None:
    test_file = tmp_path / "test_edge.py"
    test_file.write_text(
        "import pytest\n\n"
        "@pytest.mark.skip(reason='wip')\n"
        "def test_skipped_empty():\n"
        "    pass\n\n"
        "def test_explicit_fail_on_exception():\n"
        "    try:\n"
        "        val = int('42')\n"
        "    except Exception as exc:\n"
        "        pytest.fail(str(exc))\n"
        "    assert val == 42\n",
        encoding="utf-8",
    )
    metrics = analyze_python_test_file(test_file, "tests/test_edge.py")
    assert metrics.test_count == 1
    assert metrics.smells == []


def test_syntax_error_reports_dp000(tmp_path: Path) -> None:
    bad = tmp_path / "test_broken.py"
    bad.write_text("def test_bad(:\n    pass\n", encoding="utf-8")
    metrics = analyze_python_test_file(bad, "tests/test_broken.py")
    assert len(metrics.smells) == 1
    assert metrics.smells[0].rule_id == "DP000"
