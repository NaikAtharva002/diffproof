# diffproof

**Diff-scoped test confidence, mock-blindspot, and selective micro-mutation verifier for Python and JS/TS repositories.**

Code coverage tells you which lines executed. Static linters tell you which patterns look suspicious. **`diffproof`** answers the real question on every pull request or AI-generated diff:

> *Do your tests actually fail when the newly changed logic breaks—or are they quietly passing on mocks and weak assertions?*

---

## Why `diffproof`?

- **Diff-scoped micro-mutation (Python):** Extracts changed functions and line ranges from `git diff` (working tree, `--staged`, or `--base <ref>`), creates isolated temporary copies, applies deterministic AST mutations (`CompareFlip`, `BoolOpFlip`, `UnaryFlip`, `BinOpFlip`, `ReturnBoolFlip`), and executes only the mapped tests—completing in seconds instead of waiting on a full-repo mutation sweep.
- **Cross-language AST test-smell & mock-blindspot audit (Python + JS/TS):** Detects zero-assertion tests (`DP001`), over-mocked tests (`DP002`), mock-echo / spy-only assertions (`DP003`), swallowed exceptions (`DP004`), and trivial constant assertions (`DP005`).
- **Zero runtime dependencies:** Built purely on the Python standard library (`>=3.11`)—no heavy runtime footprint or external API calls.
- **CI, SARIF, HTML & SQLite history:** Emits terminal summaries, JSON, SARIF 2.1.0 for GitHub code scanning, self-contained HTML reports, and tracks confidence scores across commits in `.diffproof/history.db`.

---

## Installation

Requires Python 3.11+ (`pytest` optional for running mutation checks on pytest suites).

```bash
git clone https://github.com/NaikAtharva002/diffproof.git
cd diffproof

# Using uv (recommended)
uv venv --python 3.13 .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"   # Windows
# uv pip install --python .venv/bin/python -e ".[dev]"       # macOS/Linux

# Or standard pip
python -m venv .venv
pip install -e ".[dev]"
```

Run via `diffproof` or `python -m diffproof`:

```bash
diffproof --version
diffproof --help
```

---

## Quick Start

```bash
# Audit uncommitted changes + run diff-scoped micro-mutations
diffproof check .

# Audit only staged changes and fail if confidence score < 80
diffproof check . --staged --min-score 80

# Compare current branch against origin/main and export an HTML report
diffproof check . --base origin/main --format html --out diffproof-report.html

# Fast static smell & mock-blindspot scan across Python and JS/TS tests (no mutation)
diffproof smells .

# Mutate all non-test Python files under path (capped by --max-mutants)
diffproof check . --mutate-all --max-mutants 25

# Inspect confidence score history stored in .diffproof/history.db
diffproof history .

# Install a git pre-push gate
diffproof init-hook . --min-score 75
```

---

## Rule Reference

| Rule | Severity | Description |
|---|---|---|
| `DP000` | Error | Syntax error prevented parsing a Python test file |
| `DP001` | Error | Zero-assertion test (no `assert`, `self.assert*`, `pytest.raises`, or `expect`/`assert`) |
| `DP002` | Warning | Over-mocked test (`>= 2` mocks with mock ratio > 70%, or mocks with 0 real calls) |
| `DP003` | Warning | Mock-only or mock-echo assertion (`assert_called*` / `toHaveBeenCalled*` without verifying real outputs) |
| `DP004` | Error | Broad or empty exception swallow (`except Exception: pass` or empty `catch {}`) |
| `DP005` | Warning | Trivial constant identity check (`assert True`, `assert 1 == 1`, `expect(true).toBe(true)`) |
| `DP901` | Warning | Survived micro-mutant in changed production code (SARIF output) |

---

## Configuration (Environment Variables)

See [`.env.example`](.env.example) for optional defaults:

| Variable | Default | Purpose |
|---|---|---|
| `DIFFPROOF_MIN_SCORE` | `70` | Minimum passing Diff Confidence Score (`0–100`) |
| `DIFFPROOF_MAX_MUTANTS` | `30` | Maximum AST micro-mutants evaluated per `check` run |
| `DIFFPROOF_MUTANT_TIMEOUT` | `8` | Per-mutant test command timeout in seconds |
| `DIFFPROOF_DB_PATH` | `<repo>/.diffproof/history.db` | Custom SQLite history ledger path |

---

## CLI Options (`diffproof check`)

- `--base <ref>`: Git base ref to diff against (e.g., `origin/main`).
- `--staged`: Inspect staged changes only.
- `--no-mutate`: Skip micro-mutation and run AST smell analysis only.
- `--mutate-all`: Mutate all non-test Python files under `path` regardless of git diff.
- `--max-mutants <N>`: Maximum mutants to test per run.
- `--timeout <SEC>`: Per-mutant test execution timeout.
- `--test-cmd "<CMD>"`: Custom test command for mutation runs (defaults to `pytest` or `unittest`).
- `--min-score <0-100>`: Exit non-zero (`1`) if score is below threshold.
- `--format text|json|sarif|html`: Output format.
- `--out <FILE>`: Write output to a file instead of `stdout`.
- `--no-history`: Skip recording the run in `.diffproof/history.db`.

---

## Development & Verification

```bash
python -m pytest -v
```

## License

[MIT](LICENSE)
