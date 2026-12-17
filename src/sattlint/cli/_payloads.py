"""Typed JSON payload shapes emitted by the headless CLI.

Every command builds one of these envelopes so the serialized contract is
checked by Pyright instead of being assembled from untyped dicts.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

from ..analyzers.registry import AnalyzerMetadataDict
from ..types import JsonObject, JsonValue

if TYPE_CHECKING:
    from ..application.findings import Severity
    from ..config.string_capacities import StringCapacitiesDict
    from ..project.support import LoadFailureKind
    from ..runs.types import RunStatus

type GroupBy = Literal["none", "module", "analyzer", "target", "kind"]

type FailOn = Literal["error", "warning", "any", "none"]

type BaselineEntryStatus = Literal["unchanged", "moved", "changed", "added", "stale"]


class ErrorInfo(TypedDict):
    code: str
    message: str
    details: dict[str, object]


class ErrorPayload(TypedDict):
    schema_version: int
    command: str
    error: ErrorInfo


class ConfigInfo(TypedDict):
    path: str
    exists: bool


class ProjectPaths(TypedDict):
    program_dir: str
    ABB_lib_dir: str
    icf_dir: str
    other_lib_dirs: list[str]


class ProjectInfo(TypedDict):
    path: str
    root: str
    slproj_version: int
    mode: str
    targets: list[str]
    # Problems with the configured target list, such as a name listed twice.
    warnings: list[str]
    analyzers: list[str]
    string_capacities: StringCapacitiesDict
    analysis: dict[str, object]
    paths: ProjectPaths
    config: ConfigInfo
    cache_dir: str
    runs_dir: str
    review_output_dir: str


class ProjectShowPayload(TypedDict):
    schema_version: int
    command: str
    project: ProjectInfo


class AnalyzerInfo(AnalyzerMetadataDict):
    """One selectable analyzer. Selection is per run, so there is no default."""


class AnalyzersListPayload(TypedDict):
    schema_version: int
    command: str
    analyzers: list[AnalyzerInfo]


class FindingPayload(TypedDict):
    id: str
    target: str
    analyzer: str
    analyzer_name: str
    kind: str
    severity: Severity
    rule_id: str | None
    module_path: list[str]
    module: str
    site: str | None
    context: str | None
    message: str
    explanation: str | None
    suggestion: str | None
    file: str | None
    line: int | None
    column: int | None
    end_line: int | None
    occurrence_count: int
    data: JsonObject


class SourceContextLinePayload(TypedDict):
    line: int
    text: str
    is_target: bool


class SourceContextPayload(TypedDict):
    file: str
    start_line: int
    end_line: int
    target_line: int
    target_end_line: int
    lines: list[SourceContextLinePayload]


class RunPayload(TypedDict):
    run_id: str
    started_at: str
    finished_at: str
    project_tag: str
    project_path: str
    selected_analyzers: list[str]
    cancelled: bool
    truncated: bool
    truncation_note: str


class FindingSummary(TypedDict):
    findings: int
    occurrences: int
    by_analyzer: dict[str, int]
    by_kind: dict[str, int]
    by_module: dict[str, int]
    by_severity: dict[str, int]


class FailedTargetCompletenessPayload(TypedDict):
    """One target the run could not analyze, and why."""

    target: str
    kind: LoadFailureKind
    # The first line of the load failure: enough to act on without repeating
    # the full bounded failure list the payload already carries.
    reason: str


class CompletenessPayload(TypedDict):
    """How much of the configured target set one run actually analyzed.

    ``suppressed_parser_diagnostics`` counts, per parser diagnostic name, the
    reports SattLint accepted instead of failing the load. They never become
    findings, so an empty finding list alone does not make a target clean.
    ``analyzed_from_cache`` names analyzed targets whose reports were proven
    current without parsing the target again, so their parser diagnostics were
    not recounted by this run; the counts come from the run that did.
    """

    analyzed: list[str]
    analyzed_from_cache: list[str]
    failed: list[FailedTargetCompletenessPayload]
    suppressed_parser_diagnostics: dict[str, int]
    unavailable_libraries: list[str]


class AnalyzeSummary(FindingSummary, total=False):
    total_findings: int
    targets: int
    analyzers: int
    fail_on: FailOn
    completeness: CompletenessPayload


class FindingsSummary(FindingSummary, total=False):
    matched: int


class FindingGroup(TypedDict):
    key: str
    group_by: str
    count: int
    finding_ids: list[str]


class AnalyzeProject(TypedDict):
    path: str
    targets: list[str]


class TargetLoadFailurePayload(TypedDict):
    """One target the loader could not prepare for analysis."""

    target: str
    kind: LoadFailureKind
    message: str
    path: str | None
    line: int | None
    column: int | None


class BaselineDiffEntryPayload(TypedDict):
    """One non-unchanged entry in a baseline comparison."""

    status: BaselineEntryStatus
    identity: str
    analyzer: str
    kind: str
    severity: Severity
    module: str
    file: str | None
    line: int | None
    message: str
    # A moved entry carries where the matched baseline entry used to be.
    previous_file: NotRequired[str | None]
    previous_line: NotRequired[int | None]
    # A changed entry carries the severity the baseline accepted.
    previous_severity: NotRequired[Severity]


class BaselineBlockPayload(TypedDict):
    """The comparison counts and records added to an analyze document."""

    path: str
    added: int
    moved: int
    changed: int
    stale: int
    unchanged: int
    entries: list[BaselineDiffEntryPayload]


class BaselineUpdatePayload(TypedDict):
    schema_version: int
    command: str
    path: str
    entry_count: int
    generated_by: str
    created: str
    # Present only when a previous baseline existed and was compared.
    added: NotRequired[int]
    pruned: NotRequired[int]


class BaselineDiffPayload(TypedDict):
    schema_version: int
    command: str
    path: str
    run: RunPayload
    baseline: BaselineBlockPayload


class ParserDiagnosticPayload(TypedDict):
    target: str
    program: str
    code: str
    file: str | None
    library: str | None
    line: int | None
    column: int | None
    message: str


class AnalyzePayload(TypedDict):
    schema_version: int
    command: str
    run_id: str | None
    cancelled: bool
    status: RunStatus
    project: AnalyzeProject
    selected_analyzers: list[str]
    summary: AnalyzeSummary
    findings: list[FindingPayload]
    # Present only when some targets loaded and some failed. The run is a
    # partial result, is not stored in run history, and exits 2.
    failures: NotRequired[list[TargetLoadFailurePayload]]
    failed_targets: NotRequired[int]
    # Present only when the run was compared with a baseline.
    baseline: NotRequired[BaselineBlockPayload]
    # Present only when --include-parser-diagnostics was requested.
    parser_diagnostics: NotRequired[list[ParserDiagnosticPayload]]


class RunAnalyzerPayload(TypedDict):
    """One analyzer entry in a stored run's detail payload."""

    target: str
    key: str
    name: str
    status: str
    finding_count: int
    issue_count: int | None
    duration_ms: float | None
    summary: str | None
    skip_reason: str | None
    report_kind: str | None


class FindingsFilters(TypedDict):
    target: list[str]
    analyzer: list[str]
    module: list[str]
    exact_module: bool
    kind: list[str]
    group_by: GroupBy
    limit: int | None
    # Present only when the corresponding filter was requested.
    exclude_kind: NotRequired[list[str]]
    min_severity: NotRequired[Severity]
    fields: NotRequired[list[str]]


class FindingsPayload(TypedDict):
    schema_version: int
    command: str
    run: RunPayload
    filters: FindingsFilters
    summary: FindingsSummary
    groups: list[FindingGroup]
    findings: list[FindingPayload]


class ShowPayload(TypedDict):
    schema_version: int
    command: str
    run: RunPayload
    finding: FindingPayload
    # Present only when --context N was requested.
    context: NotRequired[SourceContextPayload]


type InspectModuleKind = Literal["single_module", "frame_module", "moduletype_instance"]
type InspectMappingDirection = Literal["input", "output", "inout", "unknown"]
type InspectMappingSourceKind = Literal["variable", "literal", "global", "unknown"]


class InspectMappingPayload(TypedDict):
    module_path: list[str]
    instance_name: str
    moduletype_name: str | None
    source_file: str | None
    target: str
    source: str | None
    source_kind: InspectMappingSourceKind
    source_literal: JsonValue
    is_global: bool
    is_duration: bool
    declared_datatype: str | None
    source_datatype: str | None
    target_direction: InspectMappingDirection
    line: int | None
    column: int | None


class InspectModulePayload(TypedDict):
    module_path: list[str]
    instance_name: str
    kind: InspectModuleKind
    moduletype_name: str | None
    moduletype_origin_file: str | None
    moduletype_origin_library: str | None
    source_file: str | None
    line: int | None
    column: int | None
    mappings: list[InspectMappingPayload]


class InspectSymbolPayload(TypedDict):
    canonical_path: str
    kind: str
    datatype: str | None
    declaration_module_path: list[str]
    display_module_path: list[str]
    field_path: str | None
    source_file: str | None
    source_library: str | None
    line: int | None
    column: int | None
    initializer: str | None
    modifiers: list[str]


class InspectReferencePayload(TypedDict):
    canonical_path: str
    source_file: str | None
    source_library: str | None
    line: int
    column: int
    length: int
    text: str


class InspectCallParameterPayload(TypedDict):
    name: str
    datatype: str
    direction: str


class InspectCallPayload(TypedDict):
    name: str
    call_kind: str
    module_path: list[str]
    source_file: str | None
    source_library: str | None
    parameters: list[InspectCallParameterPayload]


class InspectPayload[RecordT](TypedDict):
    schema_version: int
    command: str
    project: str
    target: str
    query: NotRequired[str]
    module_filter: NotRequired[list[str]]
    count: int
    records: list[RecordT]


__all__ = [
    "AnalyzePayload",
    "AnalyzeProject",
    "AnalyzeSummary",
    "AnalyzerInfo",
    "AnalyzersListPayload",
    "BaselineBlockPayload",
    "BaselineDiffEntryPayload",
    "BaselineDiffPayload",
    "BaselineEntryStatus",
    "BaselineUpdatePayload",
    "CompletenessPayload",
    "ConfigInfo",
    "ErrorInfo",
    "ErrorPayload",
    "FailOn",
    "FailedTargetCompletenessPayload",
    "FindingGroup",
    "FindingPayload",
    "FindingSummary",
    "FindingsFilters",
    "FindingsPayload",
    "FindingsSummary",
    "GroupBy",
    "InspectCallParameterPayload",
    "InspectCallPayload",
    "InspectMappingDirection",
    "InspectMappingPayload",
    "InspectMappingSourceKind",
    "InspectModuleKind",
    "InspectModulePayload",
    "InspectPayload",
    "InspectReferencePayload",
    "InspectSymbolPayload",
    "ParserDiagnosticPayload",
    "ProjectInfo",
    "ProjectPaths",
    "ProjectShowPayload",
    "RunAnalyzerPayload",
    "RunPayload",
    "ShowPayload",
    "SourceContextLinePayload",
    "SourceContextPayload",
    "TargetLoadFailurePayload",
]
