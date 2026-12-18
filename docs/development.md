# Development

This page covers local setup, the working rules that shape the codebase, and the
first checks to run when changing SattLint. Test placement and CI details are in
[Testing](testing.md) and [CI and release](ci-and-release.md).

## Requirements

- Python 3.13 or newer.
- Git.
- `uv` for the locked development environment (recommended).
- A SattLine codebase when you need real-target behavior.

## Setup

```bash
git clone https://github.com/SorenHJohansen/SattLint.git
cd SattLint
uv sync --locked --extra dev
```

Use `uv run` for commands so they use the locked environment:

```bash
uv run python -m pytest -q --tb=short
uv run ruff check .
uv run pyright src/sattlint tests
```

The fallback environment is:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

The lockfile is authoritative in CI. Regenerate `uv.lock` with `uv lock` when
you change dependencies and commit it with the change.

## Repository layout

| Path | Contents |
| --- | --- |
| `src/sattlint/` | Product source. |
| `tests/` | Owner suites, regression tests, and fixtures. |
| `scripts/` | Repository tooling, including the docs checker and fuzzers. |
| `bench/` | Opt-in performance harness, pinned unit template, and analyzer budget. |
| `.github/` | Workflows, issue templates, pull request template, and scoped instruction files. |
| `docs/` | Canonical documentation. |
| `pyproject.toml` | Package metadata, dependencies, tool configuration. |
| `mise.toml` | Local tool versions. |
| `uv.lock` | Locked dependency graph. |

## Working rules

### Start from the owning seam

Find the file or symbol that owns the behavior. Change that seam instead of
patching a caller. Widen only when the local check passes.

### Keep changes local

- One concern per pull request.
- Prefer the smallest useful diff.
- Separate refactors from behavior changes.
- Do not delete unfamiliar code without understanding its replacement.
- No placeholder TODOs in merged code.

### Types and data shapes

- Production code, including the Textual shell, is Pyright strict-clean.
- Prefer typed records and dataclasses over dictionaries and tuples.
- Use named attribute access, never positional indexing of a data shape.
- Return typed result objects instead of multi-value tuples.
- Avoid `Any`; when it is unavoidable, keep it at a boundary and document why.
- Dispatch with typed callables, not reflection or attribute-name strings.
- Make invalid states unrepresentable at construction.

The Textual shell is under strict analysis. Textual and Rich are required
dependencies, imported directly, so a missing package fails at import instead
of selecting a degraded mode.

### Case-insensitive identifiers

SattLine unit and module-type names are case-insensitive under the parser's
CP1252 name table. Compare them with the shared `utils.casefolding` helpers,
and use `casefold()` only for plain text that is not a parser-owned name.
Cover mixed-case behavior in tests.

### No silent fallbacks

Failures are explicit and actionable:

- a malformed project is rejected with a message that names the problem;
- a strict validation path raises the first structural error;
- an analyzer failure is recorded, not hidden;
- a cache miss is a miss, not a partially trusted result.

### Shared utilities before local copies

Look for an existing helper in `core/`, `analyzers/shared/`, or `utils/` before
adding a traversal, casefold comparison, or path helper. Extend the shared seam
when it is the right owner.

### File and function size

Prefer focused modules over one large file. Keep a module below roughly 500
lines when practical, treat 800 lines as a hard review trigger, and keep
functions short enough to read in one screen.

### Parser boundary

- The parser is an external package with an exact pin.
- `parser_api.py` is the single import surface for parser symbols.
- Do not add parser logic to SattLint.
- Do not change the parser pin without a deliberate AST migration and a review
  of the conversion layer.

### Documentation

Behavior changes update the page that owns the behavior in the same pull
request. See [Documentation maintenance](documentation.md).

## Local validation ladder

1. Focused test for the touched surface.
2. Ruff lint and format on the touched files.
3. Pyright on the touched files or on `src/sattlint tests`.
4. Pre-commit hygiene.
5. Full suite before pushing.

```bash
python -m pytest tests/<owner>/test_<topic>.py -q --tb=short
python -m ruff check <touched-files>
python -m ruff format --check <touched-files>
python -m pyright src/sattlint tests
python -m pre_commit run --all-files
python -m pytest -q --tb=short
```

See [Testing](testing.md) for the owner-suite map.

## Performance benchmark

The benchmark is opt in and never collected by the pytest suite. It generates
deterministic SattLine projects in a temporary directory, runs the real
`sattlint analyze` command in a subprocess, records per-mode wall time and peak
RSS plus cache statistics, and evaluates paired within-run ratios over five
scenarios:

| Scenario | Shape | Purpose |
| --- | --- | --- |
| `small` | 50 simple units, 40 lines | Baseline size, cache layers, and persisted path. |
| `large` | 200 simple units, 40 lines | Scaling with the target count. |
| `dense` | 50 simple units, 160 lines | Scaling with the line count at a fixed target count. |
| `closure` | Layered parametric libraries | Repeated instances, nested types, repeated and field-prefixed mappings. |
| `edit` | 50 simple units | A stored run after one unit's source changed. |

The explicit modes separate cache states:

- `cold`: first cache-enabled unsaved run in the fresh tree.
- `warm`: second unsaved run with reusable analyzer reports.
- `no_cache`: `--no-cache` after cold, so graph cache reuse is exercised while
  report reuse is bypassed.
- `refresh_ast`: `--no-cache --refresh-ast` after cold, so the parser per-file
  cache is warm, the graph cache is bypassed, and the graph is rebuilt.
- `saved`: second stored run in the tree, priming the first stored run so the
  run record and history sidecars exist.
- `edit`: stored run after one generated unit changed.

Every repetition gets a fresh `HOME` and fresh XDG cache, config, data, and
state directories, so user configuration and stale cache generations never
participate. The generated simple project uses `bench/unit_template.s`; the
parametric closure project uses `--closure-layers`,
`--closure-units-per-layer`, `--closure-instances-per-unit`,
`--closure-nested-instances`, and `--closure-types-per-unit`. The generated
sources and project file are byte-identical for identical arguments, and each
measured result records structural counts: targets, module-type definitions,
concrete contexts, mapping links, unique mapping links, and expected findings.
The unsaved `cold`, `warm`, `no_cache`, and `refresh_ast` modes pass `--no-save`.
The persisted `saved` and `edit` modes omit it on purpose: they measure the
default path that persists the run record and history sidecars. `saved` is
primed once and then measured, and `edit` is the warm stored run after one
generated unit changes.
Each subprocess has a timeout (180 seconds by default), and the generated
project is removed after a passing run. The harness uses no randomness and makes
no network calls.

The harness also analyzes the committed branch-heavy fixture at
`tests/fixtures/perf_corpus/perf_corpus.slproj` and gates three things:

- peak RSS sampled from `/proc/<pid>/status` `VmHWM` against `--max-rss-mb`
  (512 MB by default);
- wall time against `--max-fixture-seconds` (60 seconds by default);
- each analyzer's ratio of its own time to all other analyzer time against
  `bench/analyzer_budget.json`, with `--analyzer-tolerance` (1.5 by default).

The fixture contains sequential branch, SFC, and record-field latch units, so a
branch-frontier regression that once grew to gigabytes fails the RSS or wall-time
ceiling. The share gate catches one analyzer that becomes slow while the rest
stay flat. The analyzer registry, `BENCHMARK_ANALYZERS`, the fixture projects,
and the analyzer budget must name the same set, so a new analyzer cannot stay
outside the gate. Run `--update-analyzer-budget` after adding or intentionally
retiming an analyzer or after a shared performance change that moves analyzer
shares.

The harness asserts correctness on every measured run: simple generated runs
must reproduce their exact target and finding counts, parametric runs must clear
their structural finding floor without failures, and committed fixture runs must
clear their pinned per-kind finding floors.

A committed library fixture at
`tests/fixtures/perf_corpus/library_targets.slproj` configures only the three
latching library units. The harness runs it once cold and once warm in a fresh
HOME and XDG tree and gates each run against `--max-library-rss-mb` (256 MB) and
`--max-library-seconds` (30 seconds).

```bash
uv run python -m bench.run_benchmark
uv run python -m bench.run_benchmark --repeats 2 --json-out /tmp/benchmark.json
uv run python -m bench.run_benchmark --max-rss-mb 256 --max-fixture-seconds 20
uv run python -m bench.run_benchmark --max-library-rss-mb 192 --max-library-seconds 20
uv run python -m bench.run_benchmark --absolute-budget --baseline /tmp/benchmark-baseline.json
uv run python -m bench.run_benchmark --update-analyzer-budget
uv run python -m bench.run_benchmark --self-check
```

Use `--keep-work-dir` to inspect the generated project after a failure, and
`--max-ratio NAME=VALUE` to tighten one limit for a local experiment.

### Large opt-in fixture

`--large-fixture` adds a generated parametric project designed for a nightly or
local run. The default shape has 3 layers, 2 units per layer, 200 module types
per unit, 1 top-level instance, 1 nested instance, and 80 body repetitions per
type. It reports 1,200 module-type definitions (2,400 record and module type
definitions overall), 2,800 concrete contexts, 8,400 mapping links, and 8,400
unique mapping links. A local parse/index probe with a lightweight per-target
analyzer produced a 101.9 MB (97.2 MiB) cached graph payload per target and
peaked around 1.47 GB RSS in 185 seconds, so the opt-in gate requires the
largest cached AST payload to clear the old 64 MiB ceiling and remain within the
cache entry ceiling, checks structural floors of at least 1,000 definitions,
contexts, mapping links, and unique links, and uses generous 4,096 MB RSS and
1,800 second per-run ceilings. It is never part of the default CI benchmark:

```bash
uv run python -m bench.run_benchmark --large-fixture --repeats 1 --json-out /tmp/benchmark-large.json
```

The generated result records the structural counts, per-mode peak RSS, wall
time, cache entries and payload sizes, and every gate result under
`large_fixture`.

### Ratios are the merge gate

Shared runners vary in CPU, load, and neighbours, so an absolute wall-clock
limit would flake. The merge gate evaluates paired samples per repetition
(`numerator[i] / denominator[i]`) and takes the median of those ratios instead
of dividing medians from different samples. The limits are the `RATIO_LIMITS`
mapping in `bench/run_benchmark.py`:

| Ratio | Limit | Catches |
| --- | --- | --- |
| `warm_over_cold` | 0.30 | Report cache not used on the second run. |
| `saved_over_unsaved` | 3.0 | A stored run rebuilding the graph the fast path avoids. |
| `refresh_over_cold` | 0.90 | Parser per-file cache not reused during a graph rebuild. |
| `graph_warm_over_cold` | 0.65 | AST graph cache rejected or bypassed with report cache off. |
| `large_over_small` | 6.0 | Superlinear scaling with the target count. |
| `per_line_cost` | 2.0 | Superlinear scaling with the unit size. |
| `edit_over_warm` | 6.0 | A one-unit edit invalidating the whole cache. |

Local `--repeats 1` calibration on the default scenarios measured a worst-case
`refresh_over_cold` of about 0.79 and `graph_warm_over_cold` of about 0.45;
losing the parser cache moves refresh toward 1.0, and losing the graph cache
moves graph-warm toward the refresh ratio. Ratios are recomputed from the
current run on every CI run, so CI needs no checked-in timing baseline. A
uniform slowdown keeps every ratio stable, so ratios alone do not catch it; the
optional absolute comparison below is the local signal for that case.

### Optional absolute comparison

`--absolute-budget` is an optional local check, not part of CI. It needs an
explicit `--baseline PATH`, recorded on the same fixed machine, and fails when a
median grows by more than 25 percent or the baseline metadata no longer matches.
Write or refresh one on a fixed machine with `--update-baseline --baseline PATH`:

```bash
uv run python -m bench.run_benchmark --update-baseline --baseline /tmp/benchmark-baseline.json
uv run python -m bench.run_benchmark --absolute-budget --baseline /tmp/benchmark-baseline.json
```

The harness refuses to write a baseline that fails the ratio gate.
`--allow-baseline-mismatch` relaxes only the metadata check for a local
investigation; it never relaxes the ratio gate or a missing mode. Absolute times
are only comparable on identical hardware, so do not commit these numbers as a
CI gate.

## Adding an analyzer

The registry is the single rule catalog.

1. Write the analyzer as a `run(context) -> Report` callable with a thin public
   `analyze_*` entry point.
2. Put implementation on a class or focused helper modules.
3. Add one `AnalyzerSpecTemplate` in
   `src/sattlint/analyzers/_registry_spec_templates.py` with key, name,
   description, module, entrypoint, category, scope, default severity, report
   cache version, and the kind keys it can emit. The registry derives the
   runnable, catalogue, and delivery metadata from that declaration.
4. Add a curated severity and optional label for each emitted kind in
   `src/sattlint/findings/kinds.py`, or rely on the template's
   `default_severity` when the kind has no entry.
5. Add a focused owner test and a minimal fixture.
6. Update [Analyzers](analyzers.md) and any project examples that list keys.
7. Run the analyzer architecture tests.

The template's `version` is part of the report cache key. Bump it in the same
change that alters the analyzer's findings; the analyzer cache-version test
fails when the implementation digest moves without a version change.

### In-process analyzer registration

`register_analyzer` is a developer API for tests and embedding, not an
installation mechanism. SattLint does not scan installed distributions for
analyzers, read an entry-point group, or accept a configuration key that loads
one. Installing a package that calls `register_analyzer` therefore does not
activate anything: the import that calls it must run in the same process before
the analyzer catalog is first built.

```python
from sattlint.analyzers.plugin import register_analyzer


@register_analyzer(key="my-check", name="My check")
def my_check(context):
    ...
    return report
```

Rules:

- the runnable receives the full analysis context;
- the key must not collide with a built-in analyzer or an existing
  registration;
- registration must happen before the catalog is first built;
- the catalog is updated when the registration changes;
- registered analyzers are sorted by canonical key so the analyzer order never
  depends on import order;
- a registered report uses the same issue and finding model as a built-in
  analyzer.

## Dependency policy

- Prefer the standard library.
- A new dependency needs a clear reason, a maintenance check, and a security
  review.
- `sattline-parser` is pinned exactly because its AST is a contract.
- Development tools are pinned to avoid formatter and type-checker drift.
- Remove unused dependencies aggressively.

## Pull requests

Before opening a pull request:

- run the focused check for the changed surface;
- run the full gate for source or test changes;
- update docs and the changelog for user-facing behavior;
- fill in the pull request template with commands run and remaining risk;
- keep customer names, private paths, and internal identifiers out of prose,
  fixtures, tests, and commits.

The repository is public. Describe behavior, not origin.

## Related pages

- [Testing](testing.md)
- [CI and release](ci-and-release.md)
- [Documentation maintenance](documentation.md)
- [Architecture](architecture.md)
