"""String capacity and string style analyzers.

The capacity analyzer reports values and procedure writes that exceed a
declared string capacity. The style analyzer suggests a narrower datatype when
every observed value fits, and names the string-specific copy procedure when a
generic copy is used between strings. Both are opt-in: a project selects the
analyzer key it wants.

A finding carries the source site it was read from: the write statement for a
value or procedure finding, and the declaration for a declaration finding. A
verdict about a whole module has no single site, so its finding keeps no
position instead of naming one of the statements the verdict was derived from.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from sattlint.parser_api import BasePicture

from ...config.string_capacities import StringCapacities
from ...core.string_inference import (
    AnalysisOriginScope,
    ExactStringInferenceEngine,
    StringModuleContext,
    is_in_analyzed_origin,
)
from ...resolution import build_record_graph
from ..framework import AnalysisContext, Issue, SimpleReport
from ._checks import (
    collect_copy_findings,
    collect_declarations,
    collect_literal_findings,
    collect_rightsizing_findings,
)
from ._literal_flow import analyze_literal_flow
from ._model import OverflowFact, SlotTypes, StringUsageFinding, dedupe_findings

if TYPE_CHECKING:
    from ...models.project_graph import ProjectGraph

__all__ = ["analyze_string_capacity", "analyze_string_style", "run_string_capacity", "run_string_style"]


def _types(
    base_picture: BasePicture,
    capacities: StringCapacities,
    *,
    graph: ProjectGraph | None = None,
) -> SlotTypes:
    return SlotTypes(capacities=capacities, record_graph=build_record_graph(base_picture, graph=graph))


def _engine(
    base_picture: BasePicture,
    *,
    capacities: StringCapacities,
    graph: ProjectGraph | None,
    analyzed_target_is_library: bool,
) -> ExactStringInferenceEngine:
    return ExactStringInferenceEngine(
        base_picture,
        capacities=capacities,
        graph=graph,
        origin_scope=AnalysisOriginScope(
            origin_file=getattr(base_picture, "origin_file", None),
            origin_lib=getattr(base_picture, "origin_lib", None),
            analyzed_target_is_library=analyzed_target_is_library,
        ),
    )


def _scoped_contexts(
    base_picture: BasePicture,
    contexts: Iterable[StringModuleContext],
    *,
    analyzed_target_is_library: bool,
) -> tuple[StringModuleContext, ...]:
    """The contexts that declare code in the analyzed unit.

    The merged project view carries every module type of every dependency
    library, and a target's own tree instantiates many of them. Reporting a
    dependency type's string code would attribute it to a unit the run does not
    analyze, so only contexts that belong to the analyzed origin are checked.
    """
    return tuple(
        context
        for context in contexts
        if is_in_analyzed_origin(
            context,
            base_picture,
            analyzed_target_is_library=analyzed_target_is_library,
        )
    )


def analyze_string_capacity(
    base_picture: BasePicture,
    *,
    string_capacities: StringCapacities,
    graph: ProjectGraph | None = None,
    analyzed_target_is_library: bool = False,
) -> SimpleReport:
    types = _types(base_picture, string_capacities, graph=graph)
    engine = _engine(
        base_picture,
        capacities=string_capacities,
        graph=graph,
        analyzed_target_is_library=analyzed_target_is_library,
    )
    contexts = _scoped_contexts(
        base_picture,
        engine.module_contexts(),
        analyzed_target_is_library=analyzed_target_is_library,
    )
    flow = analyze_literal_flow(contexts, types=types)
    findings = [
        *collect_literal_findings(contexts, types=types),
        *[_overflow_finding(fact) for fact in flow.facts],
    ]
    return _report(base_picture, findings)


def analyze_string_style(
    base_picture: BasePicture,
    *,
    string_capacities: StringCapacities,
    graph: ProjectGraph | None = None,
    analyzed_target_is_library: bool = False,
) -> SimpleReport:
    types = _types(base_picture, string_capacities, graph=graph)
    engine = _engine(
        base_picture,
        capacities=string_capacities,
        graph=graph,
        analyzed_target_is_library=analyzed_target_is_library,
    )
    contexts = _scoped_contexts(
        base_picture,
        engine.module_contexts(),
        analyzed_target_is_library=analyzed_target_is_library,
    )
    declarations = collect_declarations(contexts, types=types)
    flow = analyze_literal_flow(contexts, types=types)
    findings = [
        *collect_copy_findings(
            _scoped_contexts(
                base_picture,
                engine.execution_contexts(),
                analyzed_target_is_library=analyzed_target_is_library,
            ),
            types=types,
        ),
        *collect_rightsizing_findings(
            contexts,
            types=types,
            declarations=declarations,
            flow=flow,
        ),
    ]
    return _report(base_picture, findings)


def _overflow_finding(fact: OverflowFact) -> StringUsageFinding:
    source_text = f" from '{fact.source}'" if fact.source else ""
    if fact.operation == "Assignment":
        kind = "string_capacity.assignment_overflow"
        explanation = "The source string is longer than the target can hold, so the stored value loses characters."
        suggestion = "Shorten the source, or use a larger string datatype for the target."
    else:
        kind = "string_capacity.procedure_overflow"
        explanation = (
            "The procedure writes more characters than the target can hold, so the stored result is truncated."
        )
        suggestion = "Shorten an input, move the cursor, or use a larger string datatype for the target."
    return StringUsageFinding(
        kind=kind,
        message=(
            f"{fact.operation} can write {fact.length} characters into '{fact.target}'{source_text}, "
            f"but its capacity is {fact.capacity}."
        ),
        module_path=fact.module_path,
        site=fact.site,
        details=(
            ("operation", fact.operation),
            ("target", fact.target),
            ("source", fact.source),
            ("capacity", fact.capacity),
            ("length", fact.length),
            ("site", fact.site),
        ),
        explanation=explanation,
        suggestion=suggestion,
        span=fact.span,
    )


def _report(
    base_picture: BasePicture,
    findings: list[StringUsageFinding],
) -> SimpleReport:
    issues = [
        Issue(
            kind=finding.kind,
            message=finding.message,
            module_path=list(finding.module_path),
            data=dict(finding.details),
            explanation=finding.explanation,
            suggestion=finding.suggestion,
            span=finding.span,
        )
        for finding in dedupe_findings(findings)
    ]
    return SimpleReport(name=base_picture.header.name, issues=issues)


def run_string_capacity(context: AnalysisContext) -> SimpleReport:
    """Run the capacity analyzer from the registry's single context contract."""
    return analyze_string_capacity(
        context.base_picture,
        string_capacities=context.string_capacities,
        graph=context.graph,
        analyzed_target_is_library=context.target_is_library,
    )


def run_string_style(context: AnalysisContext) -> SimpleReport:
    """Run the style analyzer from the registry's single context contract."""
    return analyze_string_style(
        context.base_picture,
        string_capacities=context.string_capacities,
        graph=context.graph,
        analyzed_target_is_library=context.target_is_library,
    )
