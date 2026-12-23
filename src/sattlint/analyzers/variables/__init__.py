"""Variable usage analysis and reporting utilities."""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Mapping
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from typing import Any, ClassVar, Protocol, cast

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    InteractObject,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    RecordGraph,
    ScalarDatatype,
    SingleModule,
    Variable,
)

from ...config.string_capacities import resolve_string_capacities
from ...core.timings import PhaseTiming
from ...models.project_graph import EMPTY_GRAPHICS_ATTACHMENTS, GraphicsAttachments, ProjectGraph
from ...reporting.variables_report import (
    DATATYPE_FIELD_ANALYSIS_KINDS,
    DEFAULT_VARIABLE_ANALYSIS_KINDS,
    FieldPathVariableIssue,
    IssueKind,
    MagicNumberIssue,
    ReadBeforeWriteIssue,
    RecordComponentOrderIssue,
    StringMappingMismatchIssue,
    UnsafeBooleanDefaultIssue,
    VariableIssue,
    VariablesReport,
    VariableTargetIssue,
)
from ...resolution import AccessKind, AmbiguousRecordInfo, CanonicalPath, ContextBuilder, ScopeContext, SemanticSession
from ...utils.casefolding import identifier_key
from ..framework import (
    AnalysisContext,
    AnalysisSharedArtifacts,
    AnalyzerLifecycleMixin,
    VariableAnalysisArtifacts,
)
from ..shared._dedupe import get_or_register_index
from ..shared._validators import ContractMappingValidator, MinMaxValidator, StringMappingValidator
from ..shared.variable_utils import VariablesConstMixin
from ._datatype_leaf_index import LeafPathIndex
from ._usage_tracker import UsageTracker
from ._variable_issue_collection import VariablesIssueCollectionMixin
from ._variable_traversal import VariablesTraversalMixin
from ._variable_traversal_objects import InteractObjectPlan
from ._variable_traversal_walk import _current_statement_text
from ._variables_access import VariablesAccessMixin
from ._variables_analyzer_facade import VariablesAnalyzerFacadeMixin
from ._variables_contracts import (
    TypedefParameterUsageSnapshot,
    TypedefUsageKey,
    VariablesContractsMixin,
)
from ._variables_dependency_usage import DependencyParameterFacts
from ._variables_effect_flow import EffectFlowTracker
from ._variables_execution import VariablesExecutionMixin
from ._variables_mapping_refs import AliasLinks
from ._variables_output_bindings import VariablesOutputBindingMixin
from ._variables_secure_candidates import SecureCandidateFacts
from ._variables_submodules import VariablesSubmodulesMixin

log = logging.getLogger("SattLint")

_FIELD_EVIDENCE_ISSUE_KINDS: frozenset[IssueKind] = frozenset(
    {
        IssueKind.UNUSED_DATATYPE_FIELD,
        IssueKind.FIELD_READ_ONLY,
        IssueKind.FIELD_NEVER_READ,
    }
)


class TraceRecorder(Protocol):
    """The recording surface the analyzer lifecycle forwards events to."""

    def event(self, phase: str, action: str, **data: object) -> None: ...


__all__ = [
    "ScopeContext",
    "TraceRecorder",
    "VariablesAnalyzer",
    "analyze_variables",
    "build_variable_analysis_artifacts",
    "filter_variable_report",
    "run",
]


def _collect_module_vars_for_artifacts(module: object, any_var_index: dict[str, list[Variable]]) -> None:
    if isinstance(module, SingleModule):
        for variable in module.moduleparameters or []:
            any_var_index.setdefault(identifier_key(variable.name), []).append(variable)
        for variable in module.localvariables or []:
            any_var_index.setdefault(identifier_key(variable.name), []).append(variable)
        for child in module.submodules or []:
            _collect_module_vars_for_artifacts(child, any_var_index)
        return
    if isinstance(module, FrameModule):
        for child in module.submodules or []:
            _collect_module_vars_for_artifacts(child, any_var_index)
        return
    if isinstance(module, ModuleTypeInstance):
        return


def build_variable_analysis_artifacts(
    base_picture: BasePicture,
    *,
    graph: object | None = None,
) -> VariableAnalysisArtifacts:
    dependency_library_display_names: dict[str, str] = {}

    root_origin_lib = getattr(base_picture, "origin_lib", None)
    if root_origin_lib:
        dependency_library_display_names[identifier_key(root_origin_lib)] = root_origin_lib

    session = SemanticSession(base_picture, graph=graph)  # type: ignore[arg-type]

    for moduletype in base_picture.moduletype_defs or []:
        if moduletype.origin_lib:
            dependency_library_display_names.setdefault(identifier_key(moduletype.origin_lib), moduletype.origin_lib)

    for datatype in base_picture.datatype_defs or []:
        origin_lib = getattr(datatype, "origin_lib", None)
        if origin_lib:
            dependency_library_display_names.setdefault(identifier_key(origin_lib), origin_lib)

    root_parameters = base_picture.moduleparameters or []
    root_locals = base_picture.localvariables or []
    root_env = {identifier_key(variable.name): variable for variable in (*root_parameters, *root_locals)}
    any_var_index: dict[str, list[Variable]] = {}
    for variable in (*root_parameters, *root_locals):
        any_var_index.setdefault(identifier_key(variable.name), []).append(variable)
    for module in base_picture.submodules or []:
        _collect_module_vars_for_artifacts(module, any_var_index)
    for moduletype in base_picture.moduletype_defs or []:
        for variable in moduletype.moduleparameters or []:
            any_var_index.setdefault(identifier_key(variable.name), []).append(variable)
        for variable in moduletype.localvariables or []:
            any_var_index.setdefault(identifier_key(variable.name), []).append(variable)

    return VariableAnalysisArtifacts(
        record_graph=session.record_graph,
        dependency_library_display_names=dict(dependency_library_display_names),
        root_env=dict(root_env),
        any_var_index={key: tuple(values) for key, values in any_var_index.items()},
    )


def _publish_shared_artifacts(
    analysis_context: AnalysisContext | None,
    analyzer: VariablesAnalyzer,
) -> None:
    if analysis_context is None or analysis_context.shared_artifacts is None:
        return
    analysis_context.shared_artifacts.variable_analyzer = analyzer


def _analysis_graphics_attachments(
    analysis_context: AnalysisContext | None,
    base_picture: BasePicture,
) -> GraphicsAttachments | None:
    if analysis_context is None:
        return None
    attachments_for = getattr(analysis_context.graph, "graphics_attachments_for", None)
    if not callable(attachments_for):
        return None
    attachments = attachments_for(base_picture)
    return attachments if isinstance(attachments, GraphicsAttachments) else None


def analyze_variables(
    base_picture: BasePicture,
    analysis_context: AnalysisContext | None = None,
    debug: bool = False,
    unavailable_libraries: set[str] | None = None,
    analyzed_target_is_library: bool = False,
    include_dependency_moduletype_usage: bool | None = None,
    selected_issue_kinds: AbstractSet[IssueKind | str] | None = None,
    trace_recorder: TraceRecorder | None = None,
    config: dict[str, Any] | None = None,
    status_update_fn: Callable[[str], None] | None = None,
    field_usage_only: bool = False,
    publish_shared_artifacts: bool = True,
) -> VariablesReport:
    effective_include_dependency_moduletype_usage = (
        analyzed_target_is_library
        if include_dependency_moduletype_usage is None
        else include_dependency_moduletype_usage
    )
    normalized_selected_issue_kinds = _normalize_selected_issue_kinds(selected_issue_kinds)
    # The reduced mode skips access, location, and effect-flow bookkeeping, so
    # it is only valid for the datatype-field issue kinds that do not consume
    # that evidence.
    if field_usage_only and (
        normalized_selected_issue_kinds is None
        or not normalized_selected_issue_kinds <= frozenset(DATATYPE_FIELD_ANALYSIS_KINDS)
    ):
        raise ValueError("field_usage_only requires only datatype-field issue kinds")
    init_started_at = time.perf_counter()
    analyzer = VariablesAnalyzer(
        base_picture,
        debug=debug,
        fail_loudly=False,
        unavailable_libraries=unavailable_libraries,
        analyzed_target_is_library=analyzed_target_is_library,
        include_dependency_moduletype_usage=effective_include_dependency_moduletype_usage,
        selected_issue_kinds=normalized_selected_issue_kinds,
        trace_recorder=trace_recorder,
        config=config,
        status_update_fn=status_update_fn,
        shared_artifacts=(analysis_context.shared_artifacts if analysis_context is not None else None),
        graphics_attachments=_analysis_graphics_attachments(analysis_context, base_picture),
        library_dependencies=(
            analysis_context.graph.view.library_dependencies()
            if analysis_context is not None and analysis_context.graph is not None
            else None
        ),
        source_dependencies=(
            analysis_context.graph.view.source_dependencies()
            if analysis_context is not None and analysis_context.graph is not None
            else None
        ),
        graph=(analysis_context.graph if analysis_context is not None else None),
        field_usage_only=field_usage_only,
    )
    init_duration_ms = round((time.perf_counter() - init_started_at) * 1000, 3)
    issues = analyzer.run()
    if publish_shared_artifacts:
        _publish_shared_artifacts(analysis_context, analyzer)
    return VariablesReport(
        basepicture_name=base_picture.header.name,
        issues=issues,
        accesses_by_definition_key=(
            {}
            if field_usage_only
            else {key: tuple(events) for key, events in analyzer.access_graph.by_path_key.items()}
        ),
        effect_flow_edges=analyzer.effect_flow_edges,
        effect_flow_display_names=analyzer.effect_flow_display_names,
        selected_issue_kinds=normalized_selected_issue_kinds,
        visible_kinds=(
            normalized_selected_issue_kinds
            if normalized_selected_issue_kinds is not None
            else frozenset(DEFAULT_VARIABLE_ANALYSIS_KINDS)
        ),
        include_empty_sections=True,
        phase_timings=[
            PhaseTiming(phase="analyzer-init", duration_ms=init_duration_ms),
            *analyzer.phase_timings,
        ],
    )


def filter_variable_report(
    report: VariablesReport,
    kinds: set[IssueKind],
) -> VariablesReport:
    if not kinds:
        return report

    filtered = [issue for issue in report.issues if issue.kind in kinds]

    return VariablesReport(
        basepicture_name=report.basepicture_name,
        issues=filtered,
        accesses_by_definition_key=dict(report.accesses_by_definition_key),
        effect_flow_edges=dict(report.effect_flow_edges),
        effect_flow_display_names=dict(report.effect_flow_display_names),
        selected_issue_kinds=frozenset(kinds),
        visible_kinds=frozenset(kinds),
        include_empty_sections=True,
        phase_timings=list(report.phase_timings),
    )


def _normalize_selected_issue_kinds(
    selected_issue_kinds: AbstractSet[IssueKind | str] | None,
) -> frozenset[IssueKind] | None:
    if selected_issue_kinds is None:
        return None

    normalized: set[IssueKind] = set()
    for raw_kind in selected_issue_kinds:
        if isinstance(raw_kind, IssueKind):
            normalized.add(raw_kind)
            continue
        try:
            normalized.add(IssueKind(str(raw_kind)))
        except ValueError:
            continue
    return frozenset(normalized)


def _issue_uses_typedef_path(issue: VariableIssue) -> bool:
    return any(segment.startswith("TypeDef:") for segment in issue.module_path)


def _string_mapping_issue_preference(issue: StringMappingMismatchIssue) -> tuple[int, int]:
    source_decl_module_path = issue.source_decl_module_path or issue.module_path
    declaration_distance = max(0, len(issue.module_path) - len(source_decl_module_path))
    return declaration_distance, 1 if _issue_uses_typedef_path(issue) else 0


def _issue_site(issue: VariableIssue) -> str | None:
    match issue:
        case MagicNumberIssue() | UnsafeBooleanDefaultIssue() | ReadBeforeWriteIssue() | RecordComponentOrderIssue():
            return issue.site
        case _:
            return None


class VariablesAnalyzer(
    AnalyzerLifecycleMixin,
    VariablesAnalyzerFacadeMixin,
    VariablesIssueCollectionMixin,
    VariablesTraversalMixin,
    VariablesAccessMixin,
    VariablesContractsMixin,
    VariablesOutputBindingMixin,
    VariablesSubmodulesMixin,
    VariablesExecutionMixin,
    VariablesConstMixin,
):
    """Walk the AST, record variable usage, and emit issue reports."""

    _OPAQUE_BUILTIN_TYPES: ClassVar[set[str]] = {
        identifier_key("eventsortrectype"),
        identifier_key("sortedeventtype"),
    }

    @property
    def _current_stmt_text(self) -> str:
        return _current_statement_text(self)

    def _resolve_variable_artifacts(
        self,
        shared_artifacts: AnalysisSharedArtifacts | None,
    ) -> VariableAnalysisArtifacts:
        if shared_artifacts is None:
            variable_artifacts = build_variable_analysis_artifacts(self.bp, graph=self._graph)
            return variable_artifacts

        variable_artifacts = shared_artifacts.ensure_foundation(
            lambda: build_variable_analysis_artifacts(self.bp, graph=self._graph)
        )
        return variable_artifacts

    @property
    def field_usage_only(self) -> bool:
        """Whether this run skipped access, location, and effect-flow bookkeeping."""
        return self._field_usage_only

    @property
    def can_reuse_datatype_field_evidence(self) -> bool:
        """Whether this run recorded the field-usage evidence datatype fields need."""
        selected = self._selected_issue_kinds
        return selected is None or bool(selected & _FIELD_EVIDENCE_ISSUE_KINDS)

    def collect_datatype_field_report(self) -> VariablesReport:
        """Build a field-only report from this analyzer's already-collected usage."""
        started_at = time.perf_counter()
        borrowed_issues = self._issues
        borrowed_indexes = self._param_mapping_issue_indexes
        borrowed_context_issues = self.context_builder.issues
        borrowed_selected_kinds = self._selected_issue_kinds
        temp_issues: list[VariableIssue] = []
        try:
            self._issues = temp_issues
            self._param_mapping_issue_indexes = {}
            self.context_builder.issues = cast(list[object], temp_issues)
            self._selected_issue_kinds = frozenset(DATATYPE_FIELD_ANALYSIS_KINDS)
            variables = self.iter_variables_for_datatype_field_analysis()
            self._add_unused_datatype_field_issues(variables)
            self._add_field_usage_asymmetry_issues(variables)
        finally:
            self._issues = borrowed_issues
            self._param_mapping_issue_indexes = borrowed_indexes
            self.context_builder.issues = borrowed_context_issues
            self._selected_issue_kinds = borrowed_selected_kinds
        duration_ms = round((time.perf_counter() - started_at) * 1000, 3)
        return VariablesReport(
            basepicture_name=self.bp.header.name,
            issues=temp_issues,
            accesses_by_definition_key={},
            effect_flow_edges={},
            effect_flow_display_names={},
            selected_issue_kinds=frozenset(DATATYPE_FIELD_ANALYSIS_KINDS),
            visible_kinds=frozenset(DATATYPE_FIELD_ANALYSIS_KINDS),
            include_empty_sections=True,
            phase_timings=[PhaseTiming(phase="datatype-field-scan", duration_ms=duration_ms)],
        )

    def _initialize_usage_state(self) -> None:
        self._issues: list[VariableIssue] = []
        self._param_mapping_issue_indexes: dict[tuple[IssueKind, int], int] = {}
        self._record_component_order_datatypes_seen: set[str] = set()
        # One literal can be reached from both the concrete instance walk and
        # the type-definition walk. The span and value identify the literal, so
        # the first (concrete) finding wins.
        self._seen_magic_numbers: set[tuple[int, int, int, int, int | float]] = set()
        # A diverted walk discards its issues, so it must not mark a literal as
        # seen either; a later collected walk still has to emit the finding.
        self._issue_collection_diversion_depth: int = 0
        # One design finding per root declaration. Scope minimization is the
        # strongest signal, then hidden coupling, then fan-in/out.
        self._root_design_signal_ids: set[int] = set()
        self.usage_tracker = UsageTracker(
            record_access_graph=not self._field_usage_only,
            record_locations=not self._field_usage_only,
        )
        self._site_stack: list[str] = []
        self._current_stmt_text_cache: str | None = ""
        self._current_stmt_obj: object = None
        self._interned_interact_object_plans: dict[int, tuple[InteractObject, InteractObjectPlan]] = {}
        selected_kinds = getattr(self, "_selected_issue_kinds", None)
        self._secure_candidate_facts: SecureCandidateFacts | None = (
            SecureCandidateFacts() if selected_kinds is None or IssueKind.SECURE_CANDIDATE in selected_kinds else None
        )
        self._secure_in_step: bool = False
        self._secure_step_name: str | None = None
        self._secure_in_transition: bool = False
        self._secure_transition_name: str | None = None

    def _initialize_artifact_state(
        self,
        variable_artifacts: VariableAnalysisArtifacts,
    ) -> None:
        self._used_dependency_libraries: set[str] = set()
        self._dependency_library_display_names = dict(variable_artifacts.dependency_library_display_names)
        self.used_params_by_typedef: dict[TypedefUsageKey, set[str]] = {}
        self.param_reads_by_typedef: dict[TypedefUsageKey, set[str]] = {}
        self.param_ui_reads_by_typedef: dict[TypedefUsageKey, set[str]] = {}
        self.param_non_ui_reads_by_typedef: dict[TypedefUsageKey, set[str]] = {}
        self.param_writes_by_typedef: dict[TypedefUsageKey, set[str]] = {}
        self._alias_links: AliasLinks = AliasLinks()
        self._ordered_alias_link_cache: tuple[tuple[Variable, Variable, str], ...] | None = None
        self._effect_flow_edges: dict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
        self._effect_flow_display_names: dict[tuple[str, ...], str] = {}
        self._external_effect_sinks: set[tuple[str, ...]] = set()
        self._effective_output_keys: set[tuple[str, ...]] = set()
        self._status_channel_variable_ids: set[int] = set()
        self._ignorable_output_variable_ids: set[int] = set()
        self._out_of_origin_consumer_variable_ids: set[int] = set()
        self._effect_flow_tracker = EffectFlowTracker(
            effect_flow_edges=self._effect_flow_edges,
            effect_flow_display_names=self._effect_flow_display_names,
            external_effect_sinks=self._external_effect_sinks,
            effective_output_keys=self._effective_output_keys,
            lookup_global_variable_fn=self._lookup_global_variable,
            get_usage_fn=self._get_usage,
            canonical_path_fn=self._canonical_path,
            record_access_fn=self._record_access,
            enabled=not self._field_usage_only,
        )
        self._contexts_by_module_path: dict[tuple[str, ...], ScopeContext] = {}
        self._root_env = dict(variable_artifacts.root_env)
        self._any_var_index = {key: list(values) for key, values in variable_artifacts.any_var_index.items()}
        self._analyzing_typedefs: set[TypedefUsageKey] = set()
        self._analyzed_dependency_typedefs: set[TypedefUsageKey] = set()
        self._dependency_parameter_facts: dict[TypedefUsageKey, dict[str, DependencyParameterFacts]] = {}
        self._dependency_declaration_contexts: dict[TypedefUsageKey, ScopeContext] = {}
        self._typedef_parameter_usage_state: dict[TypedefUsageKey, tuple[TypedefParameterUsageSnapshot, ...]] = {}
        self._secure_dependency_contexts: dict[TypedefUsageKey, ScopeContext] = {}
        self._secure_only_dependency_depth: int = 0
        self._walking_dependency_body_depth: int = 0
        self._dependency_application_seen: set[tuple[int, str, AccessKind, bool]] = set()
        self._mapping_datatype_cache: dict[tuple[str, str, str], ScalarDatatype | str | None] = {}
        self._field_datatype_cache: dict[tuple[str, str, str], ScalarDatatype | str | None] = {}
        self._canonical_path_cache: dict[tuple[int, tuple[str, ...], str], CanonicalPath] = {}
        self._dependency_mapping_application_seen: set[tuple[int, int, str, str]] = set()
        self._typedef_issue_scan_usage_already_recorded: bool = False
        self.moduletype_resolution_cache: dict[tuple[str, str, str], ModuleTypeDef | None] = {}
        self.datatype_leaf_index_cache: dict[tuple[str, str], tuple[RecordGraph, LeafPathIndex]] = {}

        self._contract_validator = ContractMappingValidator(self.record_graph)
        self._min_max_validator = MinMaxValidator()
        self._string_validator = StringMappingValidator(resolve_string_capacities(self._config))

    def __init__(
        self,
        base_picture: BasePicture,
        debug: bool = False,
        fail_loudly: bool = True,
        unavailable_libraries: set[str] | None = None,
        analyzed_target_is_library: bool = False,
        include_dependency_moduletype_usage: bool = False,
        selected_issue_kinds: AbstractSet[IssueKind | str] | None = None,
        trace_recorder: TraceRecorder | None = None,
        config: dict[str, Any] | None = None,
        status_update_fn: Callable[[str], None] | None = None,
        shared_artifacts: AnalysisSharedArtifacts | None = None,
        graphics_attachments: GraphicsAttachments | None = None,
        library_dependencies: Mapping[str, Iterable[str]] | None = None,
        source_dependencies: Mapping[str, Iterable[str]] | None = None,
        graph: ProjectGraph | None = None,
        field_usage_only: bool = False,
    ):
        self.bp = base_picture
        self._graph = graph
        self._field_usage_only = field_usage_only
        self.graphics_attachments = graphics_attachments or EMPTY_GRAPHICS_ATTACHMENTS
        self.library_dependencies = library_dependencies
        self.source_dependencies = source_dependencies
        self.debug = debug
        self.fail_loudly = fail_loudly
        self._unavailable_libraries = unavailable_libraries or set()
        self._analyzed_target_is_library = analyzed_target_is_library
        self._include_dependency_moduletype_usage = include_dependency_moduletype_usage
        self._selected_issue_kinds = _normalize_selected_issue_kinds(selected_issue_kinds)
        self._analysis_warnings: list[str] = []
        self._initialize_lifecycle(
            trace_namespace="variables",
            trace_recorder=trace_recorder,
            status_update_fn=status_update_fn,
            status_prefix="Analyzing variable issues",
        )
        self._shared_artifacts = shared_artifacts
        self._config = config
        self._suppress_param_mapping_validation_depth = 0
        self._warned_ambiguous_types: set[str] = set()
        self._limit_to_module_path: list[str] | None = None
        self._unresolved_variable_lookup_total = 0
        self._unresolved_variable_lookup_counts: dict[str, int] = defaultdict(int)
        self._unresolved_variable_lookup_examples: dict[str, tuple[int, str]] = {}
        self._root_variable_access_summary_cache_token: tuple[int, int] | None = None
        self._root_variable_access_summary_cache = {}
        self._initialize_usage_state()

        variable_artifacts = self._resolve_variable_artifacts(shared_artifacts)

        self.record_graph = variable_artifacts.record_graph
        self.type_graph = self.record_graph
        self.context_builder = ContextBuilder(
            base_picture=self.bp,
            type_graph=self.record_graph,
            issues=cast(list[object], self._issues),
            global_lookup_fn=self._lookup_global_variable,
            graph=graph,
        )
        self._initialize_artifact_state(
            variable_artifacts,
        )

    def _warn(self, message: str) -> None:
        self._analysis_warnings.append(message)
        if self.debug:
            log.warning(message)
        self._trace("warning", message=message)

    def warn(self, message: str) -> None:
        self._warn(message)

    def _warn_ambiguous_record(self, error: AmbiguousRecordInfo) -> None:
        """Report an undecidable record name once per type.

        More than one library declares the type and nothing selects a layout,
        so the reference is treated as a leaf. Deduplicating by type keeps one
        shared name from producing a warning per variable that uses it.
        """
        key = identifier_key(error.type_name)
        if key in self._warned_ambiguous_types:
            return
        self._warned_ambiguous_types.add(key)
        self._warn(str(error))

    @contextmanager
    def divert_issue_collection(self) -> Generator[None]:
        diverted_issues = self._issues
        diverted_indexes = self._param_mapping_issue_indexes
        diverted_context_issues = self.context_builder.issues
        temp_issues: list[VariableIssue] = []
        self._issues = temp_issues
        self._param_mapping_issue_indexes = {}
        self.context_builder.issues = cast(list[object], temp_issues)
        self._suppress_param_mapping_validation_depth += 1
        self._issue_collection_diversion_depth += 1
        try:
            yield
        finally:
            self._issue_collection_diversion_depth -= 1
            self._suppress_param_mapping_validation_depth -= 1
            self._issues = diverted_issues
            self._param_mapping_issue_indexes = diverted_indexes
            self.context_builder.issues = diverted_context_issues

    def _append_issue(self, issue: VariableIssue) -> None:
        self._issues.append(issue)
        self._trace(
            "issue",
            kind=issue.kind.value,
            module_path=issue.module_path,
            variable=(issue.variable.name if isinstance(issue, VariableTargetIssue) else None),
            role=issue.role,
            field_path=(issue.field_path if isinstance(issue, FieldPathVariableIssue) else None),
            site=_issue_site(issue),
        )

    def _append_param_mapping_issue(self, mapping: ParameterMapping, issue: VariableIssue) -> None:
        dedupe_key = (issue.kind, id(mapping))
        existing_index = get_or_register_index(
            self._param_mapping_issue_indexes,
            dedupe_key,
            len(self._issues),
        )
        if existing_index is None:
            self._append_issue(issue)
            return

        existing_issue = self._issues[existing_index]
        if isinstance(issue, StringMappingMismatchIssue):
            if not isinstance(existing_issue, StringMappingMismatchIssue) or _string_mapping_issue_preference(
                issue
            ) > _string_mapping_issue_preference(existing_issue):
                self._issues[existing_index] = issue
                self._trace(
                    "issue-deduped",
                    kind=issue.kind.value,
                    module_path=issue.module_path,
                    replaced_module_path=existing_issue.module_path,
                    variable=issue.variable.name,
                )
            return
        if _issue_uses_typedef_path(issue) and not _issue_uses_typedef_path(existing_issue):
            self._issues[existing_index] = issue
            self._trace(
                "issue-deduped",
                kind=issue.kind.value,
                module_path=issue.module_path,
                replaced_module_path=existing_issue.module_path,
                variable=(issue.variable.name if isinstance(issue, VariableTargetIssue) else None),
            )


def run(context: AnalysisContext) -> VariablesReport:
    """Run the analyzer from the registry's single context contract."""
    return analyze_variables(
        context.base_picture,
        analysis_context=context,
        debug=context.debug,
        unavailable_libraries=context.unavailable_libraries,
        analyzed_target_is_library=context.target_is_library,
        include_dependency_moduletype_usage=context.include_dependency_moduletype_usage,
        config=context.config,
    )
