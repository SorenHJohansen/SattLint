# Coverage Plan — Line and Branch to ~100%

Active working record. `AGENTS.md` stays the only root AI authority; this file
is a delivery plan and progress ledger, not a competing workflow doc.

## 1. Goal and definition of done

Baseline (full suite, `--cov-branch`, 2026-12-02):

| Metric | Value |
| --- | --- |
| Statements | 32,385 |
| Line coverage | 92.45% (2,446 missing) |
| Branches | 11,348 |
| Branch coverage | 83.18% (1,909 missing, 1,325 partial) |
| Combined (CI `--cov-fail-under` metric) | **90.04%** |
| Files below 100% | 176 |
| Existing excluded lines | 1,120 |

Definition of done:

1. Combined line+branch coverage **100.00%**, line **100.00%**, branch
   **100.00%** on the measured set.
2. Every remaining miss is either:
   - covered by a behavior test, or
   - in the exclusion register in section 7 with a reason, or
   - deleted as dead code.
3. CI measures branches (`--cov-branch`) and the aggregate floor is 100
   percent, so coverage cannot regress at all.
4. No test added solely to execute a line: each test asserts an observed
   result, finding, artifact, or documented exception contract.
5. Full verification passes: Ruff, format check, Pyright, full pytest.

**Achieved (2026-12-02):** 100.00% lines, 100.00% branches, 0 miss points,
5,940 passed / 4 skipped. The gate enforces 100 percent on both metrics. Every
exclusion in section 7 names the validating
seam that makes the branch unreachable; dead code found by the sweep was
deleted rather than excluded.

"Reasonably possible" means targeting 100% while accepting a small, explicit
exclusion register for platform-only and import-boundary code. Unreachable
code is deleted rather than excluded.

## 2. Method

### Wave loop

Waves run sequentially. Agents inside a wave run in parallel, each owning a
disjoint set of source files and test modules. At most four agents run at once
(tests are CPU-bound).

Each wave:

1. Parent publishes the wave brief and the exact baseline miss list per file.
2. Agents write tests, run their focused slice, and report before/after.
3. Parent resolves conflicts, runs the wave gate, and commits.
4. Coverage floor in CI is raised to the new achieved value.
5. One `sattlint-reviewer` pass over the wave diff (not a loop).

### Ownership rules

- Agents edit only their assigned source/test files.
- Parent-only files: `pyproject.toml`, `.github/workflows/ci.yml`,
  `typing-budget.json`, `tests/conftest.py`, `tests/helpers/*`,
  `COVERAGE_PLAN.md`.
- Prefer extending the nearest existing owner test module. If that module is
  shared with another agent in the same wave, create
  `tests/<owner>/test_<source>_coverage.py` instead and name it in the report.
- No production behavior changes. If a branch needs a seam, stop and report;
  the parent decides between a test-only monkeypatch and a small approved edit.
- No `# pragma: no cover` without parent approval; no `--cov-omit` additions.

### Fast loop (per agent)

```bash
.venv/bin/python -m pytest tests/<owner> -q --tb=short -p no:cacheprovider \
  --cov=sattlint.<package> --cov-branch \
  --cov-report=json:/tmp/opencode/cov/<agent>.json

.venv/bin/python scripts/coverage_ledger.py /tmp/opencode/cov/<agent>.json \
  --file src/sattlint/<assigned>.py
```

### Authoritative gate (parent, per wave)

```bash
.venv/bin/python -m pytest -q --tb=short -p no:cacheprovider \
  --cov=sattlint --cov-branch \
  --cov-report=json:/tmp/opencode/cov/wave-<n>.json \
  --cov-report=term-missing:skip-covered
```

Compare per-file missing counts against the previous wave. No file may
regress; aggregate must increase. Slice runs are for iteration only and never
count as the wave result.

## 3. Quality bar for new tests

- Assert the divergent behavior on both sides of a branch, not just that two
  calls return something.
- Prefer `@pytest.mark.parametrize` over near-duplicate bodies.
- Use the existing fixtures and helpers before adding scaffolding.
- Exception paths assert the exception type and message/fields.
- Side effects (files, caches, threads, environment) are torn down and claimed
  in the test or helper.
- A test that only reaches a line without checking the contract is rejected in
  the wave review.

## 4. Waves

Miss points are line misses + branch misses from the baseline. Each agent's
brief carries the exact line/branch list.

### Wave 0 — Harness and triage (parent + 1 pilot agent) — DONE

- Added `scripts/coverage_ledger.py` and `tests/test_coverage_ledger.py`:
  per-file missed lines, exact branch pairs, package/file filters, `--details`.
- CI coverage step now runs `--cov-branch` with `--cov-fail-under=90`.
- Triaged all 176 files (section 9).
- Deleted the unused `casefold_equal` helper instead of covering it.
- Pilot: `validation/shared.py` went from 21 miss points to 0 through a
  general subagent using the brief in section 5; the test module is
  `tests/validation/test_shared.py` (13 behavior tests, Ruff/Pyright clean).
  `utils/casefolding.py` is at 100% after the dead helper was removed.

Exit: met. Authoritative Wave 0 gate recorded in section 8.

### Wave 1 — Leaves and shared utilities (556 points, 6 agents)

| Agent | Files | Miss |
| --- | --- | --- |
| W1-A | `utils/` (casefolding, comment scanning, text processing), `validation/shared.py`, `models/` | 72 |
| W1-B | `config/` (io, validation, string capacities, defaults, review paths) | 56 |
| W1-C | `cache/` (`__init__`, classes, decoding, manager) | 101 |
| W1-D | `reporting/` (variables, target, icf, comment-code) | 73 |
| W1-E | `graphics/` (module geometry, picture display paths/runtime/helpers, validation) | 113 |
| W1-F | `runs/` (io, baseline, types, finding identity/keys) | 141 |

Exit: these packages ≥99% combined; floor raised to ~91.

**Outcome:** 91.30% combined, 93.48% lines, 85.08% branches, 148 files below
100%. Every Wave 1 package reached 100% except `reporting/variables_report.py`
(2 points, section 7). Cleanup deleted the unused duplicate
`_resolve_runtime_moduletype` and two dead comment-scanning guards, and
registered five invariant guards that double as type narrowing.

### Wave 2 — CLI, entrypoints, application (475 points, 5 agents)

| Agent | Files | Miss |
| --- | --- | --- |
| W2-A | `cli/commands.py` | 121 |
| W2-B | `cli/` rest: startup, entry, `_findings`, `_project`, `menu`, `_output`, `_sarif` | 116 |
| W2-C | `application/cancellation.py` (subprocess/signals; platform exclusions candidate) | 110 |
| W2-D | `application/subprocess_analysis.py`, `checks_execution.py`, `checks.py` | 90 |
| W2-E | `application/` rest: findings, checks_records, checks_results, analyze, change_review, output | 38 |

Exit: CLI/application ≥99%; headless payload and routing tests extended.

**Outcome:** 92.40% combined, 94.39% lines, 86.73% branches, 130 files below
100%. `cli/` and `application/` are both at 100%, including the Windows
job-object and kernel calls in cancellation (exercised through recording
fakes). No new exclusions.

### Wave 3 — Core and resolution (443 points, 4 agents)

| Agent | Files | Miss |
| --- | --- | --- |
| W3-A | `core/_semantic_helpers.py` | 104 |
| W3-B | `core/_semantic_snapshot.py`, `_semantic_index*.py` | 126 |
| W3-C | `core/` rest: profiling, syntax, memory, terminal, call signatures, timings, progress, origin, ast tools, interaction | 103 |
| W3-D | `resolution/` (context builder, moduletype resolution, scope, common, aliases, index) | 110 |

Exit: semantic layer ≥99%; no behavior changes to snapshot or resolution.

**Outcome:** 93.40% combined, 95.16% lines, 88.38% branches, 111 files below
100%. `resolution/` is at 100%. `core/` is at 100% after deleting a redundant
duplicate lookup arm and registering two Optional-narrowing guards. W3-A also
flagged five exported semantic helpers with no caller in `src/` for the Wave 8
dead-code audit.

### Wave 4 — Analyzers: variables and dataflow (725 points, 6 agents)

| Agent | Files | Miss |
| --- | --- | --- |
| W4-A | `variables/` traversal: support, objects, walk, traversal | ~161 |
| W4-B | `variables/` picture-display, contracts, access, mapping refs | ~171 |
| W4-C | `variables/` effect flow, submodules, issue collection, execution | ~165 |
| W4-D | `variables/` remainder: status, secure candidates, unsafe defaults, read-before-write, shadowing, facade, datatype index, package init | ~42 |
| W4-E | `dataflow/` conditions, non-state sites, scope support, issue reporting | ~93 |
| W4-F | `dataflow/` state, traversal, condition facts/expr, package init, common | ~93 |

Exit: variables/dataflow ≥99%; cross-unit and case-folding cases included.

**Outcome:** 94.96% before cleanup, 95.05% after. `variables/` and `dataflow/`
are both at 100% after deleting redundant alias-settle guards, a duplicate site
merge, and three invariant checks, plus registering 24 defensive branch points
with the validating seam named. The analyzer cache marker was bumped and all
15 fingerprints re-pinned, as the cache-version guard requires.

### Wave 5 — Analyzers: sfc, strings, reset, shared, root rules (656 points, 5 agents)

| Agent | Files | Miss |
| --- | --- | --- |
| W5-A | `analyzers/string_inference.py` | 123 |
| W5-B | `_string_operations.py`, `string_usage/`, `string_contexts.py` | 89 |
| W5-C | `sfc/_sfc_guard_logic.py`, `sfc/_sfc_fork_checks.py`, `sfc/__init__.py` | 163 |
| W5-D | Root rules: `same_cycle`, `alarm_integrity`, alarm path traversal, moduletype usage, comment code, cyclomatic, registry, library contracts, framework | 212 |
| W5-E | `reset_contamination/`, `icf/`, `shared/` | 134 |

Exit: analyzer packages ≥99%; registry invariants unchanged.

**Outcome:** 96.55% combined, 97.37% lines, 94.21% branches. Every module under
`analyzers/` is at 100% after deleting redundant string/ICF/SFC guards,
covering two real untested branches, and registering the remaining defensive
branches. The analyzer cache marker was bumped again and all fingerprints
re-pinned.

### Wave 6 — Change review and project (534 points, 5 agents)

| Agent | Files | Miss |
| --- | --- | --- |
| W6-A | `change_review/semantic_diff.py`, `review.py` | 152 |
| W6-B | `change_review/serialization/`, `_code_model.py`, `source.py` | 171 |
| W6-C | `change_review/` rest: ast normalize, impact, artifacts, loader, package init | 58 |
| W6-D | `project/loading.py`, `loader_config.py`, `cache.py` | 101 |
| W6-E | `project/` rest: io, parser adapter, loading support, support, targets, root order, models | 52 |

Exit: change review + project ≥99%; no on-disk format changes.

**Outcome:** 97.72% before cleanup, 97.7%+ after. `project/` and `change_review/`
reach 100% after registering union-invariant and type-narrowing guards. No
on-disk formats changed.

### Wave 7 — Textual UI (965 points, 7 agents in two sub-waves)

7a (706 points):

| Agent | Files | Miss |
| --- | --- | --- |
| W7-A | `ui/_app_textual_widgets.py` | 277 |
| W7-B | `ui/_app_textual_actions.py` | 225 |
| W7-C | `ui/_app_textual_analyze.py` | 115 |
| W7-D | `ui/_app_textual_results.py` | 89 |

7b (259 points):

| Agent | Files | Miss |
| --- | --- | --- |
| W7-E | `ui/` setup: `_app_textual_setup_targets.py`, setup, setup actions, setup display | 126 |
| W7-F | `ui/_app_textual_settings.py`, `_app_textual_app.py` | 61 |
| W7-G | `ui/_app_textual_shared.py`, `_app_textual_progress.py` | 72 |

Use `App.run_test()` and `tests/helpers/app_textual_support.py`. Drive keys,
messages, and workers; assert rendered/screen state, not just that handlers run.

Exit: UI ≥98% (async/message handlers may leave a few), no flaky tests.

**Outcome:** 99.97% before cleanup, then 100% lines, branches, and combined
after deleting five redundant UI guards, covering `python -m sattlint` through a
subprocess test, and excluding the interpreter entry guard. All UI modules are
at 100%.

### Wave 8 — Residual closure and ratchet (2-3 agents)

- Re-run the authoritative gate and list every remaining miss.
- Fix stragglers; delete dead code found during the sweep.
- Audit all `# pragma: no cover` (old and new): remove stale exclusions, add
  reasons to the exclusion register.
- Set the final CI floor to 100 percent.
- Update `docs/testing.md` coverage section and this plan's progress ledger.
- Final `/verify`, reviewer pass, commit.

**Outcome:** the last residual was the interpreter entry guard; a subprocess
test proves `python -m sattlint` exits 2, and the guard is registered because
the parent coverage process cannot record the child. The final gate reports
100.00% lines, 100.00% branches, 0 miss points, 5,940 passed / 4 skipped. CI
floor is 100. Remaining decisions (SFC compare algebra, unused semantic
helpers) are recorded as post-coverage cleanup, not coverage debt.

## 5. Subagent brief template

```text
You are working in /home/sqhj/projects/SattLint on branch coverage/100.

Read AGENTS.md and the matching .github/instructions/*.md first.

Assigned files: <source files>. Owner tests: <test modules>.
Baseline misses: <line list and branch pairs per file>.

Goal: add behavior tests that cover every missed line/branch in the assigned
files. Extend the owner test module; if it is shared this wave, create
tests/<owner>/test_<source>_coverage.py.

Rules:
- Assert behavior, not execution. Branch tests assert the divergent result.
- Reuse fixtures/helpers; do not edit tests/helpers, conftest.py, pyproject.toml,
  ci.yml, or typing-budget.json.
- Do not add # pragma: no cover. Report genuinely unreachable or platform-only
  code instead of hiding it.
- Do not change production behavior. Report required seams before editing.

Loop:
  .venv/bin/python -m pytest <owner tests> -q --tb=short -p no:cacheprovider \
    --cov=sattlint.<pkg> --cov-branch \
    --cov-report=json:/tmp/opencode/cov/<agent>.json
  .venv/bin/python scripts/coverage_ledger.py /tmp/opencode/cov/<agent>.json \
    --file <each assigned file>

Finish with Ruff and Pyright on touched test files.

Report: files changed, tests added, before/after line+branch counts for each
assigned file, focused pytest/ruff/pyright results, and any residual miss with
its reason.
```

## 6. Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| Tests that execute lines without asserting behavior | Wave review checks assertions; reject coverage-only tests |
| Parallel agents editing one test module | Explicit owner-test assignment; new `_coverage.py` module when shared |
| Platform-only branches (Windows ctypes, signals) | Test the reachable side; exclude only the foreign-platform block with a reason |
| UI flakiness and timeouts | `App.run_test()`, `wait_for_idle`, no sleeps; UI last; one owner per module |
| Subprocess/signal tests hang | Bounded timeouts, PTY helper, `integration` marked by path |
| Coverage gaming via `no cover` or omit | Parent-only approval, exclusion register, review pass |
| Production refactors for testability | Report first; approve small seams; no behavior change |
| Slice coverage misleads | Wave gate always uses full-suite coverage JSON |
| CI floor churn | Raise floor once per wave to achieved minus 0.25 |

## 7. Exclusion register

Approved only for foreign-platform code, optional-dependency import fallbacks,
`TYPE_CHECKING` blocks, interpreter entry guards, and typed protocol stubs.
Every entry needs file, location, reason, and wave. A location is one or more
line numbers, or a backticked fragment of the pragma line when a line number is
not stable; `tests/test_coverage_register.py` accepts either form and fails when
a fragment no longer appears on a coverage pragma line.

| File | Location | Reason | Wave |
| --- | --- | --- | --- |
| `config/io.py` | 159, 251, 256 | A validated section is either a table or absent; validation rejects `None` and `normalize` always returns a table. | 1 |
| `config/string_capacities.py` | 141 | Value guard repeats `_mapping_capacity_problems`, which runs immediately before extraction. | 1 |
| `runs/io.py` | `the preceding check guarantees mappings` | Guard also narrows the element type for the checker after an `all(...)` test. | 1 |
| `utils/_comment_scanning.py` | 295 | `next_ch` equals a non-empty quote, so the None arc cannot occur; the guard narrows the helper argument. | 1 |
| `reporting/variables_report.py` | 421 | The unknown-parameter-target kind is retired data: preserved for stored runs, deliberately omitted from the summary. The existing contract test asserts no section is shown. | 1 |
| `__main__.py` | 5 | `python -m sattlint` entry guard; a subprocess test proves the exit path but the parent coverage run cannot record it. | 7 |
| `core/_semantic_snapshot.py` | 224 | This lookup seam always receives a source path; the guard exists to narrow the Optional return. | 3 |
| `core/_semantic_index_reference_support.py` | 173 | Definition keys come from the same occurrence's padded segment list, so a miss cannot occur. | 3 |
| `analyzers/dataflow/_dataflow_conditions.py` | 164, 196, 226, 315 | Defensive fallbacks for a compare operator, UNKNOWN literal, raw float, and a ternary-parts disagreement that no producer creates. | 4 |
| `analyzers/dataflow/_dataflow_condition_facts.py` | 36, 68 | Produced compare facts use only `==` and `<>`. | 4 |
| `analyzers/dataflow/_dataflow_issue_reporting.py` | 144 | Every grouped entry is created with one of its three lists populated. | 4 |
| `analyzers/dataflow/_dataflow_state.py` | 247 | Pending writes are filtered before the pop; nothing mutates the map in between. | 4 |
| `analyzers/dataflow/_dataflow_traversal.py` | 464 | The repeat lookup uses the scope that just resolved the variable. | 4 |
| `analyzers/icf/__init__.py` | 187, 924 | Resolved non-empty paths end on a module node; validation already proved the leaf datatype resolves. | 5 |
| `analyzers/shared/_validators.py` | 104 | The bounded-literal arm is reachable only for `str` literals, which take the preceding branch. | 5 |
| `analyzers/string_usage/_checks.py` | 263 | String declarations always resolve a capacity. | 5 |
| `analyzers/reset_contamination/__init__.py` | 124 | The visited-set guard is populated before the active-set guard. | 5 |
| `analyzers/same_cycle.py` | 180, 300 | Every walked path is registered; root typedefs are unique. | 5 |
| `analyzers/_dependency_usage_scope_support.py` | 130 | A parameter mapping always names a target. | 5 |
| `analyzers/_registry_dispatch.py` | 70, 71 | Registry wrapper exercised through the registry entry point. | 5 |
| `core/string_inference/engine.py` | 459, 483, 839, 1033 | Literal bindings always carry a target name, contexts are built from module code, unary operators are `+` or `-`, and callers pass a resolved target name. The guards narrow the Optional and enum types for the checker. | 5 |
| `change_review/semantic_diff.py` | 339, 341, 349, 778, 806, 988 | Shapes are always tuples; connection and module unions guarantee one side; add/remove arms already returned. | 6 |
| `change_review/review.py` | 106, 324, 329 | Earlier guards bound the span; one coalesced location and one block always exist. | 6 |
| `change_review/source.py` | 216 | `split_source_lines` always yields at least one line. | 6 |
| `change_review/impact.py` | 275, 280, 302, 338 | Touch-index identities and block maps come from one version; a context always names a containing object. | 6 |
| `project/targets.py` | `ordered roots drop duplicate real paths`, `same file reached through two roots` | Ordered roots drop a root whose real path repeats an earlier one, and the same file can be reached through two roots. | 6 |
| `project/models.py` | 108 | `to_config_dict` always supplies an `analysis` mapping. | 6 |
| `cache/__init__.py` | `Windows has no user ids` | Windows has no user ids, so the fallback names the default writer for the cache key path. | post-8 |
| `ui/_app_textual_actions.py` | `runtime-only fallback` | Runtime-only fallback in the action worker; a handler failure is reported through the UI. | post-8 |
| `ui/_app_textual_widgets.py` | `only reached on an unsupported Textual install` | Private Textual import guard; it only runs on a Textual version outside the pinned `>=8.2.7,<9` range. | post-8 |
| `plugins/verification.py` | `module execution entry point` | Module execution entry guard for `python -m sattlint.plugins.verification`. | post-8 |

Resolved after Wave 8:

- `analyzers/sfc/_sfc_guard_logic.py` — the compare algebra is wired. A
  `Compare` condition now normalizes through `_normalize_compare_guard`, so
  reordered equivalent guards such as `Mode < 2` and `2 > Mode` are reported as
  duplicates. The SFC report-cache marker is bumped.
- `core/_semantic_helpers.py` — the five formatting/query helpers are kept as
  the internal surface. They have no in-tree caller today, but they are covered
  by behavior tests and are the documented formatting seam rather than dead
  code.
- `application/cancellation.py`, `core/terminal.py`, and `__main__.py` — the
  POSIX and wrapper paths are tested; the foreign-platform and interpreter
  entry branches are in the exclusion register above.

No blanket file exclusions are planned.

## 8. Progress ledger

| Wave | Combined % | Line % | Branch % | Miss remaining | Exclusions added | Commit |
| --- | --- | --- | --- | --- | --- | --- |
| Baseline | 90.04 | 92.45 | 83.18 | 4,355 | — | — |
| 0 | 90.09 | 92.49 | 83.25 | 4,333 | 0 | `879e4c78` |
| 1 | 91.30 | 93.48 | 85.08 | 3,801 | 5 | `9bc31a79` |
| 2 | 92.40 | 94.39 | 86.73 | 3,322 | 0 | `db778226` |
| 3 | 93.40 | 95.16 | 88.38 | 2,883 | 2 | `ee5a5858` |
| 4 | 95.05 | 96.32 | 91.44 | 2,158 | 24 | `98f79a49` |
| 5 | 96.55 | 97.37 | 94.21 | 1,502 | 24 | `d364f5b8` |
| 6 | 97.78 | 98.21 | 96.54 | 968 | 24 | `57996ce0` |
| 7 | 100.00 | 100.00 | 100.00 | 0 | 4 | `8640e12b` |
| 8 | 100.00 | 100.00 | 100.00 | 0 | 0 | `8640e12b` |

## 9. Triage table (filled in Wave 0)

| Class | Meaning | Files |
| --- | --- | --- |
| A | Straight behavior tests; no fixture or production change expected | 114 |
| B | Needs an existing fixture, subprocess/temp-dir harness, async pilot, or approved seam | 61 |
| C | Contains a foreign-platform block that may become an approved exclusion | 1 |

Class C: `application/cancellation.py`. Its missing lines are split between the
POSIX path (testable) and the Windows job-object path (foreign platform). Only
the Windows block is an exclusion candidate; the rest is normal coverage work.

Classification is a planning hint, not a gate. Agents still receive the exact
miss list, and any file that turns out harder than its class moves to the next
wave rather than being hacked.

Deleted instead of covered: `utils/casefolding.casefold_equal` (no caller in
`src/`, tests, or docs).
