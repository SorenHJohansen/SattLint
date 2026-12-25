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

If the managed configuration folder holds exactly one saved `.slproj`, the shell
opens that configuration automatically at startup. Otherwise it starts with no
configuration loaded. Opening a configuration renders the shell immediately,
never waits on a parser AST cache refresh, and leaves project loading to the
actions that need it. A valid report cache is reused without loading the parser
project. When selected analyzer reports are missing or stale, the shell probes
for it off the UI thread and warms the reports in a background child-process
job with status and Run log progress while staying interactive. Opening and
configuration changes cancel stale prewarm work; successful configuration
saves, including target and analyzer changes, schedule a fresh probe, and a
completed manual parser AST cache refresh (`Refresh AST cache`) schedules a
report-cache probe too. Plugin changes that require restart do not start new
prewarm work. Starting analysis or a manual refresh waits for any active
prewarm to stop first. The **Refresh AST cache** action lives in Configuration
Settings.

- **Open Configuration** opens an existing `.slproj` from the managed folder. When the folder holds exactly one saved configuration, it opens directly instead of showing the picker. It is disabled while the managed folder has no saved configuration.
- **New Configuration** creates a `.slproj` in the managed configuration folder. Enter only the name; the folder and `.slproj` suffix are fixed.
- Opening a version 1 configuration asks to migrate it and writes a `.v1.bak` backup.
  Declining keeps it readable but blocks saving until it is migrated.
- The shell checks PyPI for a newer release at most once a day and prints one
  advisory line in the Run log. App Settings has the toggle and `Check now`.
- **Help** shows first-run guidance and keyboard shortcuts. Press `F1` anywhere in the shell to open it.
- **Quit** exits.

If no configuration is open, analysis, results, settings, and review actions explain
that a configuration is required instead of silently doing nothing.

The shell requires Textual, which ships as a required dependency. It is imported
directly, so a missing package fails at import instead of starting a degraded
mode.

## Views

Switch views with `Ctrl+1` through `Ctrl+6`, the navigation tabs, or the top bar.

| View | Key | Purpose |
| --- | --- | --- |
| Analyze | `Ctrl+1` | Select analyzers, run them, and watch the Run log. |
| Results | `Ctrl+2` | Browse stored runs, modules, and findings. |
| Configuration Settings | `Ctrl+3` | Edit targets, directories, and load mode for the open configuration. |
| App Settings | `Ctrl+4` | Edit user-level settings such as run history and run-log retention. |
| Change Review | `Ctrl+5` | Generate Change Review artifacts. |
| Plugins | `Ctrl+6` | Install, disable, and remove external analyzer plugins. |

While an analysis runs, you can still switch views and open Help. Browsing
Results, the open configuration, and the app settings stays available, and the
Results run list and tree controls keep working. Controls that change the
project, the configuration, or the app settings stay disabled until the run
ends. The Analyze tab shows a trailing marker while the run is active so you can
find it again.

The footer shows the active bindings. **Copy log** (`Ctrl+C`) copies the selected
Run log text, or the whole log when nothing is selected. `Tab` / `Shift+Tab`
move focus between controls.

## Status bar

The status bar sits above the footer and has four segments:

- the open project's name, or `No configuration`;
- live work: during an analysis it shows percentage complete, an estimated
  time left, the current position, and elapsed time; other jobs show their label
  and elapsed time;
- a transient message: confirmations, hints, and recoverable warnings, with an
  info, success, warning, or error marker;
- view context: Analyze shows the selected analyzer count, the target count,
  and the last run; Results shows the selected run time, finding count,
  acknowledged count, and run status; Configuration Settings shows the target
  count, mode, and unsaved changes; App Settings shows the saved state and the
  last update check; Change Review shows the last outcome and output folder.

The view context follows the active view instead of repeating one project-wide
count. The transient message stays until it is replaced and is never
auto-hidden. While a job runs, live work takes the segment and the last message
returns when the job finishes. A finished, cancelled, or failed job leaves a
persistent outcome. Long messages are truncated with an ellipsis instead of
wrapping into a second row. A failure that needs a decision still opens a modal.

The bar keeps one row at every supported size. Below 140 columns it uses the
compact layout, which hides the project and view context and keeps a short
progress line. From 140 to 169 columns it keeps the project and view context and
uses a short progress line with the step positions. At 170 columns and wider it
shows the full progress line with the current target and analyzer names when the
project and view context leave room.

The analysis percentage advances per analyzer step, so it holds at `0%` while
the first target is loading. The time-left estimate uses the newest stored run
with the same analyzer selection when one exists, otherwise the newest
overlapping run. It then converges on the steps observed in the current run and
falls back to the targets that already finished. It covers target loading and
analysis and handles the configuration-wide analyzers as their own phase.
It reads `estimating…` with the step position until it has something to measure,
and it can move when analyzers differ in cost. When the estimate rests on
history or observed steps, the bar also shows the expected finish time.

## Analyze view

The Analyze view lists the selectable analyzers from the registry.

- The configuration's `analyzers` list is preselected when a configuration is
  opened. An empty list selects nothing, and a newly created configuration opens
  with no analyzer selected.
- Each list entry shows the analyzer's name, with a `(slow)` marker on slow
  analyzers. Selecting or highlighting one shows its name, key, category, scope,
  description, and what it finds in the read-only detail area above the Run log.
  A slow analyzer also shows `Slow: yes`. The detail area scrolls when the text
  is longer than the pane.
- Changing the selection saves it to the open configuration immediately.
  **Select all** selects every analyzer. **Clear all** clears only the
  selection and returns the detail area to its placeholder. Neither action
  clears the Run log.
- **Run selected analyses** starts the run.
- **Cancel run** or `Esc` stops a run in progress.
- The Run log shows a concise activity log: the start line, per-target and
  per-analyzer progress, one finding count per analyzer, warnings, errors, and
  the completion summary. It does not repeat every finding; full detail is in
  Results. Starting another analysis appends to the log; only **Clear log**
  removes its text.
- **Hide log** collapses the Run log and gives the analyzer detail area the full
  right side; **Show log** restores the half-and-half split. **Clear log** clears
  the log, not run history. Drag over the Run log to select text; **Copy log**
  (`Ctrl+C`) copies the selection, or the whole log when nothing is selected.
- With an open configuration but no analysis targets, the analyzer panel says
  that no targets are configured and **Run selected analyses** stays disabled.

If nothing is selected, the Run log carries the full guidance and the status bar
shows a short hint to select at least one analyzer.

During a run the status bar shows progress. The Run log's start line names how
many selected analyzers run per target and how many run for the whole
configuration, for example `Running 5 selected analyzers across 2 targets: 3 per
target, 2 configuration-wide.` The line comes from the same progress event as
the live counters, so the two counts agree. A failed target or analyzer is
reported in the Run log and does not silently disappear. The UI runs the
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

- Select a run to load its target and module tree. When an analysis finishes, the
  view opens on the run that just finished, even if another run was selected.
- The left pane lists runs; the right pane shows the module tree above the
  selected module's findings.
- The panes carry their own empty states: with no configuration open they ask
  for one, with no stored runs they point at the Analyze view, and with no
  selected run they ask for one. A selected run with no findings says so, and a
  selected module with nothing to report says so.
- Opening a large run shows a loading line in the detail panes while the record
  is read and its tree is built. The rest of the app stays responsive, and
  selecting another run discards an older load that is still in flight.
- Selecting a run that is already loaded reuses the prepared tree and findings
  instead of reading the record again.
- Modules that own findings are marked in the tree, and single-child chains are
  expanded so a deep path does not need one click per segment.
- Selecting a module shows its findings without collapsing the tree.
- A finding can be acknowledged for the selected run with its **Acknowledge**
  control; acknowledged findings are dimmed and marked. A module whose findings
  are all acknowledged is marked in the tree.
- **Expand all** and **Collapse all** control the tree.
- **Delete run** opens a confirmation popup over the view. Confirming removes
  the selected run and its sidecars and selects another remaining run.
- A run that cannot be read is reported instead of breaking the list.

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

Directory and target changes are saved back to the project file. **Refresh AST
cache** explicitly loads each configured target through the parser so its
per-file AST cache is validated against the source bytes and stale files are
reparsed. Opening a configuration renders the shell immediately and never runs
this refresh automatically.

The view does not rewrite the user configuration. Application settings belong to
App Settings.

## App Settings view

This view edits user-level settings and writes only the application sections of
the user configuration:

- **Run history**: enable or disable storage and set the retention limit.
- **Debug logging**: enable verbose diagnostics.
- **Run log retention**: how many lines the Run log keeps.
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
- Cancel writes nothing. The picker starts at the configured default folder or
  the last folder used in the session.
- Each successful target writes one HTML report.
- A failed target is reported, and the remaining targets still run.
- After a run, the view shows the last output folder and the absolute path of
  every generated artifact, followed by any per-target failure. Before the first
  run it shows the default output folder.
- The last result is kept for the session across view switches and is cleared
  when a different configuration is loaded.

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

## Plugins view

The Plugins view manages external analyzer distributions installed in the active
Python environment. Built-in analyzers and in-process registrations are not
listed as removable plugins.

- The list groups all entry points and analyzers from one distribution. Each
  row shows its name, version, status, analyzer count, and short summary.
  Select a row to see its distribution, version, status, and source.
- **Install plugin...** opens the install popup. Enter the analyzer source
  directory containing `pyproject.toml` or enter a Git repository URL such as
  `https://github.com/owner/repo` or `git+https://host/repo@tag`, then click
  **Install**. **Browse folder** sits in the same button row as **Install** and
  **Cancel** to pick a local source directory. The source is installed into the
  active Python environment. Invalid sources are rejected before installation,
  the operation reports its progress, and a centered result screen shows the
  outcome with a scrollable body. A successful install shows its confirmation
  message and **Close**; a failed or cancelled operation also shows the
  installer output and **Copy output**.
- Updates are managed by the user outside SattLint, by updating the plugin in
  the active Python environment or reinstalling an updated source. The view
  does not check for updates or update plugins automatically.
- **Disable** and **Enable** change activation in user-level plugin state, not
  in the `.slproj`. **Remove** uninstalls only that distribution, refuses when
  another installed distribution depends on it, and offers explicit checkboxes
  to remove selected analyzer keys and owned plugin settings namespaces from
  the currently open configuration. Other project files must be updated
  separately.
- The inventory refreshes when the Plugins view opens and after plugin
  operations. **Disable** and **Remove** stay disabled until a plugin row is
  selected, while **Install** stays available except while another operation is
  running.
- Installing or removing modifies the environment with `uv pip` when available,
  otherwise `<sys.executable> -m pip`. System, base, and externally managed
  (PEP 668) interpreters are refused. Installing and verification run in child
  processes; cancellation terminates the installer and refreshes the inventory
  for partial changes. Cancellation does not guarantee rollback.
- Every environment or activation change requires a restart. Until restart, a
  persistent banner says plugins changed and analysis is blocked so the parent UI
  and analysis children cannot use inconsistent plugin registries. Removed
  plugins remain visible as Restart required until the application restarts.
- The Analyze view labels each analyzer as Built-in analyzer or
  `Plugin (<distribution> <version>)` and shows its scope and slow marker. A
  plugin analyzer that belongs to a disabled or failed plugin is reported by
  name in the unknown-analyzer error.
