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

The benchmark harness is invoked directly or through the CI benchmark job; it
is not a pytest plugin. It generates deterministic SattLine projects in a
temporary directory, runs the real `sattlint analyze` command in a subprocess,
records per-mode wall time and peak RSS plus cache statistics, and evaluates
paired within-run ratios over five scenarios. A separate stress regression test
under `tests/bench/` also runs the production CLI against a structural project
during the full pytest suite:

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
- `no_cache`: `--no-cache` after cold, so parser per-file cache reuse is
  exercised while report reuse is bypassed.
- `refresh_ast`: `--no-cache --refresh-ast` after cold, so the parser per-file
  cache is warm and the cached-target shortcut is bypassed.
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
record definitions, concrete contexts, mapping links, unique mapping links,
graphics companions, and expected findings.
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
`--max-ratio NAME=VALUE` to tighten one limit for a local experiment. Add
`--post-adoption` to run the parser-system scenarios as part of the same
measurement and include them under `post_adoption` in the JSON output.

### Post-adoption scenarios

`python -m bench.post_adoption` measures parser-system costs in isolated
subprocesses with a private temporary cache root. It runs:

- generated many-instance fan-out analysis;
- filtered `inspect modules`, `mappings`, `symbol`, and `references` commands;
- a semantic `inspect calls` query that does not build the references family;
- Change Review generation for a generated official/draft pair;
- parser AST cache cold and warm inspect loads, reporting cache entries, bytes,
  hits, and misses.

The command supports `--json-out PATH`, `--keep-work-dir`, `--timeout SECONDS`,
and `--self-check` for validating scenario shapes without running them.

### Structural fixture

Every default benchmark run generates a structural project with 2 layers, 1
unit per layer, 4 top-level instances per type, 3 nested instances, 300 types
per unit, and 2 graphics companions. That is 600 module-type definitions, 600
record definitions, 4,800 concrete contexts, 14,400 mapping links, and 1,800
unique mapping links. The gate requires at least 400 module-type definitions,
400 record definitions, 3,000 concrete contexts, 3,000 mapping links, 1,000
unique mapping links, and 2 graphics companions.

The same gate runs three analyze modes (`cold`, `no_cache`, `warm`),
`inspect modules`, `inspect mappings`, and a startup cache-readiness probe in a
fresh HOME and XDG tree. Each analyze run must pass its correctness check and
stay within 1,024 MB peak RSS and 120 seconds; each inspect command must stay
within 1,024 MB peak RSS and 45 seconds; and the startup probe must stay within
1,024 MB peak RSS and 15 seconds while reporting that no target load occurred.
The generated result records the structural counts, per-mode and per-service
peak RSS and wall time, cache entries and payload sizes, and every gate result
under `large_fixture`.

Tune the shape or ceilings locally with `--large-layers`,
`--large-units-per-layer`, `--large-instances-per-unit`,
`--large-nested-instances`, `--large-types-per-unit`,
`--large-body-repetitions`, `--large-graphics-companions`,
`--large-max-rss-mb`, `--large-max-seconds`,
`--large-inspect-max-seconds`, and `--large-startup-max-seconds`:

```bash
uv run python -m bench.run_benchmark --repeats 1 --json-out /tmp/benchmark-structural.json
```

### Ratios are the merge gate

Shared runners vary in CPU, load, and neighbours, so an absolute wall-clock
limit would flake. The merge gate evaluates paired samples per repetition
(`numerator[i] / denominator[i]`) and takes the median of those ratios instead
of dividing medians from different samples. The limits are the `RATIO_LIMITS`
mapping in `bench/run_benchmark.py`:

| Ratio | Limit | Catches |
| --- | --- | --- |
| `warm_over_cold` | 0.35 | Report cache not used on the second run. |
| `saved_over_unsaved` | 3.0 | A stored run rebuilding the graph the fast path avoids. |
| `refresh_over_cold` | 0.98 | Parser per-file cache not reused during a load with report reuse bypassed. |
| `graph_warm_over_cold` | 0.98 | Parser per-file cache rejected or bypassed with report reuse off. |
| `large_over_small` | 6.0 | Superlinear scaling with the target count. |
| `per_line_cost` | 2.0 | Superlinear scaling with the unit size. |
| `edit_over_warm` | 6.0 | A one-unit edit invalidating the whole cache. |

Local `--repeats 1` calibration on the default scenarios measured worst-case
`refresh_over_cold` and `graph_warm_over_cold` ratios near 0.90; losing the
parser cache moves both toward 1.0. Ratios are recomputed from the current run
on every CI run, so CI needs no checked-in timing baseline. A uniform slowdown
keeps every ratio stable, so the structural fixture's absolute RSS and
wall-clock ceilings catch it in CI; the optional absolute comparison below is
the local signal across the ratio scenarios.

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
   description, module, entrypoint, category, scope, slow when measured slower,
   default severity, report cache version, and the kind keys it can emit. The
   registry derives the runnable, catalogue, and delivery metadata from that
   declaration.
4. Add a curated severity and optional label for each emitted kind in
   `src/sattlint/findings/kinds.py`, or rely on the template's
   `default_severity` when the kind has no entry.
5. Add a focused owner test and a minimal fixture.
6. Update [Analyzers](analyzers.md) and any project examples that list keys.
7. Run the analyzer architecture tests.

The template's `version` is part of the report cache key. Bump it in the same
change that alters the analyzer's findings; the analyzer cache-version test
fails when the implementation digest moves without a version change.

### Analyzer plugins

Codebase-specific analyzers live in a separate installed Python distribution.
SattLint discovers that distribution through the `sattlint.analyzers` entry
point group and merges its analyzers into the same registry, catalogue,
execution loop, report cache, finding model, and shared analysis artifacts as
the built-in analyzers.

Register one callable that declares every analyzer in the plugin:

```python
from sattlint.analyzers.plugin import (
    FindingKindMetadata,
    register_analyzer,
    shared_artifact,
    shared_variable_analysis,
)


def register() -> None:
    @register_analyzer(
        key="my-check",
        version="1.2.0",
        name="My check",
        description="Checks a codebase convention.",
        category="heuristic",
        scope="per-target",
        kinds=("my-check.violation",),
        kind_metadata={"my-check.violation": FindingKindMetadata("warning", "Convention violation")},
    )
    def my_check(context):
        artifacts = shared_variable_analysis(context)
        ...
        return report
```

Expose it from the plugin package's `pyproject.toml`:

```toml
[project.entry-points."sattlint.analyzers"]
my-check = "my_package:register"
```

Contract:

- the entry point must point to a zero-argument callable that registers one or
  more analyzers before it returns;
- `register_analyzer` requires a non-empty report cache `version` keyword
  argument, and that version changes when the analyzer's findings change;
- `category` is `correctness`, `heuristic`, or `style`; `scope` is `per-target`
  or `per-run`;
- `slow=True` marks an analyzer as expected to take noticeably longer than a
  plain check. The marker appears in listings, plugin metadata, and the Analyze
  view without changing selection or report cache keys;
- the analyzer key must be non-empty and must not collide with a built-in
  analyzer or another plugin analyzer (matched case-insensitively);
- every kind listed in `kinds` is registered for the analyzer. Kinds named in
  `kind_metadata` must also appear in `kinds`, and kinds without metadata use
  the analyzer's `default_severity`. Plugin kinds and labels must not collide
  with built-in or other plugin kinds, and a plugin finds its per-kind severity
  and label through the same finding-kind table as built-in analyzers;
- entry points are discovered once per process in
  `(distribution_key, entry_point_name, entry_point_value)` order, and a
  broken entry point is recorded as a failure with its partial registrations
  rolled back instead of being skipped;
- plugin analyzers run in every process that needs the catalogue, including the
  interactive shell's analysis child process, because discovery happens in the
  registry rather than in a wrapper;
- selection stays explicit through `--analyzer` or the project `analyzers`
  list, and `sattlint analyzers list` shows installed plugin analyzers.

Plugin analyzers use the same per-target shared data as built-in analyzers.
`shared_variable_analysis(context)` returns the memoized variable-analysis
foundation that the `variables` analyzer builds.
`shared_published_variable_analyzer(context)` returns the fully-run variable
analyzer when one has published usage facts for the target.
`iter_shared_modulecodes` walks the shared module-code index.
`shared_artifact(context, key, build_fn)` memoizes one named artifact on the
target's shared holder for reuse across built-in and plugin analyzers. Each
value is scoped to one target and never persisted.

Plugin settings live under a plugin-named namespace in the configuration:

```toml
[analysis.plugin_settings.my-package]
max_nesting = 3
```

Read them with `plugin_settings(context, "my-package")`. The table is validated
as JSON-compatible data and is part of the analyzer settings fingerprint in the
report cache key.

### Plugin management

The Textual Plugins view and the supporting `sattlint.plugins` package manage
external plugin distributions in the active Python environment. The lifecycle
has four separate concepts:

- **Installation:** which plugin distributions exist in the interpreter
  environment. Managed through the Plugins view from a local source directory
  or Git repository URL, or through an installer directly.
- **Activation:** which installed distributions are enabled and load
  successfully. Disabled distributions are recorded in user-level
  `plugins.json` next to `config.toml`, never in `.slproj`.
- **Selection:** which analyzers the open configuration selects in `analyzers`.
- **Configuration:** values under `[analysis.plugin_settings.<namespace>]`.

A project file never installs, activates, removes, or loads a plugin. The
manager refuses system and externally managed Python environments, protects
SattLint and its runtime dependency closure from dependency changes, verifies
new installations in a short-lived subprocess, and requires a restart after
environment or activation changes. SattLint does not check for plugin updates
or update installed plugins automatically. To update a plugin, install the new
version again from its source directory, Git URL, or package requirement. The
disabled plugin record keeps the analyzer and settings metadata that was
available when it was disabled, so a plugin installed outside the Plugins view
still keeps its analyzers and settings namespaces after a restart.
Installation and verification are not a security sandbox: plugins are
third-party Python code and may execute during installation and loading. See
[Interactive UI](interactive-ui.md#plugins-view).

#### In-process analyzer registration

`register_analyzer` also remains available for tests and embedding. That path
must call the decorator in the process that runs the analysis, before the
catalogue is first built; importing a package is not enough unless it is
registered through an entry point. In-process registrations enter the same
registry and follow the same analyzer contract as plugins.

```python
from sattlint.analyzers.plugin import register_analyzer


@register_analyzer(key="my-check", version="1")
def my_check(context):
    ...
    return report
```

Rules:

- the runnable receives the full analysis context;
- the key must not collide with a built-in analyzer or an existing
  registration;
- the catalog is updated when the registration changes;
- registered analyzers are sorted by canonical key so analyzer order never
  depends on import or discovery order;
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
