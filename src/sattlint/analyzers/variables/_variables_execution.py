"""Execution and issue-collection helpers for variable analysis."""

# pyright: reportPrivateUsage=false, reportUnusedFunction=false

from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, cast

from sattlint.parser_api import (
    BasePicture,
    DataType,
    FrameModule,
    ModuleCode,
    ModuleDef,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
    Variable,
)

from ...core.timings import PhaseTiming
from ...models._variable_issues import (
    DECLARATION_ROLE_LOCAL_VARIABLE,
    DECLARATION_ROLE_MODULE_PARAMETER,
)
from ...models.usage import VariableUsage
from ...reporting.variables_report import (
    IssueKind,
    NeverReadIssue,
    ReadOnlyNonConstIssue,
    UnusedIssue,
    VariableIssue,
    WriteWithoutEffectIssue,
)
from ...resolution import ScopeContext
from ...utils.casefolding import identifier_key
from ..reset_contamination import detect_reset_contamination
from ..shared._walk_utils import NestedModule
from ..shared.foundation import (
    TypedefParameterUsageSnapshot,
    TypedefUsageKey,
    typedef_usage_key,
)
from ..shared.variable_utils import mapping_target_name
from ._usage_tracker import UsageTracker
from ._variable_traversal_support import _IGNORED_GRAPHICS_TAIL_BASENAMES
from ._variables_contracts import (
    IssueKindSelection,
)
from ._variables_contracts import (
    explicitly_selected_issue_kinds as _explicitly_selected_issue_kinds,
)
from ._variables_contracts import (
    selected_issue_kinds as _selected_issue_kinds,
)
from ._variables_contracts import (
    should_collect_any_issue_kinds as _should_collect_any_issue_kinds,
)
from ._variables_contracts import (
    should_collect_issue_kind as _should_collect_issue_kind,
)
from ._variables_dependency_usage import walk_dependency_typedef_once, walk_dependency_typedef_secure_only
from ._variables_mapping_refs import ordered_alias_links
from ._variables_output_bindings import has_out_of_origin_consumer as _has_out_of_origin_consumer
from ._variables_picture_display_support import (
    build_typedef_root_context,
    record_graphics_binding_occurrences,
    record_picture_display_variable_occurrences,
)
from ._variables_read_before_write import collect_read_before_write_issues as _collect_read_before_write_issues
from ._variables_secure_candidates import SecureCandidateFacts
from ._variables_shadowing import collect_shadowing_issues as _collect_shadowing_issues
from ._variables_unsafe_defaults import collect_unsafe_default_issues as _collect_unsafe_default_issues

if TYPE_CHECKING:
    from . import VariablesAnalyzer


log = logging.getLogger("SattLint")

_UnresolvedLookupCounts = dict[str, int]
_UnresolvedLookupExamples = dict[str, tuple[int, str]]


class _ModuleWithParameters(Protocol):
    @property
    def moduledef(self) -> ModuleDef | None: ...

    @property
    def modulecode(self) -> ModuleCode | None: ...

    @property
    def submodules(self) -> list[SingleModule | FrameModule | ModuleTypeInstance] | None: ...

    @property
    def moduleparameters(self) -> list[Variable] | None: ...


_USAGE_VARIABLE_ISSUE_KINDS: frozenset[IssueKind] = frozenset(
    {
        IssueKind.UNUSED,
        IssueKind.READ_ONLY_NON_CONST,
        IssueKind.NEVER_READ,
        IssueKind.WRITE_WITHOUT_EFFECT,
    }
)
_TYPEDEF_SCAN_ISSUE_KINDS: frozenset[IssueKind] = _USAGE_VARIABLE_ISSUE_KINDS
_USAGE_DERIVED_ISSUE_KINDS: frozenset[IssueKind] = _USAGE_VARIABLE_ISSUE_KINDS | frozenset(
    {
        IssueKind.UNUSED_DATATYPE_FIELD,
        IssueKind.FIELD_READ_ONLY,
        IssueKind.FIELD_NEVER_READ,
        IssueKind.GLOBAL_SCOPE_MINIMIZATION,
        IssueKind.HIDDEN_GLOBAL_COUPLING,
        IssueKind.HIGH_FAN_IN_OUT,
    }
)
_POST_TRAVERSAL_ISSUE_KINDS: frozenset[IssueKind] = frozenset(
    {
        IssueKind.DATATYPE_DUPLICATION,
        IssueKind.RESET_CONTAMINATION,
        IssueKind.SECURE_CANDIDATE,
        IssueKind.STRING_MAPPING_MISMATCH,
        IssueKind.WRITE_WITHOUT_EFFECT,
        IssueKind.SHADOWING,
        IssueKind.UNSAFE_BOOLEAN_DEFAULT,
        IssueKind.READ_BEFORE_WRITE,
    }
)
_DATATYPE_FIELD_ISSUE_KINDS: frozenset[IssueKind] = frozenset(
    {
        IssueKind.UNUSED_DATATYPE,
        IssueKind.UNUSED_DATATYPE_FIELD,
        IssueKind.FIELD_READ_ONLY,
        IssueKind.FIELD_NEVER_READ,
    }
)
_FINAL_SYNTHESIS_ISSUE_KINDS: frozenset[IssueKind] = frozenset(
    {
        IssueKind.GLOBAL_SCOPE_MINIMIZATION,
        IssueKind.HIDDEN_GLOBAL_COUPLING,
        IssueKind.HIGH_FAN_IN_OUT,
    }
)


_UNSET_STATUS_SINK = object()


def _status_updates_enabled(self: object) -> bool:
    """Whether the lifecycle status sink exists and will accept an update."""
    update_status = getattr(self, "_update_status", None)
    if not callable(update_status):
        return False
    sink = getattr(self, "_status_update_fn", _UNSET_STATUS_SINK)
    if sink is _UNSET_STATUS_SINK:
        return True
    return sink is not None


status_updates_enabled = _status_updates_enabled


def _maybe_update_status(self: object, detail: str) -> None:
    if not _status_updates_enabled(self):
        return
    update_status = cast(Callable[[str], None], getattr(self, "_update_status", None))
    update_status(detail)


def _format_selected_issue_kinds(self: IssueKindSelection) -> str:
    selected_kinds = _selected_issue_kinds(self)
    if not selected_kinds:
        return "all default issue kinds"
    return ", ".join(kind.value for kind in sorted(selected_kinds, key=lambda item: item.value))


def _format_phase_timing_summary(self: object) -> str | None:
    phase_timings = cast(list[PhaseTiming] | None, getattr(self, "_phase_timings", None))
    if phase_timings is None or not phase_timings:
        return None

    parts = [f"{entry.phase}={entry.duration_ms:.3f}" for entry in phase_timings]
    return ", ".join(parts) if parts else None


def _log_debug_analysis_summary(self: IssueKindSelection, issue_counts: dict[str, int]) -> None:
    log.debug("Variables analysis complete. Issues=%d", len(getattr(self, "_issues", [])))
    log.debug("Variables selected issue kinds: %s", _format_selected_issue_kinds(self))
    if issue_counts:
        log.debug(
            "Variables issue counts: %s",
            ", ".join(f"{issue_kind}={count}" for issue_kind, count in issue_counts.items()),
        )
    else:
        log.debug("Variables issue counts: none")

    phase_summary = _format_phase_timing_summary(self)
    if phase_summary is not None:
        log.debug("Variables phase timings (ms): %s", phase_summary)

    unresolved_total = getattr(self, "_unresolved_variable_lookup_total", 0)
    unresolved_counts = cast(_UnresolvedLookupCounts | None, getattr(self, "_unresolved_variable_lookup_counts", None))
    unresolved_examples = cast(
        _UnresolvedLookupExamples | None,
        getattr(self, "_unresolved_variable_lookup_examples", None),
    )
    if not isinstance(unresolved_total, int) or unresolved_total <= 0:
        return
    if unresolved_counts is None:
        unresolved_counts = {}
    if unresolved_examples is None:
        unresolved_examples = {}

    filtered_counts = {
        variable_name: count
        for variable_name, count in unresolved_counts.items()
        if identifier_key(variable_name) not in _IGNORED_GRAPHICS_TAIL_BASENAMES
    }
    filtered_total = sum(filtered_counts.values())
    suppressed_total = max(unresolved_total - filtered_total, 0)
    if filtered_total <= 0:
        log.debug(
            "Variables unresolved lookups: suppressed %d ignored UI token hit(s)",
            suppressed_total,
        )
        return

    log.debug(
        "Variables unresolved lookups: total=%d unique=%d%s",
        filtered_total,
        len(filtered_counts),
        f" suppressed_noise={suppressed_total}" if suppressed_total else "",
    )
    for variable_name, count in sorted(
        filtered_counts.items(),
        key=lambda item: (-item[1], identifier_key(item[0])),
    )[:10]:
        env_size, path = unresolved_examples.get(variable_name, (0, ""))
        log.debug(
            "  unresolved %s x%d (first env size=%d, first path=%s)",
            variable_name,
            count,
            env_size,
            path,
        )


def _run_timed_phase(self: VariablesAnalyzer, phase: str, callback: Callable[[], object]) -> None:
    record_phase_timing = getattr(self, "_record_phase_timing", None)
    if not callable(record_phase_timing):
        callback()
        return
    started_at = time.perf_counter()
    try:
        callback()
    finally:
        record_phase_timing(phase, started_at)


_mapping_target_name = mapping_target_name


def _reset_analysis_state(self: VariablesAnalyzer) -> None:  # noqa: PLR0915
    def _clear_or_set(attr_name: str, default: object) -> None:
        current = getattr(self, attr_name, None)
        clear_method = getattr(current, "clear", None)
        if callable(clear_method):
            clear_method()
            return
        setattr(self, attr_name, default)

    self._issues = []
    self._param_mapping_issue_indexes = {}
    context_builder = getattr(self, "context_builder", None)
    if context_builder is not None:
        context_builder.issues = cast(list[object], self._issues)
        for cache_name in ("_context_cache", "_typedef_context_cache", "_typedef_static_env_cache"):
            cache = getattr(context_builder, cache_name, None)
            if isinstance(cache, dict):
                cache.clear()
    _clear_or_set("_analysis_warnings", [])
    _clear_or_set("_warned_ambiguous_types", set[str]())
    self._last_status_message = None
    self._limit_to_module_path = None
    _clear_or_set("_phase_timings", [])
    _clear_or_set("_record_component_order_datatypes_seen", set[str]())
    _clear_or_set("_seen_magic_numbers", set[tuple[int, int, int, int, int | float]]())
    _clear_or_set("_issue_collection_diversion_depth", 0)
    _clear_or_set("_root_design_signal_ids", set[int]())
    previous_tracker = getattr(self, "usage_tracker", None)
    self.usage_tracker = UsageTracker(
        record_access_graph=getattr(previous_tracker, "record_access_graph", True),
        record_locations=getattr(previous_tracker, "record_locations", True),
    )
    _clear_or_set("_site_stack", [])
    _clear_or_set("_interned_interact_object_plans", {})
    _clear_or_set("_traversal_plan_cache", {})
    selected_kinds = getattr(self, "_selected_issue_kinds", None)
    self._secure_candidate_facts = (
        SecureCandidateFacts() if selected_kinds is None or IssueKind.SECURE_CANDIDATE in selected_kinds else None
    )
    self._secure_in_step = False
    self._secure_step_name = None
    self._secure_in_transition = False
    self._secure_transition_name = None
    _clear_or_set("_used_dependency_libraries", set[str]())
    _clear_or_set("used_params_by_typedef", {})
    _clear_or_set("param_reads_by_typedef", {})
    _clear_or_set("param_ui_reads_by_typedef", {})
    _clear_or_set("param_non_ui_reads_by_typedef", {})
    _clear_or_set("param_writes_by_typedef", {})
    _clear_or_set("_alias_links", [])
    _clear_or_set("_alias_link_emission_cache", set[tuple[int, int, str]]())
    self._ordered_alias_link_cache = None
    _clear_or_set("_effect_flow_edges", defaultdict[tuple[str, ...], set[tuple[str, ...]]](set))
    effect_flow_tracker = getattr(self, "_effect_flow_tracker", None)
    if effect_flow_tracker is not None:
        effect_flow_tracker.reset_effective_output_cache()
    _clear_or_set("_effect_flow_display_names", {})
    _clear_or_set("_external_effect_sinks", set[tuple[str, ...]]())
    _clear_or_set("_effective_output_keys", set[tuple[str, ...]]())
    _clear_or_set("_ignorable_output_variable_ids", set[int]())
    _clear_or_set("_status_channel_variable_ids", set[int]())
    _clear_or_set("_out_of_origin_consumer_variable_ids", set[int]())
    _clear_or_set("_contexts_by_module_path", {})
    _clear_or_set("moduletype_resolution_cache", {})
    _clear_or_set("_analyzing_typedefs", set[TypedefUsageKey]())
    _clear_or_set("_analyzed_dependency_typedefs", set[TypedefUsageKey]())
    _clear_or_set("_dependency_parameter_facts", {})
    _clear_or_set("_dependency_declaration_contexts", {})
    _clear_or_set("_typedef_parameter_usage_state", {})
    _clear_or_set("_secure_dependency_contexts", {})
    _clear_or_set("_secure_only_dependency_depth", 0)
    _clear_or_set("_walking_dependency_body_depth", 0)
    _clear_or_set("_dependency_application_seen", set[tuple[int, str, object, bool]]())
    _clear_or_set("_mapping_datatype_cache", {})
    _clear_or_set("_field_datatype_cache", {})
    _clear_or_set("_canonical_path_cache", {})
    _clear_or_set("_dependency_mapping_application_seen", set[tuple[int, int, str, str]]())
    _clear_or_set("_typedef_issue_scan_usage_already_recorded", False)
    _clear_or_set("datatype_leaf_index_cache", {})
    self._root_variable_access_summary_cache_token = None
    self._root_variable_access_summary_cache = {}


def _analyze_root_scope(self: VariablesAnalyzer) -> ScopeContext:
    root_context = self.context_builder.build_for_basepicture()
    self._trace("root-context-built", root_symbols=len(root_context.env))

    root_path = [self.bp.header.name]
    self._contexts_by_module_path[tuple(root_path)] = root_context
    self._walk_module_code(self.bp.modulecode, root_context, path=root_path)
    self._walk_moduledef(self.bp.moduledef, root_context, path=root_path)
    self._walk_header_enable(self.bp.header, root_context, path=root_path)
    self._walk_header_invoke_tails(self.bp.header, root_context, path=root_path)
    self._walk_header_groupconn(self.bp.header, root_context, path=root_path)
    self._walk_submodules(self.bp.submodules or [], parent_context=root_context, parent_path=root_path)
    return root_context


def _run_post_traversal_analyses(self: VariablesAnalyzer) -> None:
    if _should_collect_issue_kind(self, IssueKind.DATATYPE_DUPLICATION):
        self._detect_datatype_duplications()

    if _should_collect_issue_kind(self, IssueKind.RESET_CONTAMINATION):
        issue_count_before_reset = len(self._issues)
        detect_reset_contamination(
            self.bp,
            self._issues,
            self._limit_to_module_path,
            debug=self.debug,
            trace_fn=self._trace,
            shared_artifacts=getattr(self, "_shared_artifacts", None),
            analyzed_target_is_library=self._analyzed_target_is_library,
            source_dependencies=getattr(self, "source_dependencies", None),
        )
        self._trace(
            "reset-contamination-scan",
            added_issue_count=len(self._issues) - issue_count_before_reset,
        )

    if _should_collect_issue_kind(self, IssueKind.SECURE_CANDIDATE):
        issue_count_before_secure = len(self._issues)
        facts = self._secure_candidate_facts
        if facts is not None:
            self._issues.extend(
                facts.build_issues(
                    self.contexts_by_module_path,
                    root_library=getattr(self.bp, "origin_lib", None),
                )
            )
        self._trace(
            "secure-candidate-scan",
            added_issue_count=len(self._issues) - issue_count_before_secure,
        )

    if _should_collect_issue_kind(self, IssueKind.WRITE_WITHOUT_EFFECT):
        self._effective_output_keys = self._compute_effective_output_keys()

    if _should_collect_issue_kind(self, IssueKind.SHADOWING):
        issue_count_before_shadowing = len(self._issues)
        _collect_shadowing_issues(self)
        self._trace(
            "shadowing-scan",
            added_issue_count=len(self._issues) - issue_count_before_shadowing,
        )

    if _should_collect_issue_kind(self, IssueKind.UNSAFE_BOOLEAN_DEFAULT):
        issue_count_before_unsafe_defaults = len(self._issues)
        _collect_unsafe_default_issues(self)
        self._trace(
            "unsafe-default-scan",
            added_issue_count=len(self._issues) - issue_count_before_unsafe_defaults,
        )

    if _should_collect_issue_kind(self, IssueKind.READ_BEFORE_WRITE):
        issue_count_before_read_before_write = len(self._issues)
        _collect_read_before_write_issues(self)
        self._trace(
            "read-before-write-scan",
            added_issue_count=len(self._issues) - issue_count_before_read_before_write,
        )


def _declared_datatype_names(node: BasePicture | DataType | ModuleTypeDef) -> set[str]:
    names: set[str] = set()
    for variable in [
        *cast(list[Variable], getattr(node, "moduleparameters", None) or []),
        *cast(list[Variable], getattr(node, "localvariables", None) or []),
    ]:
        datatype = variable.datatype
        if isinstance(datatype, str) and datatype:
            names.add(identifier_key(datatype))
    return names


def _instantiated_moduletype_names(node: BasePicture | ModuleTypeDef) -> set[str]:
    return {
        identifier_key(child.moduletype_name)
        for child in cast(list[NestedModule], getattr(node, "submodules", None) or [])
        if isinstance(child, ModuleTypeInstance)
    }


def _has_sequences(self: VariablesAnalyzer, node: object, seen: set[str] | None = None) -> bool:
    """Whether *node* or anything it instantiates carries SFC sequences."""
    visited: set[str] = set() if seen is None else set(seen)
    code = getattr(node, "modulecode", None)
    if getattr(code, "sequences", None):
        return True
    for child in cast(list[NestedModule], getattr(node, "submodules", None) or []):
        if isinstance(child, ModuleTypeInstance):
            key = identifier_key(child.moduletype_name)
            if key in visited:
                continue
            visited.add(key)
            builder = getattr(self, "context_builder", None)
            if builder is not None:
                resolved = builder.resolve_moduletype(child.moduletype_name)
            else:
                legacy_index = cast(dict[str, tuple[ModuleTypeDef, ...]], getattr(self, "typedef_index", None) or {})
                matches = legacy_index.get(key, ())
                resolved = matches[0] if matches else None
            if resolved is not None and _has_sequences(self, resolved, visited):
                return True
            continue
        if _has_sequences(self, child, visited):
            return True
    return False


def _consumer_moduletype_names(self: VariablesAnalyzer) -> set[str] | None:
    """The dependency module types that can reach the analyzed library's data.

    The sweep after the root traversal exists to find out-of-origin consumers,
    but the merged view also carries every library that merely sits beside the
    analyzed one. Walking all of those records usage nothing can consume and
    costs most of the analysis. A consumer is found instead by what it can
    reach: a declaration of the analyzed origin, a record type whose fields do,
    or another consumer it instantiates. ``None`` means the view declares
    nothing to reach, so the sweep keeps its exhaustive behaviour.
    """
    datatype_defs = cast(list[DataType], getattr(self.bp, "datatype_defs", None) or [])
    moduletype_defs = self.bp.moduletype_defs or []
    root_datatypes = {
        identifier_key(str(getattr(datatype, "name", "")))
        for datatype in datatype_defs
        if self._is_from_root_origin(
            getattr(datatype, "origin_file", None),
            getattr(datatype, "origin_lib", None),
        )
    }
    root_moduletypes = {
        identifier_key(moduletype.name)
        for moduletype in moduletype_defs
        if self._is_from_root_origin(
            getattr(moduletype, "origin_file", None),
            getattr(moduletype, "origin_lib", None),
        )
    }
    if not root_datatypes and not root_moduletypes:
        return None

    reaching_datatypes = set(root_datatypes)
    dependency_datatypes = [
        datatype
        for datatype in datatype_defs
        if not self._is_from_root_origin(
            getattr(datatype, "origin_file", None),
            getattr(datatype, "origin_lib", None),
        )
    ]
    changed = True
    while changed:
        changed = False
        for datatype in dependency_datatypes:
            name = identifier_key(str(getattr(datatype, "name", "")))
            if name in reaching_datatypes:
                continue
            if _declared_datatype_names(datatype) & reaching_datatypes:
                reaching_datatypes.add(name)
                changed = True

    dependency_types = [
        moduletype
        for moduletype in moduletype_defs
        if not self._is_from_root_origin(
            getattr(moduletype, "origin_file", None),
            getattr(moduletype, "origin_lib", None),
        )
    ]
    instantiated: dict[str, set[str]] = {}
    consumers: set[str] = set()
    for moduletype in dependency_types:
        name = identifier_key(moduletype.name)
        children = _instantiated_moduletype_names(moduletype)
        instantiated[name] = children
        if (_declared_datatype_names(moduletype) & reaching_datatypes) or (children & root_moduletypes):
            consumers.add(name)
    changed = True
    while changed:
        changed = False
        for name, children in instantiated.items():
            if name in consumers:
                continue
            if children & consumers:
                consumers.add(name)
                changed = True
    return consumers


def _analyze_library_dependency_typedef_usage(self: VariablesAnalyzer) -> None:
    if self._limit_to_module_path is not None:
        return
    if not self.analyzed_target_is_library:
        return

    diverted_issues = self._issues
    diverted_indexes = self._param_mapping_issue_indexes
    diverted_context_issues = self.context_builder.issues
    temp_issues: list[VariableIssue] = []

    self._issues = temp_issues
    self._param_mapping_issue_indexes = {}
    self.context_builder.issues = cast(list[object], temp_issues)
    consumers = _consumer_moduletype_names(self)
    collect_secure_candidates = _should_collect_issue_kind(self, IssueKind.SECURE_CANDIDATE)
    try:
        for moduletype in self.bp.moduletype_defs or []:
            if self._is_from_root_origin(
                getattr(moduletype, "origin_file", None),
                getattr(moduletype, "origin_lib", None),
            ):
                continue
            # Secure-candidate facts are recorded from step and transition code,
            # so an SFC type is walked even when nothing reaches it.
            if (
                consumers is not None
                and identifier_key(moduletype.name) not in consumers
                and not (collect_secure_candidates and _has_sequences(self, moduletype))
            ):
                continue
            if status_updates_enabled(self):
                _maybe_update_status(self, f"scanning dependency typedef {moduletype.name}")
            td_path = [self.bp.header.name, f"TypeDef:{moduletype.name}"]
            if consumers is not None and identifier_key(moduletype.name) not in consumers:
                walk_dependency_typedef_secure_only(self, moduletype, td_path)
            else:
                walk_dependency_typedef_once(self, moduletype, td_path)
    finally:
        self._issues = diverted_issues
        self._param_mapping_issue_indexes = diverted_indexes
        self.context_builder.issues = diverted_context_issues


def _collect_basepicture_issues(self: VariablesAnalyzer, bp_path: list[str]) -> None:
    collect_unused = _should_collect_issue_kind(self, IssueKind.UNUSED)
    collect_read_only_non_const = _should_collect_issue_kind(self, IssueKind.READ_ONLY_NON_CONST)
    collect_never_read = _should_collect_issue_kind(self, IssueKind.NEVER_READ)
    collect_write_without_effect = _should_collect_issue_kind(self, IssueKind.WRITE_WITHOUT_EFFECT)

    for variable in self.bp.localvariables or []:
        role = DECLARATION_ROLE_LOCAL_VARIABLE
        usage = self._get_usage(variable)
        # A contract outside the analyzed origin proves the variable is consumed even
        # though the read is invisible, so absence of use is not evidence of dead code.
        consumed_out_of_origin = _has_out_of_origin_consumer(self, variable)
        if collect_unused and usage.is_unused and not consumed_out_of_origin:
            self._append_issue(
                UnusedIssue(module_path=bp_path.copy(), variable=variable, role=role, declaration_role=role)
            )
            continue
        if (
            collect_read_only_non_const
            and usage.is_read_only
            and not bool(variable.const)
            and self._is_const_candidate(variable)
        ):
            self._append_issue(
                ReadOnlyNonConstIssue(module_path=bp_path.copy(), variable=variable, role=role, declaration_role=role)
            )
        elif (
            collect_never_read
            and usage.written
            and not usage.read
            and not consumed_out_of_origin
            and not self._has_ignorable_output_binding(variable)
            and not self._has_status_channel_binding(variable)
        ):
            self._append_issue(
                NeverReadIssue(module_path=bp_path.copy(), variable=variable, role=role, declaration_role=role)
            )
        elif collect_write_without_effect and (
            usage.read
            and usage.written
            and not self._has_output_effect(variable, bp_path)
            and not self._has_status_channel_binding(variable)
        ):
            self._append_issue(
                WriteWithoutEffectIssue(module_path=bp_path.copy(), variable=variable, role=role, declaration_role=role)
            )

    if collect_unused or collect_read_only_non_const or collect_never_read or collect_write_without_effect:
        current_library = getattr(self.bp, "origin_lib", None)
        for module in self.bp.submodules or []:
            self._collect_issues_from_module(
                module,
                path=bp_path,
                current_library=current_library,
                current_file=getattr(self.bp, "origin_file", None),
            )


def _collect_typedef_issues(self: VariablesAnalyzer) -> None:
    if self._limit_to_module_path is not None:
        return

    collect_unused = _should_collect_issue_kind(self, IssueKind.UNUSED)
    collect_read_only_non_const = _should_collect_issue_kind(self, IssueKind.READ_ONLY_NON_CONST)
    collect_never_read = _should_collect_issue_kind(self, IssueKind.NEVER_READ)
    collect_write_without_effect = _should_collect_issue_kind(self, IssueKind.WRITE_WITHOUT_EFFECT)
    collect_datatype_fields = _explicitly_selected_issue_kinds(self, _DATATYPE_FIELD_ISSUE_KINDS)
    collect_any_typedef_issue = (
        collect_unused or collect_read_only_non_const or collect_never_read or collect_write_without_effect
    )

    if not collect_any_typedef_issue and not collect_datatype_fields:
        return

    root_moduletypes = [
        moduletype
        for moduletype in (self.bp.moduletype_defs or [])
        if self._is_from_root_origin(
            getattr(moduletype, "origin_file", None),
            getattr(moduletype, "origin_lib", None),
        )
    ]
    for moduletype in root_moduletypes:
        if status_updates_enabled(self):
            _maybe_update_status(self, f"collecting typedef issues for {moduletype.name}")
        td_path = [self.bp.header.name, f"TypeDef:{moduletype.name}"]
        already_recorded = typedef_usage_key(moduletype) in self.param_reads_by_typedef
        previous_scan_flag = self._typedef_issue_scan_usage_already_recorded
        self._typedef_issue_scan_usage_already_recorded = already_recorded
        try:
            self._analyze_typedef(moduletype, path=td_path)
        finally:
            self._typedef_issue_scan_usage_already_recorded = previous_scan_flag

    if collect_write_without_effect and root_moduletypes:
        self._effective_output_keys = self._compute_effective_output_keys()

    if not collect_any_typedef_issue:
        return

    for moduletype in root_moduletypes:
        td_path = [self.bp.header.name, f"TypeDef:{moduletype.name}"]
        current_library = moduletype.origin_lib or getattr(self.bp, "origin_lib", None)

        for variable in moduletype.moduleparameters or []:
            role = DECLARATION_ROLE_MODULE_PARAMETER
            usage = self._get_usage(variable)
            # A library's module type is its public interface; a program outside
            # the analyzed target connects these parameters even when the
            # library's own code does not touch them.
            is_external_interface = getattr(self, "analyzed_target_is_library", False)
            if (
                collect_unused
                and usage.is_unused
                and not _has_out_of_origin_consumer(self, variable)
                and not is_external_interface
            ):
                self._append_issue(
                    UnusedIssue(module_path=td_path.copy(), variable=variable, role=role, declaration_role=role)
                )
                continue
        for module in moduletype.submodules or []:
            self._collect_issues_from_module(
                module,
                path=td_path,
                current_library=current_library,
                current_file=moduletype.origin_file,
            )

        for variable in moduletype.localvariables or []:
            role = DECLARATION_ROLE_LOCAL_VARIABLE
            usage = self._get_usage(variable)
            consumed_out_of_origin = _has_out_of_origin_consumer(self, variable)
            if collect_unused and usage.is_unused and not consumed_out_of_origin:
                self._append_issue(
                    UnusedIssue(module_path=td_path.copy(), variable=variable, role=role, declaration_role=role)
                )
                continue
            if (
                collect_read_only_non_const
                and usage.is_read_only
                and not bool(variable.const)
                and self._is_const_candidate(variable)
            ):
                self._append_issue(
                    ReadOnlyNonConstIssue(
                        module_path=td_path.copy(), variable=variable, role=role, declaration_role=role
                    )
                )
            elif (
                collect_never_read
                and usage.written
                and not usage.read
                and not consumed_out_of_origin
                and not self._has_ignorable_output_binding(variable)
                and not self._has_status_channel_binding(variable)
            ):
                self._append_issue(
                    NeverReadIssue(module_path=td_path.copy(), variable=variable, role=role, declaration_role=role)
                )
            elif collect_write_without_effect and (
                usage.read
                and usage.written
                and not self._has_output_effect(variable, td_path)
                and not self._has_status_channel_binding(variable)
            ):
                self._append_issue(
                    WriteWithoutEffectIssue(
                        module_path=td_path.copy(), variable=variable, role=role, declaration_role=role
                    )
                )


def run(  # noqa: PLR0915
    self: VariablesAnalyzer,
    apply_alias_back_propagation: bool = True,
    limit_to_module_path: list[str] | None = None,
) -> list[VariableIssue]:
    _reset_analysis_state(self)
    shared_artifacts = getattr(self, "_shared_artifacts", None)
    if shared_artifacts is not None:
        shared_artifacts.counters.variable_root_traversals += 1
    self._unresolved_variable_lookup_total = 0
    self._unresolved_variable_lookup_counts = defaultdict(int)
    self._unresolved_variable_lookup_examples = {}
    self._limit_to_module_path = limit_to_module_path
    self._trace(
        "start",
        basepicture_name=self.bp.header.name,
        localvariable_count=len(self.bp.localvariables or []),
        submodule_count=len(self.bp.submodules or []),
        moduletype_count=len(self.bp.moduletype_defs or []),
        apply_alias_back_propagation=apply_alias_back_propagation,
        limit_to_module_path=limit_to_module_path,
    )

    if self.debug:
        log.debug(
            "Variables analysis start: %s locals=%d submodules=%d typedefs=%d selected=%s",
            self.bp.header.name,
            len(self.bp.localvariables or []),
            len(self.bp.submodules or []),
            len(self.bp.moduletype_defs or []),
            _format_selected_issue_kinds(self),
        )

    def _record_display_bindings() -> None:
        record_graphics_binding_occurrences(self)
        record_picture_display_variable_occurrences(self)

    def _propagate_aliases() -> None:
        self._apply_alias_back_propagation()
        self._propagate_status_bindings()

    def _finalize_issues() -> None:
        build_root_variable_access_summaries = getattr(self, "_build_root_variable_access_summaries", None)
        if callable(build_root_variable_access_summaries):
            _run_timed_phase(
                self,
                "root-variable-access-summary-build",
                build_root_variable_access_summaries,
            )
        if _should_collect_issue_kind(self, IssueKind.GLOBAL_SCOPE_MINIMIZATION):
            self._add_global_scope_minimization_issues()
        if _should_collect_issue_kind(self, IssueKind.HIDDEN_GLOBAL_COUPLING):
            self._add_hidden_global_coupling_issues()
        if _should_collect_issue_kind(self, IssueKind.HIGH_FAN_IN_OUT):
            self._add_high_fan_in_out_issues()

    is_library_target = bool(getattr(self, "_analyzed_target_is_library", False))
    includes_dependency_typedef_usage = bool(getattr(self, "_include_dependency_moduletype_usage", False))
    should_record_display_bindings = _should_collect_any_issue_kinds(self, _USAGE_DERIVED_ISSUE_KINDS)
    datatype_field_selected = _explicitly_selected_issue_kinds(self, _DATATYPE_FIELD_ISSUE_KINDS)
    should_analyze_dependency_typedef_usage = _should_collect_any_issue_kinds(self, _USAGE_DERIVED_ISSUE_KINDS) and (
        _selected_issue_kinds(self) is None
        or (is_library_target and (includes_dependency_typedef_usage or datatype_field_selected))
    )
    should_propagate_aliases = apply_alias_back_propagation and _should_collect_any_issue_kinds(
        self,
        _USAGE_DERIVED_ISSUE_KINDS,
    )
    should_run_post_traversal_checks = _should_collect_any_issue_kinds(self, _POST_TRAVERSAL_ISSUE_KINDS)
    should_collect_basepicture_issues = _should_collect_any_issue_kinds(self, _USAGE_VARIABLE_ISSUE_KINDS)
    should_collect_typedef_issues = _should_collect_any_issue_kinds(
        self,
        _TYPEDEF_SCAN_ISSUE_KINDS | _DATATYPE_FIELD_ISSUE_KINDS,
    )
    should_finalize_issues = _should_collect_any_issue_kinds(self, _FINAL_SYNTHESIS_ISSUE_KINDS)
    should_collect_datatype_field_issues = datatype_field_selected

    _maybe_update_status(self, "building root scope")
    _run_timed_phase(self, "root-traversal", self._analyze_root_scope)
    if should_record_display_bindings:
        _maybe_update_status(self, "recording display bindings")
        _run_timed_phase(self, "display-binding-scan", _record_display_bindings)
    if should_analyze_dependency_typedef_usage:
        _maybe_update_status(self, "analyzing dependency typedef usage")
        _run_timed_phase(self, "dependency-typedef-usage", self._analyze_library_dependency_typedef_usage)

    if should_propagate_aliases:
        _maybe_update_status(self, "propagating aliases")
        _run_timed_phase(self, "alias-propagation", _propagate_aliases)
        self._trace("alias-back-propagation", alias_link_count=len(self._alias_links))

    if should_run_post_traversal_checks:
        _maybe_update_status(self, "running post-traversal checks")
        _run_timed_phase(self, "post-traversal-checks", self._run_post_traversal_analyses)

    bp_path = [self.bp.header.name]
    if should_collect_basepicture_issues:
        _maybe_update_status(self, "collecting base picture issues")
        _run_timed_phase(self, "base-picture-issue-scan", lambda: self._collect_basepicture_issues(bp_path))
    if should_collect_typedef_issues:
        _maybe_update_status(self, "collecting typedef issues")
        _run_timed_phase(self, "typedef-scan", self._collect_typedef_issues)

    if should_finalize_issues:
        _maybe_update_status(self, "finalizing findings")
        _run_timed_phase(self, "final-issue-synthesis", _finalize_issues)
    if should_collect_datatype_field_issues:

        def _collect_datatype_field_issues() -> None:
            # Both passes need the same variable inventory. Build it once; the
            # inventory is the expensive part when the dependency closure is
            # large, and each pass only reads it.
            variables = self.iter_variables_for_datatype_field_analysis()
            self._add_unused_datatype_field_issues(variables)
            if hasattr(self, "_add_field_usage_asymmetry_issues"):
                self._add_field_usage_asymmetry_issues(variables)

        _run_timed_phase(self, "datatype-field-scan", _collect_datatype_field_issues)
    if not should_finalize_issues:
        _maybe_update_status(self, "finalizing findings")
    issue_counts = dict(sorted(Counter(issue.kind.value for issue in self._issues).items()))
    self._trace(
        "complete",
        total_issue_count=len(self._issues),
        issue_counts=issue_counts,
        warning_count=len(self._analysis_warnings),
    )

    if self.debug:
        _log_debug_analysis_summary(self, issue_counts)

    return self._issues


reset_analysis_state = _reset_analysis_state


def _is_external_typename(self: VariablesAnalyzer, typename: str) -> bool:
    bp = cast(BasePicture | None, getattr(self, "bp", None))
    if bp is None:
        legacy_index = cast(dict[str, object], getattr(self, "typedef_index", None) or {})
        return identifier_key(typename) not in legacy_index
    wanted = identifier_key(typename)
    return not any(identifier_key(moduletype.name) == wanted for moduletype in (bp.moduletype_defs or []))


def _publish_typedef_parameter_usage(
    self: VariablesAnalyzer,
    mt: ModuleTypeDef,
) -> None:
    """Publish a type's parameter usage sets only when its usage changed."""
    mt_key = typedef_usage_key(mt)
    usage_rows: list[TypedefParameterUsageSnapshot] = []
    for variable in mt.moduleparameters or []:
        usage = self._get_usage(variable)
        usage_rows.append(
            TypedefParameterUsageSnapshot(
                name=identifier_key(variable.name),
                read=usage.read,
                ui_read=usage.ui_read,
                non_ui_read=usage.non_ui_read,
                written=usage.written,
            )
        )
    state = tuple(usage_rows)
    states = self._typedef_parameter_usage_state
    if states.get(mt_key) == state:
        return
    states[mt_key] = state
    used_reads = {row.name for row in state if row.read}
    used_ui_reads = {row.name for row in state if row.ui_read}
    used_non_ui_reads = {row.name for row in state if row.non_ui_read}
    used_writes = {row.name for row in state if row.written}
    self.used_params_by_typedef[mt_key] = used_reads | used_writes
    self.param_reads_by_typedef[mt_key] = used_reads
    self.param_ui_reads_by_typedef[mt_key] = used_ui_reads
    self.param_non_ui_reads_by_typedef[mt_key] = used_non_ui_reads
    self.param_writes_by_typedef[mt_key] = used_writes


def _analyze_typedef(self: VariablesAnalyzer, mt: ModuleTypeDef, path: list[str]) -> None:
    mt_key = typedef_usage_key(mt)
    if mt_key in self._analyzing_typedefs:
        return

    self._analyzing_typedefs.add(mt_key)

    try:
        context = build_typedef_root_context(self, mt, path)

        self._walk_moduledef(mt.moduledef, context, path)
        self._walk_module_code(mt.modulecode, context, path)
        self._walk_submodules(mt.submodules or [], parent_context=context, parent_path=path)
        self._walk_typedef_groupconn(mt, context, path)

        _publish_typedef_parameter_usage(self, mt)
    finally:
        self._analyzing_typedefs.discard(mt_key)


def _usage_has_content(usage: VariableUsage) -> bool:
    """Whether *usage* records any access worth propagating through an alias."""
    return bool(
        usage.read
        or usage.written
        or usage.ui_read
        or usage.non_ui_read
        or usage.field_reads
        or usage.field_writes
        or usage.usage_locations
        or usage.ui_usage_locations
    )


def _apply_alias_back_propagation(self: VariablesAnalyzer) -> None:
    usage_tracker = getattr(self, "usage_tracker", None)
    peek_callable = usage_tracker.peek_usage if isinstance(usage_tracker, UsageTracker) else None
    ordered_links = getattr(self, "_ordered_alias_link_cache", None)
    if ordered_links is None:
        ordered_links = tuple(ordered_alias_links(self._alias_links))
        self._ordered_alias_link_cache = ordered_links
    for parent_var, child_var, field_prefix in ordered_links:
        child_usage = peek_callable(child_var) if peek_callable is not None else self._get_usage(child_var)
        if child_usage is None or not _usage_has_content(child_usage):
            continue
        parent_usage = self._get_usage(parent_var)
        merge_alias_usage = getattr(parent_usage, "merge_alias_usage", None)
        if callable(merge_alias_usage):
            merge_alias_usage(child_usage, field_prefix)
            continue
        ui_keys_getter = getattr(child_usage, "ui_read_location_keys", None)
        ui_read_locations: set[tuple[str, ...]] = (
            cast(set[tuple[str, ...]], ui_keys_getter())
            if callable(ui_keys_getter)
            else {tuple(location) for location in child_usage.ui_usage_locations}
        )

        for field_path, locations in (child_usage.field_reads or {}).items():
            if field_prefix and field_path:
                full_field_path = f"{field_prefix}.{field_path}"
            elif field_prefix:
                full_field_path = field_prefix
            else:
                full_field_path = field_path

            for location in locations:
                parent_usage.mark_field_read(
                    full_field_path,
                    location,
                    ui=tuple(location) in ui_read_locations,
                )

        for field_path, locations in (child_usage.field_writes or {}).items():
            if field_prefix and field_path:
                full_field_path = f"{field_prefix}.{field_path}"
            elif field_prefix:
                full_field_path = field_prefix
            else:
                full_field_path = field_path

            for location in locations:
                parent_usage.mark_field_written(full_field_path, location)

        for location, kind in child_usage.usage_locations or []:
            is_ui_read = tuple(location) in ui_read_locations
            if field_prefix:
                if kind == "read":
                    parent_usage.mark_field_read(field_prefix, location, ui=is_ui_read)
                elif kind == "write":
                    parent_usage.mark_field_written(field_prefix, location)
            else:
                if kind == "read":
                    if is_ui_read:
                        parent_usage.mark_ui_read(location)
                    else:
                        parent_usage.mark_read(location)
                elif kind == "write":
                    parent_usage.mark_written(location)


def _analyze_single_module_with_context(
    self: VariablesAnalyzer,
    mod: _ModuleWithParameters,
    context: ScopeContext,
    path: list[str],
) -> tuple[set[str], set[str], set[str], set[str]]:
    self._walk_moduledef(mod.moduledef, context, path)
    self._walk_module_code(mod.modulecode, context, path)
    self._walk_submodules(mod.submodules or [], parent_context=context, parent_path=path)

    used_reads = {
        identifier_key(variable.name) for variable in (mod.moduleparameters or []) if self._get_usage(variable).read
    }
    used_ui_reads = {
        identifier_key(variable.name) for variable in (mod.moduleparameters or []) if self._get_usage(variable).ui_read
    }
    used_non_ui_reads = {
        identifier_key(variable.name)
        for variable in (mod.moduleparameters or [])
        if self._get_usage(variable).non_ui_read
    }
    used_writes = {
        identifier_key(variable.name) for variable in (mod.moduleparameters or []) if self._get_usage(variable).written
    }
    return used_reads, used_ui_reads, used_non_ui_reads, used_writes


def _analyze_typedef_with_context(
    self: VariablesAnalyzer,
    mt: ModuleTypeDef,
    context: ScopeContext,
    path: list[str],
) -> None:
    mt_key = typedef_usage_key(mt)
    if mt_key in self._analyzing_typedefs:
        return

    self._analyzing_typedefs.add(mt_key)

    try:
        secure_only = getattr(self, "_secure_only_dependency_depth", 0) > 0
        if not secure_only:
            self._walk_moduledef(mt.moduledef, context, path)
        self._walk_module_code(mt.modulecode, context, path)
        self._walk_submodules(mt.submodules or [], parent_context=context, parent_path=path)
        if not secure_only:
            self._walk_typedef_groupconn(mt, context, path)
        if secure_only:
            return

        _publish_typedef_parameter_usage(self, mt)
    finally:
        self._analyzing_typedefs.discard(mt_key)


class VariablesExecutionMixin(Protocol):
    def _run_timed_phase(self: VariablesAnalyzer, phase: str, callback: Callable[[], object]) -> None:
        _run_timed_phase(self, phase, callback)

    def _reset_analysis_state(self: VariablesAnalyzer) -> None:
        _reset_analysis_state(self)

    def _analyze_root_scope(self: VariablesAnalyzer) -> ScopeContext:
        return _analyze_root_scope(self)

    def _run_post_traversal_analyses(self: VariablesAnalyzer) -> None:
        _run_post_traversal_analyses(self)

    def _analyze_library_dependency_typedef_usage(self: VariablesAnalyzer) -> None:
        _analyze_library_dependency_typedef_usage(self)

    def _collect_basepicture_issues(self: VariablesAnalyzer, bp_path: list[str]) -> None:
        _collect_basepicture_issues(self, bp_path)

    def _collect_typedef_issues(self: VariablesAnalyzer) -> None:
        _collect_typedef_issues(self)

    def run(
        self: VariablesAnalyzer,
        apply_alias_back_propagation: bool = True,
        limit_to_module_path: list[str] | None = None,
    ) -> list[VariableIssue]:
        return run(
            self,
            apply_alias_back_propagation=apply_alias_back_propagation,
            limit_to_module_path=limit_to_module_path,
        )

    def _is_external_typename(self: VariablesAnalyzer, typename: str) -> bool:
        return _is_external_typename(self, typename)

    def _analyze_typedef(self: VariablesAnalyzer, mt: ModuleTypeDef, path: list[str]) -> None:
        _analyze_typedef(self, mt, path)

    def _apply_alias_back_propagation(self: VariablesAnalyzer) -> None:
        _apply_alias_back_propagation(self)

    def _analyze_single_module_with_context(
        self: VariablesAnalyzer,
        mod: _ModuleWithParameters,
        context: ScopeContext,
        path: list[str],
    ) -> tuple[set[str], set[str], set[str], set[str]]:
        return _analyze_single_module_with_context(self, mod, context, path)

    def _analyze_typedef_with_context(
        self: VariablesAnalyzer,
        mt: ModuleTypeDef,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        _analyze_typedef_with_context(self, mt, context, path)


analyze_root_scope = _analyze_root_scope
analyze_library_dependency_typedef_usage = _analyze_library_dependency_typedef_usage
analyze_single_module_with_context = _analyze_single_module_with_context
analyze_typedef = _analyze_typedef
analyze_typedef_with_context = _analyze_typedef_with_context
apply_alias_back_propagation = _apply_alias_back_propagation
collect_basepicture_issues = _collect_basepicture_issues
collect_typedef_issues = _collect_typedef_issues
is_external_typename = _is_external_typename
run_timed_phase = _run_timed_phase
run_post_traversal_analyses = _run_post_traversal_analyses

__all__ = [
    "VariablesExecutionMixin",
    "analyze_library_dependency_typedef_usage",
    "analyze_root_scope",
    "analyze_single_module_with_context",
    "analyze_typedef",
    "analyze_typedef_with_context",
    "apply_alias_back_propagation",
    "collect_basepicture_issues",
    "collect_typedef_issues",
    "is_external_typename",
    "run",
    "run_post_traversal_analyses",
    "run_timed_phase",
]
