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
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sattlint.parser_api import BasePicture

from ...config.string_capacities import StringCapacities
from ...core.string_inference import (
    AnalysisOriginScope,
    ExactStringInferenceEngine,
    StringModuleContext,
    is_in_analyzed_origin,
)
from ..framework import AnalysisContext, AnalysisSharedArtifacts, Issue, SharedArtifactKey, SimpleReport
from ._checks import (
    collect_copy_findings,
    collect_declarations,
    collect_literal_findings,
    collect_rightsizing_findings,
)
from ._literal_flow import LiteralFlowResult, analyze_literal_flow
from ._model import OverflowFact, SlotTypes, StringUsageFinding, dedupe_findings

if TYPE_CHECKING:
    from ...models.project_graph import ProjectGraph

__all__ = ["analyze_string_capacity", "analyze_string_style", "run_string_capacity", "run_string_style"]


@dataclass(frozen=True, slots=True)
class _StringAnalysisBundle:
    types: SlotTypes
    contexts: tuple[StringModuleContext, ...]
    execution_contexts: tuple[StringModuleContext, ...]
    flow: LiteralFlowResult


_STRING_ANALYSIS_BUNDLE_KEY: SharedArtifactKey[_StringAnalysisBundle] = SharedArtifactKey("string-usage-analysis")


def _types(
    engine: ExactStringInferenceEngine,
    capacities: StringCapacities,
) -> SlotTypes:
    return SlotTypes(capacities=capacities, record_graph=engine.record_graph)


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
        include_foreign_contexts=False,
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


def _analysis_bundle(
    base_picture: BasePicture,
    *,
    string_capacities: StringCapacities,
    graph: ProjectGraph | None,
    analyzed_target_is_library: bool,
    shared_artifacts: AnalysisSharedArtifacts | None,
) -> _StringAnalysisBundle:
    def build() -> _StringAnalysisBundle:
        engine = _engine(
            base_picture,
            capacities=string_capacities,
            graph=graph,
            analyzed_target_is_library=analyzed_target_is_library,
        )
        types = _types(engine, string_capacities)
        contexts = _scoped_contexts(
            base_picture,
            engine.module_contexts(),
            analyzed_target_is_library=analyzed_target_is_library,
        )
        execution_contexts = _scoped_contexts(
            base_picture,
            engine.execution_contexts(),
            analyzed_target_is_library=analyzed_target_is_library,
        )
        flow = analyze_literal_flow(contexts, types=types)
        return _StringAnalysisBundle(
            types=types,
            contexts=contexts,
            execution_contexts=execution_contexts,
            flow=flow,
        )

    if shared_artifacts is None:
        return build()
    return shared_artifacts.ensure_artifact(_STRING_ANALYSIS_BUNDLE_KEY, build)


def analyze_string_capacity(
    base_picture: BasePicture,
    *,
    string_capacities: StringCapacities,
    graph: ProjectGraph | None = None,
    analyzed_target_is_library: bool = False,
) -> SimpleReport:
    bundle = _analysis_bundle(
        base_picture,
        string_capacities=string_capacities,
        graph=graph,
        analyzed_target_is_library=analyzed_target_is_library,
        shared_artifacts=None,
    )
    return _capacity_report(base_picture, bundle)


def _capacity_report(base_picture: BasePicture, bundle: _StringAnalysisBundle) -> SimpleReport:
    findings = [
        *collect_literal_findings(bundle.contexts, types=bundle.types),
        *[_overflow_finding(fact) for fact in bundle.flow.facts],
    ]
    return _report(base_picture, findings)


def analyze_string_style(
    base_picture: BasePicture,
    *,
    string_capacities: StringCapacities,
    graph: ProjectGraph | None = None,
    analyzed_target_is_library: bool = False,
) -> SimpleReport:
    bundle = _analysis_bundle(
        base_picture,
        string_capacities=string_capacities,
        graph=graph,
        analyzed_target_is_library=analyzed_target_is_library,
        shared_artifacts=None,
    )
    return _style_report(base_picture, bundle)


def _style_report(base_picture: BasePicture, bundle: _StringAnalysisBundle) -> SimpleReport:
    declarations = collect_declarations(bundle.contexts, types=bundle.types)
    findings = [
        *collect_copy_findings(bundle.execution_contexts, types=bundle.types),
        *collect_rightsizing_findings(
            bundle.contexts,
            types=bundle.types,
            declarations=declarations,
            flow=bundle.flow,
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
    bundle = _analysis_bundle(
        context.base_picture,
        string_capacities=context.string_capacities,
        graph=context.graph,
        analyzed_target_is_library=context.target_is_library,
        shared_artifacts=context.shared_artifacts,
    )
    return _capacity_report(context.base_picture, bundle)


def run_string_style(context: AnalysisContext) -> SimpleReport:
    """Run the style analyzer from the registry's single context contract."""
    bundle = _analysis_bundle(
        context.base_picture,
        string_capacities=context.string_capacities,
        graph=context.graph,
        analyzed_target_is_library=context.target_is_library,
        shared_artifacts=context.shared_artifacts,
    )
    return _style_report(context.base_picture, bundle)
