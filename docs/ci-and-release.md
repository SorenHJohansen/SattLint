# CI and Release

GitHub Actions is the trust boundary. A pull request runs the full gate, `main`
runs the same gate on every push, and a release tag runs the gate again before
publishing. Supported interpreters are Python 3.13 and 3.14; supported
desktop platforms are Linux and Windows.

## Workflows

| Workflow | Trigger | Purpose |
| --- | --- | --- |
| `ci.yml` | Pull request, push to `main`, manual, reusable call | Lint, type-check, covered tests on 3.13, non-UI tests on 3.14, benchmark ratios, fuzz, dependency audit, docs checks, packaging on 3.13 and 3.14. |
| `publish.yml` | `v*` tag or manual dispatch | Run the release gate, build with a fixed `SOURCE_DATE_EPOCH`, verify the exact archive contents, install and analyze both the wheel and the sdist in clean environments, checksum the validated files, and publish those files to PyPI. |
| `scorecard.yml` | Weekly schedule and push to `main` | OpenSSF supply-chain analysis. |

## CI jobs

### Linux gate

1. Check out the repository.
2. Install Python 3.13.
3. Install `uv` with a cache keyed by `uv.lock`.
4. Install the locked development environment.
5. Run Ruff lint.
6. Run Ruff format check.
7. Run Pyright on production code and tests.
8. Run the release state check; for a tag, verify the tag matches the package
   version.
9. Run the pre-commit hygiene hooks, skipping the hooks already run directly.
10. Run the full pytest suite with line-and-branch coverage and a 100 percent
    floor. The reviewed [coverage exclusion register](coverage-exclusions.md)
    names any branch the gate does not measure.
11. Build a wheel, install it into a clean virtual environment, and smoke the
    package version, the UI import, and the CLI entry point. The packaging
    matrix below proves the wheel and the sdist on both supported interpreters;
    this step is the quick 3.13 smoke inside the gate.

### Python 3.14 lane

Runs the non-UI pytest selection (`-m "not ui"`) on Python 3.14. The covered gate
stays on 3.13, so the suite is measured once, while the 3.14 lane proves the
other supported interpreter runs the same tests. Textual shell tests are
excluded because they need the UI event loop and already run on the covered
lane.

### Windows gate

Runs the same lint, format, type, test, and clean-wheel smoke path on Windows.
It does not run the 100 percent coverage gate or the fuzz jobs.

### Packaging matrix

Runs on Python 3.13 and 3.14. Each job:

1. Sets `SOURCE_DATE_EPOCH` to a fixed instant.
2. Builds the wheel and the sdist twice. The wheel is compared byte for byte,
   so a build that embeds wall-clock time fails the job. The sdist backend
   stamps its archive metadata with the build instant, so the two sdists are
   compared by member names and member bytes instead.
3. Runs `twine check` over both artifacts.
4. Installs the wheel and the sdist into separate clean virtual environments.
   Each install must run `python -m sattlint --version`, `sattlint --help`,
   load the packaged assets byte for byte, and analyze a generated draft
   project (`project init`, one small `.s` unit, `analyze --format json`)
   exiting 0 or 1 with exactly one target.
5. Requires both archives to carry exactly `sattlint/assets/__init__.py`,
   `sattlint/assets/sqhj`, and `sattlint/ui/app_textual.tcss`, and no tests,
   docs, scripts, workflow files, benchmarks, or generated egg-info beyond the
   `SOURCES.txt` member setuptools appends to the sdist. The sdist carries the
   same assets under `src/`, plus `PKG-INFO`, `pyproject.toml`, `README.md`,
   `LICENSE`, and `CHANGELOG.md`.
6. Checks the archive contents from `scripts/check_release_artifacts.py`, so
   the wheel and the sdist are validated by the same rules the publish
   workflow later applies.

### Benchmark

Runs the deterministic `bench/` harness on the shared Linux runner for every
pull request and `main` push. The merge gate is ratio-based: the limits are the
`RATIO_LIMITS` mapping in `bench/run_benchmark.py`, covering warm over cold,
saved over unsaved, parser-cache-warm loads with reports bypassed over cold,
target-count scaling, per-line cost, and one-unit edit over warm. The harness
measures five scenarios: `small`, `large`, `dense`, `closure`, and `edit`. The unsaved `cold`, `warm`, `no_cache`, and `refresh_ast` modes pass
`--no-save`; the persisted `saved` and `edit` modes deliberately omit it,
because they measure the default stored path that persists the run record and
history sidecars. Ratios pair samples from the same repetition and take the
median of those ratios instead of dividing samples from different iterations.
Each measured scenario records wall time, peak RSS, structural counts, and cache
entries and payload bytes. The job also runs the harness self-check, which
proves each synthetic ratio regression, the cache-state command flags, the
fixture gates, the structural-fixture evaluator, and the optional absolute
evaluator reject failures.

The same job analyzes the committed branch-heavy performance corpus and gates
peak RSS, wall time, and each analyzer's share of analyzer time. The fixture
contains sequential branch, SFC, and record-field latch units, so a
path-frontier regression fails the RSS or wall-time ceiling, and one analyzer
that becomes slow while the rest stay flat fails its share of
`bench/analyzer_budget.json`. The analyzer registry, the generated benchmark
list, the fixture projects, and the budget must name the same set, so a new
analyzer cannot silently stay outside the gate.

It also analyzes the committed library-only project cold and warm, because a
library target can carry a much larger branch frontier than any single program.
Each run is bounded at 256 MB peak RSS and 30 seconds, which is several times
the measured 63 MB cold peak and 2 second cold run.

The default structural fixture gate generates a large project with 600
module-type definitions, 600 record definitions, 4,800 concrete contexts,
14,400 mapping links, and two graphics companions. It runs in every CI
benchmark job and gates structure floors together with hard peak-RSS and
wall-time ceilings for analyze, `inspect modules`, `inspect mappings`, and a
startup cache-readiness probe that reports parser cache diagnostics without
eagerly loading targets. See
[Development](development.md#structural-fixture) for the local options and
calibration. The optional local absolute baseline comparison remains separate;
it needs an explicit `--baseline PATH` recorded on the same fixed machine and
never runs in CI.

### Fuzz smoke

Runs the ICF and graphics fuzz targets on Linux x86_64 with a bounded run count
and a time limit. A crash in a SattLint-owned reader fails the job.

### Dependency audit

Runs `pip-audit` against the locked dependency set.

### Docs

1. Runs markdownlint over the configured Markdown files.
2. Runs `scripts/check_docs.py`.

The docs checker validates:

- every relative link target exists;
- every relative anchor resolves to a heading in the target Markdown file;
- every Markdown file under `docs/` is linked from `docs/README.md`.

Markdown style and documentation reachability are part of the required gate, so
a broken link cannot merge.

## Local equivalents

```bash
python -m pre_commit run --all-files
python -m ruff check .
python -m ruff format --check .
python -m pyright src/sattlint tests
python -m pytest -q --tb=short
python scripts/check_docs.py
```

Run markdownlint through pre-commit when the hook is installed, or through the
same markdownlint configuration used by CI.

## Distribution contents

`MANIFEST.in` gives the source distribution an explicit policy:

- included: `CHANGELOG.md`, `LICENSE`, `README.md`, the package sources under
  `src/sattlint`, and the packaged assets including `app_textual.tcss`;
- excluded: `tests/`, `docs/`, `scripts/`, `bench/`, `.github/`, and generated
  `egg-info` files. Setuptools appends `src/sattlint.egg-info/SOURCES.txt`
  after the manifest runs; that file is the only `egg-info` member in the
  archive.

The wheel carries the same package and asset set through
`[tool.setuptools.package-data]`. The packaging matrix installs the sdist as
well as the wheel, asserts the wheel carries the stylesheet and package assets,
and fails when either archive would ship an incomplete install. The build
backend is pinned in `[build-system]` so the wheel comparison measures the
project, not a backend release that happened between two builds.

## Versioning

SattLint uses calendar versioning:

```text
vYYYY.M.number
```

`YYYY` is the year, `M` is the month, and `number` is the release count within
that month. The package version is single-sourced from
`src/sattlint/__version__.py` and read dynamically by `pyproject.toml`.

### Release state

On a `v*` tag the gate fails unless `CHANGELOG.md` has
`## [<version>] - <date>` for the package version. `[Unreleased]` may be empty
once the version is dated. A skipped release number is recorded in the preamble
of the next dated section.

## Release checklist

1. Confirm `main` is clean and fully merged.
2. Run the full local gate.
3. Confirm `CHANGELOG.md` has a dated entry for the release and that the
   unreleased block is empty.
4. Confirm `sattlint --version` reports the intended version.
5. Confirm `python -m build` and `python -m twine check dist/*` pass, and that
   two builds with the same `SOURCE_DATE_EPOCH` produce an identical wheel and
   identical sdist member contents.
6. Confirm documentation matches the shipped commands, paths, exit codes, and
   configuration.
7. Confirm the release commit is an ancestor of `main`.
8. Tag the commit:

   ```bash
   git tag vYYYY.M.number
   git push origin vYYYY.M.number
   ```

## Publish workflow

The release gate runs `ci.yml`, and the build job checks the tag ancestry and
that a tag version has a dated changelog section. The build uses the same fixed
epoch as packaging. A separate validate job downloads the built archives,
rechecks their contents, installs and analyzes both archives, and records
`SHA256SUMS`. The publish job verifies those checksums before uploading the
exact validated files.

1. Runs `ci.yml` as the release gate.
2. Checks that the package version matches the tag, or the expected version
   supplied to a manual dispatch.
3. For a tag, checks that the tagged commit is an ancestor of `main`, so a tag
   on a side branch cannot publish code that never passed the main gate.
4. For a tag, or a dispatch with an expected version, requires a dated
   `CHANGELOG.md` section for that version.
5. Builds the source distribution and wheel with the fixed
   `SOURCE_DATE_EPOCH`, runs `twine check`, and verifies the exact archive
   contents.
6. Uploads the unvalidated distributions, then a separate validate job
   downloads them, rechecks the contents, installs each archive into a clean
   environment, analyzes a generated draft project, and records
   `checksums/SHA256SUMS`.
7. The publish job downloads the validated artifact, verifies `SHA256SUMS`,
   and publishes those exact files to PyPI through trusted publishing when the
   trigger is a `v*` tag.

A workflow-level concurrency group serializes every publish run and never
cancels an in-progress publish. A manual dispatch builds and validates without
publishing. Re-running a publish fails when the version already exists; it never
reports a false success.

## Environment protection

The `pypi-release` environment is restricted to tags matching `v*`. A release
tag ruleset blocks moving or deleting an existing release tag. Re-check both
settings after a repository transfer or environment rename.

## Post-publish verification

- `pipx install sattlint` or `pipx upgrade sattlint` succeeds.
- `sattlint --version` reports the released version.
- `sattlint --help` lists the documented commands.
- `sattlint analyzers list` works without a project.
- The GitHub Release is created manually from the tag, using the changelog
  entry as release notes.

## Related pages

- [Testing](testing.md)
- [Development](development.md)
- [Documentation maintenance](documentation.md)
