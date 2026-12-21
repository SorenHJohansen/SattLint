---
description: "Use when changing analyzer registry wiring, analyzer entry points, helper ownership, or analyzer architecture tests in SattLint."
name: "Analyzer Architecture"
applyTo: ["src/sattlint/analyzers/**", "tests/analyzers/**"]
---
# Analyzer Architecture

- Registry-facing analyzer keys are canonical kebab-case. Retired spellings are not aliases: a renamed key is a new key, and old runs remain readable without making the old key selectable.
- Analyzers contributed by installed plugins are discovered through the `sattlint.analyzers` entry point group and join the same registry, catalogue, execution loop, report cache, finding model, and shared artifact holder as built-in analyzers. Plugin registration requires a non-empty report cache `version`, valid `category` and `scope`, unique analyzer keys, and non-colliding finding kinds; plugin code is loaded only through the entry-point seam in `analyzers/plugin.py`.
- Plugin analyzers carry `PluginOwnership` metadata and share per-target data through `shared_artifact`, `shared_variable_analysis`, and `shared_published_variable_analyzer`. Plugin findings resolve severity and labels through the same finding-kind table as built-ins. Cache versions must move when parser or analyzer behavior changes.
- Public `analyze_*` functions under `src/sattlint/analyzers/` are reserved for registry-backed analyzers. Reporting or debugging helpers should use names such as `report_*` or `debug_*`, and any surviving non-registry `analyze_*` helper must be called out explicitly in the architecture tests.
- Do not mix `from sattlint.analyzers...` imports with sibling `from .` analyzer-package imports in the same analyzer module. Keep analyzer-package imports relative within the package.
- Before adding a new recursive module walk or root-origin comparison helper, search for the analyzer-owned shared seam first and extend that seam unless a focused test-backed exception requires a local implementation.
- Internal analyzer helper modules should be underscore-prefixed and imported with the least noisy pattern that still keeps Pyright passing for the touched slice.
- Do not use `cast(Any, ...)` as a bridge around analyzer typing or ownership problems. Fix the seam, narrow the type honestly, or move the helper to the owner that can expose a typed contract.
- Do not introduce `importlib.import_module()` inside analyzer internals to dodge local-import or cycle pressure. Reserve dynamic imports for explicit entry-point or optional-dependency seams outside analyzer core, and treat analyzer-internal cases as an architectural smell to refactor.
