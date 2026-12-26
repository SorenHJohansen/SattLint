# Architecture

SattLint is layered so the parser boundary, the application workflows, and the
presentation surfaces stay independent. This page is the detailed architecture
guide; [ARCHITECTURE.md](../ARCHITECTURE.md) is the short summary, and
`AGENTS_REFERENCE.md` holds the repository operating rules.

## Layers

```mermaid
flowchart TB
    subgraph Surface["Surface layer"]
        CLI["CLI entry and headless commands"]
        UI["Textual interactive shell"]
    end

    subgraph App["Application layer"]
        Workflows["Analysis and review workflows"]
        Config["Configuration"]
        Runs["Run history"]
        Reporting["Reporting"]
    end

    subgraph Analysis["Analysis layer"]
        Registry["Analyzer registry"]
        Analyzers["Analyzers"]
        Core["Parser semantic adapter and resolution"]
        Project["Project loading and cache"]
        Models["Project graph and issue models"]
        ChangeReview["Change Review"]
    end

    subgraph External["External parser"]
        Parser["sattline-parser"]
    end

    CLI --> Workflows
    UI --> Workflows
    Workflows --> Registry
    Workflows --> Project
    Workflows --> Config
    Workflows --> Runs
    Registry --> Analyzers
    Analyzers --> Core
    Analyzers --> Models
    Analyzers --> Reporting
    Core --> Parser
    Project --> Parser
    Project --> Models
    ChangeReview --> Core
    ChangeReview --> Models
    Runs --> Models
```

Dependency direction is downward. The parser does not import SattLint. The UI
does not own analysis logic. Analyzers do not import the project loader
directly; the application layer passes loader callables through the analysis
context.

## Source layout

| Path | Owns |
| --- | --- |
| `src/sattlint/cli/` | Command-line parser, headless commands, startup, and menu text. |
| `src/sattlint/ui/` | Textual application, screens, widgets, view state, keyboard behavior. |
| `src/sattlint/application/` | Terminal-agnostic workflows: project orchestration, checks execution, finding normalization, run records, output, Change Review entry, subprocess analysis, and the menu interaction port. |
| `src/sattlint/findings/` | Neutral finding contract: framework issues, report protocol, per-kind metadata, and the analysis finding record shared by reporting, runs, CLI and UI. |
| `src/sattlint/config/` | Configuration types, defaults, validation, TOML I/O, paths, string capacities, self-check. |
| `src/sattlint/project/` | `.slproj` model and I/O, parser binding, parser adapter, loading orchestration, project support helpers, project cache bridge. |
| `src/sattlint/core/` | Syntax and call-signature helpers, origin matching, logging, profiling, timings, terminal utilities. |
| `src/sattlint/resolution/` | Parser semantic adapter, canonical paths, scope contexts, access graph, analyzer lookup helpers. |
| `src/sattlint/analyzers/` | Analyzer implementations, registry, framework primitives, shared helpers, in-process analyzer registration, string inference. |
| `src/sattlint/models/` | Project graph, variable issue models, validation notices, usage models. |
| `src/sattlint/graphics/` | Graphics companion attachment, PictureDisplay path resolution, asset checks. |
| `src/sattlint/validation/` | Policy over parser diagnostics and shared structural error types. |
| `src/sattlint/reporting/` | Report models and human-readable rendering. |
| `src/sattlint/runs/` | Run record types, persistence, and stable finding acknowledgement keys. |
| `src/sattlint/change_review/` | Semantic diff, impact selection, review model, serialization, artifacts. |
| `src/sattlint/cache/` | Analysis report cache, cache key construction, signed manifests, pruning. |
| `src/sattlint/utils/` | Small shared utilities such as casefolding and comment scanning. |
| `src/sattlint/parser_api.py` | The single import surface for the external parser package. |

## Runtime entry points

```mermaid
flowchart LR
    Start["sattlint command"] --> Startup["cli/startup.py"]
    Startup -->|"no arguments, terminal"| Shell["Textual shell"]
    Startup -->|"arguments"| Entry["cli/entry.py"]
    Entry --> Commands["cli/commands.py"]
    Commands --> App["application/*"]
    App --> Checks["application/checks.py"]
    Checks --> Exec["application/checks_execution.py"]
    Exec --> Registry["analyzers/registry"]
    Exec --> Loading["project/loading.py"]
    Loading --> Adapter["project/parser_adapter.py"]
    Adapter --> Parser["sattline-parser"]
```

- `sattlint` with no arguments requires a terminal on stdin and stdout, then
  loads the user configuration, configures logging, checks that Textual is
  available, and starts the shell. Without a terminal it prints the usage and
  exits 2.
- `sattlint <command>` parses arguments first. Errors are reported as stable CLI
  error envelopes; the interactive shell is never started.
- `python -m sattlint` delegates to the same CLI entry point.

## Application workflows

The application layer is the seam shared by both surfaces:

- `application/project.py` exposes project iteration, target loading, library
  detection, source selection, explicit parser AST cache refresh, and startup
  cache diagnostics. Headless runs
  without streaming progress use the shared parser batch, while progress and
  UI paths keep per-target iteration.
- `application/analyze.py` exposes the public analysis actions.
- `application/checks.py` owns a run: analyzer selection, self-check, target
  iteration, per-run analyzers, cancellation, and run persistence.
- `application/checks_execution.py` owns one target's analyzer loop, report
  cache lookup, analyzer failure isolation, and timing collection.
- `application/analyzer_workers.py` runs one analyzer in the parent process and
  groups analyzers that share work so they run adjacent.
- `application/checks_results.py` defines typed target and run results.
- `application/findings.py` normalizes heterogeneous report issues into the
  single finding model.
- `application/inspect.py` loads one target for read-only module, mapping, and
  parser-index queries behind the `inspect` command.
- `application/checks_records.py` converts a result into a stored run record.
- `application/change_review.py` binds Change Review generation to the
  configured project for the UI.
- `application/subprocess_analysis.py` runs an interactive analysis in a
  short-lived child process so the UI does not retain a large analysis heap.
  The child starts with the interpreter's safe-path mode (`-P` and
  `PYTHONSAFEPATH=1`), so a module in the analyzed project directory cannot
  shadow the installed package.

## Analyzer contract

An analyzer is a `run(context) -> Report` callable described by `AnalyzerSpec`:
key, name, description, category, scope, slow, enabled, contributes, default
severity, version, and the kind keys it can emit. The registry in
`src/sattlint/analyzers/registry/` builds the catalog once from the built-in
spec templates plus the analyzers discovered from installed
`sattlint.analyzers` entry points and in-process registrations; CLI, UI,
reporting, and run history read that catalog rather than keeping their own list.

Plugin analyzers take the same execution path as built-in analyzers. They use
the same `AnalysisSharedArtifacts` holder for one target, including the
variable-analysis foundation, module-code index, and named shared artifacts, so
work derived from the parsed project is built once and reused across built-in
and plugin analyzers.

Selection is exact: the analyzers that run are the ones selected. The slow
marker is advisory and does not affect selection or report cache keys.
Execution order is the declared order, except that the `variables`,
`datatype-fields`, and `same-cycle` group runs together in producer order with
`variables` first, so the two consumer passes reuse the variable analysis
foundation and published dependency facts. That grouping is a performance
detail; every analyzer can run
standalone, no analyzer reads another analyzer's report, and there is no
`requires` contract.

`Report` exposes an `issues` sequence and a `summary()` string. Issues satisfy
the typed `ReportIssue` protocol:

- `issue_kind` (the kind text or enum value);
- `message`;
- `severity`, which may be `None` to take the kind's curated severity;
- `module_path`;
- `data`.

Framework structure issues and the variable issue records both implement the
protocol, so the findings layer consumes either without probing private fields.

Severity and human labels have one source: `FINDING_KINDS` in
`src/sattlint/findings/kinds.py` together with metadata registered by plugin
analyzers. A kind without an entry falls back to `AnalyzerSpec.default_severity`,
and a kind without a curated label is humanized from its key. Severity is keyed
by kind, not by analyzer category, because one analyzer can report both proven
defects and advice.

## Findings boundary

`application/findings.py` is the single normalization point. It turns each
report issue into an immutable `AnalysisFinding` with kind, message, module
path, optional rule identifier, severity, explanation, suggestion, source file,
line, column, end line, and a structured `data` mapping. It also attributes a
finding to a source file: a file the analyzer already reported is kept,
otherwise the loader's source index supplies the analyzed unit's file or the
declaration's origin file. A name shared by several libraries is never guessed.

The same normalized finding feeds CLI JSON, NDJSON, text, SARIF, the Results
pane, and run history. Finding identity is computed from target, analyzer, kind,
rule identifier, module path, site, context, message, and the structured
payload; source position is presentation metadata and is not part of identity.
Repeated identical findings collapse into one reported entry with an occurrence
count.

## Project, cache, runs, and review boundaries

- `project/` owns `.slproj` I/O, target scanning, parser binding, loading
  orchestration, shared parser load sessions, discovery-plan manifest inputs,
  and attaching the loaded parser project to SattLint's analysis state. It
  never runs analyzers.
- `models/` owns `ProjectGraph` (the SattLint analysis state beside the parser
  project), `ProjectView` (derived views over the parser project), and the
  grouped load state: `LoadTimings` (stage and graphics durations),
  `LoadDiagnostics` (missing names, warnings, typed failures, unavailable
  libraries, suppressed and root diagnostics), and `CacheProvenance` (cache
  key, manifest files, whether the load came from cache).
- `cache/` owns the analysis report cache, its keys, manifests, signatures, and
  pruning; the parser owns per-file parsed ASTs. It reads and writes bytes,
  never text. Report payloads store a compact manifest digest instead of a
  second manifest copy, while the signed manifest stays minified JSON with
  sorted keys. The loaded manifest snapshot, not a recapture, seeds the target
  run and refuses a save once the recorded file proof moved.
- `runs/` owns run records, sidecars, schema handling, pruning, and the
  checked-in baseline. It imports the finding model for serialization but does
  not import the analysis pipeline.
- `change_review/` owns the semantic diff, impact selection, review model, and
  HTML reports. It reuses the parser project index and the code model, runs
  no analyzers, and never depends on analyzer results.

## Parser boundary

`sattline-parser` is a pinned external dependency. It owns:

- file discovery and official/draft resolution;
- dependency resolution and cycle detection;
- parsing and AST models;
- language validation diagnostics;
- graphics companion scanning;
- the project load graph.

SattLint owns:

- parser binding from configuration;
- translation of parser diagnostics into SattLint policy;
- attachment of the loaded parser project and SattLint analysis state;
- graphics attachment, workspace asset verification, and notice wording;
- analyzers, reporting, run history, and presentation.

`src/sattlint/parser_api.py` is the only module that re-exports parser API
symbols. This keeps an import boundary that tests can verify and makes a parser
upgrade a deliberate, reviewable change.

## Project state and parser semantic view

The parser's `SattLineProject` and `ProjectIndex` are the primary loaded model:

**`SattLineProject`** owns the loaded programs, ASTs, dependency declarations,
source snapshots, and the `ProjectIndex`. **`ProjectIndex`** is the parser's
query facade over the loaded project. It holds canonical definitions,
references, calls, scopes, record layouts, module trees, and contracts.

**`ProjectGraph`** carries only SattLint's analysis state beside that project:

- `project`, the loaded `SattLineProject`;
- `diagnostics`, a `LoadDiagnostics` value with missing names, warnings, typed
  failures, unavailable libraries, and suppressed and root parser diagnostics;
- `cache_provenance`, a `CacheProvenance` value with the cache key and manifest
  files;
- `timings`, a `LoadTimings` value with per-stage, per-program, and graphics
  durations;
- graphics attachments, instrumentation counters, and stage timings.

**`ProjectView`** is a small adapter that derives source files, origins,
dependencies, loaded definitions, and the analyzer-facing base-picture view
from the parser project on demand. It stores no second registry or definition
map. SattLint keeps only the analyzer-facing resolution adapter and the access
graph it records during analysis; it does not keep a second semantic snapshot.

See [Project loading](project-loading.md) and
[Resolution and semantics](resolution-and-semantics.md).

## Error policy

SattLint distinguishes policy from language rules:

- The parser reports language diagnostics.
- SattLint decides which diagnostics are fatal and how they are worded.
- A strict validation path raises the first structural error.
- A project load is all or nothing: a target's complete declared closure is
  returned or the load fails.
- An analyzer failure is isolated and recorded; it does not abort the whole run
  unless the command considers analyzer failure fatal.
- A target load failure is recorded, and an unmatched target makes the headless
  analyze command exit `2`. When other targets loaded, their findings are still
  reported and the failed targets are marked, but the partial findings are not
  stored as a completed run; a failed-attempt record is stored so `latest`
  cannot fall back to an older success.

Failures are explicit. There are no silent fallbacks that turn a broken project
into a partial analysis result.

## Typing and boundaries

- Production code, including the Textual shell, is Pyright strict-clean.
- Textual and Rich are required dependencies. The shell imports them directly
  and is exercised by the full test suite.
- Typed records and dataclasses are preferred over ad-hoc dictionaries and
  tuples.
- Dispatch uses typed callables rather than reflection.
- Unit and module-type names are compared with the shared CP1252 casefolding
  helpers; plain text uses `casefold()`.

## Quality boundaries

- `tests/test_dependency_guard.py` enforces the parser and layering boundary.
- Analyzer architecture tests enforce registry and helper ownership rules.
- The analyzer registry is the only rule catalog; CLI, UI, and reporting read
  from it instead of duplicating analyzer lists.
- The docs checker enforces link resolution and documentation reachability.

## Related pages

- [Project loading](project-loading.md)
- [Analysis pipeline](analysis-pipeline.md)
- [Resolution and semantics](resolution-and-semantics.md)
- [Caching and runs](caching-and-runs.md)
- [Change Review](change-review.md)
- [Testing](testing.md)
