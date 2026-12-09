# Testing

Tests are the executable contract for SattLint. A behavior change needs a test
that fails without the change, and a bug fix needs a regression test that
captures the failure.

## Running tests

Use the locked environment:

```bash
uv run python -m pytest -q --tb=short -n auto --dist worksteal
```

Or the active virtual environment:

```bash
python -m pytest -q --tb=short -n auto --dist worksteal
```

Focused runs stay serial:

```bash
# One module
python -m pytest tests/app/test_cli.py -q --tb=short

# One owner directory
python -m pytest tests/analyzers -q --tb=short

# One test by name
python -m pytest -q -k "variable_usage"

# Skip slow tests
python -m pytest -q -m "not slow"
```

The full suite is CPU-bound, so the primary commands above use parallel
workers. `worksteal` hands individual tests to idle workers and re-balances as
they drain, which keeps every core busy even when one test module is large.
Focused runs stay serial so a failure is easy to read. Add `-n0` to a full-suite
command to force serial execution when debugging a worker-sensitive failure:

```bash
python -m pytest -q --tb=short -n0
```

Each worker runs its own fixtures, so tests from one module may land on
different workers. The suite's tests are isolated and do not depend on
execution order. Coverage works with the same flags; pytest-cov combines the
worker data before the gate runs. The `ui` marker selects the Textual shell and
the `unit` marker selects the rest, so `-m "not ui"` and `-m ui` can also run
as two separate processes when a runner has spare cores but a short wall-clock
budget.

The suite enforces a 60-second per-test timeout. A stalled test fails rather
than hanging a CI job.

## Markers

| Marker | Use |
| --- | --- |
| `slow` | Long-running tests, deselectable with `-m "not slow"`. |
| `integration` | Tests that spawn a child process or drive the PTY smoke test. |
| `unit` | Focused unit tests. |
| `ui` | Textual shell tests, deselectable with `-m "not ui"`. |
| `parser` | Parser-surface behavior. |
| `analyzer` | Analyzer behavior. |

Markers are strict: an unregistered marker is a configuration error.

## UI snapshots

`tests/app/test_app_textual_snapshots.py` pins the rendered settings views at
80x24 and 120x40. Regenerate a snapshot with `--snapshot-update` only after
reading the rendered diff and confirming the layout change is intended; a bulk
update accepts every change without review. Add a focused geometry assertion
when a new view has important layout behavior that a full SVG diff cannot
describe.

## Test map

| Directory | Owns |
| --- | --- |
| `tests/analyzers/` | Analyzer rules, registry invariants, architecture guards, cross-analyzer suites. |
| `tests/app/` | CLI routing, headless payloads, Textual shell, menus, analysis workflows, configuration UI. |
| `tests/cache/` | Cache keys, integrity, resilience, payload classes. |
| `tests/change_review/` | Semantic diff, normalization, review generation. |
| `tests/core/` | Semantic snapshot, symbol table, type graph, call signatures, syntax, profiling, origin matching. |
| `tests/corpus/` | Analyzer, workspace, and project corpus families, crash sweeps, production imports. |
| `tests/graphics/` | Graphics companion paths, PictureDisplay assets and runtime. |
| `tests/models/` | Issue model records. |
| `tests/project/` | Project I/O, parser adapter, graph invariants, migration, string capacities, failure state. |
| `tests/reporting/` | Report rendering and labels. |
| `tests/runs/` | Run store behavior. |
| `tests/validation/` | Shared validation spans, notices, and error policy. |
| `tests/helpers/` | Shared test support. Not a test suite itself. |
| `tests/fixtures/` | SattLine samples, projects, corpus inputs, analyzer guardrail fixtures, parser surface fixtures. |

Cross-cutting guard suites:

- `tests/test_dependency_guard.py` checks layering and parser import boundaries.
- `tests/test_casefolding_guard.py` checks case-insensitive comparison rules.
- `tests/test_suite_runtime.py` checks the UI block boundary used by the shared test session.
- `tests/test_corpus_analyzers.py` exercises one analyzer over one corpus target.
- `tests/corpus/test_workspace_corpus.py` runs every selectable analyzer over a
  single-file workspace fixture and asserts exact counts.
- `tests/corpus/test_project_corpus.py` loads a multi-unit `.slproj` through the
  production pipeline and asserts exact counts per target.
- `tests/analyzers/test_cross_unit_resolution.py` checks module-type selection
  across library boundaries, including private and ambiguous names.

## Choosing the first check

Start with the owning suite:

| Change | First check |
| --- | --- |
| CLI routing or argparse | `tests/app/test_cli.py` |
| Headless commands and JSON | `tests/app/test_cli_headless.py` |
| Analysis workflow | `tests/app/test_analysis_*.py` |
| Textual shell | `tests/app/test_app_textual*.py` |
| Analyzer rule | `tests/analyzers/test_<rule>.py` |
| Analyzer registry invariants | `tests/analyzers/test_analyzer_guardrails.py` |
| Project or configuration loading | `tests/project/` and `tests/app/test_cli_config.py` |
| ICF or graphics | `python -m pytest -k "icf or graphics"` |
| Cache keys or cache integrity | `tests/cache/` |
| Change Review | `tests/change_review/` |
| Semantic snapshot or resolution | `tests/core/` |
| Corpus analyzer or cross-unit resolution | `tests/corpus/` and `tests/analyzers/test_cross_unit_resolution.py` |
| Run store | `tests/runs/` |

Then widen to Ruff, Pyright, and the full suite.

## Fixtures

Fixtures are public and must stay safe to publish:

- use synthetic names;
- do not include customer names, private paths, or internal identifiers;
- keep a fixture minimal enough to explain the behavior it proves;
- prefer a named fixture over a large inline source string when the test is
  about analyzer behavior;
- add a corpus case when a parser or analyzer regression needs realistic shape.

Useful fixture groups:

- `tests/fixtures/sample_sattline_files/` for broad sample programs and
  libraries;
- `tests/fixtures/projects/` for `.slproj` variants such as standard and custom
  string capacities;
- `tests/fixtures/corpus/` for corpus inputs and manifests, including the
  `project/` tree of multi-unit `.slproj` fixtures;
- `tests/fixtures/analyzer_guardrails/` for analyzer invariant cases;
- `tests/fixtures/parser_surface/` for parser API shape checks.

## Test helpers

Shared helpers live in `tests/helpers/`. They cover:

- stubs for parser and application seams;
- project fixtures;
- Textual support;
- variable and access contract support;
- graphics attachment support;
- Change Review support.

A helper that is used by two suites belongs in `tests/helpers/`, not copied
between test modules.

## Coverage

CI enforces 100% line and branch coverage on the Linux gate. There is no
rounded floor: the gate fails on a single missed line or branch. Code that
cannot run in the measured environment must be in the coverage exclusion
register with a reason. Coverage is necessary but not sufficient: a test that
executes a line without asserting behavior does not prove the contract.

## Fuzzing

SattLint owns two input readers that are fuzzed with Atheris:

| Target | Reader | Format |
| --- | --- | --- |
| `scripts/fuzz/icf_fuzzer.py` | ICF decoding and parsing | `.icf` |
| `scripts/fuzz/graphics_fuzzer.py` | Graphics validation | `.g` / `.y` |

The fuzzers do not target the external parser grammar; that package owns its own
fuzzing. A crash in a SattLint-owned reader is a real failure.

Local run:

```bash
python -m pip install -e ".[fuzz]"
python scripts/fuzz/icf_fuzzer.py -runs=100000 -max_len=4096
python scripts/fuzz/graphics_fuzzer.py -runs=100000 -max_len=4096
```

Atheris requires Linux and Python 3.11 or newer; CI runs bounded smoke runs on
Linux x86_64.

## Related pages

- [Development](development.md)
- [CI and release](ci-and-release.md)
- [Documentation maintenance](documentation.md)
