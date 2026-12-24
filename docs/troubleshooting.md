# Troubleshooting

Start with the effective project, not with assumptions:

```bash
sattlint project show --format text
sattlint analyzers list
```

`project show` prints the resolved paths, targets, mode, capacities, and
analyzer selection. Most "it cannot find my code" problems are visible there.

## Installation

### `sattlint` is not found

The pipx or virtual environment scripts directory is not on `PATH`.

- With pipx: run `pipx ensurepath`, then restart the terminal.
- pipx commands live under `~/.local/bin` on Linux and
  `%USERPROFILE%\.local\bin` on Windows.
- In a virtual environment, call `.venv/bin/sattlint` or
  `.venv\Scripts\sattlint` directly.

Confirm with:

```bash
sattlint --version
```

### Python version error

SattLint requires Python 3.13 or newer. Check the interpreter used by the
installer, install a current Python, then point the pipx environment at it.
`pipx upgrade` and `pipx reinstall` keep the interpreter they were created
with unless you name a new one:

```bash
pipx reinstall --python 3.14 sattlint
```

Use the interpreter version you installed. If pipx reports that SattLint is
already installed, run `pipx install --python 3.14 --force sattlint` instead.

### Interactive shell fails to start

The shell requires Textual. Confirm the package is installed and that the
environment can import it:

```bash
python -c "import sattlint.ui; print('ok')"
```

Headless commands still work without a working interactive terminal.

## Project and configuration

### `No .slproj found`

No `.slproj` exists in the current directory or any ancestor. Either create one
or pass it explicitly:

```bash
sattlint analyze --project path/to/.slproj
```

A directory argument must contain exactly one file ending in `.slproj`.

### `Missing required [string_capacities]`

The project is version 2 but incomplete. Add the required table:

```toml
[string_capacities]
identstring = 15
tagstring = 30
string = 40
linestring = 80
maxstring = 140
```

All five keys are required, and every value must be a positive integer. A
version 1 file without the table is read with these standard values and a
warning; run `sattlint project migrate` to write them into the file.

### Unknown configuration key

A typo was ignored with a warning. Compare the key with
[Configuration](configuration.md). Unknown keys are ignored for this run but
kept unchanged when the file is next saved, so a downgrade does not discard a
setting this build does not understand.

### Configuration value error

A known key has the wrong type. Typical causes:

- a boolean written as a quoted string (`debug = "false"`);
- a list written as a string (`other_lib_dirs = "lib"`);
- a non-positive retention or threshold value;
- an invalid `mode`.

Fix the value and rerun.

### Self-check fails before analysis

The self-check reports missing directories, missing targets, or invalid analyzer
settings. Fix each reported item. A run does not start with a failed self-check.

## Targets and loading

### Target not found

Check all of these:

- the target is a bare unit name with no file extension;
- `program_dir`, `ABB_lib_dir`, and `other_lib_dirs` point at the real roots;
- the selected mode matches the available files (`official` or `draft`);
- the target actually exists in one of those roots.

### Missing libraries

Add the root that contains the library to `ABB_lib_dir` or `other_lib_dirs`.
Order matters: earlier roots are searched first.

### A unit is provided by two roots

A unit with the same name in more than one configured root produces a warning,
not an error. The loader uses the first match, searching `program_dir`, then
`other_lib_dirs` in order, then `ABB_lib_dir`. The warning names the winning
root and path and the other root that provides the same unit.

`project targets` and `project check` still exit `0`, and the unit is analyzed
once from the winning root. Remove one file or correct the directories to
silence the warning.

### A target fails to load

A load is all or nothing. The error names the target and usually the missing
dependency. When the failure is a parse failure, the message also carries the
parser's own explanation: the unexpected token and what it expected, with the
line and column the parser reported. Enable debug logging for more detail, then
rerun the focused load. If the failure is in the grammar or parser-owned syntax,
report it to the `sattline-parser` project.

When other targets loaded, the command still reports their findings and marks
the failed target, then exits `2`. The partial findings are not stored as a
completed run; a failed-attempt record is stored so `findings --run latest`
refuses it. A failure reported as a read error names the file and its path, and
the fix is usually a missing file, a directory in its place, or a permission
problem. A parse failure carries the parser's line and column when it reported
one.

Failure lists are capped at 12 entries per section and the remainder is shown
as a count, so a broken dependency graph does not turn one error into pages of
output.

### Results look outdated

- The parser's per-file AST cache validates each entry against the source
  bytes; changing a source file or a companion file re-parses or invalidates
  the result.
- The analysis report cache also depends on file manifests, analyzer settings,
  and analyzer behavior versions.
- If a stored analyzer report is suspect, delete the cache directory or run
  with `--no-cache` to ignore reports for one run. Add `--refresh-ast` only
  when you want the target loaded through the parser instead of using a warm
  cached-report shortcut.
- Opening a project in the UI renders the shell immediately and does not block
  on a parser AST refresh. A valid report cache loads no parser project; missing
  or stale reports are warmed by a background action with status and Run log
  progress while the shell stays interactive. Use **Refresh AST cache** in
  Configuration Settings when you want to explicitly load every target through
  the parser, then rerun the analysis after a large change.
- When the UI opens with debug logging enabled, the Run log prints one parser
  cache diagnostics line with the cache enabled state, disabled reason, identity
  digest, entry count, and the parser hit, miss, and save counters.

See [Caching and runs](caching-and-runs.md).

## Analyzer selection

### `No analyzers selected`

Neither the command line nor the project names an analyzer. An empty
`analyzers` list selects none. Add an `analyzers` list to the project or pass
`--analyzer`:

```bash
sattlint analyze --project app.slproj --analyzer variables
```

### `Unknown analyzer key`

Run `sattlint analyzers list` and use the exact key. Keys are
case-insensitive, but the spelling must match an available analyzer.

### An analyzer failed

The run reports which analyzer failed and on which target. A failure does not
stop other analyzers, but the headless command treats the run as failed because
a partial result is misleading.

Enable debug logging to include the full exception text. In normal mode the
message names the exception type only so internal paths and values do not leak
into shared output.

## Findings and run history

### `findings` cannot find the run

- A run is stored when run history is enabled and `--no-save` was not passed.
  A run that failed to load every target, or failed in the self-check or an
  analyzer, is stored as a failed attempt rather than as findings.
- `--run latest` uses the newest stored run for the project discovered from the
  current directory, or named with `--project`. A failed newest record is
  refused with exit `2`; it never falls back to an older success.
- Without a discoverable project, `latest` is refused; pass `--project` or an
  explicit run ID.
- A run ID prefix must be unique.
- A corrupt run record is ignored rather than partially read.

### `show` cannot find the finding

The finding ID belongs to the selected run. Pass the same `--run` value that
produced the ID, or use `latest`.

## Interactive UI

### A view says no configuration is open

Create a configuration with **New Configuration**, or open a saved one with
**Open Configuration**, in the top bar. The shell opens the only saved
configuration automatically at startup and does not auto-discover a
configuration from the working directory.

### Changes are not saved

Configuration Settings edits the open project file. App Settings edits the user
configuration. Confirm which view you are in.

### Change Review produces no files

- Configure at least one target.
- Confirm the review output directory is writable.
- Check the per-target failure message. One failing target does not stop the
  others, but a review fails entirely when every target fails.

## Documentation checks

### `check_docs.py` reports a missing link target

The linked file does not exist relative to the page. Fix the path or remove the
link. Paths are relative to the Markdown file, not to the repository root.

### `check_docs.py` reports a missing anchor

The heading does not exist, or its slug differs. Heading anchors are lowercase,
punctuation is removed, spaces become hyphens, and duplicate headings get a
numeric suffix.

### `check_docs.py` reports an unindexed page

Add a link to the page from `docs/README.md` in the appropriate table.

### markdownlint reports style

Use dash bullets, ATX headings, fenced code blocks with a language, and blank
lines around headings, lists, and fences. See
[Documentation maintenance](documentation.md).

## Performance

Analysis is CPU-bound. To understand a slow run:

- enable `SATTLINT_PROFILE=1`;
- inspect the profiling log under the cache directory;
- compare the target load stages with analyzer durations;
- try a focused analyzer selection to isolate the cost;
- run with `--no-cache` once to tell a stale analyzer report from an analyzer
  that is genuinely slow, and with `--refresh-ast` to load each target through
  the parser instead of using a warm cached-report shortcut.

A first run is slower because it builds the caches. Later runs reuse the
parser's verified per-file ASTs and stored analyzer reports.

## Getting help

- Usage and bug reports: GitHub issues.
- Security vulnerabilities: follow [SECURITY.md](../SECURITY.md).
- Parser grammar and parser-owned syntax: the `sattline-parser` project.

Include the SattLint version, operating system, exact command, and a minimal
safe reproduction.
