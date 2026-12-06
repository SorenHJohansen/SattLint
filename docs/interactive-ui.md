# Interactive UI

Run `sattlint` with no arguments, from a terminal, to open the interactive
shell. The shell is built with Textual and is the primary surface for
configuring a project, running analyzers, browsing results, and generating a
Change Review. When stdin or stdout is not a terminal, a bare `sattlint` prints
the usage and exits 2 instead of starting the shell, so a script must name a
headless command.

The headless CLI is documented in [CLI reference](cli.md). Both surfaces share
the same application layer, so they produce the same findings and run records.

## Startup

The shell always starts with no configuration loaded.

- **Open Configuration** opens an existing `.slproj` from the managed folder or through **Browse**. It is disabled while the managed folder has no saved configuration.
- **New Configuration** creates a `.slproj` in the managed configuration folder. Enter only the name; the folder and `.slproj` suffix are fixed.
- Opening a version 1 configuration asks to migrate it and writes a `.v1.bak` backup.
  Declining keeps it readable but blocks saving until it is migrated.
- The shell checks PyPI for a newer release at most once a day and prints one
  advisory line in Session output. App Settings has the toggle and `Check now`.
- **Help** shows first-run guidance and keyboard shortcuts. Press `F1` anywhere in the shell to open it.
- **Quit** exits.

If no configuration is open, analysis, results, settings, and review actions explain
that a configuration is required instead of silently doing nothing.

The shell requires Textual, which ships as a required dependency. It is imported
directly, so a missing package fails at import instead of starting a degraded
mode.

## Views

Switch views with `Ctrl+1` through `Ctrl+5`, the navigation tabs, or the top bar.

| View | Key | Purpose |
| --- | --- | --- |
| Analyze | `Ctrl+1` | Select analyzers, run them, and watch session output. |
| Results | `Ctrl+2` | Browse stored runs, modules, and findings. |
| Configuration Settings | `Ctrl+3` | Edit targets, directories, and load mode for the open configuration. |
| App Settings | `Ctrl+4` | Edit user-level settings such as run history and output retention. |
| Change Review | `Ctrl+5` | Generate Change Review artifacts. |

The footer shows the active bindings. `Ctrl+C` copies the current output, and
`Tab` / `Shift+Tab` move focus between controls.

## Status bar

The status bar sits above the footer and has three segments:

- the open project's name, or `No configuration`;
- live work: during an analysis it shows percentage complete, an estimated
  time left, the current target and analyzer, and elapsed time; other jobs show
  their label and elapsed time;
- project state: the configured target count and whether there are unsaved
  changes.

The analysis percentage advances per analyzer step, so it holds at `0%` while
the first target is loading. The time-left estimate averages the targets that
already finished and falls back to the fraction of the current target's
analyzers while the first target is still running. It reads `estimating…` until
it has something to measure, and it can move when analyzers differ in cost.

## Analyze view

The Analyze view lists the selectable analyzers from the registry.

- The configuration's `analyzers` list is preselected when a configuration is opened.
- Every analyzer shows its name, key, and description.
- **Select all** and **Clear selection** operate on the analyzer list.
- **Run selected analyses** starts the run.
- **Cancel run** or `Esc` stops a run in progress.
- Session output streams into the output pane.
- **Clear output** clears the session pane, not run history.
- With an open configuration but no analysis targets, the analyzer panel says
  that no targets are configured and **Run selected analyses** stays disabled.

If nothing is selected, the view reports the same guidance as the CLI: name at
least one analyzer in the project file or in the selection list.

During a run the active view shows progress. A failed target or analyzer is
reported in the session output and does not silently disappear. The UI runs the
analysis in a short-lived child process, then loads the stored run record, so
repeated runs do not accumulate parsed project graphs in the shell process.

Cancelling stops the child process, and the app does not wait for the current
analyzer to finish because analyzers run one at a time in that child. A
cancelled run is discarded; a run that had already finished saving when the
cancel arrived can still appear in Results. Quit also cancels a running analysis
before leaving, so the shell never waits on an analyzer. Other actions such as
Change Review also stop being waited
on when the app quits, so a review that was still being written can be left
partially finished.

## Results view

The Results view lists stored runs for the open project, newest first. A run
label carries only its timestamp. Selecting a run adds three synthetic
top-level nodes above the target modules:

- **Run information**: status, start and finish timestamps, target and analyzer
  counts, finding and occurrence counts, truncation or cancellation, and the run
  timestamp.
- **Run problems**: failed targets and analyzers, with the failure message and
  source location when the record carries one. The node is absent on a clean run.
- **Warnings**: project load warnings, target scan warnings and errors, and
  clamped-limit notices. The node is absent when there is nothing to report.

Corrupt run records are pruned automatically when the Results view is first
loaded. Records written by a newer schema stay protected for a newer build.

- Select a run to load its target and module tree.
- The left pane lists runs; the right pane shows the module tree above the
  selected module's findings.
- Modules that own findings are marked in the tree, and single-child chains are
  expanded so a deep path does not need one click per segment.
- Selecting a module shows its findings without collapsing the tree.
- A finding can be acknowledged for the selected run with its **Acknowledge**
  control; acknowledged findings are dimmed and marked. A module whose findings
  are all acknowledged is marked in the tree.
- **Expand all** and **Collapse all** control the tree.
- **Delete run** removes the selected run and its sidecars after confirmation.
- A run that cannot be read is reported instead of breaking the list.
- With no saved runs for the configuration, the view says so and points at the
  Analyze view instead of leaving an empty pane.

### Finding detail

Each finding is grouped under its analyzer and then under its kind and
declaration role, with the occurrence count. A finding line carries:

- an `[error]` tag for errors; warnings and information are unlabelled;
- the context or message;
- the containing sequence, step, or equation block when known;
- an occurrence count when the same finding repeats.

Source paths and line numbers are not shown in the Results view. A **Details**
control expands the entry to show the full message, a readable site, previous
writes, the target and source of a mapping, and the finding's `Why it matters`
explanation and `Suggested fix` suggestion when the finding model carries them.
Details are built once per selection, so toggling one entry does not rebuild the
report.

Each analyzed target is its own root, labelled with the target name. Two targets
that both contain a module named `BasePicture` therefore stay distinct. Module
labels do not carry analyzer kind suffixes such as `<BP>` or `<FM>`.

Module-parameter findings are separated from local-variable findings.

Run retention is controlled by `run_history.limit` in App Settings, per project.
A run with no stored record cannot be opened; the view reports that state.

## Configuration Settings view

This view edits the open project file.

- **Analysis Targets**: add or remove configured programs and libraries.
  Candidates are discovered from the configured roots.
- **Program Folder**: the primary program root.
- **ABB Library**: the ABB library root.
- **Other Libraries**: additional library roots.
- **ICF Folder**: the ICF configuration directory.
- **Mode & Config**: switch between official and draft source resolution.
- **String Capacities**: the required size of each SattLine string datatype.
- **Analysis Settings**: the unsafe-default token list and the behavior
  thresholds for cyclomatic complexity and fan-in/fan-out.
- **Layout Settings** and **Input Limits**, behind `Show advanced`: the module
  grid and tolerance, and the resource limits for source files and ICF input.
  Each limit label shows the effective value; when the user configuration
  ceiling lowers a project value, the label also names the requested value and
  the ceiling.
- **Show advanced** is session-only and default off. It reveals the layout and
  resource cards here and the ceiling card in App Settings.

Numeric settings open a small popup over the current view. The popup accepts a
whole number and closes on Cancel without changing the stored value. The token
list is entered as comma-separated text and must not be empty.

Directory and target changes are saved back to the project file. A change that
requires the parsed project to be refreshed marks the AST cache for refresh.

The view does not rewrite the user configuration. Application settings belong to
App Settings.

## App Settings view

This view edits user-level settings and writes only the application sections of
the user configuration:

- **Run history**: enable or disable storage and set the retention limit.
- **Debug logging**: enable verbose diagnostics.
- **Session output retention**: how many lines the output pane keeps.
- **Updates**: enable or disable the release check, and run `Check now` to
  refresh it. The card shows the current version, the latest known version, and
  the last check time.
- **User Analysis Ceilings**, behind `Show advanced`: the five user-level bounds
  a project cannot exceed.

The Change Review output folder is not an app setting. The Change Review view
asks for a destination on every run.

Saving app settings preserves project keys in the same file and keeps unknown
or stale keys on disk, so an out-of-date file does not block the save and a
downgrade does not lose a newer setting.

## Change Review view

The Change Review view generates Change Review artifacts for the configured
project.

- **Generate Change Review** asks for an output folder, then runs the review for
  every configured target.
- Cancel writes nothing. The picker starts at the project root or the last folder
  used in the session.
- Each successful target writes one JSON and one Markdown artifact.
- A failed target is reported, and the remaining targets still run.
- The generated file names are shown in the result message.

Change Review is independent of analyzers. See [Change Review](change-review.md).

## Interaction model

The Textual shell runs an asynchronous application but exposes a synchronous
interaction bridge to the shared application layer. When a workflow asks a
question, pauses, or requests a confirmation, the bridge forwards the request to
the UI thread and waits for the response.

This lets the same workflow code serve the CLI and the UI without branching on
the terminal implementation.

## Failure behavior

- A configuration or project that cannot be loaded is reported in the UI.
- A failed run leaves already produced results intact and records the failure.
- A cancelled run stops immediately and reports cancellation; a run that had
  already finished saving can still appear in Results.
- A modal error view is used for failures that need attention.
- Plain text is rendered as plain text, so a bracketed message in a path or
  exception cannot be interpreted as markup.

## Related pages

- [Getting started](getting-started.md)
- [CLI reference](cli.md)
- [Change Review](change-review.md)
- [Troubleshooting](troubleshooting.md)
