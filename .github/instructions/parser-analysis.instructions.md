---
description: "Use when changing strict validation, grammar-boundary usage, AST helpers, parser fixtures, or parser tests in SattLint. Covers parser invariants and first validation routing. Parser-core code itself lives in the external sattline-parser package."
name: "Parser Analysis Instructions"
applyTo: ["src/sattlint/parser_api.py", "src/sattlint/project/parser_adapter.py", "tests/core/test_parser_import_boundary.py", "tests/core/test_parser_surface_contract.py", "tests/analyzers/test_ast_traversal_guard.py", "tests/fixtures/parser_surface/**", "tests/fixtures/corpus/**"]
---
# Parser Analysis

- The SattLine parser core (grammar, transformer, AST models) ships as the external `sattline-parser` package; change parser-core behavior in that repo, then bump the version pin in `pyproject.toml`.
- All parser imports in `src/` go through `src/sattlint/parser_api.py`, which re-exports the supported `sattline_parser` doors. No other source module imports the parser package directly, and `tests/core/test_parser_import_boundary.py` enforces the rule with no allowlist.
- Analyzer code reads the parser model through typed fields and the parser `walk` API. Reflective `children` lookup, `__dict__` enumeration, `.data` tree sniffing, and legacy tuple-tag constants are rejected by `tests/analyzers/test_ast_traversal_guard.py`.
- Preserve strict single-file validation versus workspace-mode behavior.
- `SattLineProject.load` is all or nothing: it returns a complete closure or raises a `ProjectLoadError` subclass. Catch it at every load seam (target iteration, AST refresh, ICF program load), report the named artifact, and continue.
- Reverse-library consumers load with the target in one shared parser batch pass through `load_parser_project_batch`, so overlapping closure units are parsed and assembled once while each consumer keeps its own failure result. A target failure remains all or nothing, and a failed consumer is recorded without discarding the target or other consumers.
- Headless multi-target runs without streaming progress load all non-skipped targets and their reverse consumers in one parser pass through `load_parser_project_results`, then build each target's outcome through `parser_project_from_result` or `parser_project_batch_from_results`. Keep `iter_loaded_projects` for interactive and streaming progress paths. Only setup and input-preflight failures may fall back to the per-target path; a parser batch or adapter error must stay visible instead of being silently retried.
- Parser AST collections are tuples. A walker that tests `isinstance(value, list)` silently skips them; accept list and tuple.
- Bump every cache version when the parser model changes shape. A renamed enum, a replaced field, or a changed collection type changes the pickled AST, and a stale entry must be rejected rather than decoded.
- Module layout blocks are singular (`moduledef`, `modulecode`), and a module type definition has no parameter mappings. A mapping belongs to the submodule or module-type instance that invokes it.
- Unit and dependency names are SattLine identifiers with no fixed length bound: the discovery rule accepts any legal bare file-name component and refuses separators, drive or stream colons, control characters, and the Windows-invalid filename characters. Fixture file names must satisfy that rule or the loader refuses to resolve them; a longer name such as a 21-character unit still resolves.
- Do not add silent fallback behavior around parser validation; SattLint keeps its raise-on-first-error policy in `sattlint.validation.policy`.
- Minimal fixtures still need three header `STRING` lines before `BasePicture`.
- Compare unit and module-type names with `utils.casefolding.unit_key`/`unit_equal`, which use the parser's CP1252 language identity (`Straße` stays distinct from `STRASSE`). Use `.casefold()` only for plain text that is not a name the parser owns.
- `:OLD` and `:NEW` stay valid only on `STATE` variables.
- Choose the first focused validation route from [validation map](../../AGENTS_REFERENCE.md#validation-map); parser work normally stays on the external `sattline check` plus targeted pytest before broader runs.
- If behavior changes, update focused parser or validation tests before wider runs.
