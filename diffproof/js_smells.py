"""Stateful lexer and block analyzer for JavaScript/TypeScript test smells."""

from __future__ import annotations

from pathlib import Path
import re

from diffproof.models import SmellFinding, TestMetrics

TEST_CALL_RE = re.compile(
    r"\b(?:it|test|Deno\.test)\s*(?:\.\s*(?:only|concurrent)\s*)?\(\s*(['\"`])(.*?)\1\s*,",
    re.DOTALL,
)
SKIP_CALL_RE = re.compile(r"\b(?:it|test)\s*\.\s*(?:skip|todo)\s*\(")
ASSERT_RE = re.compile(
    r"\b(?:expect\s*\(|assert(?:\.\w+)?\s*\(|assertEquals\s*\(|assertThrows\s*\(|assertRejects\s*\()"
)
MOCK_SETUP_RE = re.compile(
    r"\b(?:vi|jest)\s*\.\s*(?:fn|mock|spyOn|doMock|stubGlobal)\b|\bsinon\s*\.\s*(?:stub|spy|mock)\b"
)
MOCK_ASSERT_RE = re.compile(
    r"expect\s*\([^)]+\)\s*\.\s*(?:not\s*\.\s*)?(?:toHaveBeenCalled|toHaveBeenCalledWith|toHaveBeenCalledTimes|toBeCalled)\b"
)
TRIVIAL_EXPECT_RE = re.compile(
    r"expect\s*\(\s*(true|false|\d+|['\"][^'\"]+['\"])\s*\)\s*\.\s*(?:toBe|toEqual|toStrictEqual)\s*\(\s*\1\s*\)"
)
CATCH_BLOCK_RE = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{")
MOCK_ASSIGN_RE = re.compile(
    r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:vi|jest|sinon)\s*\.\s*(?:fn|spyOn|stub|spy|mock)\b"
)
CALL_RE = re.compile(r"(?<!\.)\b([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)?)\s*\(")

JS_IGNORED_CALLS = frozenset({
    "if",
    "for",
    "while",
    "switch",
    "catch",
    "function",
    "return",
    "expect",
    "assert",
    "describe",
    "it",
    "test",
    "beforeEach",
    "afterEach",
    "beforeAll",
    "afterAll",
    "vi.fn",
    "jest.fn",
    "vi.mock",
    "jest.mock",
    "vi.spyOn",
    "jest.spyOn",
})


def mask_comments_and_strings(source: str) -> str:
    """Replace string and comment contents with spaces while keeping line numbers intact."""
    out: list[str] = []
    i = 0
    n = len(source)

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if ch == "/" and nxt == "/":
            out.extend((" ", " "))
            i += 2
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
            continue

        if ch == "/" and nxt == "*":
            out.extend((" ", " "))
            i += 2
            while i < n:
                if source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                    out.extend((" ", " "))
                    i += 2
                    break
                out.append("\n" if source[i] == "\n" else " ")
                i += 1
            continue

        if ch in ("'", '"', "`"):
            quote = ch
            out.append(quote)
            i += 1
            while i < n:
                cur = source[i]
                if cur == "\\":
                    out.append(" ")
                    if i + 1 < n:
                        out.append("\n" if source[i + 1] == "\n" else " ")
                        i += 2
                    else:
                        i += 1
                    continue
                if cur == quote:
                    out.append(quote)
                    i += 1
                    break
                out.append("\n" if cur == "\n" else " ")
                i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _find_matching_brace(masked: str, open_idx: int) -> int | None:
    depth = 0
    for idx in range(open_idx, len(masked)):
        if masked[idx] == "{":
            depth += 1
        elif masked[idx] == "}":
            depth -= 1
            if depth == 0:
                return idx
    return None


def _extract_test_blocks(source: str, masked: str) -> list[tuple[str, int, str, str]]:
    """Return list of (test_name, start_line, raw_body, masked_body)."""
    blocks: list[tuple[str, int, str, str]] = []
    for match in TEST_CALL_RE.finditer(source):
        if SKIP_CALL_RE.search(match.group(0)):
            continue
        test_name = match.group(2).strip() or "<anonymous>"
        # Find opening brace of callback after the comma in masked text
        brace_open = masked.find("{", match.end())
        if brace_open == -1:
            continue
        # Guard against matching a brace way past an arrow expression without braces
        between = masked[match.end() : brace_open]
        if ";" in between:
            continue
        brace_close = _find_matching_brace(masked, brace_open)
        if brace_close is None:
            continue
        start_line = source[: match.start()].count("\n") + 1
        blocks.append(
            (
                test_name,
                start_line,
                source[brace_open + 1 : brace_close],
                masked[brace_open + 1 : brace_close],
            )
        )
    return blocks


def analyze_js_test_file(file_path: Path, rel_path: str) -> TestMetrics:
    """Analyze a JS/TS test file for test smells and mock blindspots."""
    source = file_path.read_text(encoding="utf-8", errors="replace")
    masked = mask_comments_and_strings(source)
    lang = "typescript" if file_path.suffix in {".ts", ".tsx"} else "javascript"

    blocks = _extract_test_blocks(source, masked)
    smells: list[SmellFinding] = []
    total_assertions = 0
    total_mocks = 0
    total_real_calls = 0

    for test_name, start_line, raw_body, masked_body in blocks:
        assertions = len(ASSERT_RE.findall(masked_body))
        mock_vars = {m.group(1) for m in MOCK_ASSIGN_RE.finditer(masked_body)}
        mock_setups = len(MOCK_SETUP_RE.findall(masked_body))
        mock_assertions = len(MOCK_ASSERT_RE.findall(raw_body))

        real_calls = 0
        mock_var_calls = 0
        for call_match in CALL_RE.finditer(masked_body):
            callee = call_match.group(1)
            head = callee.split(".")[0]
            if callee in JS_IGNORED_CALLS or callee.startswith(("expect", "assert")):
                continue
            if head in mock_vars:
                mock_var_calls += 1
                continue
            real_calls += 1

        mock_activity = mock_setups + mock_assertions + mock_var_calls

        total_assertions += assertions
        total_mocks += mock_activity
        total_real_calls += real_calls

        if assertions == 0:
            smells.append(
                SmellFinding(
                    rule_id="DP001",
                    severity="error",
                    language=lang,
                    file_path=rel_path,
                    line=start_line,
                    test_name=test_name,
                    message=f"Test '{test_name}' contains no expect/assert calls.",
                    suggestion="Verify outputs, DOM mutations, or rejected promises explicitly.",
                )
            )

        denom = mock_activity + real_calls
        mock_ratio = (mock_activity / denom) if denom else 0.0
        if (mock_setups >= 2 and mock_ratio > 0.70) or (mock_setups >= 1 and real_calls == 0):
            smells.append(
                SmellFinding(
                    rule_id="DP002",
                    severity="warning",
                    language=lang,
                    file_path=rel_path,
                    line=start_line,
                    test_name=test_name,
                    message=(
                        f"Test '{test_name}' is over-mocked "
                        f"({mock_activity} mock ops vs {real_calls} real calls, ratio {mock_ratio:.0%})."
                    ),
                    suggestion="Mock only external network/storage boundaries rather than internal modules.",
                )
            )

        if assertions > 0 and mock_assertions >= assertions:
            smells.append(
                SmellFinding(
                    rule_id="DP003",
                    severity="warning",
                    language=lang,
                    file_path=rel_path,
                    line=start_line,
                    test_name=test_name,
                    message=f"Test '{test_name}' asserts only spy/mock call invocations.",
                    suggestion="Add state or return-value assertions on the real code under test.",
                )
            )

        for catch_match in CATCH_BLOCK_RE.finditer(masked_body):
            open_idx = catch_match.end() - 1
            close_idx = _find_matching_brace(masked_body, open_idx)
            if close_idx is None:
                continue
            catch_inner = masked_body[open_idx + 1 : close_idx].strip()
            if not catch_inner or not (
                "throw" in catch_inner or ASSERT_RE.search(catch_inner)
            ):
                catch_line = start_line + masked_body[: catch_match.start()].count("\n")
                smells.append(
                    SmellFinding(
                        rule_id="DP004",
                        severity="error",
                        language=lang,
                        file_path=rel_path,
                        line=catch_line,
                        test_name=test_name,
                        message=f"Test '{test_name}' catches an error without rethrowing or asserting.",
                        suggestion="Use expect(...).rejects / toThrow() instead of swallowing errors in catch.",
                    )
                )

        for triv_match in TRIVIAL_EXPECT_RE.finditer(raw_body):
            triv_line = start_line + raw_body[: triv_match.start()].count("\n")
            smells.append(
                SmellFinding(
                    rule_id="DP005",
                    severity="warning",
                    language=lang,
                    file_path=rel_path,
                    line=triv_line,
                    test_name=test_name,
                    message=f"Test '{test_name}' asserts a constant identity check.",
                    suggestion="Assert against computed values from the unit under test.",
                )
            )

    return TestMetrics(
        file_path=rel_path,
        language=lang,
        test_count=len(blocks),
        assertion_count=total_assertions,
        mock_count=total_mocks,
        real_call_count=total_real_calls,
        smells=smells,
    )
