"""Shared analysis framework primitives."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from time import perf_counter
from typing import Any, Literal, Protocol, cast

from sattlint.parser_api import BasePicture

from ...config.string_capacities import (
    STANDARD_STRING_CAPACITIES,
    StringCapacities,
    resolve_string_capacities,
)
from ...config.types import ConfigDict
from ...core.timings import PhaseTiming
from ...findings.issue import Findings, Issue, ReportIssue, empty_issues, format_report_header
from ...findings.kinds import FINDING_KINDS, FindingKindMetadata
from ...models.project_graph import ProjectGraph
from ...models.severity import Severity
from ._shared_analysis import (
    AnalysisSharedArtifacts,
    FieldUsageOnlyAnalyzer,
    ModuleCodeEntry,
    PublishedVariableAnalyzer,
    SharedArtifactKey,
    VariableAnalysisArtifacts,
    iter_modulecodes_shared,
    published_variable_analyzer,
)

type AnalyzerCategory = Literal["correctness", "heuristic", "style"]
type AnalyzerScope = Literal["per-target", "per-run"]


class AnalyzerInputScope(StrEnum):
    """How much of the project an analyzer reads to produce its findings."""

    UNIT = "unit"  # reads only the target unit's own AST + shared artifacts
    CLOSURE = "closure"  # reads the target unit plus its dependency closure
    TARGET_GRAPH = "target-graph"  # reads the full target invocation graph
    PROJECT = "project"  # reads across targets (current per-run scope)


class AnalyzerOutputGranularity(StrEnum):
    """How findings map back to units."""

    PER_UNIT = "per-unit"  # findings attributable to one unit
    PER_TARGET = "per-target"  # findings aggregated across the target


class AnalyzerInputArtifact(StrEnum):
    """External artifacts an analyzer reads beyond the unit's own AST."""

    SIDECAR = "sidecar"  # .l/.z dependency files
    GRAPHICS = "graphics"  # .g/.y companion files
    DISTRIBUTION = "distribution"  # distribution companion files
    ICF = "icf"  # .icf connection files
    ROOT_LISTING = "root-listing"  # directory contents of configured roots
    INVOCATION_PATHS = "invocation-paths"  # module type invocation paths/parameter mappings


__all__ = [
    "FINDING_KINDS",
    "AnalysisContext",
    "AnalysisResult",
    "AnalysisSharedArtifacts",
    "Analyzer",
    "AnalyzerCategory",
    "AnalyzerInputArtifact",
    "AnalyzerInputScope",
    "AnalyzerLifecycleMixin",
    "AnalyzerOutputGranularity",
    "AnalyzerScope",
    "AnalyzerSpec",
    "BasePictureAnalyzer",
    "FieldUsageOnlyAnalyzer",
    "FindingKindMetadata",
    "Findings",
    "Issue",
    "ModuleCodeEntry",
    "PluginOwnership",
    "ProgramAstBatchLoader",
    "ProgramAstLoader",
    "PublishedVariableAnalyzer",
    "Report",
    "ReportIssue",
    "SharedArtifactKey",
    "SimpleReport",
    "TraceRecorder",
    "VariableAnalysisArtifacts",
    "build_analysis_context",
    "empty_issues",
    "format_report_header",
    "iter_modulecodes_shared",
    "published_variable_analyzer",
]


class TraceRecorder(Protocol):
    """The recording surface the analyzer lifecycle forwards events to.

    ``variables`` publishes a structurally identical protocol; keeping this one
    local lets the framework stay independent of the analyzers that use it.
    """

    def event(self, phase: str, action: str, **data: object) -> None: ...


class BasePictureAnalyzer:
    """Default owner for class-backed analyzers.

    New analyzers should expose a thin module-level ``analyze_*`` wrapper for
    registry wiring and keep the implementation on a class. When a class grows
    beyond one file, split behavior into underscore-prefixed helper or mixin
    modules and compose them with inheritance instead of module-level re-export
    chains.
    """

    def __init__(self, base_picture: BasePicture) -> None:
        self.bp = base_picture

    @property
    def root_path(self) -> list[str]:
        return [self.bp.header.name]


class AnalyzerLifecycleMixin:
    def _initialize_lifecycle(
        self,
        *,
        trace_namespace: str,
        trace_recorder: TraceRecorder | None = None,
        status_update_fn: Callable[[str], None] | None = None,
        status_prefix: str | None = None,
    ) -> None:
        self._trace_namespace = trace_namespace
        self._trace_recorder = trace_recorder
        self._status_update_fn = status_update_fn
        self._status_prefix = status_prefix or f"Analyzing {trace_namespace}"
        self._last_status_message = None
        self._phase_timings: list[PhaseTiming] = []

    def trace(self, action: str, **data: object) -> None:
        self._trace(action, **data)

    def _trace(self, action: str, **data: object) -> None:
        trace_recorder = getattr(self, "_trace_recorder", None)
        if trace_recorder is None:
            return
        trace_recorder.event(getattr(self, "_trace_namespace", "analyzer"), action, **data)

    @property
    def phase_timings(self) -> list[PhaseTiming]:
        return list(cast(list[PhaseTiming], getattr(self, "_phase_timings", [])))

    def _record_phase_timing(self, phase: str, started_at: float, ended_at: float | None = None) -> None:
        completed_at = perf_counter() if ended_at is None else ended_at
        duration_ms = round((completed_at - started_at) * 1000, 3)
        self._phase_timings.append(PhaseTiming(phase=phase, duration_ms=duration_ms))
        self._trace("phase-complete", phase_name=phase, duration_ms=duration_ms)

    def _update_status(self, detail: str) -> None:
        status_update_fn = getattr(self, "_status_update_fn", None)
        if status_update_fn is None:
            return
        base_picture = getattr(self, "bp", None)
        target_name = getattr(getattr(base_picture, "header", None), "name", None)
        prefix = getattr(self, "_status_prefix", "Analyzing")
        text = f"{prefix} for {target_name}: {detail}" if target_name else f"{prefix}: {detail}"
        if text == getattr(self, "_last_status_message", None):
            return
        self._last_status_message = text
        status_update_fn(text)


class Report(Protocol):
    @property
    def issues(self) -> Sequence[ReportIssue]: ...

    def summary(self) -> str: ...


class Analyzer(Protocol):
    """Callable protocol for analyzer functions registered in AnalyzerSpec."""

    def __call__(self, context: AnalysisContext) -> Report: ...


class ProgramAstLoader(Protocol):
    """Contract for loading one program AST outside the caller's own layer.

    A caller that owns the project loader passes the loader in; the analyzer
    layer never imports the project package directly.
    """

    def __call__(self, cfg: ConfigDict, program_name: str) -> tuple[BasePicture, ProjectGraph]: ...


class ProgramAstBatchLoader(Protocol):
    """Contract for loading several program ASTs in one parser pass.

    The returned graph holds every program, and the mapping gives each
    requested program its own picture from that graph.
    """

    def __call__(
        self,
        cfg: ConfigDict,
        program_names: Sequence[str],
    ) -> tuple[dict[str, BasePicture], ProjectGraph]: ...


@dataclass
class SimpleReport:
    name: str
    issues: Findings[Issue] = field(default_factory=empty_issues)
    note: str | None = None

    def summary(self) -> str:
        if self.note:
            lines = format_report_header("Simple", self.name, status="info")
            lines.append(self.note)
            return "\n".join(lines)
        if not self.issues:
            lines = format_report_header("Simple", self.name, status="ok")
            lines.append("No issues found.")
            return "\n".join(lines)
        lines = format_report_header("Simple", self.name, status="issues")
        lines.append(f"Issues: {len(self.issues)}")
        lines.append("")
        lines.append("Findings:")

        for issue in sorted(
            self.issues,
            key=lambda item: (
                item.kind,
                tuple(item.module_path or ()),
                item.message,
            ),
        ):
            location = ".".join(issue.module_path or [self.name])
            lines.append(f"  - [{location}] {issue.message}")
            if issue.explanation:
                lines.append(f"      Why it matters: {issue.explanation}")
            if issue.suggestion:
                lines.append(f"      Suggested fix: {issue.suggestion}")
        return "\n".join(lines)


@dataclass(frozen=True)
class AnalysisContext:
    base_picture: BasePicture
    graph: ProjectGraph | None = None
    debug: bool = False
    target_is_library: bool = False
    config: dict[str, Any] | None = None
    shared_artifacts: AnalysisSharedArtifacts | None = None
    include_dependency_moduletype_usage: bool | None = None
    program_ast_loader: ProgramAstLoader | None = None
    program_ast_batch_loader: ProgramAstBatchLoader | None = None
    string_capacities: StringCapacities = STANDARD_STRING_CAPACITIES

    @property
    def unavailable_libraries(self) -> set[str]:
        return set() if self.graph is None else self.graph.diagnostics.unavailable_libraries


def build_analysis_context(
    base_picture: BasePicture,
    *,
    graph: ProjectGraph | None = None,
    debug: bool = False,
    target_is_library: bool = False,
    config: Mapping[str, Any] | None = None,
    shared_artifacts: AnalysisSharedArtifacts | None = None,
    create_shared_artifacts: bool = False,
    include_dependency_moduletype_usage: bool | None = None,
    program_ast_loader: ProgramAstLoader | None = None,
    program_ast_batch_loader: ProgramAstBatchLoader | None = None,
) -> AnalysisContext:
    resolved_shared_artifacts = shared_artifacts
    if resolved_shared_artifacts is None and create_shared_artifacts:
        resolved_shared_artifacts = AnalysisSharedArtifacts()
        resolved_shared_artifacts.counters.shared_artifact_holders_created += 1

    resolved_base_picture = base_picture
    if graph is not None:
        root_origin = graph.view.origin_for_basepicture(base_picture)
        if root_origin is not None:
            origin_file = base_picture.origin_file or root_origin.origin_file
            origin_lib = base_picture.origin_lib or root_origin.library_name
            if origin_file != base_picture.origin_file or origin_lib != base_picture.origin_lib:
                resolved_base_picture = replace(base_picture, origin_file=origin_file, origin_lib=origin_lib)

    return AnalysisContext(
        base_picture=resolved_base_picture,
        graph=graph,
        debug=debug,
        target_is_library=target_is_library,
        config={} if config is None else dict(config),
        shared_artifacts=resolved_shared_artifacts,
        include_dependency_moduletype_usage=include_dependency_moduletype_usage,
        program_ast_loader=program_ast_loader,
        program_ast_batch_loader=program_ast_batch_loader,
        string_capacities=resolve_string_capacities(config),
    )


@dataclass(frozen=True, slots=True)
class PluginOwnership:
    """The installed plugin distribution that registered an analyzer."""

    distribution: str
    distribution_key: str
    version: str
    entry_point_name: str
    entry_point_value: str
    location: str = ""


@dataclass(frozen=True)
class AnalyzerSpec:
    key: str
    name: str
    description: str
    run: Analyzer
    #: The report cache version marker. A behavior change without a bump would
    #: replay the cached report the old implementation produced.
    version: str = ""
    category: AnalyzerCategory = "correctness"
    enabled: bool = True
    scope: AnalyzerScope = "per-target"
    #: Whether the analyzer is expected to take noticeably longer than a plain check.
    slow: bool = False
    # Phase G: optional discoverability label for the shared artifact this analyzer writes
    # (e.g. "my-analyzer-artifacts"), set via the public `register_analyzer` API.
    contributes: str | None = None
    #: The severity a finding of an unlisted kind falls back to. Per-kind
    #: severities live in :data:`FINDING_KINDS`.
    default_severity: Severity = "warning"
    #: The kind keys this analyzer can emit; used to check its metadata.
    kinds: tuple[str, ...] = ()
    #: Plugin distribution and entry point that registered this analyzer, or
    #: ``None`` for a built-in or in-process analyzer.
    plugin: PluginOwnership | None = None
    #: Settings namespaces this analyzer reads under
    #: ``[analysis.plugin_settings.<namespace>]``.
    settings_namespaces: tuple[str, ...] = ()
    #: How much of the project this analyzer reads. Drives per-unit cache
    #: invalidation scope. Built-ins declare this explicitly; plugins default
    #: to PROJECT (conservative).
    input_scope: AnalyzerInputScope = AnalyzerInputScope.PROJECT
    #: Whether findings are attributable to one unit or aggregated across the target.
    output_granularity: AnalyzerOutputGranularity = AnalyzerOutputGranularity.PER_TARGET
    #: External artifacts this analyzer reads beyond the unit's own AST.
    #: Only declared artifacts participate in cache key derivation.
    input_artifacts: tuple[AnalyzerInputArtifact, ...] = ()
    #: Per-unit result cache version marker, separate from ``version`` (which
    #: invalidates the whole-report cache). Bump when the per-unit finding
    #: shape changes without a full behavior change.
    result_cache_version: str = ""


@dataclass(frozen=True)
class AnalysisResult:
    analyzer: AnalyzerSpec
    report: Report
