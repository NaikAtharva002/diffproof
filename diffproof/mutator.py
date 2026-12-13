"""Isolated AST micro-mutation engine scoped to changed code hunks."""

from __future__ import annotations

import ast
from dataclasses import dataclass
import difflib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from diffproof.git_diff import IGNORED_DIRS, is_python_test_file
from diffproof.models import MutantResult

COMPARE_FLIPS: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
}


@dataclass(slots=True)
class MutationCandidate:
    """Describes a single deterministic AST mutation site."""

    file_path: str
    site_index: int
    line: int
    symbol: str
    operator: str


def _is_str_constant(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _candidate_operator(node: ast.AST) -> str | None:
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        op_type = type(node.ops[0])
        if op_type in COMPARE_FLIPS:
            return f"CompareFlip({op_type.__name__}->{COMPARE_FLIPS[op_type].__name__})"
    elif isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            return "BoolOpFlip(And->Or)"
        if isinstance(node.op, ast.Or):
            return "BoolOpFlip(Or->And)"
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return "UnaryFlip(DropNot)"
    elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        if not (_is_str_constant(node.left) or _is_str_constant(node.right)):
            if isinstance(node.op, ast.Add):
                return "BinOpFlip(Add->Sub)"
            return "BinOpFlip(Sub->Add)"
    elif isinstance(node, ast.Return) and isinstance(node.value, ast.Constant):
        if isinstance(node.value.value, bool):
            target = not node.value.value
            return f"ReturnBoolFlip({node.value.value}->{target})"
    return None


def _apply_node_mutation(node: ast.AST) -> ast.AST:
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        op_type = type(node.ops[0])
        node.ops[0] = COMPARE_FLIPS[op_type]()
        return node
    if isinstance(node, ast.BoolOp):
        node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
        return node
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return node.operand
    if isinstance(node, ast.BinOp):
        node.op = ast.Sub() if isinstance(node.op, ast.Add) else ast.Add()
        return node
    if isinstance(node, ast.Return) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, bool):
        node.value = ast.Constant(value=not node.value.value)
        return node
    return node


class _CandidateCollector(ast.NodeVisitor):
    def __init__(self, rel_path: str, target_lines: set[int] | None) -> None:
        self.rel_path = rel_path
        self.target_lines = target_lines
        self.candidates: list[MutationCandidate] = []
        self._scope_stack: list[str] = []
        self._match_counter = 0

    def _current_symbol(self) -> str:
        return ".".join(self._scope_stack) if self._scope_stack else "<module>"

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802
        self._scope_stack.append(node.name)
        for item in node.body:
            self.visit(item)
        self._scope_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        self._scope_stack.append(node.name)
        for item in node.body:
            self.visit(item)
        self._scope_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:  # noqa: N802
        self._scope_stack.append(node.name)
        for item in node.body:
            self.visit(item)
        self._scope_stack.pop()

    def visit_Assert(self, node: ast.Assert) -> None:  # noqa: N802
        # Never mutate assert expressions inside production files
        return

    def generic_visit(self, node: ast.AST) -> None:
        op_label = _candidate_operator(node)
        if op_label is not None:
            lineno = getattr(node, "lineno", 0)
            idx = self._match_counter
            self._match_counter += 1
            if self.target_lines is None or lineno in self.target_lines:
                self.candidates.append(
                    MutationCandidate(
                        file_path=self.rel_path,
                        site_index=idx,
                        line=lineno,
                        symbol=self._current_symbol(),
                        operator=op_label,
                    )
                )
        super().generic_visit(node)


class _SingleSiteMutator(ast.NodeTransformer):
    def __init__(self, target_index: int) -> None:
        self.target_index = target_index
        self.current_index = 0
        self.mutated = False

    def visit_Assert(self, node: ast.Assert) -> ast.AST:  # noqa: N802
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:  # noqa: N802
        node.body = [self.visit(stmt) for stmt in node.body]
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:  # noqa: N802
        node.body = [self.visit(stmt) for stmt in node.body]
        return node

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:  # noqa: N802
        node.body = [self.visit(stmt) for stmt in node.body]
        return node

    def generic_visit(self, node: ast.AST) -> ast.AST:
        op_label = _candidate_operator(node)
        if op_label is not None:
            idx = self.current_index
            self.current_index += 1
            if idx == self.target_index and not self.mutated:
                self.mutated = True
                return _apply_node_mutation(node)
        return super().generic_visit(node)


def collect_mutation_candidates(
    file_path: Path,
    rel_path: str,
    target_lines: set[int] | None,
) -> list[MutationCandidate]:
    """Collect AST mutation candidates in a Python source file."""
    if is_python_test_file(file_path) or not file_path.is_file():
        return []
    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8", errors="replace"), filename=str(file_path))
    except SyntaxError:
        return []

    collector = _CandidateCollector(rel_path=rel_path, target_lines=target_lines)
    collector.visit(tree)
    return collector.candidates


def build_mutated_source(source: str, candidate: MutationCandidate) -> tuple[str, str, str] | None:
    """Return (mutated_source, before_snippet, after_snippet) for one candidate."""
    try:
        orig_tree = ast.parse(source)
        mut_tree = ast.parse(source)
    except SyntaxError:
        return None

    mutator = _SingleSiteMutator(candidate.site_index)
    transformed = mutator.visit(mut_tree)
    if not mutator.mutated:
        return None

    ast.fix_missing_locations(transformed)
    orig_norm = ast.unparse(orig_tree)
    mut_norm = ast.unparse(transformed)
    if orig_norm == mut_norm:
        return None

    before_line = ""
    after_line = ""
    for line in difflib.unified_diff(orig_norm.splitlines(), mut_norm.splitlines(), n=0, lineterm=""):
        if line.startswith("-") and not line.startswith("---"):
            before_line = line[1:].strip()
        elif line.startswith("+") and not line.startswith("+++"):
            after_line = line[1:].strip()
            if before_line:
                break

    if not before_line:
        raw_lines = source.splitlines()
        if 1 <= candidate.line <= len(raw_lines):
            before_line = raw_lines[candidate.line - 1].strip()
    if not after_line:
        after_line = candidate.operator

    return mut_norm + "\n", before_line, after_line


def _resolve_python_executable(repo_root: Path) -> str:
    for candidate in (
        repo_root / ".venv" / "Scripts" / "python.exe",
        repo_root / ".venv" / "bin" / "python",
        repo_root / "venv" / "Scripts" / "python.exe",
        repo_root / "venv" / "bin" / "python",
    ):
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def _copy_repo_to_temp(repo_root: Path, dest_dir: Path) -> None:
    def _ignore(directory: str, names: list[str]) -> set[str]:
        ignored = set()
        for name in names:
            if name in IGNORED_DIRS or name.endswith(".egg-info"):
                ignored.add(name)
        return ignored

    shutil.copytree(repo_root, dest_dir, ignore=_ignore, dirs_exist_ok=True)


def _has_pytest(py_exec: str, cwd: Path, env: dict[str, str]) -> bool:
    proc = subprocess.run(
        [py_exec, "-m", "pytest", "--version"],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return proc.returncode == 0


def _build_test_command(
    py_exec: str,
    rel_test_paths: list[str],
    use_pytest: bool,
    custom_cmd: str | None,
) -> list[str]:
    if custom_cmd:
        return shlex.split(custom_cmd)
    if use_pytest:
        cmd = [py_exec, "-m", "pytest", "-q", "--tb=no", "-o", "cache_dir=.diffproof_pytest_cache"]
        if rel_test_paths:
            cmd.extend(rel_test_paths)
        return cmd
    if rel_test_paths:
        return [py_exec, "-m", "unittest", *rel_test_paths]
    return [py_exec, "-m", "unittest", "discover"]


def _interleave_candidates(
    candidates: list[MutationCandidate],
    max_mutants: int,
) -> list[MutationCandidate]:
    by_file: dict[str, list[MutationCandidate]] = {}
    for cand in candidates:
        by_file.setdefault(cand.file_path, []).append(cand)

    selected: list[MutationCandidate] = []
    buckets = list(by_file.values())
    idx = 0
    while len(selected) < max_mutants:
        added = False
        for bucket in buckets:
            if idx < len(bucket):
                selected.append(bucket[idx])
                added = True
                if len(selected) >= max_mutants:
                    break
        if not added:
            break
        idx += 1
    return selected


def run_diff_mutations(
    repo_root: Path,
    changed_py_lines: dict[str, set[int] | None],
    mapped_test_files: list[Path],
    max_mutants: int = 30,
    timeout_seconds: int = 8,
    custom_test_cmd: str | None = None,
) -> tuple[list[MutantResult], bool, str | None, str | None]:
    """Run micro-mutations in an isolated temp workspace and return results + baseline status."""
    all_candidates: list[MutationCandidate] = []
    for rel_path, target_lines in sorted(changed_py_lines.items()):
        full_path = repo_root / rel_path
        all_candidates.extend(collect_mutation_candidates(full_path, rel_path, target_lines))

    if not all_candidates:
        return [], True, None, "No mutable Python statements found in diff scope."

    if not mapped_test_files and not custom_test_cmd:
        return [], True, None, "No Python test files discovered to verify mutations."

    candidates = _interleave_candidates(all_candidates, max_mutants=max_mutants)
    py_exec = _resolve_python_executable(repo_root)

    rel_tests: list[str] = []
    for test_path in mapped_test_files:
        try:
            rel_tests.append(test_path.resolve().relative_to(repo_root.resolve()).as_posix())
        except ValueError:
            rel_tests.append(Path(os.path.relpath(test_path, repo_root)).as_posix())

    with tempfile.TemporaryDirectory(prefix="diffproof_") as tmp_name:
        tmp_dir = Path(tmp_name)
        _copy_repo_to_temp(repo_root, tmp_dir)

        env = os.environ.copy()
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{tmp_dir}{os.pathsep}{existing_pp}" if existing_pp else str(tmp_dir)
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        use_pytest = False if custom_test_cmd else _has_pytest(py_exec, tmp_dir, env)
        cmd = _build_test_command(py_exec, rel_tests, use_pytest, custom_test_cmd)

        try:
            baseline_proc = subprocess.run(
                cmd,
                cwd=str(tmp_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=max(timeout_seconds * 2, 15),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return [], False, "Baseline test command timed out.", "Baseline suite timed out."
        except OSError as exc:
            return [], False, f"Failed to start test runner: {exc}", "Test runner error."

        if baseline_proc.returncode != 0:
            snippet = (baseline_proc.stdout + "\n" + baseline_proc.stderr).strip()[:400]
            return [], False, snippet or f"Baseline exited with code {baseline_proc.returncode}.", "Baseline tests failed."

        results: list[MutantResult] = []
        source_cache: dict[str, str] = {}

        for idx, cand in enumerate(candidates, start=1):
            target_file = tmp_dir / cand.file_path
            if cand.file_path not in source_cache:
                source_cache[cand.file_path] = target_file.read_text(encoding="utf-8", errors="replace")
            orig_source = source_cache[cand.file_path]

            built = build_mutated_source(orig_source, cand)
            if built is None:
                continue
            mutated_source, before_snip, after_snip = built

            t0 = time.perf_counter()
            status = "error"
            try:
                target_file.write_text(mutated_source, encoding="utf-8")
                proc = subprocess.run(
                    cmd,
                    cwd=str(tmp_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    check=False,
                )
                status = "survived" if proc.returncode == 0 else "killed"
            except subprocess.TimeoutExpired:
                status = "timeout"
            except OSError:
                status = "error"
            finally:
                target_file.write_text(orig_source, encoding="utf-8")

            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            results.append(
                MutantResult(
                    mutant_id=f"M{idx:03d}",
                    file_path=cand.file_path,
                    line=cand.line,
                    symbol=cand.symbol,
                    operator=cand.operator,
                    before_snippet=before_snip,
                    after_snippet=after_snip,
                    status=status,
                    duration_ms=elapsed_ms,
                    test_targets=rel_tests if not custom_test_cmd else [custom_test_cmd],
                )
            )

    return results, True, None, None
