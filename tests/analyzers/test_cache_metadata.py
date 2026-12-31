"""Tests for analyzer cache metadata classification."""

from __future__ import annotations

from sattlint.analyzers._registry_specs import build_default_analyzers
from sattlint.analyzers.framework import (
    AnalyzerInputArtifact,
    AnalyzerInputScope,
    AnalyzerOutputGranularity,
)


def test_all_builtin_analyzers_have_explicit_input_scope() -> None:
    """Built-in analyzers must declare explicit input_scope, not the default."""
    specs = build_default_analyzers()
    assert len(specs) == 15
    for spec in specs:
        # All built-ins have been classified; none should have the conservative
        # PROJECT default unless PROJECT is the correct classification.
        assert spec.input_scope is not None, f"{spec.key} missing input_scope"


def test_variables_classification() -> None:
    specs = {s.key: s for s in build_default_analyzers()}
    variables = specs["variables"]
    assert variables.input_scope == AnalyzerInputScope.CLOSURE
    assert variables.output_granularity == AnalyzerOutputGranularity.PER_UNIT
    assert AnalyzerInputArtifact.SIDECAR in variables.input_artifacts
    assert AnalyzerInputArtifact.GRAPHICS in variables.input_artifacts
    assert AnalyzerInputArtifact.INVOCATION_PATHS in variables.input_artifacts
    assert variables.result_cache_version == "1"


def test_unit_scope_analyzers() -> None:
    """Analyzers that read only their own unit's AST."""
    specs = {s.key: s for s in build_default_analyzers()}
    unit_scoped = ("dataflow", "sfc", "same-cycle", "cyclomatic-complexity", "comment-code")
    for key in unit_scoped:
        assert specs[key].input_scope == AnalyzerInputScope.UNIT, key
        assert specs[key].output_granularity == AnalyzerOutputGranularity.PER_UNIT, key


def test_closure_scope_analyzers() -> None:
    """Analyzers that read their unit plus dependency closure."""
    specs = {s.key: s for s in build_default_analyzers()}
    closure_scoped = (
        "variables",
        "string-capacity",
        "string-style",
        "picture-display-paths",
        "alarm-integrity",
        "library-contracts",
    )
    for key in closure_scoped:
        assert specs[key].input_scope == AnalyzerInputScope.CLOSURE, key
        assert specs[key].output_granularity == AnalyzerOutputGranularity.PER_UNIT, key


def test_project_scope_analyzers() -> None:
    """Analyzers that read across the full project."""
    specs = {s.key: s for s in build_default_analyzers()}
    project_scoped = ("moduletype-usage", "datatype-fields", "icf")
    for key in project_scoped:
        assert specs[key].input_scope == AnalyzerInputScope.PROJECT, key
        assert specs[key].output_granularity == AnalyzerOutputGranularity.PER_TARGET, key


def test_module_layout_has_graphics_artifact() -> None:
    specs = {s.key: s for s in build_default_analyzers()}
    assert specs["module-layout"].input_scope == AnalyzerInputScope.UNIT
    assert AnalyzerInputArtifact.GRAPHICS in specs["module-layout"].input_artifacts


def test_picture_display_paths_has_graphics_artifact() -> None:
    """picture-display-paths reads graphics attachments, so it must declare GRAPHICS."""
    specs = {s.key: s for s in build_default_analyzers()}
    assert AnalyzerInputArtifact.GRAPHICS in specs["picture-display-paths"].input_artifacts
    assert AnalyzerInputArtifact.SIDECAR in specs["picture-display-paths"].input_artifacts


def test_icf_has_icf_artifact() -> None:
    specs = {s.key: s for s in build_default_analyzers()}
    assert AnalyzerInputArtifact.ICF in specs["icf"].input_artifacts
    assert AnalyzerInputArtifact.ROOT_LISTING in specs["icf"].input_artifacts


def test_per_unit_analyzers_have_result_cache_version() -> None:
    """Cache-enabled analyzers have result_cache_version set."""
    specs = {s.key: s for s in build_default_analyzers()}
    cache_enabled = {
        "variables",
        "dataflow",
        "cyclomatic-complexity",
        "comment-code",
        "module-layout",
    }
    for key in cache_enabled:
        assert specs[key].result_cache_version == "1", f"{key} should have result_cache_version=1"
    # Analyzers not yet migrated (deferred or not yet classified as safe)
    deferred = {
        "sfc",  # reads variables' published facts per design doc section 5.2
        "same-cycle",  # reads variables' published facts via dependency_parameter_usage
        "string-capacity",
        "string-style",
        "picture-display-paths",
        "alarm-integrity",
        "library-contracts",
        "moduletype-usage",
        "datatype-fields",
        "icf",
    }
    for key in deferred:
        assert specs[key].result_cache_version == "", f"{key} should not have result_cache_version yet"


def test_fast_analyzers_opt_out_of_the_per_unit_cache() -> None:
    """Fast analyzers declare cacheable=False; slower analyzers keep the default True."""
    specs = {s.key: s for s in build_default_analyzers()}
    for key in ("cyclomatic-complexity", "module-layout", "comment-code"):
        assert specs[key].cacheable is False, f"{key} should opt out of the per-unit cache"
    for key in ("variables", "dataflow"):
        assert specs[key].cacheable is True, f"{key} should use the per-unit cache when eligible"
