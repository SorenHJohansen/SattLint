# Project Loading

Project loading turns a `.slproj` configuration and a bare target name into a
`BasePicture` plus a `ProjectGraph` analysis state attached to the parser's
`SattLineProject`. All SattLine source reading happens in the external parser
package; SattLint owns the binding, the diagnostic policy, graphics attachment,
and the cache.

## The loading stack

```mermaid
flowchart LR
    Config["Effective ConfigDict"] --> Binding["build_parser_binding"]
    Binding --> Loader["load_parser_project"]
    Loader --> Parser["sattline-parser project layer"]
    Parser --> Adapter["attach_parser_project / build_project_analysis"]
    Adapter --> State["ProjectGraph analysis state"]
    State --> Project["SattLineProject + ProjectIndex"]
    State --> Picture["Root BasePicture"]
    State --> Cache["Report cache manifest and provenance"]
```

| Module | Responsibility |
| --- | --- |
| `project/loader_config.py` | Validate the loader keys and coerce them into a parser binding. |
| `project/parser_adapter.py` | Call the parser, attach the loaded project, apply diagnostic policy, and attach graphics. |
| `project/loading.py` | Orchestrate target selection, reverse consumers, parser cache wiring, and analysis-state construction. |
| `project/loading_support.py` | Failure recording, warning recording, timings, and debug summaries. |
| `project/cache.py` | Bridge from the analysis report cache to the project loader. |
| `project/support.py` | Target lists, ICF file discovery, cache keys, warning printing. |

## Parser binding

`build_parser_binding` requires these keys:

- `program_dir`
- `other_lib_dirs`
- `ABB_lib_dir`
- `mode`
- `debug`

It also reads the effective string capacity table.

The binding contains:

- the primary program root;
- the ABB library root, when set;
- additional library roots in search order;
- the load mode (`official` or `draft`);
- an optional debug sink;
- optional status and timing sinks;
- the string capacities;
- the parser worker count, defaulting to the CPU count capped at eight
  processes. Real closures parse planned bodies in parallel; single-body
  closures and loads that may not start a nested pool stay in-process.

The parser may keep its own per-file lookup and AST caches under the project
cache root. It refuses a directory it cannot prove private to the user and
falls back to an in-memory load, so the parser cache is an optimization rather
than a correctness dependency. SattLint passes the configured cache directory
to the parser binding on every load and separately caches analyzer reports.

## Load sequence

A target load follows this sequence:

1. Validate the loader configuration.
2. Resolve the configured targets and select the requested target, or the first
   configured target.
3. Compute the project cache key and record it for report-cache provenance.
4. Build the parser binding with the parser's per-file cache directory.
5. Load the target's complete declared closure through the parser.
6. Attach the parser project and build SattLint analysis state: apply the
   diagnostic policy, record failures and warnings, and attach graphics.
7. For library targets, include reverse library consumers.
8. Build the analyzer-facing picture view from the parser project.
9. Build the report-cache manifest and attach its provenance.

The parser validates its per-file AST cache entries against the files on disk;
SattLint does not keep a second parsed project graph cache.

## Official and draft modes

`mode` selects which file variant the parser resolves:

- `official` resolves official source files;
- `draft` resolves draft source files.

The mode is part of the project cache key and is compared case-insensitively.
It also participates in target existence checks and Change Review loading.

## Dependency closure

The parser owns discovery and recursion:

- it resolves a program's declared dependency sidecars;
- it follows the closure across program, ABB, and additional library roots;
- it reports a circular dependency or a version-conflict condition when the
  closure cannot be completed.

SattLint does not reimplement dependency traversal. It reads dependency names
through the parser adapter when it needs to reason about consumers and it
records parser failures in the analysis state.

## Reverse library consumers

When the selected target is a library, SattLint loads the units that consume the
library into the same parser project. This makes workspace-wide checks such as
module-type usage and datatype-field usage able to see real consumers.

The loader resolves the target and its reverse consumers in one shared parser
pass, so overlapping dependency closure units are parsed, assembled, and
attached once. Each consumer keeps its own failure result: a broken, missing, or
cyclic consumer is recorded without discarding the target or the consumers that
do load. A target failure remains all or nothing and attaches no consumer.

Reverse consumers are loaded and validated as their own root targets, matching
a direct load of each consumer. They are context for the selected library, not
the subject of the run.

## What the load result contains

The parser's `SattLineProject` and its `ProjectIndex` are the primary loaded
model. `ProjectGraph` carries only SattLint's analysis state beside that
project:

- `project`: the loaded `SattLineProject`, including its programs, ASTs,
  dependencies, source snapshots, and `ProjectIndex`;
- `diagnostics` (`LoadDiagnostics`): `missing`, `warnings`, typed `failures`,
  `unavailable_libraries`, `suppressed_diagnostics`,
  `suppressed_diagnostic_details`, and `root_diagnostics`;
- `timings` (`LoadTimings`): per-stage and per-program load durations, and the
  graphics phase durations;
- `cache_provenance` (`CacheProvenance`): the analysis cache key, the files the
  key was computed from, and whether the load came back from the cache;
- `graphics_attachments` for each program;
- `counters` and `stage_timings` for instrumentation.

Parser-owned facts are not copied onto the state. `ProjectView` derives source
files, source and library dependencies, root origins, loaded definitions, and
the analyzer-facing base-picture view on demand from the parser project. Units
rejected by SattLint's diagnostic or graphics policy are recorded as failures
and hidden from that view without removing them from the parser's immutable
snapshot.

The root view returned to analyzers is derived from the parser project's
definitions by the view adapter; analyzers read resolved semantics through the
parser `ProjectIndex` and target views.

## Graphics companions

The parser scans graphics companions and returns a graphics model. SattLint
attaches the correlated record shapes to the graph:

- graphics bindings;
- graphics messages;
- composite records and occurrences;
- PictureDisplay records and occurrences;
- PictureDisplay path diagnostics.

SattLint also owns the workspace checks that need local files, such as verifying
that a literal PictureDisplay asset exists next to the program or in its screen
subdirectory. External drawing assets that cannot be inspected are skipped.

## Failures and warnings

Loading intentionally distinguishes conditions:

- **Missing program**: a declared unit could not be found.
- **Load failure**: a program exists but could not be parsed or validated.
- **Unavailable library**: a library root could not be read.
- **Warning**: a non-fatal notice attached to the graph.

An unmatched target does not produce a partial analysis. The loader records the
failure and the application layer decides whether to continue with other
targets or fail the command. The headless `analyze` command treats an unloaded
selected target as a target-loading error, and a run that still analyzed other
targets exits `2` with a failed-attempt record rather than stored findings.

Parser diagnostics that belong to the parser's own validation surface are not
copied into the analysis result. They are translated into SattLint policy only
where SattLint has a decision to make, and the diagnostics the load accepted
anyway are counted as `suppressed_diagnostics` and kept with their program,
file, line, column, and message as `suppressed_diagnostic_details` so
completeness can report them or `analyze --include-parser-diagnostics` can
surface them. Structural findings that SattLint can prove are left to the owning
analyzer.

## Target batches for headless analysis

A headless analysis run without streaming progress loads its configured targets
in one parser `load_many` pass. The parser shares discovery, parsing, and
validation across the target roots and their reverse consumers while every
target keeps its own analysis graph, diagnostics, failures, cache manifest, and
completeness record. A failed target never enters an analyzer as a complete
project, and targets whose reports the run already proved current stay skipped
before the batch starts.

Interactive and streaming runs keep the per-target `iter_loaded_projects`
loader so progress events and status updates still arrive in target order. The
batch path only changes how those targets are parsed, not the reports,
warnings, findings, or failure records they produce.

## Program batches for ICF

ICF validation references programs that are often not analysis targets. Loading
them one at a time would parse a shared dependency closure once per program.

`load_program_asts` loads a set of programs in one parser pass. The parser's
per-file AST cache keeps later runs from re-parsing unchanged sources, and the
batch graph records report-cache provenance for the exact program set.

## Load session and shared discovery

One target run, reverse-consumer batch, read-only inspect load, and explicit
parser AST cache refresh share one parser load session. The session owns one ordered
lookup and root index, one companion directory index, the metadata-validated
sidecar declaration cache, and one pair of lookup and AST cache handles. Every
target in the run resolves roots, sidecars, companions, and dependency lookups
through that session, so the workspace is listed and cache handles are opened
once instead of once per target.

Session reuse matches roots, mode, debug, and the cache directory symmetrically.
A session without a cache directory does not serve a load requesting one, two
different cache directories stay separate, and temporary direct-load sessions
are closed on every exit path.

The input-size preflight reads the session's root inventory instead of running
its own directory scans. The stat snapshot's lifetime is the load session or a
single direct load, so a file added or resized between runs is always seen.
SattLint keeps ownership of the configured byte limits, skip targets, warning
wording, reverse-consumer policy, ICF inputs, and workspace asset probe paths.

Manifest construction takes source files, companions, and dependency sidecars
from the parser discovery plan and the session sidecar cache. Source artifacts
reuse the parser's exact source proof instead of being hashed again. Existing
configured root entries, ICF files and directories, and graphics asset probe
paths stay in the SattLint manifest.

Read-only inspect loads request the parser's no-companion, no-validation
options: graphics and distribution companions are not parsed and no validation
findings are collected. They also disable live status output, so disabled
sinks perform no status formatting or dispatch. Definitions, references, and
calls are answered from the parser index's query indexes, with call and
definition filtering, ordering, and limits preserved.

Selectable analyzer specifications are cached per plugin registry generation,
so an ordinary UI refresh reuses the catalog while a plugin change still
reaches the selection list. Saved configuration listings also reuse one
directory scan until the configuration directory changes.

## Cache diagnostics

Opening a project does not block on loading or refreshing a parser project.
Startup diagnostics delegate to the parser's read-only cache status API and
report the parser cache enabled state, disabled reason, identity digest and
match flag, cache version, entry count, whether a refresh ran, and parser AST
hit, miss, and save counts together with lookup activity and manifest or report
probe counts. Reading them never creates a cache directory, writes an identity
marker, prunes or touches entries, or opens a writable cache handle. Debug
logging prints one diagnostics line into the Run log on project open.

When the selected analyzer reports are missing or stale, the shell probes off
the UI thread and runs a background prewarm job in a short-lived child process
with status and Run log progress; a warm current report cache skips parser
project loading entirely. Target scanning and run-history loading also run off
the UI thread during project open. Each project, configuration, or plugin
change publishes a new generation token that invalidates stale prewarm work.
A successful configuration save schedules a fresh probe after target, source
root, mode, analyzer selection, or analysis setting changes, and a completed
manual parser AST cache refresh schedules a probe too; plugin changes that
require restart do not start new prewarm work in the old process.

## Report cache integration

The project loader prepares the manifest for the analysis report cache:

- the project cache key covers the parser version, load mode, roots, string
  capacities, and other load-affecting settings;
- the manifest covers source files, graphics companions, distribution
  companions, dependency sidecars, and the ICF directory and files;
- a manifest mismatch is a report-cache miss;
- the validated manifest snapshot travels with the parsed graph into the
  analysis run, seeds the target's snapshot cache, and refuses report saves
  when a tracked file moved after the load;
- an incomplete graph with unavailable libraries or load failures carries no
  report-cache metadata;
- a load whose discovery plan failed or whose manifest input could not be
  statted or read also carries no report-cache metadata, so later saves cannot
  recapture a proof over changed files.

A failed load reports a bounded set of details: each list is capped at 12
entries and the remainder is stated as a count. The typed failure record names
the target, distinguishes a resolution failure from an unreadable file and a
parse failure, and carries the file, line, and column when the parser supplied
them.

A cache is an optimization. An unusable cache directory degrades to an uncached
load instead of stopping the run.

Full cache details are in [Caching and runs](caching-and-runs.md).

## Related pages

- [Project files](project-files.md)
- [Analysis pipeline](analysis-pipeline.md)
- [Resolution and semantics](resolution-and-semantics.md)
- [Caching and runs](caching-and-runs.md)
