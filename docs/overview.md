# Overview

SattLint is a Python toolkit for SattLine projects. It loads a SattLine project
through the external `sattline-parser` package, indexes the result into a
semantic project graph, and runs selected analyzers over that graph. It ships
two user surfaces:

- an interactive Textual terminal UI, started by running `sattlint` with no
  arguments;
- a non-interactive command line for scripts, CI jobs, and agents, started by
  running `sattlint <command>`.

The repository also contains a Change Review capability that compares an
official project version with a draft version and produces a compact HTML
review. Change Review is independent of static analysis: it shares the
semantic loading layer but runs no analyzers.

## What SattLint does

- Parses and validates SattLine source through the parser package.
- Checks a project's schema, roots, and target identity before analysis.
- Resolves programs, libraries, dependency closures, graphics companions, and
  ICF configuration files.
- Runs explicit, independently selected analyzers over a loaded target.
- Normalizes analyzer output into one finding model with stable identities.
- Stores completed runs so results can be queried without analyzing again.
- Produces Change Review artifacts for an official and a draft project version.

## What SattLint does not do

- It does not own the SattLine grammar, AST models, or parser-owned language
  validation. Those belong to the external `sattline-parser` package.
- Its `project check` command validates the project file, configured roots, and
  target identity. It is not a replacement for parser-owned source syntax
  validation, and it does not parse source files.
- It does not edit SattLine source files.
- It does not contact a network service during analysis.

## Supported environment

- Windows or Linux.
- Python 3.13 or newer.
- A local SattLine codebase and a `.slproj` project file that describes it.

## Product surfaces

| Surface | Entry point | Purpose |
| --- | --- | --- |
| Interactive shell | `sattlint` | Configure a project, run analyzers, browse results, generate a Change Review. |
| Headless CLI | `sattlint project`, `analyzers list`, `analyze`, `findings`, `show`, `review`, `runs`, `baseline`, `--version` | Automation with JSON, NDJSON, SARIF, or text output. |
| Change Review | Interactive Change Review view or `sattlint review` | Semantic diff plus surrounding behavior context for official versus draft code. |
| Analyzer registry | `sattlint analyzers list` | The single catalog of selectable analyzers. |

## Design decisions that shape the code

**The parser owns the language.** File discovery, official/draft resolution,
dependency recursion, parsing, syntax validation, and graphics scanning live in
`sattline-parser`. SattLint owns workspace policy, the analysis index, the
analyzers, and presentation.

**Portability is not a goal.** SattLint is a local tool. A `.slproj` file, its
caches, run history, and review artifacts are tied to the machine and
environment where they were created. Do not rely on moving them to another
machine and expecting the same result. The interactive shell manages
configurations in one local folder and does not browse for project files
elsewhere. Paths in a `.slproj` are stored as absolute paths. A relative value
in an older file is resolved from the file's directory on load and written as
an absolute path on the next save.

**Analyzer selection is explicit.** There is no hidden default analyzer set. A
run names its analyzers with `--analyzer` or with the project's `analyzers`
list. This keeps a checked-in project reproducible.

**Analyzers are isolated.** Each analyzer receives one `AnalysisContext` and
returns one report. Selection is exact: nothing is added, dropped, reordered,
or merged into another analyzer. A run may reuse parsed or memoized project
data, but no analyzer reads another analyzer's report and none requires another
to have run.

**Findings are one model.** Every report is normalized into a typed finding
with a kind, message, module path, optional rule identifier, explanation,
suggestion, and structured data. The CLI, the UI, and run history consume the
same shape.

**Caches are an optimization, never a requirement.** An unavailable cache
directory degrades to an uncached run. Cache entries are signed, versioned, and
validated against a file manifest before reuse.

**The same code serves the UI and the CLI.** Both surfaces drive the
application layer, so the Analyze view and `sattlint analyze` share selection,
loading, execution, persistence, and result construction.

## The high-level flow

```mermaid
flowchart LR
    Project[".slproj project"] --> Config["Effective configuration"]
    Config --> Loader["Parser-backed project loading"]
    Loader --> Graph["SattLineProject + ProjectIndex + analysis state"]
    Graph --> Analyzers["Selected analyzers"]
    Analyzers --> Findings["Normalized findings"]
    Findings --> Run["Stored run record"]
    Findings --> Output["CLI output / UI results"]
    Graph --> Review["Change Review (separate path)"]
```

## Where to go next

- New user: [Getting started](getting-started.md).
- Project author: [Project files](project-files.md) and
  [Configuration](configuration.md).
- Automation author: [CLI reference](cli.md).
- Analyzer author or maintainer: [Analyzers](analyzers.md),
  [Analysis pipeline](analysis-pipeline.md), and
  [Development](development.md).
- Code reader: [Architecture](architecture.md).
