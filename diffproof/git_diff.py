"""Git diff parsing, changed symbol resolution, and test file discovery."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import re
import subprocess

from diffproof.models import ChangedSymbol, DiffHunk

IGNORED_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".diffproof",
    "dist",
    "build",
    ".eggs",
    ".tox",
    "coverage",
    "htmlcov",
})

JS_TS_EXTENSIONS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
TEST_JS_SUFFIXES = tuple(f".test{ext}" for ext in JS_TS_EXTENSIONS) + tuple(
    f".spec{ext}" for ext in JS_TS_EXTENSIONS
)

HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _run_git(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def detect_repo_root(target: Path) -> Path:
    """Resolve the enclosing git repository root, or fallback to target directory."""
    resolved = target.resolve()
    base_dir = resolved if resolved.is_dir() else resolved.parent
    proc = _run_git(base_dir, ["rev-parse", "--show-toplevel"])
    if proc.returncode == 0 and proc.stdout.strip():
        return Path(proc.stdout.strip()).resolve()
    return base_dir


def get_commit_sha(repo_root: Path) -> str:
    """Return the current short commit SHA, or 'uncommitted' if no HEAD exists."""
    proc = _run_git(repo_root, ["rev-parse", "--short", "HEAD"])
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return "uncommitted"


def _has_head(repo_root: Path) -> bool:
    return _run_git(repo_root, ["rev-parse", "--verify", "HEAD"]).returncode == 0


def _has_parent_commit(repo_root: Path) -> bool:
    return _run_git(repo_root, ["rev-parse", "--verify", "HEAD~1"]).returncode == 0


def parse_unified_diff(diff_text: str) -> list[DiffHunk]:
    """Parse `git diff -U0` output into per-file DiffHunk entries."""
    hunks: list[DiffHunk] = []
    current_file: str | None = None

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("+++ "):
            target = raw_line[4:].strip()
            if target == "/dev/null":
                current_file = None
                continue
            if target.startswith('"') and target.endswith('"'):
                target = target[1:-1]
            if target.startswith("b/"):
                target = target[2:]
            current_file = target.replace("\\", "/")
            continue

        if current_file is None:
            continue

        match = HUNK_RE.match(raw_line)
        if not match:
            continue

        start = int(match.group(1))
        count = int(match.group(2)) if match.group(2) is not None else 1
        if count == 0:
            lines = [start] if start > 0 else []
            end = start
        else:
            lines = list(range(start, start + count))
            end = start + count - 1

        hunks.append(
            DiffHunk(
                file_path=current_file,
                start_line=start,
                end_line=end,
                added_lines=lines,
            )
        )
    return hunks


def _untracked_file_hunks(repo_root: Path) -> list[DiffHunk]:
    proc = _run_git(repo_root, ["ls-files", "--others", "--exclude-standard"])
    if proc.returncode != 0:
        return []
    hunks: list[DiffHunk] = []
    for rel in proc.stdout.splitlines():
        rel_clean = rel.strip().replace("\\", "/")
        if not rel_clean:
            continue
        full_path = repo_root / rel_clean
        if not full_path.is_file():
            continue
        if full_path.suffix != ".py" and not full_path.name.endswith(JS_TS_EXTENSIONS):
            continue
        line_count = max(1, len(full_path.read_text(encoding="utf-8", errors="replace").splitlines()))
        hunks.append(
            DiffHunk(
                file_path=rel_clean,
                start_line=1,
                end_line=line_count,
                added_lines=list(range(1, line_count + 1)),
            )
        )
    return hunks


def _tracked_source_hunks(repo_root: Path) -> list[DiffHunk]:
    proc = _run_git(repo_root, ["ls-files"])
    if proc.returncode != 0:
        return []
    hunks: list[DiffHunk] = []
    for rel in proc.stdout.splitlines():
        rel_clean = rel.strip().replace("\\", "/")
        full_path = repo_root / rel_clean
        if not full_path.is_file() or full_path.suffix != ".py":
            continue
        line_count = max(1, len(full_path.read_text(encoding="utf-8", errors="replace").splitlines()))
        hunks.append(
            DiffHunk(
                file_path=rel_clean,
                start_line=1,
                end_line=line_count,
                added_lines=list(range(1, line_count + 1)),
            )
        )
    return hunks


def collect_diff_hunks(
    repo_root: Path,
    base_ref: str | None = None,
    staged: bool = False,
) -> tuple[list[DiffHunk], str]:
    """Collect changed file hunks from git diff, falling back cleanly when clean or uninitialized."""
    if staged:
        proc = _run_git(repo_root, ["diff", "--cached", "-U0", "--no-color"])
        return parse_unified_diff(proc.stdout), "staged"

    if base_ref:
        proc = _run_git(repo_root, ["diff", "-U0", "--no-color", f"{base_ref}...HEAD"])
        if proc.returncode != 0:
            proc = _run_git(repo_root, ["diff", "-U0", "--no-color", base_ref])
        hunks = parse_unified_diff(proc.stdout)
        return hunks, base_ref

    if _has_head(repo_root):
        proc = _run_git(repo_root, ["diff", "-U0", "--no-color", "HEAD"])
        hunks = parse_unified_diff(proc.stdout) + _untracked_file_hunks(repo_root)
        if hunks:
            return hunks, "working-tree"
        if _has_parent_commit(repo_root):
            commit_proc = _run_git(repo_root, ["diff", "-U0", "--no-color", "HEAD~1", "HEAD"])
            return parse_unified_diff(commit_proc.stdout), "HEAD~1..HEAD"
        return _tracked_source_hunks(repo_root), "HEAD-initial"

    return _untracked_file_hunks(repo_root), "uncommitted"


def _walk_python_symbols(
    node: ast.AST,
    prefix: str,
    symbols: list[tuple[str, int, int]],
) -> None:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.ClassDef):
            cls_name = f"{prefix}.{child.name}" if prefix else child.name
            _walk_python_symbols(child, cls_name, symbols)
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qual = f"{prefix}.{child.name}" if prefix else child.name
            end_line = getattr(child, "end_lineno", child.lineno) or child.lineno
            symbols.append((qual, child.lineno, end_line))
            _walk_python_symbols(child, qual, symbols)


def map_lines_to_python_symbols(
    file_path: Path,
    rel_path: str,
    changed_lines: set[int],
) -> list[ChangedSymbol]:
    """Map changed line numbers in a Python file to enclosing functions/methods."""
    if not file_path.is_file() or not changed_lines:
        return []
    try:
        source = file_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=str(file_path))
    except SyntaxError:
        return []

    raw_symbols: list[tuple[str, int, int]] = []
    _walk_python_symbols(tree, "", raw_symbols)

    grouped: dict[tuple[str, int, int], list[int]] = {}
    for line in sorted(changed_lines):
        enclosing = [sym for sym in raw_symbols if sym[1] <= line <= sym[2]]
        if not enclosing:
            continue
        # Innermost enclosing function/method has smallest span
        innermost = min(enclosing, key=lambda sym: sym[2] - sym[1])
        grouped.setdefault(innermost, []).append(line)

    return [
        ChangedSymbol(
            file_path=rel_path,
            qualname=qual,
            start_line=start,
            end_line=end,
            changed_lines=lines,
        )
        for (qual, start, end), lines in sorted(grouped.items(), key=lambda item: item[0][1])
    ]


def is_python_test_file(path: Path) -> bool:
    """Return True if path matches standard Python test file naming."""
    name = path.name
    if path.suffix != ".py":
        return False
    return name.startswith("test_") or name.endswith("_test.py")


def is_js_test_file(path: Path) -> bool:
    """Return True if path matches standard JS/TS test or spec naming."""
    return path.name.endswith(TEST_JS_SUFFIXES)


def discover_test_files(
    repo_root: Path,
    target_path: Path | None = None,
) -> tuple[list[Path], list[Path]]:
    """Discover Python and JS/TS test files under target_path (or repo_root)."""
    root = (target_path or repo_root).resolve()
    py_tests: list[Path] = []
    js_tests: list[Path] = []

    if root.is_file():
        if is_python_test_file(root):
            py_tests.append(root)
        elif is_js_test_file(root):
            js_tests.append(root)
        return py_tests, js_tests

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in sorted(dirnames)
            if d not in IGNORED_DIRS and not d.endswith(".egg-info")
        ]
        base = Path(dirpath)
        for fname in sorted(filenames):
            candidate = base / fname
            if is_python_test_file(candidate):
                py_tests.append(candidate)
            elif is_js_test_file(candidate):
                js_tests.append(candidate)

    return py_tests, js_tests


def _extract_imported_modules(test_file: Path) -> set[str]:
    try:
        tree = ast.parse(test_file.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:
        return set()

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
                imported.update(alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module)
                imported.update(node.module.split("."))
            for alias in node.names:
                imported.add(alias.name)
    return imported


def _safe_relpath(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return Path(os.path.relpath(path, root)).as_posix()


def map_changed_sources_to_tests(
    repo_root: Path,
    changed_files: list[str],
    all_py_tests: list[Path],
) -> list[Path]:
    """Select Python test files directly changed or importing changed modules."""
    if not all_py_tests:
        return []

    changed_set = {p.replace("\\", "/") for p in changed_files}
    changed_stems: set[str] = set()
    for rel in changed_set:
        if rel.endswith(".py") and not is_python_test_file(Path(rel)):
            path_obj = Path(rel)
            changed_stems.add(path_obj.stem)
            dotted = ".".join(path_obj.with_suffix("").parts)
            changed_stems.add(dotted)

    matched: list[Path] = []
    for test_path in all_py_tests:
        rel_test = _safe_relpath(test_path, repo_root)
        if rel_test in changed_set:
            matched.append(test_path)
            continue
        imported = _extract_imported_modules(test_path)
        if imported & changed_stems:
            matched.append(test_path)

    return matched if matched else all_py_tests
