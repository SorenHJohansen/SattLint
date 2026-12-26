# Analysis Pipeline

An analysis run is a deterministic pipeline: select analyzers, validate the
configuration, load each target, run analyzers, normalize findings, and store a
run record. The CLI and the interactive shell use the same pipeline.

## Pipeline at a glance

```mermaid
flowchart TB
    Select["Selected analyzer keys"] --> Catalog["Registry catalog"]
    Catalog --> Partition["Split per-target and per-run"]
    Partition --> SelfCheck["Configuration self-check"]
    SelfCheck --> Targets["Target loop"]
    Targets --> Load["Load target"]
    Load --> Context["Build AnalysisContext"]
    Context --> AnalyzerLoop["Per-target analyzer loop"]
    AnalyzerLoop --> ReportCache{"Report cache hit?"}
    ReportCache -->|"yes"| Reuse["Reuse stored report"]
    ReportCache -->|"no"| Run["Run analyzer"]
    Run --> Normalize["Normalize report and findings"]
    Reuse --> Normalize
    Normalize --> TargetResult["Target result"]
    TargetResult --> RunResult["Run result"]
    RunResult --> Store["Store run record"]
    Partition --> PerRun["Per-run analyzers"]
    PerRun --> RunResult
```

## 1. Selection

Entry points:

- `sattlint analyze` through `cli/commands.py`;
- the interactive Analyze view through the application handlers.

The command line resolves analyzer keys first:

1. `--analyzer` values, when present;
2. otherwise the project's `analyzers` list;
3. otherwise a usage error that lists every selectable key.

Keys are canonicalized for case, then matched against the registry. Unknown keys are a usage error.

The registry returns `AnalyzerSpec` values. Nothing is added to the selection.

## 2. Partitioning by scope

The selected specs are split into:

- per-target analyzers, which run once for every loaded target;
- per-run analyzers, which run once for the whole run.

ICF configuration is the per-run analyzer. If the selection contains only
per-run analyzers, SattLint does not load any target; loading would pay the
parse cost for nothing.

## 3. Configuration self-check

Before loading, SattLint runs the configuration self-check. It reports the
Python version, required configuration keys, directories, targets, and analyzer
settings. A failure aborts the run before a target is loaded.

## 4. Target loop

For every configured target, the project application loads a target:

1. The loader builds the parser binding with its per-file AST cache directory.
2. The parser loads the target closure and SattLint indexes it.
3. The graph records failures, warnings, unavailable libraries, timings, and
   the report-cache manifest.

A target that cannot be loaded is recorded as a load failure. The run continues
to other targets so the user sees every failure. When at least one target loads,
the headless analyze command writes the successful targets' findings, marks the
failed targets, and exits `2`. Those partial findings are not stored as a
completed run; a failed-attempt record is stored so `latest` cannot resolve to
an older success. When no target loads, the command reports the failure instead
of a partial document. The failure report is capped at 12 entries per list, and
an unreadable file is reported as a read failure rather than a parse failure.
Every run result also carries per-target completeness: which targets were
analyzed, which targets were reported from cache, which failed, which parser
diagnostics were suppressed, and which libraries were unavailable. The
suppressed diagnostics keep their program, file, line, column, and message so
`analyze --include-parser-diagnostics` can report the sites without changing
the default finding document.

The loop releases each target graph before loading the next one so two complete
projects are not held at the same time.

### Shared discovery and the warm target path

One SattLint discovery lookup serves every target of a run. The session is
created around the target loop, is keyed to the exact roots, mode, and debug
setting, and is removed when the run ends, so an edited workspace never reads a
stale index. The parser keeps its own per-target lookup, but the shared
SattLint lookup no longer rebuilds the root index for each target.

Before a target is loaded, the run probes the analysis report cache for every
selected per-target analyzer. The probe declines cheaply on an input-limit
failure, an unclassifiable target, or a missing or stale entry: it proves every
manifest and payload is available before deserializing any report, then checks
that each report exposes a summary, is stored in the presented form (or needs
no definition-path rewrite), and is valid for its own file snapshot. When every
check passes, the target is reported from the cache without loading, validating,
or converting its graph. This is the warm path. A changed file, a changed
analyzer setting, a missing or stale report, a profile requirement, or an
input-limit failure falls back to the normal load. The fallback is the
correctness rule; the shortcut never guesses.

Stored runs do not embed the module tree; the Results view rebuilds navigation
from each finding's module path. Module-tree construction is therefore an
explicit opt-in for live callers that consume a target's `module` field. Those
callers cache a presentation entry beside the reports and reuse it on a warm
run; CLI analyze and the interactive child process leave the tree off and do
not require a presentation entry to take the warm path.

The report cache stores reports in the form the run presents, including the
instance-path rewrite, so a presented warm hit reproduces invoked-scope findings
without rebuilding the module tree or rewriting its issue paths again. The key
includes the analysis-scope generation, so a report produced against the old
full-namespace view is not reused.

## 5. Analysis context

For each target, `execute_target` builds one `AnalysisContext` shared by every
per-target analyzer for that target. The context carries:

- the loaded base picture, scoped to the target's own module-type definitions
  plus the transitive closure of types its module tree invokes. Dependency
  definitions that the target never invokes stay in the project graph for
  resolution and reverse lookup but are not walked by analyzers. Every module
  type is instantiated in the unit that declares it, so a target-owned
  definition always has an instance here; a `TypeDef:` path that remains after
  the instance rewrite is dependency code and is dropped;
- the project graph;
- the effective configuration;
- debug state;
- whether the target is a library;
- the string capacities;
- the unavailable-library set;
- program loaders for analyzers that need them;
- shared analysis artifacts.

The context is the only input an analyzer receives. Analyzers do not reach into
the application layer.

## 6. Analyzer execution

Each per-target analyzer runs in selection order:

1. The analyzer's name and key are written to the Run log.
2. The framework tries the analysis report cache.
3. On a miss, the analyzer's `run(context)` is called.
4. The report is post-processed:
   - declaration-path findings are rewritten to the inspected instance where
     appropriate;
   - the report target name is normalized;
   - issues are extracted into structured findings.
5. The analyzer result records status, summary, report kind, issue count,
   findings, duration, and phase timings.

A report-cache hit reuses the stored report without re-running the analyzer.
The cache key covers the project cache key, the analyzer key, the analyzer's
version marker, and the effective analyzer settings. The slow marker is not
part of the key.

### Diagnostics detail

The run emits a human-readable report body according to one detail mode:

- `full` writes each analyzer's report body. This is the headless default.
- `summary` writes one line per analyzer with its finding count, streamed as the
  run proceeds. The interactive shell uses this mode.
- `none` writes no analyzer report body.

Target and analyzer headers, warnings, failures, the self-check output, and the
final summary are always written, so a concise run never hides a problem. A
failed analyzer keeps its failure summary in every mode, because that summary is
stored and shown in Results. The structured findings are unaffected: they are
normalized and stored whether or not their report body is printed.

### Sequential analyzer execution

Analyzers are pure Python, so a thread cannot overlap two of them: the
interpreter lock serializes them anyway. A process pool was measured against the
in-process loop on the benchmark fixtures and lost every scenario, because each
worker paid for setup the parent had already done. There is no pooled path.

`execute_target` runs the analyzers in this process, one at a time:

- the graph and analysis context are built once per target and reused by every
  analyzer;
- analyzers that share work are grouped so later members reuse what earlier
  members published instead of recomputing it (`variables`, `datatype-fields`,
  and `same-cycle` run together with `variables` first);
- the declared analyzer order is the execution order, except that the grouped
  `variables`, `datatype-fields`, and `same-cycle` members are hoisted to the
  first selected member's position in producer order so later passes reuse the
  earlier work, and the printed sections and stored run record stay
  deterministic;
- an analyzer that raises becomes a failure record and the run continues;
- cancelling interrupts the current analyzer and the next one does not start.

Analyzers are independent. A run may reuse the parsed project graph and any
memoized data the framework built from it, but no analyzer reads another
analyzer's report and no analyzer requires another to have run. Reuse costs
time, never correctness: every analyzer can run standalone.

## 7. Failure isolation

A per-target analyzer that raises is recorded as failed:

- the run continues with the remaining analyzers;
- the failure message names the exception type in normal mode;
- debug mode includes the full exception text;
- the headless command treats an analyzer failure as a run failure with exit
  code `2`, because a partial result would be misleading.

A per-run analyzer failure is recorded the same way and does not abort the
other per-run analyzers.

Cancellation is separate from failure. A `KeyboardInterrupt` marks the run
cancelled, keeps results already produced, and returns exit code `130`.

## 8. Per-run analyzers

After the target loop, per-run analyzers execute in selection order. They get a
context with no target base picture and can use the program loaders to inspect
whatever the configuration describes. ICF validation uses this path to load
every referenced program once per session.

Per-run results are stored as project-level analyzer records rather than under a
target.

## 9. Result assembly

The run result contains:

- the run-log lines produced by the selected diagnostics mode;
- target results, each with analyzer results;
- project-level per-run results;
- the selected analyzer keys;
- cancellation state;
- load failure records;
- per-target completeness records for what the load accepted or could not
  analyze;
- the run ID when the run was stored.

## 10. Finding normalization

Every report exposes `issues` as a typed `ReportIssue` sequence. Reports from
structure analyzers and the variable analyzers share that protocol:
`issue_kind`, `message`, `severity`, `module_path`, `data`, and `span`. The
findings layer normalizes them into one immutable `AnalysisFinding`:

- kind;
- message;
- module path;
- optional rule identifier;
- severity;
- optional explanation and suggestion;
- optional source file, line, column, and end line;
- structured data.

The `span` is the statement or declaration a finding was read from. A finding
that names no single site, such as a verdict about a whole module, carries no
span, so its normalized line and column stay null instead of pointing at one of
the statements the verdict was derived from.

Severity and the human label come from one source: the per-kind metadata table
in the analyzer framework. A kind without a severity falls back to the
analyzer's declared default; a kind without a curated label is humanized from
its key.

The layer also fills common display fields such as site, context, and relation
from issue models that carry them, and attributes each finding to the source
file the loader recorded. The same normalized finding feeds the CLI, the results
tree, and run history.

## 11. Run persistence

Runs are stored unless `--no-save` is passed or run history is disabled. A run
that failed still stores a record, with a failed status and its failure detail,
so the newest record explains the failure instead of hiding it. The record
captures:

- run identity and timestamps;
- project tag and project path;
- selected analyzers;
- target records with analyzer records and findings;
- project-level analyzer records and findings;
- per-analyzer issue counts and durations;
- the number of emitted run-log report blocks, not their text;
- cancellation state.

The record keeps findings, not the human report text. A current record does not
store `output_lines` or completed analyzer summaries; a failed analyzer's
summary is kept because it explains the failure. Legacy records that carry
`output_lines` are still read.

Run IDs are sortable and unique. A stored run can later be queried with
`findings` and `show`.

## 12. Interactive execution

The Textual shell can run the analysis in a short-lived child process. The child
process loads targets, runs analyzers, and stores the run, then publishes the
saved run ID to a small file. The shell reads that ID and loads the run record
instead of retaining the parsed graphs and analyzer indexes in the UI process.

The child runs with the concise diagnostics mode, so the shell receives one
line per analyzer instead of every finding, and forwards those lines in small
batches. This keeps the interactive application responsive and keeps analysis
memory from accumulating across repeated runs.

## Profiling

When profiling is enabled through the environment, the pipeline records:

- per-target load stage timings;
- graphics timings;
- per-analyzer durations;
- analyzer phase timings;
- the slowest analyzer and slowest phase;
- manifest, scan, report-cache, parser-cache, and AST decode/freeze counters;
- stage timings for `sattlint inspect` and `sattlint review`, including load,
  AST cache decode and freeze, cache manifest, snapshot/query construction,
  references-off and references-on index builds, query, code model, diff,
  relevance, and artifact write stages.

Profiling writes a JSONL log under the cache directory and never changes
analysis results.

## Related pages

- [Analyzers](analyzers.md)
- [Project loading](project-loading.md)
- [Caching and runs](caching-and-runs.md)
- [Resolution and semantics](resolution-and-semantics.md)
- [CLI reference](cli.md)
