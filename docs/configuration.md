# Configuration

SattLint has two configuration layers:

- a machine-local user configuration that supplies defaults and application
  settings;
- a local `.slproj` configuration file that describes one analysis project.

The project file is documented in [Project files](project-files.md). This page
documents the user configuration, the shared settings, and the merge and
validation rules.

## Location

| Platform | Configuration file |
| --- | --- |
| Linux | `$XDG_CONFIG_HOME/sattlint/config.toml`, or `~/.config/sattlint/config.toml` |
| Windows | `%APPDATA%\sattlint\config.toml` |

On first interactive launch SattLint creates the file from built-in defaults.
The file is TOML.

The file starts with a schema version:

```toml
schema_version = 1
```

A file written before the version key existed is version 0. Version 0 and
version 1 have the same key shape, so reading a version 0 file applies the
current defaults in memory; the file itself is not rewritten. The next save
writes version 1. This build refuses to load or save a file whose version is
higher than it supports, so a downgrade cannot silently discard settings. The
message names the file, the version it declares, and the version this build
supports; upgrade SattLint, or move the file aside to start from a fresh
configuration.

A key the current build does not understand is reported, not applied, and kept
when the file is next saved. This holds for top-level keys and for keys inside a
table with a fixed contract such as `[run_history]`.

The same directory contains:

- `projects/`, a location the interactive shell can use for project files;
- `change-review/`, the default Change Review output directory.

The cache and run history live under the platform cache directory, not the
configuration directory. See [Caching and runs](caching-and-runs.md).

## Defaults

The built-in configuration is the base layer for every merge.

```toml
schema_version = 1
analyzed_programs_and_libraries = []
mode = "official"
debug = false
program_dir = ""
ABB_lib_dir = ""
icf_dir = ""
other_lib_dirs = []

[string_capacities]
identstring = 15
tagstring = 30
string = 40
linestring = 80
maxstring = 140

[run_history]
enabled = true
limit = 50

[output]
retention_lines = 4000

[review]
output_dir = ""

[updates]
enabled = true

[analysis]
```

An empty `[analysis]` table means every analyzer setting uses its own default.
See [Analyzer settings](#analyzer-settings).

## Top-level keys

| Key | Type | Purpose |
| --- | --- | --- |
| `schema_version` | integer | Configuration schema this file was written with. Managed by SattLint. |
| `analyzed_programs_and_libraries` | list of strings | Default analysis targets. A project file normally supplies these. |
| `mode` | `"official"` or `"draft"` | Which file variant the loader resolves. |
| `debug` | boolean | Enables verbose diagnostics and debug-level logging. |
| `program_dir` | path string | Primary program root. |
| `ABB_lib_dir` | path string | Primary ABB library root. |
| `icf_dir` | path string | ICF configuration directory. |
| `other_lib_dirs` | list of path strings | Additional library roots. |
| `string_capacities` | table | Capacity of each string datatype. |
| `run_history` | table | Whether runs are stored and how many are retained. |
| `output` | table | Run-log retention for the interactive shell. |
| `review` | table | Change Review output location for headless runs. The interactive shell asks for a folder on each review. |
| `updates` | table | Whether the interactive shell checks PyPI for a newer release. |
| `analysis` | table | Analyzer-specific settings. |

## Application settings

Five sections are application-level and are written back by the interactive
**App Settings** view without touching project keys:

- `debug`
- `run_history`
- `output`
- `review`
- `updates`

`run_history` controls whether completed runs are saved and how many recent
runs are kept:

```toml
[run_history]
enabled = true
limit = 50
```

The limit applies per project: saving a run in one project never deletes
another project's history.

`output.retention_lines` controls how many lines the interactive Run log keeps.
The key name is unchanged for compatibility, but it applies to the Run log, not
a separate output pane.

`review.output_dir` selects the default Change Review output directory for
headless runs. An empty value uses `<config dir>/change-review`. A relative
value resolves against the configuration directory, not against the current
working directory, so the location is independent of where the shell was
started. The interactive shell does not read this value; it asks for a folder on
every review.

`updates.enabled` controls the interactive release check. It defaults to
`true`. The shell checks PyPI at most once every 24 hours, caches the result,
and prints a one-line advisory when a newer release exists. Headless commands
only read that cache and never make the network call. Set the value to `false`,
or set `SATTLINT_NO_UPDATE_CHECK`, `NO_UPDATE_CHECK`, or `CI`, to disable the
check.

## Analyzer settings

Analyzer settings live under `[analysis]`. The same table can appear in the user
configuration and in a project file. Project values win.

| Key | Default | Used by |
| --- | --- | --- |
| `unsafe_default_tokens` | `["bypass", "enable"]` | Variable analysis: flags initialized to true whose names contain one of these tokens. |
| `magic_number_ignore_below` | `21` | Variable analysis: integer literals with a smaller magnitude are not reported as magic numbers. |
| `magic_number_allowed_values` | `[]` | Variable analysis: exact integer literals that are never reported as magic numbers, for project conventions such as percentage or time constants. |
| `cyclomatic_module_threshold` | `20` | Cyclomatic complexity: worst scope in a program or module. |
| `cyclomatic_step_threshold` | `10` | Cyclomatic complexity: an SFC step. |
| `cyclomatic_equation_block_threshold` | `10` | Cyclomatic complexity: an equation block. |
| `fan_in_out_threshold` | `3` | Variable analysis: high fan-in or fan-out of a root-level variable or a module-type parameter or local variable. |
| `module_grid` | `0.02` | Module layout: drawing grid used when a module writes no `Grid` clause. |
| `module_grid_tolerance` | `0.00001` | Module layout: distance below which a value counts as exactly on the grid. The same distance decides when an object is fully outside a clipping rectangle. |
| `source_byte_limit` | `33554432` | Largest single source file, in bytes, that the loader parses. |
| `icf_byte_limit` | `16777216` | Largest single ICF file, in bytes, that the ICF analyzer reads. |
| `project_byte_limit` | `536870912` | Largest total source size, in bytes, over every configured root. |
| `icf_project_byte_limit` | `268435456` | Largest total ICF size, in bytes, that one ICF analyzer run reads. |
| `icf_file_limit` | `64` | Most ICF files one ICF analyzer run reads. |
| `plugin_settings` | `{}` | Named tables for installed analyzer plugins, read with `plugin_settings(context, namespace)`. Every value must be JSON-compatible. |

Five user-level ceiling keys bound those limits. A project file can lower a
limit but cannot raise it past the ceiling, so an untrusted project cannot ask
for a load the user configuration does not allow:

| Key | Default | Bounds |
| --- | --- | --- |
| `source_byte_limit_ceiling` | `268435456` | `source_byte_limit` |
| `project_byte_limit_ceiling` | `4294967296` | `project_byte_limit` |
| `icf_byte_limit_ceiling` | `134217728` | `icf_byte_limit` |
| `icf_project_byte_limit_ceiling` | `1073741824` | `icf_project_byte_limit` |
| `icf_file_limit_ceiling` | `512` | `icf_file_limit` |

The ceilings live in the user configuration. A project value above its ceiling
is clamped for the run, and `project check` reports the requested and effective
values so the clamp is visible instead of silent.

The interactive shell shows the five behavior thresholds by default. The
layout settings and resource limits are behind the `Show advanced` toggle in
Configuration Settings. The ceilings are behind the same toggle in App
Settings. The magic-number settings are not shown in the interactive shell.

Rules:

- An empty list for `unsafe_default_tokens` is treated as the default list.
- A magic-number threshold must be a non-negative integer; `0` disables the
  small-integer exemption. The exemption applies to integer literals only, so a
  float such as `2.5` is still reported. An invalid value falls back to the
  default when read, and configuration validation reports it as an error.
- Every magic-number allowed value must be an integer; an invalid entry falls
  back to the configured valid entries when read, and configuration validation
  reports it as an error.
- The other thresholds must be a positive integer; an invalid value falls back
  to the default when read, and configuration validation reports it as an
  error.
- A byte limit must be a positive integer; an invalid value falls back to the
  default when read, and configuration validation reports it as an error.
- A module-layout distance must be a finite positive number; an invalid value
  falls back to the default when read, and configuration validation reports it
  as an error.
- The analyzer settings are part of the analysis report cache key. Changing one
  invalidates cached analyzer reports even though the parsed project is
  unchanged. This includes `[analysis.plugin_settings]`, whose tables are
  validated as JSON-compatible data and read by plugin analyzers with
  `plugin_settings(context, namespace)`.
- Disabled plugin distributions live in the user-level `plugins.json` state
  file, not in `config.toml` or `.slproj`. Plugin management through the UI
  requires a virtual environment, pipx, or uv tool installation and never
  modifies a system or PEP 668 externally managed interpreter.
- The byte limits and the ICF file limit are not part of the project cache key.
  They decide whether a load or an ICF read is refused, not what a parsed graph
  contains.

### Input size limits

The loader refuses a target before the parser reads any source byte when a
configured source root is too large. The preflight checks `program_dir`,
`other_lib_dirs`, and `ABB_lib_dir`, stats every regular file directly under
each root whose suffix is one of the parser's code extensions for the configured
mode (official mode reads `.x`; draft mode reads `.s` and `.x`), and never opens
the file. Nested directories are not scanned because the parser indexes one
directory level per root, and a file reachable through two overlapping roots is
counted once.

- When one source file is above `source_byte_limit`, the target load fails
  with a message naming the file, its byte size, and the limit to raise.
- When the combined size of every source file is above `project_byte_limit`,
  the target load fails with a message naming the total, the file count, and
  the limit to raise.
- Files with any other suffix are ignored.

The ICF analyzer reads each configured file through the same kind of bounded
read. A file above `icf_byte_limit` is reported as one "ICF file too large"
finding that names the file and the limit, and the analyzer keeps validating
the remaining ICF files.

The ICF analyzer also has aggregate budgets. `icf_file_limit` caps how many ICF
files one run reads, and `icf_project_byte_limit` caps their combined size.
When a run would exceed either budget, the analyzer reports one finding that
names the budget and the limit, then stops reading further ICF files instead of
growing without bound.

A refused target is one target's load failure. The run continues instead of
aborting, other targets still load, and the summary marks the failed target.
An oversized file that names a configured target fails that target only. A
file that names no configured target could be a shared dependency, so it fails
every target. A project whose total size is over the limit fails every target
because the size is a project-wide property; the single message names the
total and the limit.

The defaults fit a large real project: 32 MiB per source file, 16 MiB per ICF
file, and 512 MiB of source in total. Configuration Settings edits the source
and project totals in whole MB. Raise any other limit in `[analysis]` when a
legitimate file is larger.

## Load and merge order

Every effective configuration is built in this order:

1. Built-in defaults.
2. The user `config.toml`.
3. The `.slproj` project file.

Nested tables merge field by field. A project that sets one analyzer threshold
inherits the rest. Application sections from the user configuration survive a
project load.

The resulting configuration is what the loader, analyzers, run store, and
Change Review receive.

## Validation

Configuration validation has two levels.

**Value validation** checks shape and allowed keys:

- unknown top-level or section keys are reported and ignored for this run, and
  kept unchanged when the file is next saved;
- wrong types are load errors, for example `debug = "false"` or a string where
  a list is expected;
- `mode` must be `official` or `draft`;
- `run_history.limit` and `output.retention_lines` must be positive integers;
- `review.output_dir` must be a path string;
- every string capacity must be a positive integer;
- every analyzer threshold must be a positive integer;
- every input byte limit, ICF file limit, and limit ceiling must be a positive
  integer;
- a module-layout distance must be a finite positive number.

**Filesystem validation** checks configured paths and targets:

- `program_dir` must exist and be readable when set;
- `icf_dir` is checked only when the `icf` analyzer is selected;
- `ABB_lib_dir` and every `other_lib_dirs` entry are checked only when a
  configured target is not found under `program_dir` alone, because they are
  optional inputs for targets that live elsewhere;
- every configured target must resolve in one of the configured roots under the
  selected mode.

An optional directory that nothing needs no longer blocks an unrelated run. A
missing required path is a warning at configuration load time and an error at
analysis self-check time. This lets settings be edited while a directory is
temporarily unavailable.

Saving settings performs value validation only. It never fails because a
configured directory is temporarily missing.

## Self-check before analysis

Before an analysis run starts, SattLint prints a self-check:

- the Python version;
- every required top-level configuration key;
- each configured directory;
- each configured target;
- the analyzer settings namespace.

A failed self-check aborts the run before targets are loaded. The run result
carries no target results, and the headless CLI reports a preflight failure
with exit code `2`.

## Warnings

Unknown project keys are ignored with a warning:

```text
Warning: Ignoring unknown .slproj key 'programdir' in my-project/.
```

Unknown configuration keys are also reported before they are ignored, so a
typo does not silently disable a setting. An unknown key stays in the file: it
is written back unchanged on the next save, so downgrading and re-upgrading does
not lose a setting. With `--format json` or `--format ndjson`, configuration
warnings are attached to the CLI error envelope's `details` when a command
fails.

## Environment variables

| Variable | Effect |
| --- | --- |
| `XDG_CONFIG_HOME` | Relocates the Linux configuration directory. |
| `XDG_CACHE_HOME` | Relocates the Linux cache directory. |
| `APPDATA` | Relocates the Windows configuration and cache roots. |
| `SATTLINT_PROFILE` | Enables the profiler-gated diagnostics log. |
| `SATTLINT_PROFILE_ANALYZERS` | Enables analyzer reuse diagnostics and timings. |
| `SATTLINT_UI` | Selects the interactive UI. `textual` is the only supported value. |

A base-directory variable is honored only when it holds an absolute path. An
empty or relative value is treated as unset, so the cache and configuration
directories stay under the home directory instead of the working directory.

Profiling writes a JSONL log under the cache directory. It never changes
analysis results.

## Related pages

- [Project files](project-files.md) for the `.slproj` configuration schema.
- [Caching and runs](caching-and-runs.md) for cache and run-history locations.
- [Troubleshooting](troubleshooting.md) for configuration errors.
