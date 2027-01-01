# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses calendar versioning (`vYYYY.M.number`) to match
`sattline-parser`.

## [Unreleased]

### Changed

- Planning documents are no longer part of the repository. The reviewed coverage
  exclusion register now lives in [docs/coverage-exclusions.md](docs/coverage-exclusions.md).
- Project loads now use the parser worker pool by default, capped at eight
  processes or the CPU count when lower. Single-body closures and loads that
  cannot start a nested pool stay in-process. On large projects this cuts the
  parser load wall time by more than half.

## [2026.12.4] - 2026-12-31

### Added

- The per-unit result cache now implements all four eviction strategies from
  the Phase 4 design (section 8.1). Orphan pruning removes generation
  directories whose parser, foundation, or schema version no longer matches
  the current build, by directory name only, on cache open. Age bound pruning
  removes entries older than `analysis.unit_result_cache_max_age_seconds`
  (default 30 days) on cache open. Size bound eviction enforces
  `analysis.unit_result_cache_max_size_bytes` (default 256 MB) after each
  save, removing least-recently-written entries first. Removed-unit pruning
  via `prune_removed_units` deletes entries whose unit no longer exists in the
  current project during the save phase. All eviction paths are no-ops in
  read-only mode and treat OSError as a skip, never an error. An
  `evicted_records` counter on `UnitResultCache` reports how many entries
  eviction removed since the cache was opened.
- Analyzer metadata now carries input scope, output granularity, and input
  artifact declarations. Each built-in analyzer declares how much of the
  project it reads (`unit`, `closure`, `target-graph`, `project`), whether its
  findings are attributable to one unit or aggregated per target, and which
  external artifacts (sidecar, graphics, distribution, ICF, root listing,
  invocation paths) participate in cache invalidation. Plugins default to the
  conservative `project` scope until they declare narrower inputs.
- A per-unit analyzer result cache stores one entry per analyzer per unit,
  keyed on the parser's snapshot digests. A warm fresh process skips an
  analyzer for units whose inputs have not changed, returning byte-identical
  findings. The migrated analyzers are `variables`, `dataflow`,
  `cyclomatic-complexity`, `comment-code`, and `module-layout`. Entries use
  the same signed-envelope, restricted-unpickler, and atomic-write discipline
  as the report cache. `--no-cache` bypasses both the report cache and the
  per-unit result cache. The cache key includes artifact-specific digests
  (sidecar, graphics, distribution, ICF, invocation paths) only when the
  analyzer declares the corresponding input artifact, so an edit to an
  artifact an analyzer does not read does not invalidate its entries.
  Analyzers that read published facts from the `variables` analyzer (`sfc`,
  `same-cycle`) are not yet cache-enabled because a warm cache hit must
  re-publish those facts for downstream consumers.
- The per-unit result cache shares one memoizing snapshot adapter across
  all analyzers in a target run, so the parser's datecode digests (unit
  content, dependency boundary, and revision inventory) compute once per
  unit per run instead of once per analyzer.
- Analyzer metadata carries a `cacheable` flag. An analyzer that declares
  `cacheable = False` always runs and never stores or serves per-unit cache
  entries, which suits analyzers whose typical runtime is below the cache
  key computation cost. The fast analyzers `cyclomatic-complexity`,
  `module-layout`, and `comment-code` opt out this way.
- The `picture-display-paths` analyzer declares the graphics artifact in
  its input artifacts alongside the sidecar, because it reads graphics
  attachments. When its per-unit cache version is set, an edit to a unit's
  graphics companion will invalidate its cached entries.
- `sattlint analyze --prewarm` populates the per-unit result cache without
  writing a run record. It runs all selected analyzers, writes cache entries,
  and exits, which is useful for CI warm-up or pre-populating a cache before
  an interactive session. `sattlint analyze --cache-read-only` opens the
  per-unit result cache for reading only: no writes, no eviction, and no
  signing-key creation. Read-only mode also activates via
  `analysis.cache_read_only = true` in the project configuration or
  automatically when the cache directory is not writable. If the HMAC key file
  does not exist in read-only mode, every entry is a miss because signatures
  cannot be verified.
- Analyzer metadata now carries an advisory slow marker for analyzers with a
  noticeably longer measured runtime. No built-in analyzer is currently marked
  slow; the workspace-wide checks were evaluated individually and measured times
  do not warrant the marker. The marker appears in `sattlint analyzers list`
  text and JSON output, plugin inventory and verification state, and the
  Analyze list and detail views without changing analyzer selection or report
  cache keys. Plugins can set `slow=True` when registering an analyzer.
- Opening a project with debug logging prints one parser cache diagnostics line
  in the Run log with cache enablement, disabled reason, identity digest and
  match flag, cache version, entry count, and parser hit, miss, and save
  counters, without loading the project.
- Profiling diagnostics now include typed manifest and scan counters, parser
  cache hits and misses, AST decode and freeze durations, and stage timings for
  `sattlint inspect` and `sattlint review`.
- The synthetic parser-backed equivalence harness compares analyzer findings
  and parser index facts, and the benchmark harness adds opt-in scenarios for
  many-instance fan-out, filtered inspect commands, references-off semantic
  queries, Change Review, and parser cache load cost.
- Analyzer plugins are discovered from the `sattlint.analyzers` entry point
  group and join the built-in analyzer registry, catalogue, execution loop,
  report cache, finding model, and shared analysis artifacts. Plugin analyzers
  declare their own version, category, scope, and per-kind severity and label
  metadata, and can read namespace settings from `[analysis.plugin_settings]`.
- The Plugins view installs analyzer plugins from a local source folder or a
  Git repository URL. The install popup accepts a folder path or URL, offers a
  folder browser, reports installer progress, and shows a centered result
  screen with scrollable failure output.
- The Plugins view lists installed analyzer distributions, enables and
  disables plugins, removes distributions with optional cleanup of analyzer
  keys and plugin settings in the open configuration, and requires a restart
  after environment or activation changes.

### Changed

- Bumped `sattline-parser` pin from 2026.12.4 to 2026.12.6. Picks up qualified
  declaration identity fixes, cache schema version bumps (unit record v3,
  snapshot key v3, fragment cache v2), and the flaky warm-load freeze test fix.

- The per-unit result cache key now uses datecode-based digests from the
  parser (`SnapshotAdapter.unit_datecode_digest` and
  `SnapshotAdapter.boundary_datecode_digest`) instead of fingerprint-based
  `UnitSnapshotKey` and `ReferencedBoundaryFingerprint` computation. The
  datecode digests hash the sorted effective datecodes of trusted declaration
  revisions, avoiding source hashing and definition signature walking.
  Measured 20x faster cache key computation on a real 35-program project
  (49ms vs 995ms per program). The warm unit cache run is now 16% faster than
  the warm parser-only run on GC.slproj (29.5s vs 35.1s), with the variables
  analyzer alone dropping from 23.9s to 9.0s. Requires sattline-parser
  2026.12.4 or later.
- Background report-cache prewarm in the interactive shell no longer blocks
  the UI. Prewarm runs on a daemon thread coordinated by `PrewarmCoordinator`
  instead of through the busy-action path, so the toolbar, configuration
  edits, analyzer selection, and target changes remain available while it
  runs. Prewarm output is silent unless it reports issues; the success status
  message is removed. Starting a user-initiated action cancels any active
  prewarm without waiting, and configuration saves still advance the
  generation token to cancel stale prewarm and schedule a fresh probe.
- Interactive project open now moves target scanning, run-history loading,
  report probing, and stale-report prewarming off the UI thread. Prewarm runs
  in a short-lived child process, persists report-cache entries only, writes no
  run history, formats no reports, and skips per-run analyzers such as ICF. A
  published project generation token invalidates prewarm on project,
  configuration, or plugin changes, and cache-writing actions serialize through
  one single-flight writer so starting analysis or a manual refresh cancels and
  waits for any active prewarm first. Successful configuration saves reschedule
  a report-cache probe after target add or removal, source-root or mode changes,
  analyzer selection saves, and project or app analysis setting changes; a
  completed manual parser AST cache refresh also probes again. Failed saves and
  plugin changes that require restart do not start new prewarm work.
- Change Review now checks every selected target with parser planning before it
  creates an output directory or loads a version. A target must resolve to its
  own draft `.s` source; a `.s` file belonging only to another target or
  dependency does not qualify. A selection with no reviewable target reports
  the per-target reasons without creating artifacts, while a mixed selection
  reviews the valid targets and reports failures for the rest. Official `.x`
  sources are never compared with a draft fallback `.x` source.
- Change Review source preflight now caches each target's draft-source plan in a
  bounded process-local cache keyed by target, parser version, and configured
  root identities and presence. The cached decision is reused only while a
  manifest of the planning roots, resolved artifact, dependency sidecar, and
  graphics and distribution companions still matches disk, so adding, removing,
  or changing a tracked file or companion re-plans before a target is accepted
  or rejected. Planning roots are captured before planning and checked after
  planning, so a source change during planning prevents caching a stale result.
  Declaration lookup no longer forces the project-wide reference index while
  still mapping builtin record-field references, and each version load releases
  unreachable parser project objects before the next version loads.
- Change Review now audits and removes repeated projection work before caching:
  instance projection uses declaration-prefix and descendant indexes, module
  type lookup is indexed, definition source maps slice only relevant keys
  through a producer index, and semantic diff reuses one definition index and
  canonical module map. A bounded process-local review cache keyed by mode,
  validation policy, target, parser version, project roots, and source manifest
  validates manifest stats before reuse, keeps review validation isolated from
  analysis validation, and no longer reuses an official projection as a draft
  snapshot. Review loading was audited and
  repeated projection work was replaced with indexed lookups, including
  removing parser module snapshot fingerprinting from review loads. Review
  cache reuse checks configured root presence and verifies source digests when
  manifest stats cannot prove writes, and impact site collection preserves
  both versions' block models. Review artifact and serialization stage timings
  are recorded once, and cold and warm review benchmarks report per-run sampled
  peak RSS, work counts, stage timings, and parity-gated budgets.
- Change Review now skips declaration semantic comparison for matched
  declarations and statement, graph-object, and module semantic comparison for
  matched modules when parser declaration revision facts show the same trusted
  datecode. Only trusted, unchanged declarations are skipped; a declaration
  edit, including comments, header, formatting, or whitespace, changes its
  datecode and is reviewed normally, nested declarations are matched
  independently rather than relying on a parent datecode, and a datecode-only
  bump is not reported as a change. Different datecodes, missing datecodes,
  conflicts, duplicates, and incomplete revision facts fall back to the
  existing semantic comparison. Datecodes remain excluded from statement,
  connection, record field, graph object, and module semantic keys, and review
  cache invalidation, the draft `.s` requirement, and the refusal to compare two
  `.x` versions are unchanged. Review work counts add
  `declarations_skipped_by_matching_datecode`, and the review benchmark budget
  adds `min_declarations_skipped_by_matching_datecode`.

- Variable analysis now scans non-consumer dependency sequence types only for
  secure-candidate facts, caches member paths, parameter usage, effect keys,
  and canonical access paths per run, and resolves each mapping source and
  function-call status signature once. Inspect queries pass limits into the
  parser index and reuse cached module-type definitions, while analyzer status
  updates skip formatting when the sink is disabled. Analyzer report cache
  versions and the resolution foundation pin are refreshed.
- Opening a project in the interactive shell renders immediately and no longer
  shows a blocking parser AST refresh modal or loads every target before the
  shell is interactive. The shell probes selected analyzer reports off the UI
  thread: a warm valid report cache skips loading the parser project, missing
  or stale reports trigger a non-blocking background prewarm action with status
  and Run log progress, and the explicit **Refresh AST cache** action in
  Configuration Settings loads targets through the parser. The headless
  `--refresh-ast` switch keeps its behavior.
- Startup cache diagnostics delegate to the parser's read-only cache status API
  and report whether the parser cache is enabled, the disabled reason, identity
  digest and match flag, cache version, and entry count, together with parser
  AST hit, miss, and save counts, lookup activity, and manifest or report probe
  counts. Reading them never creates a directory, writes an identity marker,
  prunes or touches an entry, or opens a writable cache handle.
- Missing cache directories and ancestors created for the SattLint cache are
  owner-only, so a group-writable process umask no longer makes the parser
  disable its AST cache across restarts.
- Project loading now shares one parser load session and its lookup, sidecar,
  companion, and AST cache handles across a target run, reverse-consumer batch,
  read-only inspect load, and cache refresh. Root inventories, discovery plans,
  and the sidecar declaration cache replace SattLint directory scans, filtered
  target lookups, and companion scans in preflight, reverse-consumer discovery,
  target previews, and manifest construction. SattLint keeps byte limits, skip
  targets, reverse-consumer policy, warning wording, ICF inputs, graphics asset
  probe paths, and configured root entries.
- Manifest construction reuses parser source proofs for source artifacts and
  validates in stat and hash passes. A bounded POSIX file digest memo reuses a
  digest only while the status-change proof holds, while Windows keeps full
  hashing. The loaded manifest snapshot seeds each target run so completeness,
  presentation, and analyzer reports share one proof and a save is refused when
  the files moved after the load.
- Analysis report payloads store a compact manifest digest instead of a second
  copy of the manifest, while signed manifests are minified JSON with sorted
  keys. Report batch loads preflight manifest and payload availability before
  validation and group entries sharing one manifest identity. The report cache
  version and generation pin are bumped.
- Reverse-consumer discovery caches parsed dependency names and discovery
  results with metadata validation, reuses the parser session sidecar cache,
  and avoids duplicate reads of unreadable sidecars. Inspect read-only loads use
  the parser no-companion and no-validation options and answer definitions and
  calls through the parser query indexes with matching filters, limits, and
  ordering.
- Report-cache metadata is attached only after discovery planning and manifest
  capture succeed, so failed planning or an unreadable manifest input yields no
  report-cache proof. Session reuse compares the cache directory symmetrically,
  temporary sessions close on every failure path, inspect loads disable live
  status, report payload validation refuses malformed or non-ASCII keys and
  digests, and sidecar evidence is verified against its snapshot revision.
- Selectable analyzer specifications are cached by plugin registry generation,
  and the saved configuration listing reuses one directory scan until the
  configuration directory changes.
- Headless analysis runs without streaming progress now load all configured
  targets and their reverse consumers in one shared parser batch, preserving
  per-target findings, failures, skipped targets, cache metadata, and
  completeness records. Interactive and streaming progress paths keep
  per-target loading.
- Library contract identity checks and alarm integrity now read configured
  parameter values through the parser's concrete instance scopes and parameter
  bindings in targeted scoped expansions per analyzer run instead of expanding
  the whole unit's storage. Scoped views stay cached on the parser project
  index, avoiding repeated contract queries while preserving parser-owned
  resolution. Because a targeted scope has its own expansion budget, deep
  contracts on units where the full expansion exceeded its budget can now
  resolve their mappings or defaults instead of appearing missing, so findings
  may appear where they were previously skipped. Their analyzer report cache
  version markers are refreshed.
- Collapsed the remaining `ProjectGraph` mirror: the parser `SattLineProject`
  and `ProjectIndex` are now the primary loaded model, and `ProjectGraph` keeps
  only SattLint analysis state (graphics attachments, diagnostics, failures,
  timings, cache provenance, and instrumentation). Mirrored program registries,
  definition and dependency maps, the merged picture builder, program-by-program
  translation, and `ProjectGraph` pickling and legacy layout state are removed;
  `ProjectView` derives parser-owned views on demand. Analyzer and resolution
  cache versions are refreshed for the change.
- Analysis, inspect, and warm-cache performance are restored after the parser
  adoption: analyzers share parser sessions and dependency facts, inspect
  filters records before materialization, and project startup leaves parser AST
  validation to the loads that need files.
- Dependency mapping replay keeps each concrete instance's overrides separate,
  so mapped field usage is attributed to the correct actual. Analyzer report
  cache version markers are refreshed for that change.
- The benchmark suite always runs a structural fixture with 600 module types and
  600 records, including inspect and startup gates with hard RSS and wall limits.
- Upgraded `sattline-parser` to `2026.12.1` and exposed its public project,
  semantic, review, and source-slice surfaces through the single parser import
  door.
- Change Review now uses the parser's canonical semantic fingerprints for
  statement and graph-object comparison, the parser's source document mapping
  for compressed-source display, and parser declaration spans for equation and
  sequence block source.
- Graphical validation trusts the parser's authoritative and uncertain binding
  lists instead of re-reading modelled record fields.
- Root ordering now delegates duplicate-path and shadowed-library rules to the
  parser.
- Regular project and program loads skip distribution companion parsing.
  Read-only inspect loads also skip graphics companion parsing and validation,
  and keep that reduced graph out of the analysis graph cache.
- `sattlint inspect` accepts projects with parser diagnostics because it loads
  without validation findings, matching a read-only query rather than an
  analysis run.
- Removed the duplicate in-repo semantic index, symbol tables, scope and record
  resolution, module-type index, and parsed-project cache. Analyzers, Change
  Review, and `sattlint inspect` now read the parser's project index, scopes,
  record layouts, contracts, module trees, and per-file AST cache.
- Analyzer traversal now follows the parser's lexical scoping, global alias
  handling, ordered module-type selection, and record ambiguity and leaf
  behavior. A same-named module-type pair resolves to one ordered definition,
  and dependency module types without an in-scope instance no longer produce
  duplicate findings.
- Refreshed analyzer report cache version markers and the resolution foundation
  version for the semantic adoption.
- Analyzer resolution reuses the loaded parser project's index instead of
  rebuilding one per analyzer. Benchmark cache-state limits and the analyzer
  budget are calibrated for the parser-owned per-file AST cache.
- Analyzer plugin registration now requires a non-empty report cache `version`,
  validates declared finding kinds even without explicit metadata, and keeps
  shared artifacts keyed by identity rather than a display name.
- Plugin management records preserve analyzer metadata across disable and
  enable, write through an atomic locked state file, and back up corrupt state
  files with a warning instead of silently discarding them. Plugin install,
  remove, and activation state-save failures are reported separately while the
  restart requirement and inventory refresh still happen.
- The Plugins view shows compact details only, removes update checks and
  automatic plugin updates, and removes the environment footer. The install
  popup keeps the source field themed, places **Browse folder** beside
  **Install** and **Cancel**, and drops the third-party code notice.
- Scrollbars in the Analyze view and plugin dialogs use the shell theme colors
  instead of black backgrounds, and long plugin result output scrolls inside a
  bounded body so the action buttons stay visible. Plugin result dialogs use a
  distinct success header, spaced output labels, and tighter output boxes.
  Success dialogs hide installer output and the Copy output button, while
  failure dialogs size their body to the content so the action buttons stay
  fully visible without trailing blank space.
- The Plugins view drops the refresh-inventory button, enables Disable and
  Remove only after a plugin row is selected, and lets the restart banner span
  the full window width. The install dialog uses equal-width buttons with
  one-cell gaps aligned to the source field.
- Plugin installation in a virtual environment remains available when the base
  interpreter carries an externally managed marker. System and non-virtual
  managed interpreters remain refused.
- Failed or cancelled plugin operations report their result explicitly, and
  the plugin inventory refreshes after install attempts and cancellation for
  partial changes.
- Graph and analyzer report caches prune entries from older cache generations,
  old key formats, and retired analyzer versions automatically after upgrades.
  Existing cache entries are rebuilt once on the first run after upgrading, and
  obsolete entries no longer need manual deletion.
- Stored run records no longer carry module trees, session output, or timings;
  the Results view rebuilds navigation from stored findings. `datatype-fields`
  uses the reduced field-usage walk whenever it must inspect code, preserving
  its findings without building access-graph evidence. Reverse-library
  consumers load with the target in one shared parser batch pass.
- Graphics and distribution companion lookup delegates to the parser's shared
  companion index instead of duplicating its extension, folded-name, and
  collision rules. `sattlint inspect symbol` and `inspect calls` skip unused
  reference or call-signature collection, canonical paths cache their identity
  key, and variable reference access splits names once. Built-in analyzer
  report cache versions and the resolution foundation cache version were bumped
  for the shared framework changes.
- Removed the OpenSSF Scorecard workflow. The parser repository does not run
  Scorecard, and the SattLint workflow only surfaced repository-settings
  findings (branch protection, review policy) rather than code issues.

### Fixed

- `sattlint analyze` output, baseline comparisons, and `--fail-on` decisions
  use the complete in-memory findings even when the stored run record is
  truncated to fit its size cap.
- The Plugins view keeps the selected row highlighted across inventory
  refreshes and reports multiline plugin results in the status bar as a single
  line.
- Upgraded pytest to 9.0.3 or later to resolve CVE-2025-71176 (GHSA-6w46-j5rx-g56g),
  a temporary directory permission vulnerability in pytest before 9.0.3. The
  pytest-textual-snapshot dependency pinned syrupy 4.8.0 which required
  pytest<9, blocking the upgrade. Replaced pytest-textual-snapshot with a
  custom `snap_compare` fixture in `tests/app/_snapshot_compare.py` that
  renders Textual apps to SVG via `textual._doc.take_svg_screenshot` and
  compares against stored snapshots directly, removing the pytest-textual-snapshot
  and syrupy dependencies entirely. The `_restrictive_tmp_path_permissions`
  mitigation fixture in `tests/conftest.py` is no longer needed and was removed.

## [2026.12.2] - 2026-12-17

### Added

- `sattlint inspect` adds read-only queries for one configured target:
  `inspect symbol`, `inspect references`, and `inspect calls` use the semantic
  snapshot, while `inspect modules` and `inspect mappings` report module
  instances, nested modules, parameter mapping sources, resolved datatypes, and
  target directions. Output is json, ndjson, or text.
- `sattlint analyze --include-parser-diagnostics` reports the sites of parser
  diagnostics accepted without a finding in a top-level `parser_diagnostics`
  array and in the text report. The sites are kept for warm runs from the
  completeness cache; default output stays unchanged.
- `sattlint findings` adds `--exclude-kind`, `--min-severity`, and `--fields`.
  The filters and field projection keep strict validation, and default query
  documents keep their existing shape.
- `sattlint show --context N` prints bounded surrounding source lines for a
  finding in JSON, text, and Markdown without touching the source file.

- The Analyze view shows the focused analyzer's name, key, category, description,
  and what it finds in a read-only detail area above the Run log. The area
  scrolls when the text is longer than the pane.
- The Analyze view's output panel is a collapsible **Run log**. **Hide log** and
  **Show log** toggle it, and the analyzer detail area takes the full right side
  while it is hidden. The log's text can be selected and copied.
- When an analysis finishes, the Results view opens on the run that just
  finished, even if another run was selected.
- The Results view shows an in-view empty state for no open configuration, no
  stored runs, no selected run, and a run with no findings. Opening a large run
  shows a loading line until its tree is ready.
- The Change Review view shows the last output folder and the absolute path of
  every generated artifact, plus any per-target failure, for the session.
- The status bar carries a transient message for confirmations, hints, and
  recoverable warnings, visible on every view and styled by severity.
- The status bar has compact, medium, and full layouts. It keeps one row at the
  minimum terminal size, shows the view context for the active view, and keeps a
  persistent outcome after a finished, cancelled, or failed job.
- Views and Help stay available while an analysis runs, and the Results run list
  and tree controls remain usable. Mutating controls stay disabled until the run
  ends.
- The time-left estimate uses stored run durations for the first target,
  handles configuration-wide analyzers with their own phase, and shows a human
  duration and expected finish time.
- Opening a large run reads and prepares it off the UI thread and mounts the
  tree in batches, so the shell stays responsive. Selecting a run that is
  already loaded reuses it.
- `sattlint analyze --diagnostics {full,summary,none}` controls the detail of the
  human-readable report on stderr, and `--run-id-file PATH` writes the saved run
  ID after persistence. A stored failed run publishes its ID the same way, and
  the file is emptied when no run was stored.
- The Results run list notices runs saved or deleted by another process while
  the view is open, without switching views or restarting.

### Changed

- Upgraded `sattline-parser` to `2026.12.0`.
- Change Review now compares modules with the parser's semantic fingerprints and
  field roles, preserves the written order of sequences and equations, and uses
  parser identifier segments for quoted names.
- Graphical companion validation includes bindings from modelled records, warns
  when literals are unparsed or bindings sit outside modelled records, and
  resolves sibling navigation through the parser's path grammar.
- Graphical companion reads for variable usage now come from the parser's
  authoritative record reader; variables referenced only inside unmodelled raw
  graphics subrecords are no longer treated as reads.
- The Analyze view saves the analyzer selection as it changes. The Save selection
  button is gone.
- An empty `analyzers` list selects no analyzers, and a newly created
  configuration opens with nothing selected. This matches the CLI and the
  project file.
- **Clear all** clears only the selection, returns the detail area to its
  placeholder, and no longer clears the output.
- Selected analyzers show a checkmark, and unselected rows are blank instead of
  showing an `X`.
- The Run log renders as selectable text like the other read-only panes; drag to
  select and use **Copy log** (`Ctrl+C`) to copy the selection.
- Analyzer descriptions moved from the output panel to the Analyze detail area.
- The output panel is now the **Run log**; **Copy log** and **Clear log** replace
  **Copy output** and **Clear output**. It shows a concise activity log with one
  finding count per analyzer instead of repeating every finding, and points at
  Results for detail.
- The analysis start line names the per-target and configuration-wide analyzer
  counts from the same progress event as the live counters.
- Results empty-state guidance is shown inside the panes, and run listing reads
  only the open project's summary sidecars.
- Delete run asks for confirmation in a popup over the Results view instead of
  replacing the view.
- A unit that two roots provide is a warning that names the winning root and
  path; `project targets` and `project check` keep exit code `0` and the loader
  still uses the first match.
- Run-history prune trusts a valid summary sidecar, so cleanup does not parse
  every stored finding set.
- Variable analysis now reports write-without-effect, global-scope minimization,
  hidden global coupling, and high fan-in/out by default. These checks were
  previously computed and then hidden.
- High fan-in/out now covers library targets and module-type local variables,
  such as a shared `Dv`, and names the variable in the finding.
- The Results view caches the run listing for the open project and invalidates it
  when a run is saved, deleted, pruned, or the project changes, so switching
  between Analyze and Results no longer rescans the run store.
- A cleanup pass backfills a current summary sidecar for legacy run records, so
  later run listings do not reparse their full finding sets.
- `output.retention_lines` is described as Run log retention.
- Magic-number findings ignore integer literals below
  `[analysis].magic_number_ignore_below` (default `21`) and any exact integer
  listed in `[analysis].magic_number_allowed_values`. Small counts, indices, and
  offsets no longer need a name; float literals are still reported.
- A variable declaration reports at most one design finding. Scope minimization
  takes priority, then hidden global coupling, then high fan-in/out, so the same
  design problem is not repeated as several findings.
- `project check` reports a value-validation error, such as an analyzer setting
  or a byte limit, with exit code `2`; a filesystem or target error remains exit
  code `1`.

### Fixed

- Quoted identifier segments containing periods stay one segment during
  reference resolution instead of being split on the period.
- Module layout analysis skips a module invocation that omits graphical
  coordinates instead of failing on it.
- Clearing the analyzer selection no longer erases the Run log.
- Starting an analysis appends to the Run log instead of clearing it; **Clear log**
  is the only action that removes its text.
- The analyzer detail pane fills the right side to the bottom when the Run log is
  hidden.
- The progress start line no longer disagrees with the per-target and
  configuration-wide live counts.
- The configuration-wide time estimate no longer includes the time spent on the
  target loop, and the status bar keeps one row at the supported widths with the
  project and view context prioritized over the flexible progress text.
- Switching back to Results with the same run and module no longer rebuilds the
  findings pane, and module highlighting no longer scans every finding in the
  target.
- A run with many findings no longer writes every finding to the log; the log
  stays proportional to the analyzer count while Results keeps every finding.
- Opening Results or deleting a run no longer parses every project's run records
  to build the run list.
- A successful AST cache refresh no longer pushes the project warning out of the
  Run log; only a failed refresh writes its report.
- App Settings **Check now** bypasses the daily freshness window, so the last
  checked time updates immediately.
- Long warning labels in Results scroll horizontally instead of being clipped.
- A private module type reached through a public module type's internals no
  longer aborts the datatype-field analyzer.
- A Change Review artifact that would reuse an existing report name gets a short
  unique suffix instead of overwriting the earlier report.

### Removed

- The procedure-status check is removed. Status outputs are ordinary writes;
  status-channel sinks stay recognised so they are not re-reported as never-read,
  and a stored run still renders its old procedure-status findings.
- The implicit-latch check is removed. Its local path analysis could not tell an
  intentional latch from a missing clear, so it produced mostly false positives
  on handshakes, state variables, and latches cleared in another step. A stored
  run still renders its old implicit-latch findings.
- The Save selection button and its manual save flow.
- The duplicate-unit error. A unit provided by two roots is now a warning.
- The dataflow analyzer no longer reports a non-State variable written from
  several continuous scan sites. The same-cycle analyzer's parallel read/write
  and parallel write checks are unchanged.

## [2026.12.1] - 2026-12-07

### Added

- `F1` opens the Help dialog from anywhere in the interactive shell.
- The Analyze view states when the open configuration has no analysis
  targets, so the disabled run action has a visible reason.
- The Results view adds `Run information`, `Run problems`, and `Warnings` nodes
  above the module tree. Run information carries the status, timestamps, counts,
  truncation or cancellation, and a timestamp-only run identifier. Run problems
  lists failed targets and analyzers, and Warnings carries project load
  warnings, target scan findings, and clamped-limit notices.
- The Results view prunes corrupt run records automatically when it is first
  loaded. Records written by a newer schema stay protected.
- Opening a version 1 project asks to migrate it. Accepting writes a `.v1.bak`
  backup and reloads the project; declining keeps it readable but blocks saving
  until it is migrated.
- Target scan warnings and errors are written to Session output when a project
  opens, and the Analyze view names the first project setup error.
- Configuration Settings has an Analysis Settings card for the unsafe-default
  token list and the behavior thresholds.
- `Show advanced` reveals the layout settings, resource limits, and user-level
  ceilings. The toggle is session-only and default off.
- The Analyze view can save the selected analyzers back to the project file.
- The interactive shell checks PyPI for a newer release at most once a day and
  prints a cached advisory. App Settings has an update-check toggle and
  `Check now`. `sattlint --version` prints the cached advisory without a network
  call. Headless commands never refresh the cache.
- Change Review asks for an output folder on every run instead of using a
  configured default.

- Configuration Settings has an Input Limits card. It edits the per-file and
  project source limits in the project file in whole MB, shows the effective
  value, and names the requested value and user ceiling when the ceiling clamps
  it.
- Numeric settings open a small popup over the current view instead of an
  inline prompt pane. String capacities, input limits, run-history retention,
  and session-output retention all use it.
- The analyzer corpus asserts exact finding counts for every family. A finding
  that is not named in the manifest fails the case instead of widening what the
  suite accepts.
- A project corpus family loads multi-unit `.slproj` files through the
  production pipeline and pins exact counts per target. It covers a library
  that depends on another library that a program depends on, library targets
  with reverse consumers, missing dependencies, private types, and two roots
  that declare one name.
- Shared analyzer findings carry a line and column when the analyzer knows
  the statement, so text output and `sattlint show` print a position. A
  module-level finding with no single site stays null.
- The Results view marks findings as acknowledged for the selected run and
  stores the acknowledged keys in a small `<run-id>.acknowledged` sidecar.
  Acknowledged rows are dimmed and marked, and a module whose findings are all
  acknowledged is marked in the tree. The baseline remains the durable,
  checked-in record of accepted findings.
- `sattlint runs list --verify` parses every stored record instead of trusting
  its summary sidecar, so a damaged record with a valid sidecar is reported as
  skipped instead of listed as healthy. The default listing remains the fast
  sidecar path.
- `sattlint runs show` reports the report class each analyzer produced as
  `report_kind`, matching the stored run record.

### Changed

- The first-run notice asks the user to create or open a configuration.
- Creating a configuration accepts only a name, writes the `.slproj` file in
  the managed configuration folder, and opens Configuration Settings.
- Open Configuration stays disabled until the managed folder has a saved
  configuration.
- Interactive shell copy uses configuration terminology, and the top action
  rows on Analyze, Results, Configuration Settings, and App Settings line up
  with the panels below.
- Configurations, caches, runs, and review artifacts are local to the machine
  where they were created. Open Configuration lists only the managed
  configuration folder. `.slproj` path values are written as absolute paths;
  a relative value in an older file is resolved on load and rewritten on the
  next save.
- The previous-runs list now shows only each run's timestamp. Counts and status
  live in the Run information node.
- Finding site lines use dotted module paths and omit the `INSTANCE` marker.
- New Configuration saves relative names inside the managed configuration
  folder. Open Configuration lists only that folder, never the working
  directory.
- App Settings no longer has a Change Review output folder. The review view asks
  for a destination each time. `review.output_dir` remains the headless default.
- The configuration schema adds an `updates` table with `enabled = true`.
- The Analyzer Settings and advanced cards validate numbers in the UI and show
  the effective value plus any clamp notice.
- The shared target scan now backs the Setup view, so target kind, path, and
  mode availability come from the project layer instead of a UI copy.
- Change Review writes one standalone HTML report per target. It groups direct
  edits by source structure, with red and green diffs, filtering, and sorting.

- Workspace corpus cases declare the full finding count and may name an explicit
  set of unpinned findings. A case with no rule counts is no longer accepted.
- Stored run records hold what the Results view renders plus the small fields
  the CLI reports: run identity, status, targets, analyzers, findings and their
  details, failure detail, selected analyzer keys, per-analyzer counts and
  durations, and the output line count. Session output text, module trees, and
  stage timings are no longer persisted, so records shrink from tens of
  megabytes to the size of their findings. The Results view rebuilds the module
  tree from finding module paths.
- `sattlint runs list` reads the summary sidecars and parses a record only when
  its sidecar is missing or invalid, so listing no longer parses every stored
  finding.
- Stored run records are validated strictly when read: `finished_at` is
  required, and a non-object entry in a target, analyzer, finding, failure, or
  module bucket makes the record unreadable instead of silently dropping the
  entry. New records also carry the report class each analyzer produced.
- A `.slproj` value under `[analysis]` that JSON cannot represent, such as a
  TOML date, is rejected at load instead of being converted to a string.
- A non-string `mode` reports `mode must be a string` instead of raising.

- Analyzers walk only the analyzed target's own module-type definitions plus
  the transitive closure of types its module tree invokes. Dependency types
  from the loaded library closure remain available for resolution and reverse
  lookup, but code the target never invokes no longer produces findings. Every
  module type is instantiated in the unit that defines it, so a target-owned
  type resolves to that instance. A type with no instance in the analyzed
  picture is dependency code; its findings are dropped instead of being reported
  under a synthetic `TypeDef:` path. Analysis report cache entries from the old
  namespace are invalidated.
- The Results view labels each root with the analyzed target name, strips
  analyzer kind suffixes such as `<BP>` and `<FM>` from module labels, shows
  only `[error]` severity, and no longer prints source paths or line numbers.
- `--module` accepts a configured target name as the root of a filter, so
  `--module Target` and `--module Target.Pump` return the target's findings.
  A raw analyzer path without the target prefix still works.
- `--output` documents are written to a temporary sibling and published with an
  atomic replace, so a failed run leaves the previous document, or no document,
  instead of a truncated one.
- A repeated configured target produces a warning that names each duplicate and
  the spelling that was kept, and `project check` reports `ok (warnings)`.
  `project show` and `project targets` report the same count.
- Cache keys and entries carry a resolution foundation version, and the AST
  warm-up validates the manifest instead of trusting its presence, so a
  resolution change or a changed source rebuilds instead of reusing stale data.
- An empty or relative XDG base directory is treated as unset and falls back to
  the home default, so cache and configuration paths stay absolute.
- The configuration self-check accepts any `PathLike` root value and reports a
  malformed value instead of stringifying it into a plausible path.
- Finding source attribution uses the graph's loaded unit name, so a parsed
  picture whose header keeps the `BasePicture` keyword is attributed to its
  target rather than to the keyword.

### Removed

- Configured roots are no longer confined to the directory that holds the
  `.slproj` file. `program_dir`, `ABB_lib_dir`, `icf_dir`, and `other_lib_dirs`
  may point at any location, so a project stored in the shared projects folder
  can analyze sources elsewhere. Loading no longer warns about absolute roots or
  raw values with a `..` component. The `allow_external_roots` key is gone; a
  file that still carries it loads with the usual unknown-key warning.
- The **Open Configuration** dialog no longer shows a typed-path field. Open a
  configuration from the list or use Browse.
- The interactive shell has no list filters. The Results view no longer filters
  a run by analyzer, severity, or module, the Analyze view no longer narrows its
  analyzer list by typed text, and the Setup view no longer filters configured
  target names. The `f`, `s`, `m`, and `r` keybindings, the filter prompts, the
  Clear filter control, and the filter help text are gone. CLI filtering is
  unchanged.
- Textual and Rich are required dependencies. The optional-dependency probe,
  the `has_textual` export, and the fallback import block are removed.

### Fixed

- The App Settings scroll bar uses the same colors as the other views instead
  of the default black track.
- Saving a project from Configuration Settings no longer copies the user-level
  limit ceilings into the `.slproj`.
- The default `source_byte_limit` is 32 MiB and its user ceiling is 256 MiB, so
  a real multi-megabyte library body loads without configuration while the
  preflight still refuses a hostile or accidental giant file.
- Cross-unit module-type resolution keeps same-named definitions from different
  units separate. A private type invoked outside its declaring unit is refused,
  and two libraries that declare one name report ambiguity instead of silently
  selecting one. Analysis report and resolution cache generations are bumped.
- PictureDisplay path resolution expands a private dependency module type that
  is instantiated inside another module type, so a valid runtime path that
  descends into it is no longer reported as unresolved. Source-level lookups
  still refuse a private type invoked outside its declaring unit.
- Tab and Shift+Tab move focus at the app level and inside an open interaction
  pane. The pane actions previously called focus methods that do not exist on a
  widget, so pressing them raised `AttributeError`.
- A chained comparison in a dataflow condition evaluates every link against
  the previous operand instead of comparing the first operand with each right
  side.
- Guarded equation writes that provably cannot run in the same scan are no
  longer reported as a lost write, so complementary guards such as
  `Mode == 1` and `Mode == 2` produce no multi-site finding.
- SFC duplicate transition guard detection compares reordered equivalent
  comparisons, such as `Mode < 2` and `2 > Mode`, as the same guard.
- Dependency parameter writes are recorded at their real site, including a
  conditional or sequence site, instead of one continuous site.
- Dataflow finds a whole-record write in one module and a field write in a
  sibling, and resolves a `GLOBAL`-sourced parameter mapping to the declaration
  it writes.
- One member of an uninstantiated module-type cycle is walked, so mutually
  recursive types are no longer skipped.
- The `InsertString` third argument is modelled as a character count, so a
  capacity check no longer treats it as a cursor position.
- A per-run-only analyzer selection no longer requires configured targets.
  Targets are required only when the selection includes a per-target analyzer.
- A report generation written by another process is kept while it is still
  being written instead of being pruned.
- A large run no longer stores zero findings. The old bounds dropped every
  finding before dropping the module tree, so a run with many findings and a
  large tree was saved without the results it was meant to keep.

## [2026.11.6] - 2026-11-29

SattLint 2026.11.6 pairs with `sattline-parser==2026.11.9`. Version 2026.11.5
was never released, so this section covers every change since 2026.11.4.

### Security

- Human-facing output treats project text as untrusted. Terminal and Results
  view labels replace C0, DEL, C1, and Unicode format characters with a visible
  `?`, so an escape sequence or bidirectional override in a target, module, or
  finding name cannot change the terminal or hide text. Change Review Markdown
  picks a code fence longer than any backtick run in the source, so a snippet
  cannot close its block and inject a heading. Configuration warnings on stderr
  and the shell's output pane and error dialog pass through the same sanitizer.
  JSON and NDJSON output keep the original values.
- The cache directory is no longer a trust boundary. A project graph manifest now
  carries its own magic and HMAC-SHA256 signature under the same key as the
  payload, and both the payload and the manifest record the cache key they belong
  to, so a writer who can reach the cache directory cannot pair a signed old
  payload with a fresh-looking file snapshot or copy one target's entry onto
  another target's key. The signing key is read only from a regular file of the
  expected size that the current user owns and that group and other cannot read or
  write; a symlink, a foreign owner, or a wider mode makes the entry a miss
  instead of being followed. Cached pickles are decoded by a restricted unpickler
  that resolves only the SattLint and parser model modules and named standard
  library objects, with introspection helpers and code builders refused, so a
  crafted payload cannot call a process launch or another arbitrary global. Cache
  keys now include the cached model version and the key schema moved to 3, so
  entries written before this release are not reused and an older manifest is
  discarded. Manifest digests are streamed in bounded chunks, so proving a
  multi-gigabyte companion unchanged never loads it whole. The AST cache also
  applies its payload budget after each save instead of only at startup.
- A project file cannot silently point the tool at an unrelated directory.
  `program_dir`, `ABB_lib_dir`, `icf_dir`, and every `other_lib_dirs` entry must
  resolve under the directory that contains the `.slproj` file. An external
  root fails to load with a message that names the raw value, the resolved
  path, the project root, and the `allow_external_roots = true` opt in. Loading
  warns about absolute roots and raw values with a `..` component, including
  ones that still resolve inside the project.
- Generated artifacts and diagnostics are owner-only and bounded. Change Review
  creates its dedicated output directory with mode `0700`, narrows an existing
  broader directory, and writes both artifacts atomically with mode `0600`. The
  profile log lives in a `0700` directory, is created with mode `0600`, and is
  capped at 8 MiB: before an append would exceed the cap it rotates to
  `profile.jsonl.1`. The log is opened without following a symlink and is
  written only when the opened descriptor is a regular file. A stored run keeps
  at most 2,000 output lines and 512 KiB of output text, caps each analyzer
  summary at 4,000 characters, and caps the serialized record at 8 MiB. When
  session output is not enough, stored findings are dropped target-first and
  then module trees, while each analyzer keeps its reported `issue_count`. A
  shortened record carries `truncated: true` and a `truncation_note` naming what
  was cut, including how many findings were stored versus reported, so an
  oversized diagnostic is never stored silently. The `findings` and `show` run
  payloads carry the same `truncated` and `truncation_note` fields, and their
  text header names the truncation, so a reduced finding set is never presented
  as complete.

### Added

- A new `library-contracts` analyzer checks documented library module
  contracts. It reports a PBIOLib hardware `Name` parameter that does not match
  the instance name, and a `DispHeader.Usage` value outside `Control`, `Master`,
  or empty. Values supplied by variables are skipped.
- `alarm-integrity` composes message and event tags before comparing them.
  `OpMessage*`, `EventP2`, `EventP3`, and `RegularSystemAlarm` parts are joined
  from their parameter mappings, so two sources that compose the same tag in one
  declaring scope are reported as `alarm.duplicate_message_tag` or
  `alarm.duplicate_event_tag`. Different prefix references stay distinct, and a
  fully literal tag is also compared across declaring scopes.
- Analysis input size limits. `[analysis].source_byte_limit` (default 8 MiB)
  refuses a target before the parser reads a source file that is too large,
  `[analysis].icf_byte_limit` (default 16 MiB) bounds the ICF read, and
  `[analysis].project_byte_limit` (default 512 MiB) bounds the combined source
  size over every configured root. A refused load names the file or total and
  the setting to raise, and the run continues instead of aborting. ICF
  reference parsing is now a linear scan instead of a backtracking regular
  expression, so a long colon-free line cannot stall the analyzer. A direct
  call to the ICF parser also applies the default limit instead of reading an
  unbounded file.
- An ICF file above the configured limit is reported as its own finding, and
  the source preflight counts exactly the code extensions the parser accepts
  for the configured mode.
- Findings can carry a source location. JSON output gains optional `file`,
  `line`, `column`, and `end_line` fields, and text, Markdown, and the Results
  view show the location when an analyzer records one. Missing locations stay
  `null` instead of being invented. The headless CLI JSON contract moves from
  `schema_version` 1 to 2 to carry the added finding fields.
- Findings carry a severity of `error`, `warning`, or `info`, assigned per
  finding kind so correctness defects and style advice stay apart. `analyze`
  and `findings` add a `by_severity` count to their summaries, text lines gain a
  severity tag, `show` reports the severity, and JSON finding payloads carry a
  `severity` field. `--fail-on` now accepts `error`, `warning`, `any`, and
  `none`; the default remains `any`, and `--fail-on warning` is the recommended
  CI gate. The analyze summary names the threshold as `fail_on`.
- Analysis can compare a run with a checked-in `.sattlint-baseline.json`.
  `analyze --baseline` reports added, moved, changed, stale, and unchanged
  findings and fails only on new or more severe ones at the `--fail-on`
  threshold. `baseline update` accepts the current findings and prunes stale
  entries, and `baseline diff` reports the comparison without writing. Finding
  identities now use an unambiguous encoding, so delimiter-like text in a
  finding cannot collide with another finding.
- The checked-in `.sattlint-baseline.json` has its own `schema_version: 1`,
  separate from the CLI JSON schema.
- `sattlint review` generates the Change Review JSON and Markdown artifacts
  without the TUI. It reuses the same application seam, creates a missing output
  directory, defaults to every configured target, and exits `0` for a complete
  review, `1` for a partial one, and `2` when nothing was generated.
- `sattlint runs list`, `runs show`, and `runs prune` inspect stored run history.
  A failed analysis is stored with a failed status and its per-target or
  per-analyzer detail, so it becomes `latest` instead of leaving an older
  success in place. `findings --run latest` refuses a failed or unreadable
  newest record with exit `2`.
- `sattlint project targets`, `project init`, and `project check` support the
  first setup: targets are listed with their inferred kind and resolved path,
  init writes a minimal version 2 file, and check validates the schema, roots,
  and target identity. Duplicate names in one root warn, while the same name in
  two roots, a retained file suffix, and a missing target are errors.
- `sattlint analyze --format sarif` and `sattlint findings --format sarif`
  export SARIF 2.1.0 for code scanning. Severity maps to SARIF levels, the rule
  ID is the finding rule or analyzer plus kind, and a finding without a location
  stays a document-level result instead of receiving a fake position.
- `findings --kind` accepts documented finding labels as well as kind keys,
  and rejects an unknown value with exit `2`. Text finding lines name the
  target, and `--group-by target` groups by it.
- A benchmark harness under `bench/` generates deterministic projects at run
  time and measures cold, warm, and `--no-cache` analysis. CI gates on
  warm-over-cold, 200-over-50, and per-line ratios; a nightly self-hosted job
  applies a 25 percent absolute budget. The harness self-check proves a
  synthetic regression fails the evaluator.
- A warm target can now be reported without loading its graph when every
  selected analyzer report is valid for the current file snapshot. The shared
  discovery lookup and the presented-form report cache cut the 200-unit warm
  `--no-save` benchmark from about 3.5 seconds to about 0.8 seconds. A saved run
  builds the module tree and keeps the normal load path.

- The shell's status bar now reports live analysis progress: percentage
  complete, an estimated time left, the target and analyzer currently running,
  and elapsed time, next to the open project's name and its configured target
  count. The analysis child process emits typed progress records on stderr,
  which the shell parses; `sattlint analyze --progress` exposes the same stream
  to scripts.
- The Analyze view can cancel a running analysis with **Cancel run** or `Esc`.
  The analysis child process is stopped together with the analyzer workers it
  forked, and the run is discarded unless it had already finished saving. Quit
  also stops a running analysis before leaving, and never waits for an analyzer
  to finish.
- A comprehensive documentation set under `docs/`, indexed from
  `docs/README.md`, covering installation, project files, configuration, the
  CLI, analyzers, architecture, loading, the analysis pipeline, semantics,
  caching, run history, Change Review, the interactive UI, development,
  testing, CI, and troubleshooting.
- The documentation checker now validates heading anchors, requires every
  page under `docs/` to be linked from `docs/README.md`, and verifies that the
  root README points at the documentation index. The same checker runs as a
  pre-commit hook when Markdown changes.
- A project file can select its analyzers with a top-level `analyzers = [...]`
  list, so a checked-in project reproduces a run. `--analyzer` still wins over
  the project list, and `sattlint project show` reports the selection.
- Per-target analyzers run in a forked worker pool when a target selects more
  than one, with `sattlint analyze --jobs N` controlling the worker count. The
  parent loads the target once and the workers inherit that graph, so a run is
  no longer limited to one core while printing the same sections in the same
  order. Analyzers that share work run as one job: `datatype-fields` reuses the
  views `variables` publishes instead of repeating the variable traversal.
- The variable analyzer only sweeps dependency module types that can reach the
  analyzed library's declarations, instead of walking every module type in the
  merged view. On a large project that is 54 types instead of 1879 and turns
  the dominant phase from 16 seconds into 50 milliseconds.
- `sattlint analyze --refresh-ast` rebuilds each target's parsed project graph
  while still reusing the parser's per-file cache.
- `findings` text grouping prints analyzer and finding labels instead of
  machine identifiers, and NDJSON output starts with an envelope record that
  carries the run, filters, summary, and groups.
- Change Review reports module parameter connection changes, such as a
  submodule parameter remapped to another source, with the connection text on
  both sides.
- The Results view marks modules that own findings, separates module-parameter
  findings from local-variable findings, and lets a finding be acknowledged for
  the selected run with a checkmark and dimmed text. Clicking a module now shows
  its findings without collapsing the tree.
  A module that owns findings turns green once every finding it owns is
  acknowledged, and the color follows each acknowledgement toggle.
- Two opt-in string analyzers, both scoped to the analyzed unit: module types
  from dependency libraries are not walked even when the analyzed tree
  instantiates them, so a finding never describes code this project does not
  own. `string-capacity` reports literal initializers,
  assignments, parameter mappings, and string-procedure writes that exceed a
  declared string capacity. `string-style` suggests a narrower string datatype
  when every literal a local receives fits, and names the string-specific copy
  procedure when a generic copy is used between strings. Both resolve only
  literals and same-module locals: no value is carried across a module boundary
  or a branch, so a module costs its own statements instead of a whole-program
  fixed point.
- The SFC analyzer reports a fork that jumps back to the step it belongs to,
  and a fork that targets an element in another sequence.
- The variable analyzer reports Secure candidates: local numeric or boolean
  values that are written in a step and later read by a transition guard, so a
  restart before that transition could lose them. OpSave values are no longer
  reported as missing a reset; instead, a reset path that writes an OpSave value
  is reported as reset contamination.
- A `module-layout` analyzer. It checks that each module's clipping rectangle
  has area and an origin at the center or bottom-left corner, that clipping and
  placed module sizes follow the drawing grid, that placement is aligned to the
  containing module's grid, and that no graphics or interactor object sits
  entirely outside the visible area. Geometry driven by variables is skipped.
- `SECURITY.md`, `SUPPORT.md`, `CODE_OF_CONDUCT.md`, and `FEATURE_GUIDE.md`
  document the security intake, the stable and preview surfaces, community
  expectations, and the headless command reference.
- `scripts/check_docs.py` fails when a relative Markdown link points at a file
  that does not exist.
- A question issue template, and a dependency audit job in CI.
- `uv.lock` pins the development environment that CI installs.
- A module type usage analyzer reports module types the analyzed target defines
  but no loaded consumer invokes, following source-level dependencies across
  programs.
- The Results view groups findings by the persisted module hierarchy and shows
  the selected module's findings as plain text with expandable detail.
- The SFC checks report a sequence that does not begin with an initial step.

### Changed

- The performance benchmark now analyzes the committed branch-heavy corpus and
  gates peak RSS, wall time, and each analyzer's share of analyzer time. The
  analyzer registry, the generated benchmark list, the fixture project, and
  `bench/analyzer_budget.json` must name the same set, so a new analyzer cannot
  stay outside the gate.
- Analyzers now run one at a time in the parent process. The forked worker pool
  was slower in every benchmark scenario, so it and the `--jobs` option are
  removed. The declared analyzer order is preserved, with `variables` and
  `datatype-fields` hoisted adjacent so the second pass reuses the first.
- `--version` and `--help` no longer import the command tree, Textual UI,
  Change Review, analyzer registry, or worker code, cutting their startup from
  about 284 ms to 39 ms.
- Installation uses `pipx install sattlint` as the primary path, with a
  dedicated virtual environment as the fallback. The bare `pip install --user`
  recommendation is gone from the readme, the getting started page, and the
  troubleshooting page.
- The package declares Linux and Windows support instead of the untested
  OS-independent claim, lists Python 3.14, and bounds `rich` below the next
  major (`<16`) to match the tested release.
- A missing shell stylesheet now falls back to a minimal stylesheet and logs a
  warning instead of failing at import, so an installation with incomplete
  package data still starts. CI asserts the wheel carries the stylesheet and
  the package assets.
- CI builds the wheel and the sdist twice with a fixed `SOURCE_DATE_EPOCH`
  and a pinned build backend, compares the wheels byte for byte and the sdist
  members by content, installs both artifacts on Python 3.13 and 3.14, checks
  the expected sdist and wheel contents, checks that a release tag is an
  ancestor of `main`, and serializes every publish run.
- The shell's **Open Configuration** dialog accepts a typed path and offers
  **Browse**, so a checked-in `.slproj` opens from its own directory. **New
  Configuration** defaults to the current directory instead of the configuration
  folder, and the former Output view is now **Change Review**.
- The user configuration carries `schema_version = 1`. Unknown keys survive a
  read and write, and a file written by a newer version is refused rather than
  overwritten. `project show` renders the effective analysis settings with
  defaults resolved, and filesystem validation checks optional ICF and library
  directories only when a selected analyzer or target needs them.
- The documentation adds an adoption page with a runnable CI workflow, SARIF
  upload, baseline, and Change Review artifacts, plus the new project commands
  in the getting started path and feature guide.

- Project discovery prefers a literal `.slproj` and otherwise accepts the only
  `*.slproj` file in the nearest ancestor directory. Two or more named files is
  an error that lists the candidates and asks for `--project`, and an explicit
  `--project` skips discovery. `findings` and `show` resolve `latest` within the
  discovered project and refuse the lookup when no project is found.
- `sattlint analyze` runs per-target analyzers in order by default. Pass
  `--jobs 0` to pick a worker count from the CPU count, or `--jobs N` for an
  explicit number of forked workers.
- Upgraded `sattline-parser` to `2026.11.9` and pinned it exactly, with
  `uv.lock` regenerated.
- Reverse-library consumers load in one parser pass that keeps every consumer
  that succeeds, so one broken consumer no longer discards the healthy ones or
  forces their shared closure to be parsed again.
- Project-layer unit names, origin matching, and picture-display module-type
  matching use the parser's language identity instead of Unicode case folding,
  so `Library` and `library` still match while `Straße` and `STRASSE` stay
  distinct.
- Change Review slices source lines with the parser's line rule (CRLF, LF, and a
  lone CR), so snippets line up with the spans the parser reports, and its
  source-file keys use the same language identity.
- `sattlint analyze --no-cache` now means what it always documented: ignore
  stored analyzer reports. It no longer discards the parsed project graph or the
  parser's per-file cache, which made a one-target run re-parse for over two
  minutes where a cached load takes seconds. Rebuilding the graph is now an
  explicit `--refresh-ast`.
- Project files are version 2 and must declare a top-level
  `[string_capacities]` table with `identstring`, `tagstring`, `string`,
  `linestring`, and `maxstring` as positive integers. A missing table, a
  missing or unknown key, and a non-positive value are load errors that name
  the problem, and a version 1 project is rejected with a message naming the
  table and the standard values (15, 30, 40, 80, 140). The values feed string
  inference and validation, PictureDisplay path resolution, and the project
  cache key, so changing a capacity invalidates cached results.
- String inference stops as soon as its string values stop changing, even when
  an unrelated integer counter keeps growing. A value whose known/unknown status
  oscillated between passes is reported as unknown instead of being recomputed
  until the pass limit. The PictureDisplay path analyzer benefits from the
  shorter run.
- Analyzer selection is always explicit. A run names its analyzers with
  `--analyzer` or the project's `analyzers` list; a run that names none fails
  with an error that lists every selectable analyzer, in both the CLI and the
  Textual Analyze view. The Analyze view preselects the project's list when a
  configuration is opened.
- Record layouts resolve per library, so two libraries that define the same
  record name keep their own fields and leaf paths. When a name is declared
  by more than one library and the caller cannot decide, the analyzer warns
  and treats the type as a leaf instead of guessing a layout or failing the
  run.
- Run timing values are typed inside the run pipeline while the stored run
  record keeps its existing JSON shape, and the run collector is split into
  execution, record, and result seams without changing cancellation,
  streaming, or persistence.
- Root symbol paths are qualified by the program's identity, and record
  definitions are stored by library, name, and file, so the project graph no
  longer overwrites a same-named record from another library. Field expansion
  still resolves through one type graph per project. Failure detail is carried by
  the typed failure record instead of being re-read from prose markers, and the
  unused workspace-discovery surface is gone.
- Reset-contamination classifies compound guards, so a reset written under
  `NOT Seq.Reset AND Guard` is reported as a reset rather than run code. A
  shared procedure-status sink names every call binding, shadowing includes
  module parameters, and compound-condition flags travel as a typed record.
- Per-typedef usage facts are keyed by library and type name, aliases propagate
  deepest link first so mapping chains no longer depend on link order, and the
  datatype leaf-path rule is shared by both callers instead of living twice with
  different cycle and unknown-record behavior.
- String inference reads SFC step, branch, and subsequence code, and a frame
  module scope is built from its own parameters and locals.
- Cross-site dataflow scanning groups accesses by symbol path instead of
  comparing every pair and re-walking the module tree, with unchanged findings.
- Frame modules get one scope builder shared by the analyzer, the semantic
  snapshot, and dependency-usage resolution, so all three agree on parameters,
  parent chain, and keys.
- The CLI streams NDJSON records as they are produced, uses one JSON document
  encoder for stdout, NDJSON, and the stderr error envelope, treats blank filter
  values, a negative `--limit`, and `--exact-module` without `--module` as usage
  errors, and reports project settings, version, and config path in text.
- Report sections are rendered from the same set that is counted, table widths
  follow the rendered cells, ordering is case-insensitive where identifiers are,
  and an empty module path has a single label.
- Cache payloads are signed before their manifests are published, cache and run
  files are owner-only, the signing key lives outside the cache root, a read
  never creates it, and a manifest is validated before its payload is
  unpickled. An empty file set stores no entry, and cache-keying carries an
  explicit schema version.
- Run ids must be a single path segment, unsafe ids are rejected, listing a run
  store never writes, orphan sidecars are pruned, and corrupt scalar fields
  reject the record instead of degrading silently.
- The TUI keeps the open project path separate from the user configuration path,
  so a run started before a project is opened is no longer attributed to the
  configuration file. Session-log trimming keeps the reader's position, error
  dialogs do not stack, focus returns after a dialog, and the guidance notes
  render again.
- Change Review resolves a relative output folder against the configuration
  directory, names artifacts from the review's UTC timestamp, searches block
  headers case-insensitively, reads each source file once, and keeps blocks and
  calls that stopped being touched in the related context.
- The unreachable foundation analysis cache and its disk-restore path are gone;
  per-run memoization stays. Cache keys carry an explicit schema version and
  read the installed parser release from the parser surface; the key payload is
  canonical JSON, and lookup-root order stays significant because an earlier
  root wins during discovery.
- Config validation asks the parser's own code-discovery surface whether a
  target exists instead of restating the extension table.
- The reference index keys occurrences by library and file, so a query cannot
  return a definition from another library that has a same-named file.
- Problem records are rebuilt rather than mutated: typedef path rewriting
  returns new issues and hits, and no frozen record is changed in place.
- Analyzer direction checks use the call-parameter predicates instead of seven
  separately hardcoded direction sets.
- The plugin registry rejects a duplicate key and lists analyzers in canonical
  order, so import order no longer decides the catalogue.
- ICF drift is rendered from structured records instead of parsing the
  producer's wording with regular expressions.
- Analyzer output streams to the UI as each line is produced, and the
  completion message distinguishes failure and cancellation.
- Assets load on demand with an empty-text fallback instead of at import time.
- Missing libraries are recorded as typed failure entries rather than prose, and
  a companion code body that cannot be parsed warns and names the skipped path
  checks.
- Root origins are keyed by program name, so a project with several programs
  reports each target's own source file and library. A graph with unavailable
  libraries or target failures is no longer cached, and an unusable cache
  directory degrades to running without a cache at every entry point.
- `.slproj` values are validated against the project defaults: missing keys take
  their defaults, wrong types raise a project error at exit 2, and unknown keys
  are reported and ignored.
- `--rule` matches a finding's rule ID and falls back to its kind. The analyzer
  catalogue no longer publishes the always-empty `rule_ids` field.
- The CLI writes UTF-8 with backslash escapes when stdout or stderr cannot
  encode a character, reports an output-file failure at exit 2, treats a closed
  pipe as exit 141, and reports an invalid `--ui` value without a traceback.
- Config and project saves are atomic, and saving settings no longer requires
  the configured directories to exist.
- Run records are written atomically with collision-free ids; per-run analyzer
  findings are stored in a separate project-level bucket instead of a phantom
  target. The run-record schema is version 2.
- Reverse consumers are discovered for every analyzed target, not only for
  targets the loader classifies as libraries by their location. The scan
  prefers the mode's dependency sidecar (`.l` in draft, `.z` in official) and
  falls back to the other one when a program has no preferred sidecar, so a
  program that exists in only one body family still contributes its uses.
- Module-type usage treats a type as unused when it has no invocation at all,
  or exactly one invocation and that invocation is its declaring file. Two or
  more invocations count as use, wherever they occur, and the analyzed target's
  program/library label no longer changes the result.
- The reset-contamination and implicit-latch scans now cover module-type
  instances and their nested modules exactly once, with a recursion guard.
  Read-before-write findings name the variable in text reports, and
  spec-compliance typedef findings use the `TypeDef:` path tag.
- A plugin analyzer cannot claim a built-in analyzer key, and the cached
  analyzer catalogue rebuilds whenever the plugin registry changes.
- The interactive shell configures logging before it starts, and only a
  boolean `debug` value enables debug output.
- Boolean latch path merging deduplicates and caps its frontier like the
  non-boolean reset scan, so a wide parallel fan-out cannot grow without
  bound. Mapped string literals take their capacity from the target datatype
  instead of always assuming `MAXSTRING`.
- The semantic index records single-module parameters and locals with their
  own symbol kinds, and module-type instance parameters and locals likewise,
  matching the typedef path.
- CI installs the locked environment with `uv sync --frozen`, runs a Markdown
  style gate, and cancels superseded pull request runs.
- The release workflow validates the package version against the tag, accepts
  a manual dispatch version, and fails instead of silently skipping an artifact
  that already exists on PyPI.
- The pull request template, issue templates, and release notes in
  `CONTRIBUTING.md` match the shipped commands.
- The pinned Ruff version matches the pre-commit hook revision.
- Upgraded `sattline-parser` to `2026.11.6` and pinned it exactly, with
  `uv.lock` regenerated. The parser renames `Simple_DataType` to
  `ScalarDatatype`, stores module layout blocks as the singular `moduledef` and
  `modulecode` fields, and removes the interim graphics payload classes. The
  2026.11.6 delta is additive for this codebase: no imported name or signature
  changed except for new keyword fields and new project helpers.
- Project loading is all or nothing. A missing or unparseable body, sidecar, or
  companion now fails the target with a message that names the artifact,
  instead of dropping the program silently. SattLint catches the parser load
  errors at every load seam, reports the failure, and continues with the next
  analyzed target.
- Every cache version is bumped, so an entry written before the parser upgrade
  is rejected rather than decoded into the new model.
- A declared dependency that is not present is no longer recorded as a missing
  library, because the parser refuses to return a partial project.
- A module type definition no longer carries parameter mappings, so the
  variables analyzer checks mappings only on submodules and module-type
  instances, which is where the grammar allows them.
- Dependency sidecar lookup is requester independent and pairs a sidecar with
  the selected body's own prefix, matching the parser's ordered roots.
- The unknown parameter mapping target rule stays with SattLint's variables
  analyzer, so a root that carries that finding is still indexed.
- The Analyze view no longer offers a Cancel control that could not stop a
  running analysis, since the analysis pipeline has no cancellation checkpoint.
- A companion is paired only with the artifact family of its body, and companion
  stems match case-insensitively, following the parser rules.
- PictureDisplay path diagnosis is computed once per target and reused by the
  analyzer instead of being repeated.
- The unused SFC parallel-write collector and contract-index subsystem are
  removed.
- The same-cycle shared access rule is removed; its findings repeated the
  parallel-branch rules and fired on ordinary module interaction. The
  parallel read/write and parallel write rules stay.
- Cyclomatic complexity defaults, parameter mapping checks, read-before-write,
  state-reset, and parallel-branch analysis were tightened to drop false
  positives.

### Removed

- `findings --rule` is gone. No analyzer sets a rule identifier, so the flag
  advertised a filter that could only repeat `--kind`; `--kind` still accepts a
  kind key or its documented label and still rejects an unknown value with exit
  code 2.
- `analyzers list` publishes only behavior-backed fields: key, name,
  description, category, and default severity. Acceptance-test paths, fixture
  paths, implementation buckets, artifact dependencies, delivery scope labels,
  enablement and the baseline and incremental capability flags are gone, and
  the internal delivery templates that carried them are deleted.
- The per-run acknowledgement sidecar and its Results view controls are
  removed. Accepted findings belong in the checked-in baseline.
- The corpus differential helper and its test are removed. Baseline diff and
  headless Change Review cover run comparison.
- Unreferenced modules are deleted: the repository-path helper and a redundant
  UI re-export module that only repeated the package surface. The variable-usage
  reporting helpers that only tests imported move into the test helpers, so the
  package no longer contains a module that only tests import.

- The engineering-spec compliance analyzer and its `analysis.spec_compliance`
  prefix settings, and the module version-drift analyzer with its comparison
  helpers. Stored runs still render their findings. Analyzer report caches are
  invalidated for the remaining analyzers.
- The default analyzer set (`--analyzer` is now always required or comes from
  the project file).
- The unused tracing module, the unreachable foundation-cache store, the unused
  workspace-discovery subsystem, the duplicate comment-hit model, and the
  test-only second loader. Corpus and crash-sweep tests now exercise the
  production project loader.

### Fixed

- Implicit-latch path collection no longer grows exponentially on long
  sequences of IF/ELSE statements. The existing 64-state frontier cap now
  applies after every statement and at sequential branch returns, so a unit
  with many branches completes with bounded memory instead of stalling the
  `variables` analyzer.
- ICF reference parsing still drops one value prefix and recovers the reference
  in text such as `note F::Program:Path`, but a value that would lose its colon
  after the prefix is removed, such as `Program:Module.Note::x`, keeps its full
  path instead of being dropped.
- A run no longer hangs when an analyzer worker process dies before it reports.
  Every analyzer that has not answered yet finishes with a failed result that
  names the lost worker, so the run exits with those diagnostics instead of
  waiting forever. Stopping a run early still terminates its workers promptly.

- A run where one target fails to load now reports the successful targets'
  findings and marks the failed target instead of discarding the whole result.
  The command exits 2, the partial run is not saved to history, failure reports
  are capped at 12 entries per section, an unreadable file is reported as a read
  error, and parser positions reach the machine-readable diagnostic.
- The analysis child process no longer imports modules from the analyzed
  project directory, so a project file named like the package cannot run code
  inside it.
- A bare `sattlint` prints the usage and exits 2 when stdin or stdout is not a
  terminal, instead of starting the interactive shell and writing escape
  sequences into a pipe.
- Picture display path analysis reads tuple-shaped parser collections again,
  and string inference, latch scanning, magic-number walking, and cyclomatic
  complexity walk both list and tuple child collections.
- Magic-number and record-component-order findings no longer leak into the
  opt-in datatype-field analyzer, so selecting both analyzers does not
  duplicate findings.
- Implicit-latch detection now respects a clear before or after the branch, a
  branch that ends false, a record field, and a reset in the sequence init
  step. A flag that is genuinely only set is still reported.
- Never-cleared alarm findings use the alarm source's condition mapping instead
  of the variable name, and root globals are merged across modules so a clear
  in a sibling module counts.
- Dataflow no longer treats an interactor's `OutVar_` write, a builtin output
  argument, or a cross-module write to a root global as a constant fact.
- A step's outgoing transition guard also reaches the first transition of an
  `ALTERNATIVESEQ` branch, and a forward fork target is not reported as
  unreachable.
- Reset contamination is detected in code declared directly on the
  BasePicture, not only inside submodules and module types.
- The Results view includes per-run analyzer findings, keeps findings with
  different payloads in separate rows, and acknowledges them separately.
- `latest` refuses to fall back to another project's run, old-schema run files
  are pruned, and clearing acknowledgements reports a failed removal.
- The analyzer corpus executes manifests by `mode` instead of file-name prefix,
  rejects duplicate JSON keys and count drift, runs with the cache disabled,
  and covers the datatype-field and module-type-usage analyzers.
- PictureDisplay paths to external `.wmf` and `.emf` assets are skipped
  silently instead of being reported as unresolved, and they no longer emit a
  graphics validation warning.
- Value-widget bindings (`TextBox_`, `CheckBox_`, `OptBut_`, `ComBut_`) count as
  reads as well as writes, so a variable displayed only by a widget is no
  longer reported as never read.
- A variable wired into an out-of-origin or unresolved submodule is treated as
  consumed and is no longer reported as unused or never read. This applies to
  locals and module parameters.
- Reads in cyclic equation blocks are no longer reported as read-before-write;
  equation-block writes still initialize later step reads.
- A step's outgoing transition is evaluated before that step's `EXITCODE`, so a
  reset written on exit no longer makes the guard look permanently false.
- A `:Old` read is no longer folded to the declaration default after the
  variable has been written, so a scan-history check is not reported as an
  always-false condition.
- A condition is no longer folded to a constant when it reads an unmapped
  module parameter of a library target, a local a submodule writes through a
  parameter mapping, or an `OpSave` declaration initializer that only applies to
  the first start.
- Reset contamination recognizes a module's own `Reset`/`ResetOld` block, does
  not treat a sequence whose `.Reset` is externally driven as a reset path, and
  lets a reset of a record field clear its nested fields.
- An unused module-type parameter is not reported when the analyzed target is a
  library, because the connecting program outside the target consumes it.
- The datatype duplication finding now reports field groups that several record
  datatypes repeat, suggesting a nested record, instead of counting variables
  that share a complex type.
- Non-State multi-site writes treat equations guarded by different
  ``NOT <Seq>.Reset`` flags as mutually exclusive, so sibling operation
  equations no longer look like concurrent writers.
- An enable flag that defaults to True is not reported as an unsafe startup
  default when the thing it enables is an alarm, warning, message, log, or
  display rather than equipment or logic.
- Non-state multi-site findings require two write sites that can run in the
  same scan, use canonical module paths, and no longer treat a terminal step as
  a self-loop. Same-cycle reports an invoked parallel node once.
- Datatype-field findings are reported only for datatypes and fields with no
  consumer in the scanned workspace; a module that leaves some fields untouched
  no longer produces per-instance read-only or never-read findings.
- ICF programs are derived from each file's entries instead of the filename, so
  a multi-program file validates each referenced program. The journal-parameter
  record-completeness rule is removed; the identity rule covers the
  DCStoMES/MEStoMES groups only.
- Module-type usage is decided by the reverse consumer closure, including
  transitive consumers and the ABB root. One consumer suppresses the finding,
  and `PRIVATE_` definitions are never reported.
- Module cyclomatic complexity is the worst nested scope, not the sum of every
  equation block and step.
- SFC branch checks ignore the empty terminal step that closes a parallel
  branch and compare transition guards only between sibling alternative
  branches. An alarm is considered cleared when a submodule writes its bound
  parameter to `False`.
- A datatype that nothing declares or uses is reported once as an unused
  datatype; once a field is touched, the report names the unused fields.
- A failed analyzer names only the exception type in run history, CI output,
  and the UI; the full exception text appears when debug is enabled.
- Findings carry the scope in `context` and a parameter mapping in `relation`
  instead of overloading one key with both meanings.
- A completed run keeps its findings when one analyzer fails; only the failing
  analyzer is reported. Duplicate module-type names resolve within their own
  library, and datatype-field findings stay inside the analyzed target.
- The UI treats view text as plain text, so a message with brackets cannot lose
  text or abort the error dialog.
- File-open, new-configuration, and quit actions respect the busy and modal
  guards, and an analysis run snapshots its configuration and project path.
- Configured targets are matched case-insensitively for the self-check, and a
  wrong-typed config value is rejected at load instead of failing later.
- A newly added ICF file invalidates the cached report. The unreachable
  foundation cache is gone, so there is no separate store left to clear.
- A failed program index no longer leaves root origins, record or module-type
  definitions, dependency edges, or a source file behind for a program that is
  reported as failed.
- ICF validation recognises an already-loaded program by its program name
  instead of the literal `BasePicture` keyword, so the in-memory program is
  reused.
- The parser dependency moves to 2026.11.7: a `SUBSEQUENCE`, `SUBSEQSTEP`, or
  `SUBSEQTRANSITION` wrapper may reuse the name of an element inside its own
  body without a false duplicate-name finding. Sibling steps and transitions
  must still be unique.
- Change Review continues with the remaining targets when one target fails and
  names every failure; it reports an error only when every target fails.
- An analyzer filter hides entries without clearing their selection, so the
  selection survives filtering and returns when the filter is cleared.
- A second interaction request waits for the active one instead of being
  completed as a denial, and cancelling a prompt or confirmation no longer runs
  the submission handler. Escape no longer re-saves a value or reports an empty
  name.
- Change Review source snippets are decoded with the parser's source reader, so
  compressed and byte-coded files keep exact character offsets.
- The AST refresh modal renders a bounded status tail and can always be closed,
  including while a rebuild is still running.
- A run with a failed analyzer is saved to run history with that analyzer marked
  failed, instead of being discarded, so the other analyzers' findings stay
  reviewable.
- Module-type resolution prefers the definition declared in the same source
  file, hides `PRIVATE_` types from other units, and follows the unit's
  dependency sidecar before the shared library folder. Duplicate type names in
  one library folder therefore resolve instead of failing the analyzer.
- Datatype-field findings stay inside the analyzed target. Dependency and
  reverse-consumer typedef bodies still contribute usage evidence, but no longer
  produce findings, and a `TypeDef:` path is only rewritten to an invocation
  inside the target rather than into another loaded unit.
- A rebuilt target or project list keeps its highlight, so Open and Remove stay
  enabled and act on the visible selection.
- Change Review compares datatypes, block, step and sequence names, and module
  paths case-insensitively, like the language does.
- Change Review reports steps with no code and steps nested in alternative,
  parallel or subsequence bodies as membership changes.
- Change Review snippet lookup is keyed by library and file, so same-named
  files in different libraries no longer read the wrong source.
- Change Review pairs reordered and shifted statements by position and target,
  so a changed `IF` block is one change instead of an add plus a remove, and an
  inserted statement does not misalign the statements after it.
- Change Review keeps a transition's own span (including a literal condition)
  and derives block spans from their statements.
- Record-field declarations retain their initializer and modifiers in Change
  Review.
- Frame-module code is indexed in the frame's own variable scope, so its
  references and call signatures are visible to Change Review.
- Read-only findings no longer include constant fields, and a parameter mapping
  that targets a name outside the declared list is no longer reported.
- The Results view hides empty module branches and keeps a finding's site,
  duplicate count, and previous writes visible.
- A reverse-library consumer that cannot load no longer discards the selected
  library's analysis. The batch falls back to one load per consumer, records the
  failing consumer, and keeps the library findings.
- ICF analysis reports a load-failure issue when a referenced program cannot be
  loaded instead of raising out of the analyzer.
- An AST refresh reports a target that cannot load and continues with the rest
  of the analyzed targets.
- An unknown parameter mapping target is reported for a mapping from a global
  source as well, matching the parser rule.
- An analyzer that raises now fails the command instead of producing an empty
  finding set with a zero exit code, and the failed run is not persisted.
- An unusable cache directory degrades to running without a cache instead of
  aborting analysis, and a cache write error no longer fails a target.
- An empty target list is reported as a configuration error instead of an
  internal error.
- `import sattlint.runs` works on its own; the application package no longer
  imports run persistence eagerly.
- A misspelled configuration key warns instead of being silently discarded.
- Interactive startup reports a malformed configuration cleanly instead of
  printing a traceback.
- Repeated modules with parameter mappings no longer report false drift caused
  by differing source positions, and datatype names compare case-insensitively.
- A module type instance resolves its body against the type's own library
  instead of the caller's library.
- A same-named datatype declared in different case no longer produces two
  entries with load-order dependent field resolution.
- An unknown PictureDisplay asset path can no longer resolve outside the
  program directory, and very large asset paths are rejected.
- The analysis summary counts loaded targets rather than the per-run analyzer
  pseudo-target.
- Run history records the project file, so adding or removing a target no
  longer hides earlier runs, and two projects with the same target names no
  longer share entries.
- The output log trims in batches instead of rebuilding the whole widget for
  every line once retention is reached.
- A failed setup save marks the project dirty instead of reporting the values as
  saved, and the file-browser add path no longer mutates the config before the
  duplicate-target check.
- Deleting a stored analysis run asks for confirmation.
- The Results view no longer presents an older stored run as the result of a run
  that was not saved.
- Moving through stored runs no longer reads and rebuilds on every highlight.
- The AST refresh status fallback no longer touches widgets from a worker
  thread.
- Text reports use section labels instead of internal kind identifiers.
- The corpus harness fails on a missing target instead of skipping, counts every
  emitted finding, and every manifest family is schema checked.
- The release smoke, the Markdown gate, and the contributor documentation now
  describe what the workflows actually run.
- A blank `program_dir` is no longer treated as the process working
  directory. A project that leaves the root empty cannot let a same-named
  source beside the invocation shadow a configured library body, and the cache
  versions are bumped so an entry built under the old search is not reused.
- The input-size preflight counts only the source files the parser indexes:
  one directory level per root, and each file once when configured roots
  overlap. A valid project is no longer refused for a nested file or a
  double-counted root.
- The variables analyzer passes the containing unit and its dependency
  sidecar into module-type resolution, so duplicate type names in one library
  resolve for parameter mapping checks, shadowing, and typedef analysis
  instead of being treated as external.
- The ICF analyzer's batch load carries the graph's unavailable libraries,
  so a reference that resolves through a missing library is reported as a
  dependency skip instead of an unresolved path.
- A sibling module that clears a root alarm flag now suppresses the
  never-cleared finding. A child local that shadows the root name is no
  longer mistaken for a write to the root global.
- A text CLI error prints its message once instead of also dumping the detail
  mapping, and `--output ""` is rejected like the other path options.
- `baseline update` and `baseline diff` reject a run recorded against another
  project, so one project's baseline cannot take another project's identities.
- The Results view clears its tree and finding text when the open project is
  removed, and a run with only project-wide analyzers no longer creates and
  prunes the analyzer report cache it would never read.
- A skipped run record explains a missing `latest` only when it belongs to the
  queried project, and its message reads as complete sentences.
- A missing optional root or ICF directory no longer disables the AST and
  report caches. Only existing paths enter the manifest, and the cache key
  records whether each configured root exists, so creating or removing one
  still invalidates the entry.
- A load session's proven-target skip set applies only when the loader
  resolves the same roots, so a second configuration with the same target
  names cannot make its targets vanish.
- Target discovery follows the parser's root order and drops a later root
  whose directory name is already present, so it no longer lists a target
  the loader can never resolve.
- A child analysis that fails every target keeps the per-target failures and
  their count from its error envelope instead of reporting one synthetic
  `analysis` failure.
- Abandoned cache temporary files are removed during cleanup, and an empty
  manifest is a cache miss instead of an entry that can never go stale.

## [2026.11.4] - 2026-11-12

SattLint 2026.11.4 pairs with `sattline-parser==2026.11.4` and completes the
parser AST migration.

### Fixed

- A target that fails to load no longer produces a successful headless run.
  Diagnostics are captured with the run output, the command exits with a
  target-loading error, and the partial run is not saved to run history. JSON
  and NDJSON commands keep stderr machine-readable, and the interactive shell
  reports that the run was incomplete.
- Report cache keys include the analyzer settings under `analysis`, so changing
  a threshold or naming option cannot reuse a report computed with other
  settings.
- Change Review reports declaration initializer and modifier changes, root
  module parameter declarations, and sequence fork target or break changes.
- Function calls inside expressions apply their declared output writes, so a
  later condition does not treat the previous value as still current. Shared
  dependency-usage and scan-order collection use the same argument directions.
- Graphics bindings contribute their references and call signatures to the
  semantic index again. Quoted symbols in tails no longer count as variable
  reads or writes.
- Opening a project preserves the user's saved run-history, output-retention,
  and Change Review settings. Root module parameters now resolve, are indexed
  as parameter definitions, and participate in variable analysis.
- Run history reports a failed save instead of returning an identifier for a
  run that was not written, and old runs are pruned only after a successful
  save.
- Parser validation diagnostics no longer depend on the removed severity field.
  Every final diagnostic is an error, and diagnoses the parser marks as
  tentative become notices.
- Module definition code blocks are read from `equationblocks`, matching the
  parser model.
- Graphics companion records, bindings, and picture display correlations live on
  the project graph instead of on the parser's AST. Attachments resolve for the
  merged base picture the analyzers receive, and parser `var` bindings are
  normalized to `VarRef` at the graphics seam.
- Module type resolution reads library dependencies from the project graph.
- Source loading uses the parser's `load_source_text` and `source_text_for_parse`
  helpers, so byte-coded streams and compressed sources keep the parser's
  character coordinates instead of a SattLint-local decode pipeline.
- Comment placement is left to the parser grammar. The commented-out-code
  detector reads keyword facts from the parser constants instead of a local
  keyword list.

### Changed

- Parser access in shipped code goes through one module,
  `sattlint.parser_api`, so a parser release that moves internal modules cannot
  break `src/` imports. Tests may reach `sattline_parser` directly for surface
  contract coverage. The unused `sattlint.models.ast_model` compatibility
  wrapper is removed.
- Analyzer traversal reads the parser model through typed fields and the
  `walk` API. The shared variable and call-site collectors in
  `sattlint.core.ast_tools` are filters over that walk.
- Requires `sattline-parser` 2026.11.4, pinned exactly.
- Added reference-visibility tests over real parser output for text objects,
  pick buttons, header arguments, clipping tails, procedure calls, interactor
  bodies, and literal versus variable parameter mappings. The corpus manifests
  pass under 2026.11.4, and the differential against a 2026.11.3 worktree
  produced an identical finding set.
- Change Review now derives layout ignoring from parser field metadata instead
  of a global field-name list. Bound tails (`Enable_`, `Module_In_View`,
  coordinate tails, clipping tails) are semantic, spans and parser-marked
  layout fields are not, and comment streams stay a small SattLint policy
  exception. Assignment targets are collected with the parser `walk` API.
- Bumped the AST, project graph, foundation, and analysis report cache
  identities so cached graphs and reports from the previous parser release or
  analyzer settings are not reused.
- Call signatures and graphics validation messages now derive from the parser's
  `BuiltinFunction` and `GraphicsMessage` types instead of field-for-field
  copies. The four suppressed language diagnostics carry a written reason at
  the suppression site.

### Removed

- The reflective traversal layer: mapping, sequence, dataclass, `children`, and
  `__dict__` guessing in the analyzer path. A guard test rejects those patterns
  in `src/sattlint/analyzers`.
- The parser compatibility tests that exercised the retained parse tree. The
  exact-pin checks now live in the parser surface contract test.
- Tests that fed hand-built legacy tuple, dictionary, and
  `SimpleNamespace(children=...)` shapes to analyzer traversal helpers.
- The duplicate comment-placement pre-scan; the parser grammar now owns that
  check.
- The historical parser upgrade plan moved from the repository root to
  `docs/parser-upgrade-plan.md`.

## [2026.11.3] - 2026-11-05

### Fixed

- Restored installs against the published parser. The previous range
  `>=2026.11.3,<2027` accepted `sattline-parser` 2026.11.4, which changes the
  AST surface before the analyzer migration lands, so a fresh install failed at
  import. This release pins the parser to the supported version.

### Changed

- Upgraded `sattline-parser` to `2026.11.3` and pinned it exactly. The parser
  now checks internal builtin registrations, carries the full
  configuration-defined record field tables, resolves SFC element names
  program-wide, keeps base-picture module parameters, and defaults project
  loads to invoked validation scope. The pin moves only together with the
  analyzer migration.

## [2026.11.2] - 2026-11-02

### Added

- Headless CLI for automation and agents: `sattlint project show`,
  `sattlint analyzers list`, `sattlint analyze --format json|ndjson|text`,
  `sattlint findings`, and `sattlint show <finding-id>`. Commands are
  non-interactive, keep data on stdout and diagnostics on stderr, emit a
  versioned JSON envelope, and use stable content-derived finding IDs.
  `analyze` supports `--project`, `--analyzer`, `--target`, `--module`,
  `--no-cache`, `--no-save`, `--fail-on {any,none}`, `--output`, and
  `--quiet`; `findings` supports run lookup (`latest` or an ID/prefix),
  analyzer/target/module/kind/rule filters, module-prefix grouping, and
  `--limit`. Text and Markdown output use human-readable finding labels;
  machine IDs stay in JSON and NDJSON. Pure syntax and project validation
  remain owned by the external `sattline-parser` tool.
- The results view can group findings by analyzer or by module. The module
  view collapses single-child module chains into one node, so long paths use
  less vertical space.
- `analyze` reports the id of the saved run in its JSON payload, and
  `--no-save` skips run-history persistence for one-off runs.

### Changed

- Field-level variable analysis aggregates reads and writes across every
  instance of a datatype before reporting, so partial-field findings describe
  the analyzed target instead of one instance. Whole-record access stays
  directional.
- Module parameters are treated as contract values: unused-assignment
  findings apply to locals only, including module-type parameters.
- SFC dataflow discards pending writes and constant traces between step
  phases (enter, active, exit) while transition conditions still see the
  latest values. Literal `TRUE`/`FALSE` conditions no longer produce
  always-true or always-false findings.
- Frame modules inherit their parent's parameter keys, so inherited
  parameters are treated as contract values rather than uninitialized locals.
- Change Review builds its semantic model from root-origin modules and skips
  dependency internals.
- Commented-code detection ignores abbreviated control-structure templates
  such as `IF Cond THEN ... ENDIF` instead of skipping every comment that
  contains an ellipsis.
- Min/Max bound detection also recognizes the marker before a trailing path
  segment, for example `_Min_Mn.Value`.
- PictureDisplay checks treat an existing `.emf`/`.wmf` asset as present and
  report that content inspection is not implemented instead of unresolved.
- `.slproj` analysis overrides survive merging with the default configuration.

### Fixed

- Field read-only and never-read findings were duplicated or reported per
  instance instead of per analyzed datatype.
- Unused-assignment findings were reported for module parameters.
- Literal conditions produced always-true and always-false dataflow findings.
- Dead-overwrite and conflicting-constant findings crossed SFC step phases.
- Frame-module parameters were classified as uninitialized locals.
- Existing `.emf`/`.wmf` PictureDisplay assets were reported as unresolved.
- Template ellipses suppressed commented-code findings for real code.
- `.slproj` analysis settings were dropped when the project configuration was
  merged with defaults.

## [2026.11.1] - 2026-11-01

### Changed

- Validation is now single-source in `sattline-parser`. `sattlint syntax-check`
  and the analyzer type helpers consume `sattline_parser.validation`; SattLint
  keeps only policy and error shapes. The duplicated rule modules, builtin
  signature tables, builtin datatype tables, and datecode comparison are
  removed, and the parser validation suite is the rule oracle. Builtin call
  checks understand optional trailing async/debug parameters and object handle
  types, so existing projects do not gain false arity or type findings.
- Project loading consumes the parser project layer directly: per-program
  diagnostics, library and resolved-base provenance, datecode conflicts, and
  cycle paths come from the loaded project. Definition datecode conflicts are
  now compared against the full loaded registry instead of first-wins maps, so
  real projects can surface conflicts that were previously missed.
- Graphics companions consume the parser's `GraphicsModel`. SattLint keeps the
  workspace asset checks, code correlation, and notice wording, and the second
  binding and record scanner is deleted.
- Parser-core compatibility wrappers are gone. Grammar constants and the
  transformer are imported from `sattline_parser` directly.
- The parser adapter no longer reads a refresh mode. AST-only refreshes pass
  `LoadValidation.NONE` to the parser and skip the program view explicitly,
  instead of branching inside the adapter.
- Upgraded `sattline-parser` to `>=2026.11.2,<2027`.
- Project loading now uses the parser's invoked validation scope. The selected
  target is validated in full; dependency libraries are limited to the module
  types the target invokes, transitively, so unused library internals no longer
  add findings.
- Validation performance improved substantially through the parser release:
  the type graph is reused per program instead of per expression, and a warm
  cache load no longer unpickles every AST just to prune it.
- The `sattline-parser` 2026.10.1 API migration is included:
  `read_text_cp1252` (strict Windows-1252, no encoding fallback)
  replaces `read_text_with_fallback`; `SEQFORK`/`SEQBREAK` are now a suffix on
  `SFCStep.fork`/`SFCTransition.fork` (`SFCBreak` is gone); optional
  `SFCSubsequence.name` values are handled. Analyzer, validation, change-review,
  test, and corpus-fixture call sites were updated to the new model.
- Sequence validation treats a fork suffix as terminating the linear path, so
  nodes after a `SEQFORK` are left to the reachability analyzer instead of being
  reported as consecutive steps or transitions.

- Final parser project-layer milestone: the `SattLineProjectLoader` shell is
  fully retired. `project/loader.py`, `project/loader_base.py`, and the final
  loader seams are deleted; all loads now route through
  `loader_config.build_parser_binding` (returns a `ParserProjectBinding`) into
  `parser_adapter.load_parser_project`/`convert_project_into_graph`. `loading.py`
  owns the `_load_parser_graph`/`_visit_target_into_graph` seams and reads
  dependency names via `parser_adapter.find_dependency_path`/`read_dependency_names`;
  reverse-consumer resolution passes injected callables into
  `loading_support._include_reverse_library_consumers`. `engine.py` re-exports
  `ParserProjectBinding` and the parser-adapter errors.
- Phase 6 of the parser project layer: retired the old recursive-loader
  machinery from SattLint. `loader_lookup.py` is deleted; `CacheManager`,
  `cache/classes.py`, and `cache/__init__.py` no longer track the parser-owned
  `FileLookupCache`/`FileASTCache` (the parser owns those behind its own
  `cache_dir=None` contract, keeping the SattLint adapter hermetic); the
  `use_file_ast_cache` seam, `ast_cache_counts`, the `ast_cache_save` refresh
  stage, the `contextual_lookup`/`SattLineProjectLoaderDependencies` plumbing,
  and the legacy `**kwargs` loader-factory path are all removed.
- Phase 7 docs and cleanup: `ARCHITECTURE.md`, `AGENTS_REFERENCE.md`,
  `PYTHON_API.md`, and the `README.md` project-files section describe the
  parser-adapted project loading (`loader_config.build_parser_binding` +
  `parser_adapter` → parser project layer → `ProjectGraph` reindex) and the
  parser-owned cache split.

### Added

- Phase 5 parser project layer: the SattLint project loader delegates all
  SattLine discovery, dependency resolution, and parsing to `sattline-parser`'s
  project layer through `sattlint.project.parser_adapter`, with
  `SattLineProjectLoader` in `sattlint.project.loader` reduced to a thin
  temporary compatibility shell. Per-program semantic validation, graphics
  companion handling, dependency version-conflict detection, library naming,
  and indexing behavior are preserved; the corpus, app-loader, analyzer, and
  new adapter test suites all pass.

### Removed

- The duplicated invalid corpus fixtures and their unreferenced manifests are
  removed. Language-validation fixtures live in `sattline-parser`; the SattLint
  corpus keeps analyzer and semantic fixtures only.
- The `sattlint.grammar` constants shim, the `sattlint.transformer` package, the
  `sattlint.validation` facade, the dead external-datatype validation flags, and
  the temporary parity snapshot scripts are removed.

## [2026.9.3] - 2026-09-16

### Added

- Change Review: a TUI-only semantic diff and impact analysis between the
  official and draft versions of a configured project, producing a compact
  JSON + Markdown review artifact. Triggered from the Analyze view via the
  `Generate Change Review` button; output directory configured through the
  App Settings `review.output_dir` setting.
- Dataflow `conflicting_constants` finding: the same variable is assigned two
  different constant values on one path with a read in between (path-sensitive,
  so branch-exclusive constants do not fire). Replaces the removed
  `loop-stability` conflicting-setpoint analyzer.
- Cyclomatic-complexity equation-block finding (`equation.cyclomatic_complexity`)
  that flags equation blocks exceeding the configured threshold.
- Configurable engineering-spec prefixes under `analysis.spec_compliance`
  (`step_prefix`, `transition_prefix`, `sequence_prefix`, `equation_prefix`),
  with opt-in sequence-name and equation-block-name prefix checks.
- PictureDisplay above-base finding (`picture_display_paths.above_base`) for
  paths that escape above the base picture of the declaring module.
- Configurable analyzer thresholds and token sets under `analysis`:
  `cyclomatic_module_threshold`, `cyclomatic_step_threshold`,
  `cyclomatic_equation_block_threshold`, `fan_in_out_threshold`, and
  `unsafe_default_tokens`.

### Changed

- Analyzer descriptions rewritten for plain-English clarity and concrete
  examples across the whole catalog (variables, datatype-fields,
  picture-display-paths, icf, sfc, comment-code,
  spec-compliance, alarm-integrity, cyclomatic-complexity, same-cycle,
  dataflow, version-drift), with the version-drift and datatype-mismatch
  semantic rules reframed to match.
- Analyzer execution no longer has a dependency graph: `AnalyzerSpec.requires`,
  the registry validation/order helpers, the dispatcher requirement-expansion
  helpers, and `plugin.requires` are gone. Each analyzer is self-contained and
  selection is exact — the analyzers that run are exactly the selected ones.
- Analyzers now declare a `scope` (`per-target` or `per-run`); `icf` is
  `per-run` and runs exactly once per session, and the checks runner splits the
  batch by scope instead of branching on the ICF key.

### Removed

- All CLI subcommands and flags: `sattlint` is now a single no-argument TUI
  launch. `analyze`, `cache-prune`, `syntax-check`, `init`, `--project`,
  `--config`, `--no-cache`, `--quiet`, `--debug`, `--version`, `--ui`, and the
  rest are gone; every capability is reachable from the Textual UI.
- The cross-analyzer `derived_reports` memoization compartment
  (`ReportsByKey`) and `run_registry_analyzer(use_shared_artifacts=...)`, along
  with the now-dead semantic reuse counters. The opportunistic per-target
  foundation / collected-views cache remains.
- The `loop-stability` analyzer (conflicting-setpoint findings): superseded by
  the dataflow `conflicting-constants` finding, its semantic rule
  (`semantic.loop-conflicting-setpoint`) is hard-deleted.
- The `mms-interface` analyzer (duplicate-tag / datatype-mismatch / dead-tag
  findings) along with its registry spec/delivery templates, `mms` package,
  `mms_report`, corpus manifests, and fixtures. Its MMS datatype-mismatch and
  version-drift semantic-rule reframes followed.
- The `depends_on_analyzers` delivery metadata field (both template and
  `AnalyzerDeliveryMetadata`); it had no consumers.
- `picture-display-paths` no longer suppresses `missing_program` findings for
  library targets: `Program:`-coupling references in libraries are always
  reported (`picture_display_paths.unresolved`). `missing_parent` (above-base)
  stays suppressed for library targets.
- Variables findings that duplicated the parameter-mapping contract layer:
  UI/display-only variables, naming-to-behavior role mismatches, name
  collisions, and required-but-unconnected parameters (display-only variables
  and collisions now surface through the remaining UNUSED / READ_ONLY_NON_CONST
  / parameter-mapping findings).
- The orphaned `layout_overlap` label and the unused `symbolic_lite.py`
  symbolic-execution engine together with its registry delivery template.
- The `numeric-constraints` analyzer (limit-violation findings) and the
  `parameter-drift` analyzer, together with their registry spec/delivery
  templates, semantic rules, corpus manifests, and fixtures.
- The display-only metadata layer on analyzer findings: `severity`,
  `confidence`, `category`, and `applies_to` are gone from `Issue`,
  `AnalysisFinding`, `SemanticRule`, and the rule-metadata catalog. Findings
  are now identified by `rule_id`, `explanation`, and `suggestion` only, and
  the `SimpleReport` / SattLine semantics summaries no longer print a
  severity/confidence column. The per-analyzer `supports_live_diagnostics`
  spec flag and the library-target `severity="info"` branch in
  picture-display-paths were removed with it.
- The standalone `shadowing` analyzer: the finding now folds into the
  `variables` analyzer (`IssueKind.SHADOWING`, reported by default).
- The standalone `unsafe-defaults` analyzer: the unsafe-boolean-default
  finding now folds into the `variables` analyzer as a lifecycle kind
  (`unsafe_boolean_default`, reported by default).
- The standalone `signal-lifecycle` and `data-dependency` analyzers: their
  read-before-write and initialization-order findings merge into one
  `variables` lifecycle finding (`read_before_write`, reported by default)
  with a single exclusion policy (init value / module parameters /
  same-module declaration). The old `semantic.signal-lifecycle-*` and
  `semantic.data-dependency-*` rule ids are hard-deleted; the merged rule is
  `semantic.read-before-write`.
- The SFC transition always-true/always-false findings: folded into dataflow's
  `condition_always_true` / `condition_always_false` (dataflow already
  evaluates every transition guard); the SFC guard-truth engine is gone and
  `semantic.transition-always-*` ids are hard-deleted.
- The parallel write-race finding moved from `sfc` to `same-cycle`, sharing
  the existing parallel-branch hazard collection; `sfc` no longer runs a
  second SFC-aware variables traversal for it.
- The non-state multi-site finding moved from `same-cycle` to `dataflow` as
  `dataflow.non_state_multi_site`; the old `same_cycle_non_state_multi_site_hazard`
  kind and `semantic.same-cycle-non-state-multi-site` id are hard-deleted
  (new rule id `semantic.non-state-multi-site`).

## [2026.9.2] - 2026-09-10

### Fixed

- The released wheel was missing `sattlint/ui/app_textual.tcss`, so a bare
  `sattlint` invocation (interactive Textual shell) crashed with
  `FileNotFoundError`. The UI stylesheet is now declared as package data so it
  ships in the wheel.
- Added a clean-wheel smoke check (`import sattlint.ui.app_textual`) to the
  Linux, Windows, and publish gates so missing package data fails CI instead of
  breaking installs after release.

## [2026.9.1] - 2026-09-09

### Added

- Strict single-file syntax validation via the `syntax-check` CLI command.
- Configurable heuristic static analysis (`analyze`) over `.slproj` project files.
- `.slproj` project scaffolding via `sattlint init`, explicit `--project PATH`,
  and auto-discovery from the current working directory.
- ICF validation and graphics-rule analysis.
- Textual interactive UI for guided setup, analysis, and tools workflows.
- Config validation (`validate-config`) and cache pruning (`cache-prune`).
- Single-source package version export via `sattlint.__version__`.
- CLI `--version` support.
- Release and security repository metadata.

## [0.1.1] - 2026-04-23

### Added

- Static analysis and parser validation for SattLine projects.
- Non-interactive `syntax-check` CLI command for strict single-file validation.
- Analysis pipeline entry points.

### Notes

- This entry establishes the changelog baseline for future tagged releases.

[2026.11.4]: https://github.com/SorenHJohansen/SattLint/releases/tag/v2026.11.4
[2026.9.3]: https://github.com/SorenHJohansen/SattLint/releases/tag/v2026.9.3
[2026.9.2]: https://github.com/SorenHJohansen/SattLint/releases/tag/v2026.9.2
[2026.9.1]: https://github.com/SorenHJohansen/SattLint/releases/tag/v2026.9.1
