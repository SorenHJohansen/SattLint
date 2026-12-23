# Architecture Summary

This is the short architecture summary for onboarding and AI routing. The
detailed guide, including the analyzer contract and the findings, cache, run,
and Change Review boundaries, is [docs/architecture.md](docs/architecture.md).
Repository operating rules live in `AGENTS.md` and `AGENTS_REFERENCE.md`.

## Layering

```mermaid
flowchart LR
    subgraph Surface["Surface layer"]
        CLI["cli/ (entry, commands, startup)"]
        UI["ui/ (Textual shell)"]
    end

    subgraph App["Application layer"]
        WORK["application/ (workflows)"]
        CONFIG["config/"]
        RUNS["runs/"]
    end

    subgraph Analysis["Analysis layer"]
        ANALYZERS["analyzers/"]
        FINDINGS["findings/ (neutral finding model)"]
        CORE["core/ and resolution/"]
        PROJECT["project/ (loader binding, loading)"]
        MODELS["models/ (project graph, issues)"]
        CABINET["cache/, graphics/, validation/, reporting/"]
        REVIEW["change_review/"]
    end

    PARSER["sattline-parser (external)"]

    CLI --> WORK
    CLI --> UI
    UI --> WORK
    WORK --> ANALYZERS
    WORK --> PROJECT
    WORK --> CONFIG
    WORK --> RUNS
    ANALYZERS --> CORE
    ANALYZERS --> MODELS
    PROJECT --> PARSER
    PROJECT --> MODELS
    CORE --> PARSER
    REVIEW --> PROJECT
    CABINET --> MODELS
```

Dependency direction is downward. The parser does not import SattLint, the UI
does not own analysis logic, and analyzers do not import the project loader.

## Layer responsibilities

- `src/sattlint/cli/` owns argument parsing, headless commands, and the
  interactive-shell bridge.
- `src/sattlint/ui/` owns the Textual shell and view state.
- `src/sattlint/application/` owns terminal-agnostic workflows: project
  iteration, checks execution, finding normalization, run records, output,
  subprocess analysis, and Change Review entry.
- `src/sattlint/config/` owns settings types, defaults, merge, validation, and
  the analyzer settings accessors.
- `src/sattlint/project/` owns the `.slproj` model and I/O, parser binding,
  target scanning, loading orchestration, and the loader-to-graph adapter.
- `src/sattlint/models/` owns `ProjectGraph` (the SattLint analysis state
  beside the parser project), `ProjectView` (derived views over the parser
  project), the grouped load state (`LoadTimings`, `LoadDiagnostics`,
  `CacheProvenance`), variable issues, and severity.
- `src/sattlint/findings/` owns the neutral finding contract, the report
  protocol, the analysis finding record, and the per-kind severity and label
  table. Reporting, runs, CLI, UI, and analyzers consume it without importing
  each other's private models.
- `src/sattlint/analyzers/` owns the analyzer implementations, the registry,
  and the framework contract (`AnalysisContext`, `AnalyzerSpec`, `Report`).
- `src/sattlint/core/` owns syntax and call-signature helpers, origin
  matching, and shared low-level utilities.
- `src/sattlint/resolution/` adapts the parser's semantic view for analyzers
  and owns the analyzer access graph and path helpers.
- `src/sattlint/cache/` owns the analysis report cache and its signed
  manifests; the parser owns per-file parsed ASTs;
  `src/sattlint/runs/` owns run-history records and the baseline;
  `src/sattlint/change_review/` owns semantic diffing and review artifacts.
- `src/sattlint/parser_api.py` is the only import surface for the external
  package.

## Runtime entry points

- `sattlint` with no arguments starts the Textual shell when stdin and stdout
  are terminals; otherwise it prints the usage and exits `2`.
- `sattlint <command>` dispatches the headless commands through
  `src/sattlint/cli/entry.py`.
- `python -m sattlint` delegates to the same entry point.

## Contract anchors

- An analyzer is `run(context) -> Report`. Selection is exact and an analyzer
  never requires another analyzer to have run.
- Report issues satisfy the typed `ReportIssue` protocol. Severity and human
  labels come from one per-kind table, with the analyzer's default severity as
  the fallback.
- The parser `SattLineProject` and `ProjectIndex` are the primary loaded model.
  `ProjectGraph` carries only SattLint analysis state (diagnostics, timings,
  cache provenance, graphics attachments, instrumentation), and `ProjectView`
  derives parser-owned views on demand.
- Parser-owned language validation stays in `sattline-parser`. SattLint owns
  project policy, indexing, analyzers, caches, run history, and presentation.

## Quality anchors

- Fast local gate: `python -m pre_commit run --all-files`, or `ruff check`,
  `pyright`, and focused `pytest`.
- Pyright runs strict package-wide, including the Textual shell. Textual and
  Rich are required dependencies, so the shell has no optional-import
  fallback.
- Full suite: `python -m pytest -q`.
- CI runs ruff, pyright, the full pytest suite, and wheel smokes.
