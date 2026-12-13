"""Tests for JavaScript/TypeScript test-smell analysis."""

from __future__ import annotations

from pathlib import Path

from diffproof.js_smells import analyze_js_test_file, mask_comments_and_strings


def test_mask_comments_and_strings_preserves_line_numbers() -> None:
    src = (
        "// expect(true).toBe(true)\n"
        "const s = 'it(\"fake\", () => {})';\n"
        "/* multi\n"
        "   line comment */\n"
        "it('real', () => { expect(1).toBe(2); });\n"
    )
    masked = mask_comments_and_strings(src)
    assert masked.count("\n") == src.count("\n")
    assert "expect(true)" not in masked
    assert "fake" not in masked


def test_clean_ts_tests_including_preceding_skip(tmp_path: Path) -> None:
    ts_file = tmp_path / "cart.test.ts"
    ts_file.write_text(
        "it.skip('todo feature', () => {});\n"
        "it('computes total with spy', () => {\n"
        "  const spy = vi.spyOn(logger, 'info');\n"
        "  const total = computeTotal([10, 20]);\n"
        "  expect(total).toBe(30);\n"
        "  expect(spy).toHaveBeenCalledTimes(1);\n"
        "});\n",
        encoding="utf-8",
    )
    metrics = analyze_js_test_file(ts_file, "src/cart.test.ts")
    assert metrics.language == "typescript"
    assert metrics.test_count == 1
    assert metrics.smells == []


def test_detects_js_smells_dp001_through_dp005(tmp_path: Path) -> None:
    js_file = tmp_path / "service.spec.js"
    js_file.write_text(
        "test('empty test', () => {\n"
        "  const x = 1 + 2;\n"
        "});\n\n"
        "test('mock only', () => {\n"
        "  const a = jest.fn();\n"
        "  const b = jest.fn();\n"
        "  a();\n"
        "  expect(a).toHaveBeenCalled();\n"
        "});\n\n"
        "test('swallowed catch and trivial check', () => {\n"
        "  try {\n"
        "    riskyCall();\n"
        "  } catch (err) {}\n"
        "  expect(true).toBe(true);\n"
        "});\n",
        encoding="utf-8",
    )
    metrics = analyze_js_test_file(js_file, "src/service.spec.js")
    assert metrics.language == "javascript"
    rules = {s.rule_id for s in metrics.smells}
    assert {"DP001", "DP002", "DP003", "DP004", "DP005"}.issubset(rules)
