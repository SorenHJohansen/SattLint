---
description: "Use when changing src/ or tests/ in SattLint. Critical SattLine language invariants, validation rules, variable-analysis gotchas, CLI testing rules, and workspace-loading boundaries that must not be broken."
name: "SattLine Invariants"
applyTo: ["src/**", "tests/**"]
---
# Critical SattLine And SattLint Invariants

## Language And Parser

- The grammar start rule requires three header `STRING` lines before `BasePicture`; parser tests and minimal fixtures must include them.
- SattLine identifiers are case-insensitive under the language's CP1252 name table, not Unicode case folding. Compare unit and module-type names with `utils.casefolding.unit_key`/`unit_equal`; `Library` matches `library`, but `Straße` does not match `STRASSE`.
- Extended Latin letters are valid in identifiers.
- Keyword-prefixed identifiers such as `NOTOG217Active` or `IFState` are valid because keywords tokenize only as standalone words.
- `SEQFORK` accepts multiple comma-separated targets.
- `.s` and `.l` are draft-mode files; `.x` and `.z` are official or frozen files.
- A module type is always instantiated in the program or library that declares it, but it may have no invocation anywhere else. A target-owned type therefore always resolves to an instance in the analyzed picture; a remaining `TypeDef:` path is dependency code outside the analyzed scope and is dropped.

## Validation Rules To Preserve

- Post-transform validation rejects consecutive `SEQSTEP` nodes with no intervening transition, missing initial steps, duplicate sequence labels, and unknown `SEQFORK` targets.
- `:OLD` and `:NEW` access is only valid on `STATE` variables.
- Scope uniqueness checks reject duplicate local variable names, datatype names, moduletype names, and sibling submodule instance names within the same declaration scope.
- Declaration validation rejects builtin-like datatype typos and incompatible declaration init literals.
- String literals are rejected in module-code function or procedure call arguments; they are allowed in parameter mappings.
- Builtin call validation checks arity, variable-reference requirements for `in var`, `out`, and `inout`, const-write restrictions, and datatype compatibility. `SetStringPos` and `GetStringPos` on `CONST` string variables remain allowed.
- Single-file `sattline check` (external parser CLI) rejects freestanding comments directly inside `ModuleCode` before the first `EQUATIONBLOCK` or `SEQUENCE` or `OPENSEQUENCE`.
- Single-file `sattline check` remains stricter than workspace loading by design.

## Syntactic vs. Semantic Validity (CRITICAL FOR SCAFFOLDING)

**A passing `sattline check` does NOT mean the scaffold is complete or correct.**

A file can be syntactically valid but semantically broken:

- `TYPEDEFINITIONS Module1 = MODULEDEFINITION DateCode_ 1 ModuleDef ... ENDDEF` with zero SUBMODULES is syntactically correct but a bare shell
- `SUBMODULES Equipment Invocation (...) : UnknownType` is syntactically correct but references a non-existent type
- A support library with no TYPEDEFINITIONS is syntactically correct but provides no reusable module types

**For unit scaffolding, always perform semantic validation AFTER `sattline check`:**

1. Main library unit moduletype must declare MODULEPARAMETERS (beyond just Tag)
2. Main library unit moduletype must declare LOCALVARIABLES for process state
3. Main library unit moduletype must declare SUBMODULES invoking support-library types
4. Support library must contain at least one equipment/operation MODULEDEFINITION
5. Every type referenced in SUBMODULE invocations must be defined in the support library
6. Do NOT treat "`sattline check` OK" as "scaffold complete"—always verify module substance

## Variable-Analysis Gotchas

- Field-level usage matters. Record access can flow through parameter mappings and nested aliases, not just direct reads or writes.
- Record layouts are library-scoped. A record resolves in the library of the scopes that reference it, and a field's own datatype resolves in the library that declares the record holding it, so nested records keep their library. Two libraries may declare the same record name with different fields; no consumer may pick one layout by name alone.
- Record ambiguity is not fatal. When more than one library declares a name and the reference's library cannot decide, treat the type as a leaf, warn once per type where a warning channel exists, and leave the layout unresolved elsewhere. Direct `TypeGraph.record`/`field` lookup still raises for callers that handle the case themselves; production consumers go through `resolution.type_graph.resolve_record` or a leaf-expansion policy with an `on_issue` callback.
- Respect parameter mappings when tracing usage and datatype compatibility.
- Whole-record access suppresses partial-field unused findings for that datatype.
- Partial record-leaf reporting uses `UNUSED_DATATYPE_FIELD`, aggregated by datatype across the analyzed target rather than as per-variable noise.
- For analyzed targets outside `program_dir`, root `ModuleTypeDef` moduleparameters are treated as externally open for datatype-field reporting, and dependency `ModuleTypeInstance` mappings can count as external read or write usage.
- Graphics and interact `InVar_` tails can represent real reads. Preserve parser-core tail storage and analyzer coverage for invocation coordinates, `ModuleDef` clipping bounds, and supported graphics or interact properties. Ignore literal numeric or boolean tails rather than treating them as variables.

## CLI And Testing

- The installed `sattlint` console script targets `sattlint.cli.startup:cli`. With arguments it dispatches the headless commands (`project show`, `analyzers list`, `analyze`, `findings`, `show`); with no arguments it opens the Textual interactive shell when stdin and stdout are terminals, and otherwise prints the usage and exits 2.
- SattLint validates the `.slproj` schema, configured roots, and target identity with `sattlint project check`; strict SattLine syntax checking belongs to the parser and the external checker.
- If you change CLI routing or the interactive shell, keep `tests/app/test_cli*.py` and `tests/app/test_app_textual*.py` in sync.
- Do not rely on the IDE test runner as the first validation path here; use repo-venv pytest commands directly, and treat IDE zero-test collection as expected noise rather than a project signal.
- Prefer targeted test modules first, for example `tests/app/test_cli.py` for CLI work, `tests/analyzers/test_cyclomatic_complexity.py` for analyzer work, and the matching source-owner test module for the touched seam.
- Use the real fixtures under `tests/fixtures/sample_sattline_files/` when uncertain about syntax or semantics.

## Workspace And Project Loading

- Workspace or project loading may use dependency context, local snapshots, cached bundles, and proximity-based `.l` or `.z` resolution. CLI and config-driven resolution remain unchanged.
- All dependencies are resolved and parsed when present, including proprietary vendor libraries such as `ControlLib`. A dependency whose source is absent is always reported as a missing-code error; no library is special-cased as "expected unavailable".
- Workspace validation intentionally differs from single-file strict validation for some dependency cases. Do not collapse those two modes together.
- Single-file strict validation still rejects unknown locally resolvable parameter targets and duplicate sibling submodule names; workspace or project loading may continue past those issues in dependency libraries outside `program_dir`.
