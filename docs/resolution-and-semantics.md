# Resolution and Semantics

SattLint analyzers agree on one semantic view of a loaded project. The parser
owns that view: `sattline-parser` builds the project index, lexical scopes,
record layouts, aliases, references, calls, and module trees. SattLint adapts
those public results to analyzer traversal and keeps the analysis-local pieces
it needs.

## Parser semantic view

`sattline-parser` exposes the semantic view through its loaded project
(`SattLineProject`) and `ProjectIndex`. It contains:

- the loaded programs and libraries with their source ownership;
- canonical symbol definitions and references;
- module types, datatypes, and resolved records;
- lexical scopes and variable storage with aliases and parameter mappings;
- resolved calls and accesses;
- module trees and instance expansion;
- semantic fingerprints used by Change Review.

The parser owns these facts and their lookup rules. SattLint does not keep a
second symbol table, type graph, or semantic snapshot. A loaded `ProjectGraph`
carries the parser project as its primary model for analysis, `sattlint
inspect`, and Change Review; `ProjectView` derives analyzer-facing maps and the
base-picture view from that project on demand.

### Definitions and references

The parser records resolved definitions with:

- the canonical path;
- the symbol kind and datatype;
- the declaration module path and display path;
- an optional field path;
- the source file and library;
- the declaration span;
- the initializer and modifiers.

Resolved references record the target definition key and source location.
Lookups use the parser's language identifier fold, so every spelling the
language treats as one name agrees.

### Queries

The parser index supports the read-only queries SattLint uses:

- listing definitions by name or path suffix;
- finding definitions and references at a source location;
- finding calls and their argument facts;
- walking module trees and parameter mappings;
- resolving record fields, variable storage, and module types.

## Canonical paths

`resolution/paths.py` owns SattLint's path helpers and canonical path wrapper.
The canonical path is the stable name of a symbol: module path segments plus
the variable or field path, normalized with the parser's language identity
rule.

Two rules follow from this:

- a lookup by any spelling the language treats as equal resolves to the same
  definition;
- comparisons use the parser's identifier key, not Unicode case folding or raw
  string equality.

## Record layouts

The parser's `RecordGraph` resolves record datatypes and their leaf fields. It
indexes records by library and name so two libraries can declare the same
record name with different layouts.

Resolution prefers the exact library record, then the analyzed root library,
then the sole remaining definition. If a name is declared by several libraries
and no library disambiguates it, the parser reports an undecidable name and
SattLint treats the type as a leaf instead of guessing a layout. Record
expansion also detects cycles and unknown record names.

Built-in record specifications form a separate, library-agnostic tier that only
answers when no loaded library declares the name.

## Analyzer scope adaptation

`resolution/adapter.py` provides the analyzer-facing view over parser scopes.
`ScopeContext` translates the parser's lexical scopes into the shape analyzer
traversal expects:

- direct variable declarations;
- parameter mappings from a parameter name to its source variable and field
  prefix;
- the logical module path and display path;
- module-parameter keys;
- the current library and source file;
- the parent context;
- a small resolution cache for repeated references.

`resolve_variable` reconstructs the full field path through a parameter
mapping. For example, a reference `signal.value` mapped to `Dv.I.WT001`
resolves to the source variable with the path `I.WT001.value`.

The parser decides lexical visibility, `GLOBAL` climbing, and mapping
resolution. SattLint adds the declaration-path and display-path translation
needed by existing analyzer records and source reports.

A separate nearest-declaration lookup walks scopes without following aliases.
That distinction matters when an analyzer needs the declaration a reference
actually names rather than the variable an alias eventually points to.

`resolve_global_name` searches declarations only, ignoring parameter mappings,
which is how an explicit global lookup behaves.

## Access graph

`resolution/access_graph.py` records canonical read and write events emitted by
analyzer traversal. It lets analyzers reason about:

- which module read or wrote a symbol;
- whether an access is a read, a write, or both;
- the order of accesses within a scope.

The access graph is built from the loaded project's semantic model. An analyzer
that needs it builds one for its target; it is not a required artifact another
analyzer must have produced.

## Call signatures

The parser resolves call sites and their argument facts. SattLint's
`core/call_signatures.py` provides analyzer helpers for builtin and procedure
call signatures and parameter information.

Call signatures let analyzers inspect connection semantics without re-walking
the AST.

## Origin matching

Every root program has an origin: the source file and library it was loaded
from. Origin matching answers whether a reference belongs to the analyzed root
or to a dependency.

This is how root-only analysis stays honest:

- a root-only check does not report a dependency's internal variable as if the
  analyzed program owned it;
- dependency modules are still available where a check needs workspace context,
  such as module-type usage and datatype-field usage.

Origin comparisons use the parser's language identity rule and remain
library-aware.

## Module-type resolution

Module-type selection uses the parser's ordered resolution over local and
visible definitions. Definitions are ranked by the parser's visibility order,
and duplicate folded names follow that order deterministically. SattLint does
not maintain a separate module-type index or reject a definition as ambiguous
when the parser selects one.

The analyzer adapter resolves module types through the loaded parser project
and records whether the selected definition belongs to the analyzed origin.

## Module contracts

An analyzer that needs configured parameter values, including library contract
identity checks and alarm integrity, reads the parser's concrete instance
scopes and parameter bindings through one shared adapter. Only the selected
mapping or formal default is extracted for one synthetic definition or instance
path. A synthetic `TypeDef:` path is mapped to its concrete instance before the
lookup. A path with no instance scope is treated as unconfigured instead of
being re-resolved from AST parameter mappings. Reading the concrete scopes uses
parser-owned targeted expansions cached on the parser project index: analyzers
collect the concrete instance paths they query and share one scoped view per
run instead of expanding the whole unit's storage. Because each targeted scope
has its own expansion budget, deep contracts can resolve on units where the
whole-unit expansion exceeded its budget and skipped those paths.

## Datatype leaf indexing

The variable analyzer builds a compact prefix index over datatype leaf fields.
It normalizes a field path and answers membership questions without expanding a
record per query.

Leaf expansion uses the parser's explicit policy:

- some types are intentionally opaque and stop as leaves without reporting;
- cycles, unknown records, and ambiguous records terminate at the current prefix;
- the result is always a set of leaf paths, even when the caller records a
  problem.

## Shared analysis artifacts

Per-target analyzers may receive an `AnalysisSharedArtifacts` holder for their
target. It memoizes work derived from the parsed project, such as the
variable-analysis foundation (resolved records, indices, root environment,
and any-variable index), local-variable environments, the module-code index
that the state-flow passes walk, and named artifacts declared with
`SharedArtifactKey`, with performance counters for diagnostics. Built-in and
plugin analyzers share the same holder and the same helpers, so derived work is
built once per target and reused across analyzers.

The holder is opportunistic:

- an analyzer that needs the foundation ensures it is built, and the first
  caller pays for it;
- an analyzer that runs alone builds what it needs;
- no analyzer reads another analyzer's report and none requires another to have
  run first;
- shared state is never mutated after construction;
- it is scoped to one target, one run, and one parse, and is never persisted.

## Related pages

- [Project loading](project-loading.md)
- [Analysis pipeline](analysis-pipeline.md)
- [Analyzers](analyzers.md)
- [Architecture](architecture.md)
