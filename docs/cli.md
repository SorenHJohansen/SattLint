# CLI Reference

Running `sattlint` with no arguments opens the interactive shell when stdin and
stdout are terminals, and exits 2 with the usage otherwise. Running
`sattlint <command>` uses the headless CLI. Headless commands never prompt,
write data to stdout, write diagnostics to stderr, and return a documented exit
code.

[FEATURE_GUIDE.md](../FEATURE_GUIDE.md) is the one-page command map. This page
is the full reference, including selection rules and output contracts.

## Commands at a glance

| Command | Purpose |
| --- | --- |
| `sattlint project show` | Show the resolved project settings. |
| `sattlint project targets` | List the targets the configured roots provide. |
| `sattlint project check` | Validate the project schema, roots, and targets. |
| `sattlint project init` | Create a minimal version 2 project file. |
| `sattlint project migrate` | Upgrade a version 1 project file to version 2. |
| `sattlint analyzers list` | List selectable analyzers with keys, categories, and metadata. |
| `sattlint analyze` | Run analyzers and report findings. |
| `sattlint inspect` | Query module instances, mappings, symbols, references, and calls without running analyzers. |
| `sattlint review` | Generate HTML Change Review reports. |
| `sattlint findings` | Query findings from a stored run. |
| `sattlint show` | Show one finding by its stable ID. |
| `sattlint runs list` | List stored runs with status and counts. |
| `sattlint runs show` | Show one stored run, including analyzer and failure detail. |
| `sattlint runs prune` | Remove run records this build cannot read. |
| `sattlint baseline update` | Accept the current findings as the checked-in baseline. |
| `sattlint baseline diff` | Compare a stored run with the baseline without writing it. |
| `sattlint --version` | Print the package version and any cached update advisory. |

## Update advisory

The interactive shell checks PyPI at most once every 24 hours. Headless commands
never refresh that cache. Text commands print a cached advisory to stderr after
their normal output, and `sattlint --version` prints it after the version line.
Machine formats (`json`, `ndjson`, `sarif`) and `--quiet` suppress the advisory.

The advisory only suggests an upgrade. SattLint never installs one. Set
`[updates] enabled = false`, or set `SATTLINT_NO_UPDATE_CHECK`, `NO_UPDATE_CHECK`,
or `CI`, to disable it.

## Project selection

Every analysis command needs a `.slproj` project file.

- `--project PATH` accepts a file or a directory.
- A directory must contain exactly one file ending in `.slproj`.
- Without `--project`, SattLint walks upward from the current working directory.
  At each directory it uses the literal `.slproj` when it exists; otherwise the
  only `*.slproj` file there. The suffix match is case-insensitive, directories
  are ignored, and the walk stops at the first directory with a candidate.
- Two or more project files in that directory is an error that lists the
  candidates; pass `--project` to choose one.
- An explicit `--project` skips discovery.
- A blank `--project` value is a usage error instead of falling back to
  discovery.
- Project settings merge over the user configuration.

`findings`, `show`, `runs list`, and `runs show` use the same discovery rule to
scope stored-run queries. `latest` resolves to the newest run recorded for the
resolved project. `runs list` with no discoverable project lists every stored
run; `runs show latest` still requires a scope.

See [Project files](project-files.md) for the schema and merge rules.

## `sattlint project show`

Prints the effective project after merging project and user configuration.

Options: `--project`, `--format {json,text}`, `--output`, `--quiet`.

The JSON payload contains:

- the project path and root directory;
- the project schema version;
- the load mode;
- configured targets, listed once even when a name is repeated in the project
  file, with a warning naming each repeat and the spelling that is kept;
- the project's analyzer selection;
- the effective string capacities;
- the effective `[analysis]` settings, with defaults resolved;
- the resolved program, ABB, ICF, and additional library paths;
- the config file path and whether it exists;
- the cache directory, run-history directory, and Change Review directory.

Because the analysis settings are resolved rather than copied from the file, a
setting left out of the project or user configuration appears with the value the
analyzers actually use. Configuration validation follows the same merge: an
optional ICF or library directory is checked only when a selected analyzer or a
configured target needs it, so an unused path does not block an unrelated run.

```bash
sattlint project show --project app.slproj
sattlint project show --project ./projects --format json
```

## `sattlint project targets`

Lists every target the configured roots provide, with the inferred kind
(`program` or `library`), the resolved file path, and any identity problem. The
text summary names the project, the active mode, and the target count; warnings
and errors follow as bullet lists.

Options: `--project`, `--format {json,text}`, `--output`, `--quiet`.

- A target under `program_dir` is a program; a target under `ABB_lib_dir` or an
  `other_lib_dirs` entry is a library. The kind is inferred from the root, not
  parsed from the source.
- A unit's `.s` and `.x` files are one target: they are the draft and official
  versions of the same unit, not a duplicate.
- Two files for one unit with the same extension shadow each other and produce
  a warning.
- A configured target that repeats an earlier name, including a case-only
  repeat, produces a warning that names both entries and the spelling that is
  kept.
- The same unit name in two roots produces a warning that names the winning
  root and path and the other root that provides it. The loader uses the first
  match, searching `program_dir`, then `other_lib_dirs`, then `ABB_lib_dir`.
- A configured target that keeps a file suffix, or that is not found in any
  configured root, is an error that suggests the correction.
- Source files the active mode does not read are reported as a warning with
  their extension counts and the mode that would read them. The JSON payload
  also carries the full `ignored_files` list, so an empty target list is not
  mistaken for an empty directory.
- The command exits `1` when it reports an error and `0` otherwise. Warnings,
  including a duplicate unit provided by two roots, do not change the exit
  code. A missing project is exit `2`.

```bash
sattlint project targets --project app.slproj
sattlint project targets --format json
```

## `sattlint project check`

Validates the project schema, configured roots, and target identity without
running analyzers.

Options: `--project`, `--format {json,text}`, `--output`, `--quiet`.

The check combines the conditional filesystem validation with the target scan,
so an unused optional directory does not fail it while a missing required root
does. It reports the active mode and the ignored source
files the same way `project targets` does. A configured target that appears
more than once, including a case-only repeat, and a unit name that two roots
both provide are warnings rather than errors, because the loader analyzes the
unit once from the winning root; the text result then reads `ok (warnings)` and
the exit code stays `0`. The JSON payload carries `ok`,
`errors`, `warnings`, `target_count`, `mode`, and `ignored_files`. The command
exits `0` when the project is valid, `1` when a configured root or target is
unusable, and `2` when the project is missing or unreadable or a value fails
validation, such as an analyzer setting, a byte limit, or another schema rule.

This is project validation, not source validation: SattLine syntax and
language rules stay with the parser package.

```bash
sattlint project check --project app.slproj
```

## `sattlint project init`

Writes a minimal valid version 2 project file. A bare path names a directory:
the directory is created when it is missing and the project file is written
inside it as `.slproj`. Only a path that already ends in `.slproj` names the
file itself. Parent directories are created, and an existing file is never
overwritten.

The mode follows the source files already in the target directory: a directory
with only official files gets `official`, a directory with any draft file gets
`draft` so no file is hidden, and an empty directory keeps the documented
`official` default. The command prints the chosen mode and the reason.

Options: `PATH` (a directory or a `.slproj` path, default the current
directory), `--format {json,text}`, `--output`, `--quiet`.

```bash
sattlint project init
sattlint project init ./demo
sattlint project init ./demo/app.slproj --format json
```

A new user can go from an empty directory to a valid target list with three
commands:

```bash
sattlint project init
sattlint project targets
sattlint project check
```

## `sattlint project migrate`

Upgrades a version 1 project file to version 2 in place. Version 1 predates the
required `[string_capacities]` table; loading one works but reports a warning
that names the missing table and the standard values, so the migration is the
durable fix.

- The original bytes are copied to `<project>.v1.bak` before the file is
  replaced atomically.
- Unknown top-level keys are preserved.
- A version 1 file whose explicit capacities conflict with the required shape
  is refused instead of rewritten.
- A file that is already version 2 is not rewritten, so the command is
  idempotent and safe to run in a pipeline.

Options: `--project`, `--format {json,text}`, `--output`, `--quiet`.

```bash
sattlint project migrate --project app.slproj
```

## `sattlint analyzers list`

Lists every analyzer a run can select. The `key` value is the exact value for
`--analyzer`.

Options: `--format {json,text}`, `--output`, `--quiet`.

The text listing shows each analyzer's key, category, default finding severity,
display name, and a `(slow)` marker on slow analyzers. JSON output adds the
description and a `slow` boolean. The same catalog drives the CLI and the
interactive Analyze view. The slow marker is advisory and never changes which
analyzers a run selects.

```bash
sattlint analyzers list
sattlint analyzers list --format json
```

## `sattlint analyze`

Runs the selected analyzers against the project targets.

| Option | Effect |
| --- | --- |
| `--project PATH` | Project file or directory. |
| `--analyzer KEY` | Analyzer to run; repeatable. Overrides the project's `analyzers` list. |
| `--target NAME` | Analyze only this target; repeatable. Names must be configured. |
| `--module PREFIX` | Report only findings in this target, or at or below this module path; repeatable. |
| `--fail-on {error,warning,any,none}` | Exit `1` at or above this severity, or always exit `0`; default `any`. With `--baseline`, only added or changed findings are considered. |
| `--baseline PATH` | Compare the filtered findings with a checked-in baseline and fail only on new or more severe ones. |
| `--no-cache` | Ignore stored analyzer reports for this run. The parsed project graph is still reused. |
| `--no-save` | Do not store the run in run history. |
| `--refresh-ast` | Load each target through the parser instead of reporting a cached target without loading its project. The parser still validates its per-file AST cache against the source bytes. |
| `--progress` | Emit machine-readable progress records on stderr while the run is in progress. |
| `--diagnostics {full,summary,none}` | Detail of the human-readable report on stderr; default `full`. |
| `--run-id-file PATH` | Write the saved run ID to `PATH` after the run is stored. |
| `--include-parser-diagnostics` | Include accepted parser diagnostic sites in a top-level `parser_diagnostics` array and the text report. |
| `--format {json,ndjson,sarif,text}` | Output format; default `text`. |
| `--output PATH` | Write output to a file instead of stdout. |
| `--quiet` | Suppress progress and diagnostics on stderr. |

Selection rules:

- The command line wins over the project's `analyzers` list.
- If neither names an analyzer, the command fails with an error that lists every
  selectable analyzer.
- Analyzer keys are case-insensitive.
- Selection is exact. Nothing is added, removed, reordered, or replaced.
- Slow analyzer markers are informational and never filter or change the
  selection.
- Targets are matched case-insensitively against configured target names.
- A run whose selected analyzers are all per-run does not load targets, so it
  can run in a project with no configured targets. A selection that includes a
  per-target analyzer requires at least one configured target.
- A `--module` filter may name a configured target. `--module Demo` selects
  every finding the target reported, and `--module Demo.Pump` selects the
  findings at or below `Pump` in that target. A module path on its own, such as
  `--module BasePicture.Pump`, keeps matching the raw reported path.
- A `--module` prefix that matches none of the target names or module paths the
  run reported is a usage error with exit code `2`, instead of an empty report
  that exits `0`.
- An empty filter value is a usage error.

Analyzers run in the parent process, one at a time, in the run's declared order.
The `variables`, `datatype-fields`, and `same-cycle` group stays adjacent in
producer order with `variables` first, so the later passes reuse the work the
first one published.

Severity thresholds:

| `--fail-on` | Exit `1` when |
| --- | --- |
| `error` | at least one `error` finding exists |
| `warning` | at least one `warning` or `error` finding exists |
| `any` | any finding exists, regardless of severity |
| `none` | never |

Only the filtered findings decide the exit code. A value outside this set is a
usage error with exit code `2`.

With `--baseline PATH`, the same filtered findings are compared with the
baseline first, and the exit code depends only on the added and changed entries:

| `--fail-on` | Exit `1` when |
| --- | --- |
| `error` | at least one added or changed entry is `error` |
| `warning` | at least one added or changed entry is `warning` or `error` |
| `any` | any entry was added or changed, regardless of severity |
| `none` | never |

Stale, moved, and unchanged entries never fail. A severity decrease is not a
change. Without `--baseline`, the previous table applies unchanged.

A relative `--baseline` path is resolved against the project root, so
`--project sub/app.slproj --baseline .sattlint-baseline.json` reads the file next
to the project. An absolute path is used as given.

`--baseline` is the CI gate. Review new findings, accept the known ones with
`sattlint baseline update`, and commit the baseline file. The `findings` command
is a query only and never applies the baseline.

Progress records carry a `sattlint-progress` prefix followed by a space and one JSON object
per line. Each record names the phase (`start`, `loading`, `analyzing`, or
`target-complete`) plus the target and analyzer positions, so a supervising
process can show live progress without parsing human diagnostics. `--quiet`
suppresses them together with the rest of the stderr output.

`--diagnostics` controls how much of each analyzer's human-readable report
reaches stderr. It never changes the findings on stdout.

| Value | Effect |
| --- | --- |
| `full` | Write each analyzer's report body. This is the default. |
| `summary` | Write one line per analyzer with its finding count, streamed as the run proceeds. |
| `none` | Write no analyzer report body. |

Target and analyzer headers, warnings, failures, the self-check output, and the
final summary are always written. A failed analyzer keeps its failure summary in
every mode, because that summary is stored and shown in Results. The interactive
shell runs with `summary`.

`--run-id-file PATH` writes the saved run ID to `PATH` after the run is stored,
so a supervising process does not need to read the output artifact to find the
run. A blank value is a usage error.

```bash
sattlint analyze --project app.slproj
sattlint analyze --project app.slproj --analyzer variables --format ndjson
sattlint analyze --project app.slproj --module Demo.Pump --fail-on none --format json
sattlint analyze --project app.slproj --fail-on warning
sattlint analyze --project app.slproj --no-cache --no-save
sattlint analyze --project app.slproj --baseline .sattlint-baseline.json --fail-on warning
sattlint analyze --project app.slproj --diagnostics summary --run-id-file run.id
```

The analyze summary carries `findings` (distinct findings after repeats
collapse) and `occurrences` (every reported issue), `by_severity`, `fail_on`,
and the completeness block described below.

### Module attribution

A full run reports a module-type problem once, at the type's declaration path.
A run limited with `--module` reports the same problem at the instance path you
asked to inspect. The two forms are alternatives, not duplicates: an
instance-level finding appears only in a scoped run.

### Datatype findings

A record datatype with no declaration or field access anywhere is reported once
as an unused datatype. Once any field is touched, the report names the fields
that stay unused instead.

### Output behavior on failure

If one or more targets cannot be loaded but at least one target succeeds, the
command still writes the successful targets' findings, adds a `failures` array
and a `failed_targets` count to the document, marks the failed targets in the
text summary, and returns exit code `2`. The partial result is not stored as a
completed run. A failed-attempt record is stored instead, so `findings --run
latest` refuses it rather than presenting an older success as current.

Each failure entry names the target, its `kind` (`load`, `read`, or `parse`),
a message, and the file, line, and column when the parser reported them; absent
positions are `null`. An unreadable file is reported as a `read` failure with
its path, not as a parse failure. A parse failure appends the parser's own
explanation, including the unexpected token and the expected alternatives.
Failure lists are capped at 12 entries and the remainder is summarized as a
count.

If every target fails, an analyzer raises, or the self-check fails, the command
writes diagnostics to stderr, removes any previous `--output` file, and returns
exit code `2`. The run is stored with a `failed` status and its failure detail,
so it becomes `latest` instead of an older successful run.
`findings --run latest` then exits `2` and names the failed run. A cancelled run
returns `130` and removes the stale output file; it is not stored. This prevents
a pipeline from archiving an old result as if it were fresh.

`--quiet` suppresses the unknown-project-key warning and the human summary, but
never the final error line.

### Completeness

Every analyze document carries `summary.completeness`, which states how much of
the configured target set the run actually covered:

- `analyzed`: targets that produced analyzer results;
- `analyzed_from_cache`: analyzed targets reported from the warmed report cache,
  so this run did not recount their parser diagnostics;
- `failed`: targets that did not load, each with its failure kind and the first
  line of the reason;
- `suppressed_parser_diagnostics`: parser diagnostics accepted without failing
  the load, counted by name;
- `unavailable_libraries`: dependencies the graph could not resolve.

A failed target produced no findings, and the text summary says so. An empty
finding list is not a clean result when a target failed or a diagnostic was
suppressed.

With `--include-parser-diagnostics`, the JSON and NDJSON documents add a
top-level `parser_diagnostics` array and the text report lists each accepted
site. Each entry carries `target`, `program`, `code`, `file`, `library`, `line`,
`column`, and `message`. Details are kept in the target completeness cache, so a
warm run reports them too. Without the flag the document shape is unchanged.
The flag is not accepted with `--format sarif`, which stays findings-only.

```bash
sattlint analyze --project app.slproj --include-parser-diagnostics --format json
```

## `sattlint inspect`

Queries one configured target without running analyzers or storing a run. The
command family reads the loaded parser project index that the analyzers also
adapt from. `modules` and `mappings` walk the target's invocation tree,
including nested single modules, frame modules, and module-type instances.

| Option | Effect |
| --- | --- |
| `--project PATH` | Project file or directory. |
| `--target NAME` | Configured target to inspect; required and case-insensitive. |
| `--refresh-ast` | Load the target through the parser; its per-file AST cache is validated against the source bytes. |
| `--format {json,ndjson,text}` | Output format; default `text`. |
| `--output PATH` | Write output to a file instead of stdout. |
| `--quiet` | Suppress progress and diagnostics on stderr. |

Subcommands:

| Subcommand | Options | Records |
| --- | --- | --- |
| `inspect symbol` | `--name QUERY`, `--limit N` | Symbol definitions matching the name or path suffix. |
| `inspect references` | `--name QUERY`, `--limit N` | References to the matching symbol. |
| `inspect calls` | `--name NAME`, `--limit N` | Builtin and procedure call sites with their resolved parameters. |
| `inspect modules` | `--module PREFIX`, `--limit N` | Module instances and nested single or frame modules with parameter mappings. |
| `inspect mappings` | `--module PREFIX`, `--limit N` | Parameter mappings flattened from the same module tree. |

Rules:

- `symbol` and `references` exit `2` with `symbol_not_found` when the name
  matches no definition. A definition with no references returns an empty
  record list.
- `calls` accepts an omitted or empty `--name` to list every resolved call.
- `--module` is repeatable and matches a module path prefix case-insensitively;
  `/` is treated like `.` and a `.*` suffix is removed. A value that names no
  segment, such as `.`, exits `2` with `invalid_filter`.
- `--limit` applies after filtering. `0` returns no records.
- JSON carries `schema_version`, `command`, `project`, `target`, `count`, and
  `records`; `query` or `module_filter` appears when relevant. NDJSON writes an
  `envelope` record followed by one `record` record per item.
- A load failure exits `2` with `target_load_failed`; an unconfigured target
  exits `2` with `unknown_target`.

Module records carry `module_path`, `instance_name`, `kind`
(`moduletype_instance`, `single_module`, or `frame_module`), `moduletype_name`,
`moduletype_origin_file`, `moduletype_origin_library`, `source_file`, `line`,
`column`, and nested `mappings`. Mapping records carry `module_path`,
`instance_name`, `moduletype_name`, `target`, `source`, `source_kind`
(`variable`, `literal`, `global`, or `unknown`), `source_literal`, `is_global`,
`is_duration`, `declared_datatype`, `source_datatype`, `target_direction`
(`input`, `output`, `inout`, or `unknown`), `source_file`, `line`, and
`column`.

```bash
sattlint inspect modules --project app.slproj --target Demo --format json
sattlint inspect mappings --project app.slproj --target Demo --module Demo.Pump --format json
sattlint inspect symbol --project app.slproj --target Demo --name Outlet03 --format json
sattlint inspect references --project app.slproj --target Demo --name Outlet03 --format json
sattlint inspect calls --project app.slproj --target Demo --name Timer --format json
```

## `sattlint review`

Generates Change Review artifacts without the interactive UI. It reuses the
same review engine as the TUI, so the HTML content is identical for
the same project and target.

| Option | Effect |
| --- | --- |
| `--project PATH` | Project file or directory. |
| `--target NAME` | Review only this target; repeatable. Defaults to every configured target. Names are matched case-insensitively. |
| `--output-dir PATH` | Directory for the artifacts. Defaults to the configured review directory. A missing directory is created. |
| `--format {json,text}` | Command summary format; default `text`. |
| `--output PATH` | Write the report to a file instead of stdout. The artifacts still go to the review output directory. |
| `--quiet` | Suppress progress and diagnostics on stderr. |

For each reviewed target the command writes one HTML report into the review
output directory. For example:

- `Demo - Change Review - 2026-11-19 10-20-30.123456 UTC.html`

The timestamp is UTC and comes from the review metadata. A relative
`--output-dir` resolves against the current working directory. The JSON summary
names the resolved project, the resolved output directory, every generated
artifact, and every failed target:

```json
{
  "schema_version": 4,
  "command": "review",
  "project": "/workspace/app.slproj",
  "output_dir": "/workspace/change-review",
  "targets": [
    {
      "target": "Demo",
      "html": "/workspace/change-review/Demo - Change Review - 2026-11-19 10-20-30.123456 UTC.html"
    }
  ],
  "failures": [],
  "generated_targets": 1,
  "failed_targets": 0
}
```

Exit codes:

| Code | Meaning |
| --- | --- |
| `0` | Every selected target generated an HTML report. |
| `1` | At least one target generated artifacts and at least one failed (partial). |
| `2` | Missing project, no configured or selected target, unusable output directory, or a usage error. Nothing was generated. |

The command never returns `0` when it generated no artifact. A partial review
still writes the successful targets' artifacts and returns `1`. A full failure
uses the CLI error envelope, names each failed target, and returns `2`.

```bash
sattlint review --project app.slproj
sattlint review --project app.slproj --target Demo --output-dir change-review
sattlint review --project app.slproj --format json --quiet
sattlint review --project app.slproj --format text --output review-report.txt
```

## `sattlint findings`

Reads findings from a stored run without analyzing again.

| Option | Effect |
| --- | --- |
| `--project PATH` | Project file or directory that scopes the run lookup. |
| `--run ID` | Run ID, unique prefix, or `latest`; default `latest`. |
| `--analyzer KEY` | Filter by analyzer key; repeatable. |
| `--target NAME` | Filter by target name; repeatable. |
| `--module PREFIX` | Filter by target or module path prefix; repeatable. |
| `--exact-module` | Require an exact module path match. |
| `--kind KIND` | Filter by finding kind or its documented label; repeatable. |
| `--exclude-kind KIND` | Exclude a finding kind or its documented label; repeatable. |
| `--min-severity SEVERITY` | Keep findings at or above `error`, `warning`, or `info`. |
| `--fields FIELD` | Limit finding JSON to these fields; repeatable or comma-separated. |
| `--group-by {none,module,analyzer,target,kind}` | Also return grouped counts; default `none`. |
| `--limit N` | Return at most N findings after filtering. |
| `--format {json,ndjson,sarif,text}` | Output format; default `text`. |
| `--output PATH` | Write output to a file instead of stdout. |
| `--quiet` | Suppress progress and diagnostics on stderr. |

Rules:

- Module filters match a path prefix by default and compare case-insensitively.
- A module filter may name a target. `--module Demo` selects every finding the
  target reported, and `--module Demo.Pump` selects the findings at or below
  `Pump` in that target. A raw path such as `--module BasePicture.Pump` keeps
  matching the reported module path.
- `/` in a module filter is treated like `.`.
- A `.*` suffix is accepted and removed.
- `--exact-module` requires at least one `--module`.
- `--kind` accepts either the kind key (for example `unused`) or its documented
  label (for example `Unused variable`). An unknown value exits `2`; it never
  returns an empty result with exit `0`.
- `--exclude-kind` accepts the same keys and labels and validates them the same
  way. Exclusions apply after the include filters, so excluding a kind that is
  also included yields no findings.
- `--min-severity` keeps findings at or above the named severity: `error` keeps
  only errors, `warning` keeps errors and warnings, and `info` keeps all
  severities. Without it there is no severity floor.
- `--fields` accepts serialized finding field names such as `id`, `kind`,
  `severity`, `module`, or `data`; repeated flags and comma-separated values
  both work. Unknown or empty field names exit `2`. It applies to `json` and
  `ndjson` output and is a usage error with `text` or `sarif`: in JSON the
  finding objects and the NDJSON `finding` records keep only the selected
  fields while the envelope, summary, groups, and `record_type` stay intact.
- The JSON `filters` object adds `exclude_kind`, `min_severity`, and `fields`
  only when those options are used, so default query documents keep their
  existing shape.
- `--exclude-kind` accepts every kind named in the run even when the registry
  does not define that kind.
- The summary counts both findings and occurrences, and reports `by_severity`.
  Repeated identical findings collapse into one entry with an occurrence count.
- `--limit` applies after filtering and before grouping.
- Each finding line starts with its severity tag, for example `[warning]`, then
  the target name, then the source location the loader recorded for the finding,
  for example `[warning] Demo  /work/app/programs/Demo.s:12:4`. The file is the
  resolved source path, so it is absolute when the configured root resolves to
  an absolute path; the CLI does not rewrite it to a repository-relative form.
  A span renders as `Demo.s:12-14:4`. The baseline file stores a project-relative
  file instead. A finding with only a line, or no location, stays readable
  without placeholders.
- `latest` resolves within the project: discovery from the current directory,
  or an explicit `--project`. A run recorded for another project is never
  returned.
- With no discoverable project, `latest` is refused with exit code `2` and a
  message that asks for `--project` or an explicit `--run`. An explicit run ID
  needs no project.
- `latest` includes a failed run. When the newest record failed, the command
  exits `2` with the `run_failed` code and a message that names the run and
  points at `sattlint runs show`; it never returns an older run's findings. An
  explicit `--run ID` naming a failed run is refused the same way.
- When a record newer than the resolved run cannot be read, `latest` exits `2`
  with the `run_unreadable` code instead of falling back to an older record.
  `sattlint runs list` names the skipped record and `sattlint runs prune`
  removes it.
- Text and NDJSON output name the resolved project next to the run.

```bash
sattlint findings --run latest
sattlint findings --project app.slproj --run latest
sattlint findings --run 2026-11-26T10-00-00 --format json
sattlint findings --module Demo.Pump --group-by module --format json
sattlint findings --group-by target --format text
sattlint findings --kind "Unused variable" --format json
sattlint findings --exclude-kind "Magic number" --min-severity warning --format json
sattlint findings --fields id,kind,severity,module --format json
```

`--quiet` drops the progress and diagnostic lines on stderr, including the
unknown-project-key warning. It never suppresses the final error line or the
document on stdout, so `--format json --quiet` writes only the JSON document to
stdout and nothing to stderr on success.

## `sattlint show`

Shows one finding, including its location and context, by its stable ID.

| Option | Effect |
| --- | --- |
| `FINDING_ID` | Stable finding ID from `analyze` or `findings`. |
| `--project PATH` | Project file or directory that scopes the run lookup. |
| `--run ID` | Run ID, unique prefix, or `latest`; default `latest`. |
| `--context N` | Show N source lines before and after the finding line range. |
| `--format {json,markdown,text}` | Output format; default `text`. |
| `--output PATH` | Write output to a file instead of stdout. |
| `--quiet` | Suppress progress and diagnostics on stderr. |

```bash
sattlint show f_7d3f9c1a --format markdown
```

Text output adds a `Severity:` line and `File:`, `Line:`, and `Column:` lines
when the finding records them. Markdown output adds `Severity` and `Location`
bullets. A location the analyzer does not know is omitted rather than shown as
zero.

`--context N` is read-only and reads the finding's source file through the
parser's source doors, which accept plain Windows-1252, byte-coded, and
marker-compressed SattLine text; compressed files use decoded display lines
when they keep the same line structure. JSON adds a `context` object with
`file`, `start_line`, `end_line`, `target_line`, `target_end_line`, and `lines`,
where each line carries `line`, `text`, and `is_target`. Text adds a `Context:`
section and Markdown adds a `## Context` code block, with `>` marking the target
lines; terminal and Markdown output sanitize control characters while JSON keeps
the source text unchanged. Without the flag the output is unchanged. A finding
without a source location, an unreadable file, or a line outside the file exits
`2` with `source_unavailable`.

A missing finding, an ambiguous run identifier, an unscoped `latest`, or a
newest run that failed is an error with exit code `2`.

## `sattlint runs`

Run-history commands read the stored records without analyzing again.

### `sattlint runs list`

Lists stored runs newest first. Each row shows the run ID, start time, target
count, finding count, status, and project. A truncated record shows
`[truncated]` beside its status, because its stored finding count can be
smaller than the analyzer reported.

| Option | Effect |
| --- | --- |
| `--project PATH` | Project file or directory that scopes the listing. |
| `--limit N` | Show at most N runs. |
| `--verify` | Parse every record instead of trusting its summary sidecar. |
| `--format {json,text}` | Output format; default `text`. |
| `--output PATH` | Write output to a file instead of stdout. |
| `--quiet` | Suppress progress and diagnostics on stderr. |

- With `--project`, only runs recorded for that project are listed.
- Without it, discovery walks up from the current directory. When no project is
  found, every stored run is listed.
- Listing trusts a record's summary sidecar, so a damaged record is not parsed
  on the fast path. `--verify` parses every record and reports the damaged ones
  with the reason and the project path when the store can attribute one. They
  are never silently dropped from a verified listing.
- Summary sidecars are written beside a record that saved successfully, so a
  valid sidecar is the listing source. Records this build cannot read that have
  no usable sidecar are counted and named after the table.
- The JSON document carries `project`, `runs`, `skipped`, and `skipped_count`.
  Each run carries `run_id`, `started_at`, `finished_at`, `project_tag`,
  `project_path`, `target_count`, `analyzer_count`, `finding_count`,
  `occurrences`, `issue_count`, `failure_count`, `status`, and `truncated`.
  `occurrences` counts every issue before repeated findings collapse;
  `issue_count` is the same value under its old name and is kept as a
  one-release alias. A truncated run shows `[truncated]` in the text status
  column, because the stored finding count can be smaller than the analyzer
  reported.

```bash
sattlint runs list --project app.slproj
sattlint runs list --format json --limit 5
```

### `sattlint runs show`

Shows one stored run: the same summary as `runs list`, plus the selected
analyzers, one line per analyzer result, and every recorded failure.

| Option | Effect |
| --- | --- |
| `RUN_ID` | Run ID, unique prefix, or `latest`; default `latest`. |
| `--project PATH` | Project file or directory that scopes `latest`. |
| `--format {json,text}` | Output format; default `text`. |
| `--output PATH` | Write output to a file instead of stdout. |
| `--quiet` | Suppress progress and diagnostics on stderr. |

`runs show` always displays a failed run; it does not apply the refusal
`findings` uses. The JSON document adds `cancelled`, `selected_analyzers`,
`truncated`, `truncation_note`, `failure_message`, `failure_reason`,
`analyzers`, `failures`, and `output_line_count`. An analyzer entry names its
target, key, name, status, finding count, issue count, duration, summary, and
skip reason. `issue_count` is the count the analyzer reported before findings
were truncated; `finding_count` is what the stored record contains. A failure
entry carries `kind`, the `target` and `analyzer` it belongs to, a message, and
the file, line, and column when known. `output_line_count` is the number of
report blocks the run emitted, not physical lines. A current record does not
store the run-log text or completed analyzer summaries; see
[Caching and runs](caching-and-runs.md).

```bash
sattlint runs show latest --project app.slproj
sattlint runs show 20261128T101500000000Z-abc123 --format json
```

`latest` resolves within the project and refuses with exit code `2` when no
project can be discovered, when a newer record cannot be read, or when the run
does not exist.

### `sattlint runs prune`

Removes run records this build cannot load, such as a corrupt file, together
with their sidecars. A record from another schema version is left in place
unless `--force` asks for it, because it may be history a newer build still
needs to read.

| Option | Effect |
| --- | --- |
| `--keep N` | Also delete readable records older than the newest N for the project. |
| `--project PATH` | Project file or directory that scopes the `--keep` cut. |
| `--all-projects` | Apply the `--keep` cut to the combined readable set instead of one project. |
| `--force` | Also delete records from another schema version. |
| `--format {json,text}` | Output format; default `text`. |
| `--output PATH` | Write output to a file instead of stdout. |
| `--quiet` | Suppress progress and diagnostics on stderr. |

A plain prune deletes only records it cannot read. A record from another schema
version is counted and protected, not deleted. A readable record is deleted
only when `--keep N` asks for a bounded history, and that cut is scoped to one
project so pruning one project never deletes another project's runs. Without a
project scope, `--keep` is refused; pass `--project` or `--all-projects`.

The JSON document carries `removed`, `unreadable`, `over_limit`, `kept`,
`removed_run_ids`, `protected`, and `protected_run_ids`.

```bash
sattlint runs prune
sattlint runs prune --keep 20
sattlint runs prune --keep 20 --all-projects
sattlint runs prune --force
```

## `sattlint baseline`

The baseline is a checked-in JSON document that records findings a team has
accepted. By default it is `.sattlint-baseline.json` next to the project file.
The document carries a schema version, the generator and creation time, and an
`entries` array sorted by stable finding identity. Each entry stores the
identity, analyzer, kind, severity, module path, project-relative file, line,
message, optional rule identifier, and the symbol and context the finding is
about. It never stores an absolute path, a source snippet, or an occurrence
count.

A reader rejects an unknown schema version instead of treating the document as
empty.

### `sattlint baseline update`

Rewrites the baseline from a stored run. This is the command that accepts known
findings and prunes entries that no longer occur.

| Option | Effect |
| --- | --- |
| `--project PATH` | Project file or directory. |
| `--run ID` | Run ID, unique prefix, or `latest`; default `latest`. |
| `--path PATH` | Baseline file. Defaults to `.sattlint-baseline.json` next to the project file. |
| `--format {json,text}` | Output format; default `text`. |
| `--output PATH` | Write output to a file instead of stdout. |
| `--quiet` | Suppress progress and diagnostics on stderr. |

When a baseline already exists, the command compares it with the rewritten
entries and reports how many entries were added and pruned. A new baseline
reports the entry count only.

A run that failed is refused with exit code `2`, so an incomplete run never
becomes the accepted baseline.

The JSON payload carries `path`, `entry_count`, `generated_by`, `created`, and
the `added` and `pruned` counts when a previous baseline existed.

### `sattlint baseline diff`

Compares a stored run with the baseline and never writes. It exits `0`
regardless of added or changed entries, because the CI gate is
`analyze --baseline`. The run resolution and options are the same as for
`baseline update`. The JSON payload carries `path`, the resolved run, and a
`baseline` object with the same counts and records as the analyze document.

```bash
sattlint baseline update --project app.slproj
sattlint baseline diff --project app.slproj --run latest --format json
sattlint analyze --project app.slproj --baseline .sattlint-baseline.json --fail-on warning
```

### Baseline matching

- Identity comes first. The stable finding ID is the same in the baseline and
  the run.
- Unchanged: same identity, same severity, same file, and same line.
- Moved: same identity with a different file or line, or an identity that
  disappeared while exactly one unmatched baseline entry shares its analyzer,
  kind, and module path, and any rule identifier, symbol, or context the
  baseline recorded. The secondary match ignores the message, so an analyzer
  that reworded a finding between releases still matches the accepted entry.
  A moved entry is reported, never fatal.
- Changed: same identity with a higher severity. This is the only change that
  can fail a run.
- Added: a current finding with no identity match and no unique secondary
  match.
- Stale: a baseline entry with no current match. Stale entries are advisory and
  are pruned by `baseline update`.
- If several baseline entries or several current findings share the secondary
  fields, the current findings are reported as added and the baseline entries as
  stale. The tool never guesses.

A severity decrease is not a change. It is reported as moved when the site also
moved, otherwise as unchanged.

The `findings` command remains a query over stored runs. It never applies the
baseline, so `findings --run latest` reports the same findings with or without
one.

## Output contracts

### Streams

- Data goes to stdout.
- Diagnostics, progress, and self-check output go to stderr.
- `--quiet` suppresses progress and diagnostics.
- `--output PATH` redirects the data document to a file; diagnostics still go
  to stderr.

### JSON

- Every JSON document is a single object.
- Every document carries `schema_version: 2`, except the review report,
  which uses `schema_version: 4` for HTML-only artifacts.
- Every document carries a `command` field.
- Errors use a separate error envelope on stderr with an `error` object
  containing a stable code, a message, and details.
- A partial analyze document adds a `failures` array and a `failed_targets`
  count. Successful runs keep the same shape without those fields.
- Every analyze summary carries `findings`, `occurrences`, `by_severity`,
  `total_findings`, `targets`, `analyzers`, `fail_on`, and `completeness`.
- An `analyze --baseline` document adds a `baseline` object with `path`, the
  `added`, `moved`, `changed`, `stale`, and `unchanged` counts, and an `entries`
  array for every non-unchanged entry. A moved record adds `previous_file` and
  `previous_line`; a changed record adds `previous_severity`.
- An `analyze --include-parser-diagnostics` document adds a
  `parser_diagnostics` array with `target`, `program`, `code`, `file`,
  `library`, `line`, `column`, and `message` per accepted diagnostic.
- An `inspect` document carries `schema_version`, `command`, `project`,
  `target`, `count`, and `records`, with `query` or `module_filter` when
  relevant. Its NDJSON form writes an `envelope` record followed by one
  `record` record per item.
- A `baseline update` document carries `path`, `entry_count`, `generated_by`,
  `created`, and `added` and `pruned` when a previous baseline existed.
- A `baseline diff` document carries `path`, the resolved `run`, and a
  `baseline` object with the same counts and records as the analyze document.
- A `runs list` document carries `project`, `runs`, `skipped`, and
  `skipped_count`. A `runs show` document carries the run summary plus
  `selected_analyzers`, `analyzers`, `failures`, and the failure reason. A
  `runs prune` document carries `removed`, `unreadable`, `over_limit`, `kept`,
  `removed_run_ids`, `protected`, and `protected_run_ids`.
- A `review` document carries `project`, `output_dir`, `targets`, `failures`,
  `generated_targets`, and `failed_targets`. Each target entry carries its
  target and HTML artifact path. Each failure entry
  carries the target and a message. A partial review keeps this shape and adds
  failure entries.
- Every finding carries `severity` (`error`, `warning`, or `info`) and optional
  `file`, `line`, `column`, and `end_line` fields. Positions are one-based. A
  position the analyzer does not know is `null`, never zero.

### NDJSON

NDJSON output writes one compact JSON object per line. For finding queries it
starts with one envelope record that carries the run, filters, summary, and
groups, followed by one record per finding. On stdout, records are flushed as
they are produced, so a consumer can stream them. A file target is written to a
temporary sibling and published atomically when the stream ends, so the file
appears complete or not at all.

### SARIF

`sattlint analyze --format sarif` and `sattlint findings --format sarif` write a
SARIF 2.1.0 document for a code-scanning consumer such as GitHub Code Scanning.

- One run carries the SattLint tool driver, one rule per analyzer and finding
  kind, and one result per selected finding.
- A rule ID is the finding's rule identifier when it has one, otherwise
  `<analyzer>.<kind>`, for example `variables.unused`.
- `severity` maps to SARIF levels: `error` to `error`, `warning` to `warning`,
  and `info` to `note`.
- A finding with a source file and line gets a physical location. The path is
  emitted as written by the analyzer, with forward slashes.
- A finding without a usable location is emitted as a document-level result
  with no `locations` array. The exporter never invents a line or column.
- Each result keeps the target, analyzer, kind, severity, module, and occurrence
  count in its `properties`.
- `--quiet` keeps stdout to the SARIF document and drops diagnostics on stderr.

A SARIF document is machine output. Its content is not part of the versioned
CLI JSON schema; consumers should pin the SARIF 2.1.0 contract instead.

### Text and Markdown

Text and Markdown output use human-readable finding labels. Machine
identifiers stay in JSON and NDJSON. Text output is designed for terminals and
CI logs; Markdown output is designed for a pull request comment or a review.
When a finding records a source location, text finding lines start with it and
`show` lists it, while Markdown carries it as a `Location` bullet.

### Finding identity

A finding ID is a stable hash of the target, analyzer, finding kind, optional
rule identifier, module path, site, context, message, and structured payload.
The encoded parts are an array, so separator-like text inside one part cannot
shift a boundary into another part. The same finding keeps the same ID across
runs. The location fields are presentation metadata and are not part of the
identity hash.

Repeated identical findings within one run collapse into one entry with an
occurrence count.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success, or no finding at or above the `--fail-on` threshold. For `review`, every selected target generated artifacts. |
| `1` | At least one filtered finding is at or above the `--fail-on` threshold. With `--baseline`, at least one added or changed entry is. For `review`, a partial review: some targets generated artifacts and some failed. For `project check` and `project targets`, a filesystem or target error: a missing required root, an unusable target, or a suffix that must be stripped. |
| `2` | Usage, configuration, project, or target-loading error. A stored run that failed or could not be read is also exit `2`. For `project check`, a missing or unreadable project file and every value-validation error, including an analyzer setting, a byte limit, and another schema rule. For `review`, missing input, no selected target, an unusable output directory, or no artifact generated. |
| `3` | Internal error. |
| `130` | Interrupted. |
| `141` | Broken pipe, such as when a downstream `head` closes the stream. |

A query against a failed or unreadable run reports a stable error code:
`run_failed` when the resolved run did not complete, and `run_unreadable` when a
newer record for the scope cannot be loaded. Both exit `2`, so a pipeline can
tell a refusal apart from an empty result.

A CI job that treats every finding as a failure can rely on the default
`--fail-on any` and skip parsing. A job that reports findings without failing
should pass `--fail-on none` and inspect the JSON payload.

The recommended CI setting is `--fail-on warning`. It fails the build on
correctness defects and on risky patterns, while naming, comment, complexity,
and design advice remains visible as `info` without breaking the pipeline. A
strict correctness gate can use `--fail-on error` instead.

A team that has accepted known findings can commit `.sattlint-baseline.json`
and gate only on new or more severe findings:

```bash
sattlint analyze --project app.slproj --baseline .sattlint-baseline.json --fail-on warning
```

The baseline gate ignores unchanged, moved, and stale entries, so only added or
changed findings at or above the threshold fail the job.

```bash
sattlint analyze --project app.slproj --fail-on warning --format json
```

## End-to-end example

```bash
# 1. Confirm the project resolves as expected.
sattlint project show --project app.slproj --format json

# 2. Run every selected analyzer and write findings to a file.
sattlint analyze --project app.slproj --format json --output findings.json

# 3. Keep the run for later queries, then inspect one module.
sattlint findings --run latest --module Demo.Pump --group-by module --format json

# 4. Open one finding with its full context.
sattlint show <finding-id> --format markdown

# 5. Accept reviewed findings and commit the baseline.
sattlint baseline update --project app.slproj

# 6. Make CI fail only on new or more severe findings.
sattlint analyze --project app.slproj --baseline .sattlint-baseline.json --fail-on warning
```

## Related pages

- [Analyzers](analyzers.md) for what each key reports.
- [Configuration](configuration.md) for the effective settings behind
  `project show`.
- [Caching and runs](caching-and-runs.md) for run history.
- [Interactive UI](interactive-ui.md) for the non-headless surface.
