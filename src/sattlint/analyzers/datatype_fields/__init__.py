"""Datatype-field analysis (opt-in split from the ``variables`` analyzer).

The three datatype-field issue kinds live in the ``variables`` analyzer but are
only collected when they are explicitly selected. This module exposes them as a
dedicated, opt-in ``datatype-fields`` analyzer: every run scans the reverse
consumers of the analyzed target, so it is more expensive than a plain
``variables`` run and must be chosen explicitly.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sattlint.parser_api import BasePicture

from ...reporting.variables_report import DATATYPE_FIELD_ANALYSIS_KINDS, VariablesReport
from ..framework import AnalysisContext, published_variable_analyzer
from ..shared.published_facts import field_usage_evidence
from ..variables import analyze_variables as _analyze_variables_impl

__all__ = ["analyze_datatype_fields", "run"]


def analyze_datatype_fields(
    base_picture: BasePicture,
    analysis_context: AnalysisContext | None = None,
    debug: bool = False,
    unavailable_libraries: set[str] | None = None,
    analyzed_target_is_library: bool = False,
    config: dict[str, Any] | None = None,
    status_update_fn: Callable[[str], None] | None = None,
) -> VariablesReport:
    """Analyze datatype fields: unused, read-only, and never-read fields.

    Delegates to :func:`analyze_variables` with the three datatype-field kinds
    explicitly selected. Reverse-consumer loading is driven by
    ``analyzed_target_is_library`` exactly like the ``variables`` analyzer.

    When a full variable analyzer is already published on the shared context,
    this run only needs field evidence: it skips access-graph, per-access
    location, and effect-flow bookkeeping and leaves the full analyzer in place
    for later checks.
    """
    shared_artifacts = analysis_context.shared_artifacts if analysis_context is not None else None
    published_slot = None if shared_artifacts is None else shared_artifacts.variable_analyzer
    evidence = field_usage_evidence(published_slot)
    if evidence is not None and evidence.bp is base_picture and evidence.can_reuse_datatype_field_evidence:
        return evidence.collect_datatype_field_report()
    published = published_variable_analyzer(published_slot)
    reuse_published_slot = published is not None and not bool(getattr(published, "field_usage_only", False))
    # Field findings need usage flags and field paths, not the access graph,
    # per-access locations, or effect-flow edges. Run the source traversal in
    # reduced mode on every path that has to walk code.
    return _analyze_variables_impl(
        base_picture,
        analysis_context=analysis_context,
        debug=debug,
        unavailable_libraries=unavailable_libraries,
        analyzed_target_is_library=analyzed_target_is_library,
        include_dependency_moduletype_usage=None,
        selected_issue_kinds=frozenset(DATATYPE_FIELD_ANALYSIS_KINDS),
        config=config,
        status_update_fn=status_update_fn,
        field_usage_only=True,
        publish_shared_artifacts=not reuse_published_slot,
    )


def run(context: AnalysisContext) -> VariablesReport:
    """Run the analyzer from the registry's single context contract."""
    return analyze_datatype_fields(
        context.base_picture,
        analysis_context=context,
        debug=context.debug,
        unavailable_libraries=context.unavailable_libraries,
        analyzed_target_is_library=context.target_is_library,
        config=context.config,
    )
