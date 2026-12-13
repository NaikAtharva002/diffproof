"""Static AST analyzer for Python unit-test smells and mock blindspots."""

from __future__ import annotations

import ast
from pathlib import Path

from diffproof.models import SmellFinding, TestMetrics

MOCK_CREATOR_NAMES = frozenset({
    "Mock",
    "MagicMock",
    "AsyncMock",
    "NonCallableMock",
    "NonCallableMagicMock",
    "PropertyMock",
    "create_autospec",
    "patch",
})

MOCK_ATTR_PREFIXES = frozenset({
    "patch",
    "setattr",
    "delattr",
    "MagicMock",
    "Mock",
    "AsyncMock",
    "create_autospec",
})

MOCK_ASSERT_METHODS = frozenset({
    "assert_called",
    "assert_called_once",
    "assert_called_with",
    "assert_called_once_with",
    "assert_any_call",
    "assert_has_calls",
    "assert_not_called",
})

MOCK_VERIFY_ATTRS = frozenset({"called", "call_count", "call_args", "call_args_list"})

EXCEPTION_CTX_NAMES = frozenset({"raises", "warns", "assertRaises", "assertRaisesRegex", "assertWarns"})

UNITTEST_ASSERTS = frozenset({
    "assertEqual",
    "assertNotEqual",
    "assertTrue",
    "assertFalse",
    "assertIs",
    "assertIsNot",
    "assertIsNone",
    "assertIsNotNone",
    "assertIn",
    "assertNotIn",
    "assertIsInstance",
    "assertNotIsInstance",
    "assertRaises",
    "assertRaisesRegex",
    "assertAlmostEqual",
    "assertGreater",
    "assertLess",
    "assertRegex",
    "fail",
})

PYTHON_BUILTINS = frozenset(dir(__builtins__)) if isinstance(__builtins__, dict) else frozenset(dir(__builtins__))


def _dotted_name(node: ast.AST) -> str:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return ".".join(reversed(parts))


def _is_test_function(node: ast.FunctionDef | ast.AsyncFunctionDef, in_test_class: bool) -> bool:
    if node.name.startswith("test_"):
        return True
    return in_test_class and node.name == "runTest"


def _is_skipped(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        name = _dotted_name(dec.func if isinstance(dec, ast.Call) else dec)
        if "skip" in name.lower():
            return True
    return False


def _is_constant_equivalent(left: ast.expr, right: ast.expr) -> bool:
    if isinstance(left, ast.Constant) and isinstance(right, ast.Constant):
        return left.value == right.value and type(left.value) is type(right.value)
    return ast.dump(left) == ast.dump(right)


def _is_trivial_assert(stmt: ast.Assert) -> bool:
    test = stmt.test
    if isinstance(test, ast.Constant) and bool(test.value) is True:
        return True
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and len(test.comparators) == 1:
        op = test.ops[0]
        if isinstance(op, (ast.Eq, ast.Is)) and _is_constant_equivalent(test.left, test.comparators[0]):
            return True
    return False


def _is_trivial_unittest_assert(call: ast.Call) -> bool:
    attr = call.func.attr if isinstance(call.func, ast.Attribute) else ""
    if attr == "assertTrue" and len(call.args) == 1:
        arg = call.args[0]
        return isinstance(arg, ast.Constant) and arg.value is True
    if attr == "assertFalse" and len(call.args) == 1:
        arg = call.args[0]
        return isinstance(arg, ast.Constant) and arg.value is False
    if attr == "assertEqual" and len(call.args) >= 2:
        return _is_constant_equivalent(call.args[0], call.args[1])
    return False


def _handler_fails_or_raises(handler: ast.ExceptHandler) -> bool:
    for node in ast.walk(handler):
        if isinstance(node, ast.Raise):
            return True
        if isinstance(node, ast.Assert) and isinstance(node.test, ast.Constant) and node.test.value is False:
            return True
        if isinstance(node, ast.Call):
            name = _dotted_name(node.func)
            if name in {"pytest.fail", "self.fail"} or name.endswith(".fail"):
                return True
    return False


def _is_broad_or_empty_handler(handler: ast.ExceptHandler) -> bool:
    if not handler.body:
        return True
    if all(
        isinstance(stmt, ast.Pass)
        or (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis)
        for stmt in handler.body
    ):
        return True
    if handler.type is None:
        return not _handler_fails_or_raises(handler)
    exc_name = _dotted_name(handler.type)
    if exc_name in {"Exception", "BaseException"}:
        return not _handler_fails_or_raises(handler)
    return False


class _TestBodyVisitor(ast.NodeVisitor):
    """Walks a single test function body without descending into nested helper defs."""

    def __init__(self, func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.func_node = func_node
        self.assertions = 0
        self.real_assertions = 0
        self.mock_assertions = 0
        self.mock_setups = 0
        self.real_calls = 0
        self.mock_vars: set[str] = set()
        self.mock_return_literals: set[object] = set()
        self.trivial_lines: list[int] = []
        self.swallowed_try_lines: list[int] = []
        self.mock_echo_suspect = False

    def inspect(self) -> None:
        for dec in self.func_node.decorator_list:
            dec_name = _dotted_name(dec.func if isinstance(dec, ast.Call) else dec)
            tail = dec_name.split(".")[-1]
            if tail in MOCK_CREATOR_NAMES or "patch" in dec_name:
                self.mock_setups += 1

        for arg in self.func_node.args.args:
            if arg.arg in {"monkeypatch", "mocker", "mock"} or arg.arg.startswith("mock_"):
                self.mock_vars.add(arg.arg)
                self.mock_setups += 1

        for stmt in self.func_node.body:
            self.visit(stmt)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        return

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:  # noqa: N802
        return

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802
        return

    def visit_Assign(self, node: ast.Assign) -> None:  # noqa: N802
        # Track mock variable creations and mock.return_value literals
        if isinstance(node.value, ast.Call):
            cname = _dotted_name(node.value.func).split(".")[-1]
            if cname in MOCK_CREATOR_NAMES:
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        self.mock_vars.add(tgt.id)
                for kw in node.value.keywords:
                    if kw.arg == "return_value" and isinstance(kw.value, ast.Constant):
                        self.mock_return_literals.add(kw.value.value)

        for tgt in node.targets:
            if isinstance(tgt, ast.Attribute) and tgt.attr == "return_value":
                if isinstance(node.value, ast.Constant):
                    self.mock_return_literals.add(node.value.value)

        self.generic_visit(node)

    def visit_With(self, node: ast.With) -> None:  # noqa: N802
        for item in node.items:
            if isinstance(item.context_expr, ast.Call):
                dotted = _dotted_name(item.context_expr.func)
                tail = dotted.split(".")[-1]
                if tail in EXCEPTION_CTX_NAMES:
                    self.assertions += 1
                    self.real_assertions += 1
                elif tail == "patch" or dotted.endswith(".patch"):
                    self.mock_setups += 1
                    if isinstance(item.optional_vars, ast.Name):
                        self.mock_vars.add(item.optional_vars.id)
        self.generic_visit(node)

    def visit_Try(self, node: ast.Try) -> None:  # noqa: N802
        for handler in node.handlers:
            if _is_broad_or_empty_handler(handler):
                self.swallowed_try_lines.append(handler.lineno)
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert) -> None:  # noqa: N802
        self.assertions += 1
        if _is_trivial_assert(node):
            self.trivial_lines.append(node.lineno)
        if self._assert_checks_only_mock(node.test):
            self.mock_assertions += 1
        else:
            self.real_assertions += 1
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802
        dotted = _dotted_name(node.func)
        parts = dotted.split(".")
        head = parts[0] if parts else ""
        tail = parts[-1] if parts else ""

        if tail in MOCK_ASSERT_METHODS:
            self.assertions += 1
            self.mock_assertions += 1
        elif head == "self" and tail in UNITTEST_ASSERTS:
            self.assertions += 1
            if _is_trivial_unittest_assert(node):
                self.trivial_lines.append(node.lineno)
            self.real_assertions += 1
        elif tail in MOCK_CREATOR_NAMES or tail in MOCK_ATTR_PREFIXES or head in {"mocker", "monkeypatch"}:
            self.mock_setups += 1
        elif dotted in {"pytest.raises", "pytest.warns", "pytest.fail"}:
            self.assertions += 1
            self.real_assertions += 1
        elif head in self.mock_vars:
            self.mock_setups += 1
        elif tail not in PYTHON_BUILTINS and not dotted.startswith("pytest."):
            self.real_calls += 1

        self.generic_visit(node)

    def _assert_checks_only_mock(self, expr: ast.expr) -> bool:
        for sub in ast.walk(expr):
            if isinstance(sub, ast.Attribute) and sub.attr in MOCK_VERIFY_ATTRS:
                return True
        if isinstance(expr, ast.Compare) and len(expr.comparators) == 1:
            comp = expr.comparators[0]
            if (
                isinstance(comp, ast.Constant)
                and comp.value in self.mock_return_literals
                and self.mock_setups > 0
                and self.real_calls == 0
            ):
                self.mock_echo_suspect = True
                return True
        return False


def analyze_python_test_file(file_path: Path, rel_path: str) -> TestMetrics:
    """Analyze a Python test file and return TestMetrics plus SmellFindings."""
    source = file_path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(source, filename=str(file_path))
    except SyntaxError as exc:
        return TestMetrics(
            file_path=rel_path,
            language="python",
            test_count=0,
            assertion_count=0,
            mock_count=0,
            real_call_count=0,
            smells=[
                SmellFinding(
                    rule_id="DP000",
                    severity="error",
                    language="python",
                    file_path=rel_path,
                    line=exc.lineno or 1,
                    test_name="<module>",
                    message=f"SyntaxError while parsing Python test file: {exc.msg}",
                    suggestion="Fix syntax error so tests can be parsed and executed.",
                )
            ],
        )

    smells: list[SmellFinding] = []
    test_count = 0
    total_assertions = 0
    total_mocks = 0
    total_real_calls = 0

    def inspect_func(node: ast.FunctionDef | ast.AsyncFunctionDef, qualname: str) -> None:
        nonlocal test_count, total_assertions, total_mocks, total_real_calls
        if _is_skipped(node):
            return

        test_count += 1
        visitor = _TestBodyVisitor(node)
        visitor.inspect()

        total_assertions += visitor.assertions
        mock_activity = visitor.mock_setups + visitor.mock_assertions
        total_mocks += mock_activity
        total_real_calls += visitor.real_calls

        if visitor.assertions == 0:
            smells.append(
                SmellFinding(
                    rule_id="DP001",
                    severity="error",
                    language="python",
                    file_path=rel_path,
                    line=node.lineno,
                    test_name=qualname,
                    message=f"Test '{qualname}' contains no assertions or exception expectations.",
                    suggestion="Assert return values, state transitions, or wrap expected failures in pytest.raises().",
                )
            )

        denom = mock_activity + visitor.real_calls
        mock_ratio = (mock_activity / denom) if denom else 0.0
        if (visitor.mock_setups >= 2 and mock_ratio > 0.70) or (
            visitor.mock_setups >= 1 and visitor.real_calls == 0
        ):
            smells.append(
                SmellFinding(
                    rule_id="DP002",
                    severity="warning",
                    language="python",
                    file_path=rel_path,
                    line=node.lineno,
                    test_name=qualname,
                    message=(
                        f"Test '{qualname}' is over-mocked "
                        f"({mock_activity} mock ops vs {visitor.real_calls} real calls, ratio {mock_ratio:.0%})."
                    ),
                    suggestion="Reduce patches/stubs to external I/O boundaries and execute real production logic.",
                )
            )

        if visitor.assertions > 0 and (
            (visitor.mock_assertions == visitor.assertions and visitor.real_assertions == 0)
            or visitor.mock_echo_suspect
        ):
            smells.append(
                SmellFinding(
                    rule_id="DP003",
                    severity="warning",
                    language="python",
                    file_path=rel_path,
                    line=node.lineno,
                    test_name=qualname,
                    message=f"Test '{qualname}' verifies only mock calls or echoed mock return values.",
                    suggestion="Assert observable system output or state changes rather than mock call wiring alone.",
                )
            )

        for try_line in visitor.swallowed_try_lines:
            smells.append(
                SmellFinding(
                    rule_id="DP004",
                    severity="error",
                    language="python",
                    file_path=rel_path,
                    line=try_line,
                    test_name=qualname,
                    message=f"Test '{qualname}' swallows exceptions in a broad or empty except block.",
                    suggestion="Remove try/except or use pytest.raises() so unexpected exceptions fail the test.",
                )
            )

        for triv_line in visitor.trivial_lines:
            smells.append(
                SmellFinding(
                    rule_id="DP005",
                    severity="warning",
                    language="python",
                    file_path=rel_path,
                    line=triv_line,
                    test_name=qualname,
                    message=f"Test '{qualname}' contains a trivial tautological assertion.",
                    suggestion="Replace constant self-comparisons with checks on actual computed values.",
                )
            )

    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_test_function(stmt, False):
            inspect_func(stmt, stmt.name)
        elif isinstance(stmt, ast.ClassDef) and stmt.name.startswith("Test"):
            for item in stmt.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_test_function(item, True):
                    inspect_func(item, f"{stmt.name}.{item.name}")

    return TestMetrics(
        file_path=rel_path,
        language="python",
        test_count=test_count,
        assertion_count=total_assertions,
        mock_count=total_mocks,
        real_call_count=total_real_calls,
        smells=smells,
    )
