"""Issue collection helpers for the variable usage analyzer."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, cast

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    LeafExpansionIssue,
    LeafIssueKind,
    ModuleTypeDef,
    ModuleTypeInstance,
    RecordGraph,
    RecordType,
    ScalarDatatype,
    SingleModule,
    SourceSpan,
    Variable,
)

from ...config.analysis import (
    fan_in_out_threshold,
    magic_number_allowed_values,
    magic_number_ignore_below,
)
from ...models._variable_issues import (
    DECLARATION_ROLE_LOCAL_VARIABLE,
    DECLARATION_ROLE_MODULE_PARAMETER,
    DeclarationRole,
)
from ...models.usage import VariableUsage
from ...reporting.variables_report import (
    FieldNeverReadIssue,
    FieldReadOnlyIssue,
    GlobalScopeMinimizationIssue,
    HiddenGlobalCouplingIssue,
    HighFanInOutIssue,
    IssueKind,
    MagicNumberIssue,
    UnusedDatatypeFieldIssue,
    UnusedDatatypeIssue,
)
from ...resolution import (
    AccessEvent,
    AccessKind,
    AmbiguousRecordInfo,
    expand_leaf_paths_for,
    resolve_record_type,
)
from ...resolution import resolve_moduletype_def_strict as _resolve_moduletype_def_strict
from ...utils.casefolding import identifier_key
from ._datatype_leaf_index import LeafPathIndex
from ._variable_module_issue_scan import collect_issues_from_module
from ._variables_contracts import should_collect_issue_kind as _should_collect_issue_kind

if TYPE_CHECKING:
    from . import VariablesAnalyzer

__all__ = [
    "VariablesIssueCollectionMixin",
    "_add_field_usage_asymmetry_issues",
    "_add_global_scope_minimization_issues",
    "_add_hidden_global_coupling_issues",
    "_add_high_fan_in_out_issues",
    "_add_magic_number_issue",
    "_add_unused_datatype_field_issues",
    "_build_moduletype_variable_access_summaries",
    "_build_root_variable_access_summaries",
    "_collect_issues_from_module",
    "_is_exempt_magic_number",
    "iter_variables_for_datatype_field_analysis",
]


def _default_resolve_moduletype_def_strict(
    base_picture: BasePicture,
    moduletype_name: str,
    *,
    current_library: str | None = None,
    current_file: str | None = None,
    unavailable_libraries: object | None = None,
    moduletype_index: object | None = None,
    library_dependencies: object | None = None,
    source_dependencies: object | None = None,
    respect_privacy: bool = True,
) -> ModuleTypeDef:
    return _resolve_moduletype_def_strict(
        base_picture,
        moduletype_name,
        current_library=current_library,
        current_file=current_file,
        unavailable_libraries=unavailable_libraries,
        moduletype_index=moduletype_index,
        library_dependencies=library_dependencies,
        source_dependencies=source_dependencies,
        respect_privacy=respect_privacy,
    )


resolve_moduletype_def_strict = _default_resolve_moduletype_def_strict


def _empty_access_by_module() -> dict[tuple[str, ...], set[AccessKind]]:
    return {}


def _empty_display_paths() -> dict[tuple[str, ...], tuple[str, ...]]:
    return {}


def _empty_module_key_set() -> set[tuple[str, ...]]:
    return set()


@dataclass
class _RootVariableAccessSummary:
    access_by_module: dict[tuple[str, ...], set[AccessKind]] = field(default_factory=_empty_access_by_module)
    display_paths: dict[tuple[str, ...], tuple[str, ...]] = field(default_factory=_empty_display_paths)
    reader_modules: set[tuple[str, ...]] = field(default_factory=_empty_module_key_set)
    writer_modules: set[tuple[str, ...]] = field(default_factory=_empty_module_key_set)
    access_module_keys: set[tuple[str, ...]] = field(default_factory=_empty_module_key_set)
    has_root_level_access: bool = False


def _iter_access_graph_by_path_items(
    self: VariablesAnalyzer,
) -> list[tuple[tuple[str, ...], list[AccessEvent]]]:
    indexed_events = getattr(self.access_graph, "by_path_key", None)
    if isinstance(indexed_events, dict):
        return list(cast(dict[tuple[str, ...], list[AccessEvent]], indexed_events).items())

    fallback_index: dict[tuple[str, ...], list[AccessEvent]] = {}
    for event in getattr(self.access_graph, "events", ()):
        typed_event = cast(AccessEvent, event)
        fallback_index.setdefault(typed_event.canonical_path.key(), []).append(typed_event)
    return list(fallback_index.items())


def _events_for_declaration(events: list[AccessEvent], variable_id: int) -> list[AccessEvent]:
    """Accesses that resolved to this declaration.

    Only a real access event carries declaration identity. Test doubles and
    older path-only events keep the path-based behavior.
    """
    return [event for event in events if event.declaration_id is None or event.declaration_id == variable_id]


def _record_access_event(
    summary: _RootVariableAccessSummary,
    event: AccessEvent,
    *,
    label_start: int,
) -> None:
    display_path = tuple(str(segment) for segment in event.use_module_path)
    relative_path = display_path[label_start:]
    if not relative_path:
        summary.has_root_level_access = True
        return

    module_key = tuple(identifier_key(segment) for segment in relative_path)
    summary.access_module_keys.add(module_key)
    summary.display_paths.setdefault(module_key, relative_path)
    summary.access_by_module.setdefault(module_key, set()).add(event.kind)
    if event.kind is AccessKind.READ:
        summary.reader_modules.add(module_key)
    elif event.kind is AccessKind.WRITE:
        summary.writer_modules.add(module_key)


def _build_root_variable_access_summaries(
    self: VariablesAnalyzer,
) -> dict[str, _RootVariableAccessSummary]:
    state = self
    cache_token = (id(self.access_graph), len(getattr(self.access_graph, "events", ())))
    cached_token = cast(tuple[int, int] | None, getattr(state, "_root_variable_access_summary_cache_token", None))
    cached_summaries = cast(
        dict[str, _RootVariableAccessSummary],
        getattr(state, "_root_variable_access_summary_cache", {}),
    )
    if cached_token == cache_token:
        return cached_summaries

    root_key = identifier_key(self.bp.header.name)
    root_variables = {identifier_key(variable.name): variable for variable in self.bp.localvariables or []}
    summaries: dict[str, _RootVariableAccessSummary] = {}

    for path_key, events in _iter_access_graph_by_path_items(self):
        if len(path_key) < 2 or path_key[0] != root_key:
            continue

        variable_key = path_key[1]
        variable = root_variables.get(variable_key)
        if variable is None:
            continue

        # A path segment is not identity. A submodule named like a global can
        # produce a canonical path under the same key, so require the access to
        # name this declaration. Older/manual events without identity keep the
        # path-based behavior.
        matching = _events_for_declaration(events, id(variable))
        if not matching:
            continue

        summary = summaries.setdefault(variable_key, _RootVariableAccessSummary())
        for event in matching:
            _record_access_event(summary, event, label_start=1)

    state._root_variable_access_summary_cache_token = cache_token
    state._root_variable_access_summary_cache = summaries
    return summaries


def _build_moduletype_variable_access_summaries(  # noqa: PLR0915
    self: VariablesAnalyzer,
) -> list[tuple[tuple[str, ...], Variable, _RootVariableAccessSummary, DeclarationRole]]:
    """Fan-in/out summaries for root-owned module-type local variables.

    A library's largest shared state usually lives in a module type, not in the
    base picture. Each concrete instantiation contributes its own summary, so a
    finding is reported at an instance that actually contains the accesses.
    Accesses made while the type body is analyzed under its ``TypeDef:`` path
    are shared by every instantiation and are counted for each of them.
    """
    moduletype_variables: dict[int, Variable] = {}
    moduletype_parameter_ids: set[int] = set()
    for moduletype in self.bp.moduletype_defs or []:
        if not self._is_from_root_origin(
            getattr(moduletype, "origin_file", None),
            getattr(moduletype, "origin_lib", None),
        ):
            continue
        for variable in moduletype.moduleparameters or []:
            moduletype_variables[id(variable)] = variable
            moduletype_parameter_ids.add(id(variable))
        for variable in moduletype.localvariables or []:
            moduletype_variables[id(variable)] = variable
    if not moduletype_variables:
        return []

    locals_by_context: dict[tuple[str, ...], dict[str, Variable]] = {}
    display_by_context: dict[tuple[str, ...], tuple[str, ...]] = {}
    typedef_body_contexts: set[tuple[str, ...]] = set()
    concrete_contexts_by_variable: dict[int, list[tuple[str, ...]]] = {}
    typedef_contexts_by_variable: dict[int, list[tuple[str, ...]]] = {}
    for module_path, context in self.contexts_by_module_path.items():
        context_key = tuple(identifier_key(str(segment)) for segment in module_path)
        local_names: dict[str, Variable] = {}
        for variable in getattr(context, "env", {}).values():
            if id(variable) in moduletype_variables and getattr(variable, "name", None):
                local_names[identifier_key(str(variable.name))] = variable
        if not local_names:
            continue
        display_path = tuple(str(segment) for segment in module_path)
        locals_by_context[context_key] = local_names
        display_by_context[context_key] = display_path
        is_typedef_body = bool(display_path) and display_path[-1].startswith("TypeDef:")
        if is_typedef_body:
            typedef_body_contexts.add(context_key)
        for variable in local_names.values():
            target = typedef_contexts_by_variable if is_typedef_body else concrete_contexts_by_variable
            target.setdefault(id(variable), []).append(context_key)

    # A concrete instance owns its finding. Only a type that has no concrete
    # instance falls back to its declaration path.
    target_contexts_by_variable: dict[int, list[tuple[str, ...]]] = {}
    for variable_id, contexts in concrete_contexts_by_variable.items():
        target_contexts_by_variable[variable_id] = contexts
    for variable_id, contexts in typedef_contexts_by_variable.items():
        target_contexts_by_variable.setdefault(variable_id, contexts)

    summaries: dict[tuple[tuple[str, ...], int], _RootVariableAccessSummary] = {}
    template_by_variable: dict[int, _RootVariableAccessSummary] = {}
    variables: dict[int, Variable] = {}
    for path_key, events in _iter_access_graph_by_path_items(self):
        # The local variable sits immediately after its module-instance path.
        # Try the longest context first so a nested type is not attributed to
        # an outer module with a local of the same name.
        for split in range(len(path_key) - 1, 0, -1):
            context_key = path_key[:split]
            context_locals = locals_by_context.get(context_key)
            if context_locals is None:
                continue
            variable = context_locals.get(path_key[split])
            if variable is None:
                continue
            variable_id = id(variable)
            variables[variable_id] = variable
            matching = _events_for_declaration(events, variable_id)
            if not matching:
                break
            if context_key in typedef_body_contexts:
                target_contexts = target_contexts_by_variable[variable_id]
            else:
                target_contexts = [context_key]
            template = template_by_variable.get(variable_id)
            if template is None:
                template = _RootVariableAccessSummary()
                template_by_variable[variable_id] = template
            for event in matching:
                _record_access_event(template, event, label_start=split)
            for target_context in target_contexts:
                summaries[(target_context, variable_id)] = template
            break

    return [
        (
            display_by_context[context_key],
            variables[variable_id],
            summary,
            DECLARATION_ROLE_MODULE_PARAMETER
            if variable_id in moduletype_parameter_ids
            else DECLARATION_ROLE_LOCAL_VARIABLE,
        )
        for (context_key, variable_id), summary in summaries.items()
    ]


type _DatatypeStateKey = tuple[str, str]


def _empty_prefix_set() -> set[str]:
    return set()


@dataclass(frozen=True, slots=True)
class _DatatypeFieldVariable:
    """One in-scope variable plus the library that declares it."""

    path: list[str]
    variable: Variable
    role: str
    root_owned: bool
    library: str | None = None


@dataclass(slots=True)
class _DatatypeDefinitionState:
    """Field-usage state for one datatype definition across the analyzed target."""

    datatype_name: str
    module_path: tuple[str, ...]
    index: LeafPathIndex
    library: str | None = None
    accessed_prefixes: set[str] = field(default_factory=_empty_prefix_set)
    has_whole_access: bool = False
    externally_open: bool = False


def _datatype_state_key(name: str, library: str | None) -> _DatatypeStateKey:
    return (identifier_key(library or ""), identifier_key(name))


def _find_datatype_state(
    states: dict[_DatatypeStateKey, _DatatypeDefinitionState],
    name: str,
    library: str | None,
    *,
    on_ambiguity: Callable[[AmbiguousRecordInfo], None] | None = None,
) -> _DatatypeDefinitionState | None:
    """Find a datatype definition's state, preferring the caller's library.

    When the caller's library does not decide and several definitions share the
    name, there is no state to attribute usage to. ``on_ambiguity`` reports
    that once per type instead of letting the usage disappear silently.
    """
    exact = states.get(_datatype_state_key(name, library))
    if exact is not None:
        return exact
    name_key = identifier_key(name)
    candidates = [state for (_library, key), state in states.items() if key == name_key]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1 and on_ambiguity is not None:
        on_ambiguity(AmbiguousRecordInfo(name, tuple(state.library for state in candidates)))
    return None


type _NestedDatatypeStep = tuple[str, str | None, str]
type _RecordTypeCache = tuple[object, dict[tuple[str, str], RecordType | None]]
type _NestedStepsCache = tuple[object, dict[tuple[str, str, tuple[str, ...]], tuple[_NestedDatatypeStep, ...]]]


def _resolve_record_type_cached(
    self: VariablesAnalyzer,
    record_graph: object,
    type_name: str,
    library: str | None,
) -> RecordType | None:
    cache: _RecordTypeCache | None = cast(_RecordTypeCache | None, getattr(self, "_datatype_record_type_cache", None))
    if cache is None or cache[0] is not record_graph:
        cache = (record_graph, {})
        self._datatype_record_type_cache = cache
    key = (identifier_key(type_name), identifier_key(library or ""))
    entries = cache[1]
    if key in entries:
        return entries[key]
    resolved = cast(
        RecordType | None,
        resolve_record_type(
            record_graph,
            type_name,
            library=library,
            on_ambiguity=self._warn_ambiguous_record,
        ),
    )
    entries[key] = resolved
    return resolved


def _nested_datatype_steps(
    self: VariablesAnalyzer,
    record_graph: object,
    datatype: ScalarDatatype | str,
    segments: list[str],
    library: str | None,
) -> tuple[_NestedDatatypeStep, ...]:
    cache: _NestedStepsCache | None = cast(
        _NestedStepsCache | None, getattr(self, "_datatype_nested_steps_cache", None)
    )
    if cache is None or cache[0] is not record_graph:
        cache = (record_graph, {})
        self._datatype_nested_steps_cache = cache
    key = (
        identifier_key(str(datatype)),
        identifier_key(library or ""),
        tuple(identifier_key(segment) for segment in segments),
    )
    entries = cache[1]
    cached = entries.get(key)
    if cached is not None:
        return cached

    steps: list[_NestedDatatypeStep] = []
    current_type: ScalarDatatype | str = datatype
    current_library = library
    for index, segment in enumerate(segments):
        if isinstance(current_type, ScalarDatatype):
            break
        record_type = _resolve_record_type_cached(self, record_graph, str(current_type), current_library)
        if record_type is None:
            break
        field_def = record_type.field(segment)
        if field_def is None:
            break
        current_type = field_def.datatype
        current_library = record_type.owner.library
        if isinstance(current_type, ScalarDatatype):
            break
        remaining_path = ".".join(segments[index + 1 :])
        steps.append((str(current_type), current_library, remaining_path))
    result = tuple(steps)
    entries[key] = result
    return result


def _record_nested_datatype_access(
    self: VariablesAnalyzer,
    datatype_state: dict[_DatatypeStateKey, _DatatypeDefinitionState],
    variable: Variable,
    field_path: str,
    library: str | None = None,
) -> None:
    """Attribute a nested record access to the datatype that owns the field.

    ``library`` is the referencing scope's library. The parser ``Variable``
    carries no declaration library, so it cannot override it.
    """
    segments = [segment for segment in field_path.split(".") if segment]
    if not segments:
        return
    record_graph = getattr(self, "record_graph", None) or getattr(self, "type_graph", None)
    if record_graph is None:
        return

    for datatype_name, nested_library, remaining_path in _nested_datatype_steps(
        self,
        record_graph,
        variable.datatype,
        segments,
        library,
    ):
        state = _find_datatype_state(
            datatype_state,
            datatype_name,
            nested_library,
            on_ambiguity=self._warn_ambiguous_record,
        )
        if state is None:
            continue
        if remaining_path:
            state.accessed_prefixes.add(identifier_key(remaining_path))
        else:
            state.has_whole_access = True


@dataclass(slots=True)
class _DatatypeFieldUsage:
    """Field usage aggregated across every instance of one datatype."""

    index: LeafPathIndex
    read_mask: int = 0
    write_mask: int = 0


@dataclass(frozen=True, slots=True)
class _InstanceFieldUsage:
    """One variable instance's field usage, kept for issue emission."""

    path: tuple[str, ...]
    variable: Variable
    role: str
    has_whole_read: bool
    has_whole_write: bool
    read_mask: int
    write_mask: int
    library: str | None = None


def _leaf_index(
    self: VariablesAnalyzer,
    datatype_text: str,
    library: str | None = None,
) -> LeafPathIndex:
    """Return the shared leaf index for one datatype definition.

    ``library`` selects the layout when two libraries declare the same record
    name. An undecidable name has no known layout, so the index stays empty
    and the ambiguity is reported once per type.
    """
    cache: dict[tuple[str, str], tuple[RecordGraph, LeafPathIndex]] | None = getattr(
        self, "datatype_leaf_index_cache", None
    )
    if cache is None:
        cache = {}
        self.datatype_leaf_index_cache = cache

    key = (identifier_key(library or ""), identifier_key(datatype_text))
    record_graph = getattr(self, "record_graph", None) or getattr(self, "type_graph", None)
    if record_graph is None:
        return LeafPathIndex.empty()
    cached = cache.get(key)
    if cached is not None and cached[0] is record_graph:
        return cached[1]

    def _on_issue(issue: LeafExpansionIssue) -> None:
        if issue.kind is LeafIssueKind.AMBIGUOUS_RECORD:
            self._warn_ambiguous_record(
                AmbiguousRecordInfo(
                    issue.record or datatype_text,
                    tuple(candidate.library for candidate in issue.candidates),
                )
            )

    leaf_paths = expand_leaf_paths_for(
        record_graph,
        datatype_text,
        library=library,
        on_issue=_on_issue,
    )
    index = LeafPathIndex.from_paths(".".join(field_path) for field_path in leaf_paths if field_path)
    cache[key] = (record_graph, index)
    return index


def _has_whole_record_access(usage: VariableUsage, kind: str) -> bool:
    if kind == "read" and getattr(usage, "whole_read", False):
        return True
    if kind == "write" and getattr(usage, "whole_write", False):
        return True
    return any(access_kind == kind for _, access_kind in usage.usage_locations)


def _add_field_usage_asymmetry_issues(
    self: VariablesAnalyzer,
    variables: list[_DatatypeFieldVariable] | None = None,
) -> None:
    collect_field_read_only = _should_collect_issue_kind(self, IssueKind.FIELD_READ_ONLY)
    collect_field_never_read = _should_collect_issue_kind(self, IssueKind.FIELD_NEVER_READ)
    if not collect_field_read_only and not collect_field_never_read:
        return

    datatype_usage: dict[_DatatypeStateKey, _DatatypeFieldUsage] = {}
    instances: list[_InstanceFieldUsage] = []
    for entry in variables if variables is not None else iter_variables_for_datatype_field_analysis(self):
        variable = entry.variable
        if isinstance(variable.datatype, ScalarDatatype):
            continue

        datatype_key = _datatype_state_key(variable.datatype_text, entry.library)
        state = datatype_usage.get(datatype_key)
        if state is None:
            index = _leaf_index(self, variable.datatype_text, entry.library)
            if not index.leaf_keys:
                continue
            state = _DatatypeFieldUsage(index=index)
            datatype_usage[datatype_key] = state

        usage = self.get_usage(variable)
        read_mask, has_whole_field_read = state.index.match(usage.field_reads or ())
        write_mask, has_whole_field_write = state.index.match(usage.field_writes or ())
        state.read_mask |= read_mask
        state.write_mask |= write_mask
        # Dependency typedef bodies contribute usage evidence above, but a
        # finding belongs to the analyzed target only.
        if not entry.root_owned:
            continue
        instances.append(
            _InstanceFieldUsage(
                path=tuple(entry.path),
                variable=variable,
                role=entry.role,
                has_whole_read=has_whole_field_read or _has_whole_record_access(usage, "read"),
                has_whole_write=has_whole_field_write or _has_whole_record_access(usage, "write"),
                read_mask=read_mask,
                write_mask=write_mask,
                library=entry.library,
            )
        )

    for instance in instances:
        # Module parameters are contract values: a read-only field is an input
        # and a write-only field is an output consumed by the parent.
        if instance.role == "moduleparameter":
            continue
        state = datatype_usage[_datatype_state_key(instance.variable.datatype_text, instance.library)]
        if collect_field_read_only and not instance.has_whole_write:
            _emit_field_issues(self, IssueKind.FIELD_READ_ONLY, instance, state)
        if collect_field_never_read and not instance.has_whole_read:
            _emit_field_issues(self, IssueKind.FIELD_NEVER_READ, instance, state)


def _emit_field_issues(
    self: VariablesAnalyzer,
    kind: IssueKind,
    instance: _InstanceFieldUsage,
    state: _DatatypeFieldUsage,
) -> None:
    if kind is IssueKind.FIELD_READ_ONLY:
        candidate_mask = instance.read_mask & ~state.write_mask
    else:
        candidate_mask = instance.write_mask & ~state.read_mask
    if not candidate_mask:
        return

    leaf_items: list[tuple[str, str]] = []
    while candidate_mask:
        lowest = candidate_mask & -candidate_mask
        position = lowest.bit_length() - 1
        candidate_mask ^= lowest
        leaf_items.append((state.index.leaf_keys[position], state.index.leaf_paths[position]))

    for _leaf_key, leaf_path in sorted(leaf_items):
        if kind is IssueKind.FIELD_READ_ONLY and _is_const_field(self, instance.variable, leaf_path, instance.library):
            continue
        if kind is IssueKind.FIELD_READ_ONLY:
            self.append_issue(
                FieldReadOnlyIssue(
                    module_path=list(instance.path),
                    variable=instance.variable,
                    role=instance.role,
                    declaration_role=DECLARATION_ROLE_LOCAL_VARIABLE,
                    field_path=leaf_path,
                )
            )
        else:
            self.append_issue(
                FieldNeverReadIssue(
                    module_path=list(instance.path),
                    variable=instance.variable,
                    role=instance.role,
                    declaration_role=DECLARATION_ROLE_LOCAL_VARIABLE,
                    field_path=leaf_path,
                )
            )


def _is_const_field(
    self: VariablesAnalyzer,
    variable: Variable,
    field_path: str,
    library: str | None = None,
) -> bool:
    if variable.const:
        return True
    datatype = variable.datatype
    for segment in field_path.split("."):
        if isinstance(datatype, ScalarDatatype):
            return False
        record_graph = getattr(self, "record_graph", None) or getattr(self, "type_graph", None)
        if record_graph is None:
            return False
        record = _resolve_record_type_cached(self, record_graph, str(datatype), library)
        definition = record.field(segment) if record is not None else None
        if record is None or definition is None:
            return False
        if definition.const:
            return True
        datatype = definition.datatype
        library = record.owner.library
    return False


def _typedef_root_ownership(self: VariablesAnalyzer) -> dict[str, bool]:
    """Map each typedef name to whether some definition belongs to the target.

    Built once per pass: scanning every merged typedef for every context would
    be quadratic on a large project, and the merged list holds every dependency
    type.
    """
    ownership: dict[str, bool] = {}
    for mt in self.bp.moduletype_defs or []:
        key = identifier_key(mt.name)
        owned = self.is_from_root_origin(getattr(mt, "origin_file", None), getattr(mt, "origin_lib", None))
        ownership[key] = ownership.get(key, False) or owned
    return ownership


def _typedef_path_is_root_owned(path: list[str], ownership: dict[str, bool]) -> bool:
    """Whether every typedef named in *path* belongs to the analyzed target.

    Variables reached through a scope context carry no origin of their own, so
    the enclosing ``TypeDef:`` segment is the only evidence available.
    """
    for segment in path:
        if segment.startswith("TypeDef:") and not ownership.get(identifier_key(segment.removeprefix("TypeDef:")), True):
            return False
    return True


def iter_variables_for_datatype_field_analysis(
    self: VariablesAnalyzer,
) -> list[_DatatypeFieldVariable]:
    """Collect each in-scope variable once with the module path that owns it.

    Paths are shared between variables declared in the same module. Callers only
    read them, and issue construction copies the path, so one list per module
    replaces one list per variable on projects with tens of thousands of
    declarations.
    """
    variables: list[_DatatypeFieldVariable] = []
    seen_variable_ids: set[int] = set()

    def _append_variable(
        path: list[str],
        variable: Variable,
        role: str,
        root_owned: bool,
        library: str | None,
    ) -> None:
        variable_id = id(variable)
        if variable_id in seen_variable_ids:
            return
        seen_variable_ids.add(variable_id)
        variables.append(
            _DatatypeFieldVariable(
                path=path,
                variable=variable,
                role=role,
                root_owned=root_owned,
                library=library,
            )
        )

    bp_path = [self.bp.header.name]
    root_library = getattr(self.bp, "origin_lib", None)
    for variable in self.bp.localvariables or []:
        _append_variable(bp_path, variable, "localvariable", True, root_library)

    def _collect_from_module(
        mod: SingleModule | FrameModule | ModuleTypeInstance,
        path: list[str],
        library: str | None,
    ) -> None:
        if isinstance(mod, SingleModule):
            my_path = [*path, mod.header.name]
            for variable in mod.moduleparameters or []:
                _append_variable(my_path, variable, "moduleparameter", True, library)
            for variable in mod.localvariables or []:
                _append_variable(my_path, variable, "localvariable", True, library)
            for child in mod.submodules or []:
                _collect_from_module(child, my_path, library)
        elif isinstance(mod, FrameModule):
            my_path = [*path, mod.header.name]
            for child in mod.submodules or []:
                _collect_from_module(child, my_path, library)

    for mod in self.bp.submodules or []:
        _collect_from_module(mod, bp_path, root_library)

    if self.limit_to_module_path is None:
        for mt in self.bp.moduletype_defs or []:
            root_owned = self.is_from_root_origin(
                getattr(mt, "origin_file", None),
                getattr(mt, "origin_lib", None),
            )
            if not root_owned and not (self.analyzed_target_is_library and self.include_dependency_moduletype_usage):
                continue
            td_path = [self.bp.header.name, f"TypeDef:{mt.name}"]
            typedef_library = getattr(mt, "origin_lib", None) or root_library
            for variable in mt.moduleparameters or []:
                _append_variable(td_path, variable, "moduleparameter", root_owned, typedef_library)
            for variable in mt.localvariables or []:
                _append_variable(td_path, variable, "localvariable", root_owned, typedef_library)

    typedef_ownership = _typedef_root_ownership(self)
    for module_path, context in self.contexts_by_module_path.items():
        path = list(module_path)
        path_is_root_owned = _typedef_path_is_root_owned(path, typedef_ownership)
        context_library = getattr(context, "current_library", None) or root_library
        moduleparameter_keys = set(getattr(context, "moduleparameter_keys", ()))
        param_mapping_keys = set(getattr(context, "param_mappings", {}).keys())
        for variable_name, variable in getattr(context, "env", {}).items():
            role = (
                "moduleparameter"
                if variable_name in moduleparameter_keys or variable_name in param_mapping_keys
                else "localvariable"
            )
            # A parser Variable carries no origin of its own; the scope path is
            # the only evidence of which target declares it.
            root_owned = path_is_root_owned
            _append_variable(path, variable, role, root_owned, context_library)

    return variables


def _datatype_field_variables(self: VariablesAnalyzer) -> list[_DatatypeFieldVariable]:
    return iter_variables_for_datatype_field_analysis(self)


def _add_unused_datatype_field_issues(
    self: VariablesAnalyzer,
    variables: list[_DatatypeFieldVariable] | None = None,
) -> None:
    datatype_state: dict[_DatatypeStateKey, _DatatypeDefinitionState] = {}

    for datatype in self.bp.datatype_defs or []:
        if not self.is_from_root_origin(datatype.origin_file, datatype.origin_lib):
            continue
        library = datatype.origin_lib or getattr(self.bp, "origin_lib", None)
        index = _leaf_index(self, datatype.name, library)
        if not index.leaf_keys:
            continue
        datatype_state.setdefault(
            _datatype_state_key(datatype.name, library),
            _DatatypeDefinitionState(
                datatype_name=datatype.name,
                module_path=(self.bp.header.name, f"DataType:{datatype.name}"),
                index=index,
                library=library,
            ),
        )

    if not datatype_state:
        return

    for entry in variables if variables is not None else _datatype_field_variables(self):
        variable = entry.variable
        if isinstance(variable.datatype, ScalarDatatype):
            continue

        state = _find_datatype_state(
            datatype_state,
            variable.datatype_text,
            entry.library,
            on_ambiguity=self._warn_ambiguous_record,
        )
        if state is None:
            continue

        if (
            self.analyzed_target_is_library
            and entry.root_owned
            and entry.role == "moduleparameter"
            and any(segment.startswith("TypeDef:") for segment in entry.path)
        ):
            state.externally_open = True

        usage = self.get_usage(variable)
        if getattr(usage, "whole_read", False) or getattr(usage, "whole_write", False) or usage.usage_locations:
            state.has_whole_access = True

        for field_path in list((usage.field_reads or {}).keys()) + list((usage.field_writes or {}).keys()):
            normalized = ".".join(segment for segment in field_path.split(".") if segment)
            if normalized:
                state.accessed_prefixes.add(identifier_key(normalized))
                _record_nested_datatype_access(self, datatype_state, variable, normalized, entry.library)

    collect_unused_datatype = _should_collect_issue_kind(self, IssueKind.UNUSED_DATATYPE)
    for state in datatype_state.values():
        if state.externally_open or state.has_whole_access:
            continue
        if not state.accessed_prefixes:
            # A datatype nothing touches is one finding for the definition,
            # not one finding per field: the field list would only repeat the
            # same "this record is dead" fact.
            if collect_unused_datatype:
                self.append_issue(
                    UnusedDatatypeIssue(
                        module_path=list(state.module_path),
                        datatype_name=state.datatype_name,
                        role="datatype",
                    )
                )
            continue

        unused_mask = state.index.all_mask & ~state.index.mask_for_prefixes(state.accessed_prefixes)
        unused_paths: list[str] = []
        while unused_mask:
            lowest = unused_mask & -unused_mask
            position = lowest.bit_length() - 1
            unused_mask ^= lowest
            unused_paths.append(state.index.leaf_paths[position])

        for leaf_path in sorted(unused_paths):
            self.append_issue(
                UnusedDatatypeFieldIssue(
                    module_path=list(state.module_path),
                    datatype_name=state.datatype_name,
                    field_path=leaf_path,
                    role="datatype field",
                )
            )


def _add_hidden_global_coupling_issues(self: VariablesAnalyzer) -> None:
    if self.analyzed_target_is_library:
        self.trace("hidden-global-coupling-scan", added_issue_count=0)
        return

    added_issue_count = 0
    summaries = _build_root_variable_access_summaries(self)

    for variable in self.bp.localvariables or []:
        summary = summaries.get(identifier_key(variable.name))
        if summary is None:
            continue

        # Scope minimization is the more actionable finding for this
        # declaration. Do not repeat the same design problem as coupling.
        if id(variable) in self._root_design_signal_ids:
            continue

        if len(summary.access_by_module) < 2:
            continue

        if not any(AccessKind.WRITE in kinds for kinds in summary.access_by_module.values()):
            continue

        module_summaries: list[str] = []
        for module_key in sorted(summary.access_by_module):
            kinds = summary.access_by_module[module_key]
            labels = "/".join(kind.value for kind in sorted(kinds, key=lambda kind: kind.value))
            display_path = summary.display_paths.get(module_key, module_key)
            module_summaries.append(f"{'.'.join(display_path)} ({labels})")

        self.append_issue(
            HiddenGlobalCouplingIssue(
                module_path=[self.bp.header.name],
                variable=variable,
                role=("hidden global coupling across modules: " + ", ".join(module_summaries)),
            )
        )
        self._root_design_signal_ids.add(id(variable))
        added_issue_count += 1

    self.trace("hidden-global-coupling-scan", added_issue_count=added_issue_count)


def _fan_in_out_role(
    summary: _RootVariableAccessSummary,
    *,
    threshold: int,
) -> str:
    role_parts: list[str] = []
    if len(summary.reader_modules) >= threshold:
        role_parts.append(f"high fan-in with {len(summary.reader_modules)} readers")
    if len(summary.writer_modules) >= threshold:
        role_parts.append(f"high fan-out with {len(summary.writer_modules)} writers")
    return "; ".join(role_parts)


def _add_high_fan_in_out_issues(self: VariablesAnalyzer) -> None:
    threshold = fan_in_out_threshold(getattr(self, "_config", None))
    added_issue_count = 0
    summaries = _build_root_variable_access_summaries(self)

    for variable in self.bp.localvariables or []:
        summary = summaries.get(identifier_key(variable.name))
        if summary is None:
            continue

        if id(variable) in self._root_design_signal_ids:
            continue

        role = _fan_in_out_role(summary, threshold=threshold)
        if not role:
            continue

        self.append_issue(
            HighFanInOutIssue(
                module_path=[self.bp.header.name],
                variable=variable,
                role=role,
                declaration_role=DECLARATION_ROLE_LOCAL_VARIABLE,
            )
        )
        added_issue_count += 1

    for context_path, variable, summary, declaration_role in _build_moduletype_variable_access_summaries(self):
        role = _fan_in_out_role(summary, threshold=threshold)
        if not role:
            continue

        self.append_issue(
            HighFanInOutIssue(
                module_path=list(context_path),
                variable=variable,
                role=role,
                declaration_role=declaration_role,
            )
        )
        added_issue_count += 1

    self.trace("high-fan-in-out-scan", added_issue_count=added_issue_count)


def _add_global_scope_minimization_issues(self: VariablesAnalyzer) -> None:
    if self.analyzed_target_is_library:
        self.trace("global-scope-minimization-scan", added_issue_count=0)
        return

    added_issue_count = 0
    summaries = _build_root_variable_access_summaries(self)

    for variable in self.bp.localvariables or []:
        summary = summaries.get(identifier_key(variable.name))
        if summary is None or summary.has_root_level_access:
            continue

        if not summary.access_module_keys:
            continue

        common_prefix = list(next(iter(summary.access_module_keys)))
        for module_key in summary.access_module_keys:
            shared_len = 0
            while (
                shared_len < len(common_prefix)
                and shared_len < len(module_key)
                and common_prefix[shared_len] == module_key[shared_len]
            ):
                shared_len += 1
            common_prefix = common_prefix[:shared_len]
            if not common_prefix:
                break

        if not common_prefix:
            continue

        candidate_scope = _display_for_prefix(summary, tuple(common_prefix))
        access_summaries = [
            ".".join(summary.display_paths.get(module_key, module_key))
            for module_key in sorted(summary.access_module_keys)
        ]

        self.append_issue(
            GlobalScopeMinimizationIssue(
                module_path=[self.bp.header.name],
                variable=variable,
                role=(
                    f"global scope can be reduced to module subtree {candidate_scope}: " + ", ".join(access_summaries)
                ),
            )
        )
        self._root_design_signal_ids.add(id(variable))
        added_issue_count += 1

    self.trace(
        "global-scope-minimization-scan",
        added_issue_count=added_issue_count,
    )


def _display_for_prefix(
    summary: _RootVariableAccessSummary,
    prefix: tuple[str, ...],
) -> str:
    """The declared spelling of a common module-path prefix.

    ``display_paths`` only holds full access keys, so the common prefix of
    several children may not be a key. Take the prefix from any full access
    path that starts with it instead of falling back to the folded key.
    """
    for module_key, display_path in summary.display_paths.items():
        if module_key[: len(prefix)] == prefix:
            return ".".join(display_path[: len(prefix)])
    return ".".join(prefix)


def _is_exempt_magic_number(value: int | float, config: Mapping[str, object] | None) -> bool:
    """Whether a literal is structural rather than a magic number.

    Zero is always exempt. Other integers are exempt when their magnitude is
    below the configured threshold or the exact value is listed as a known
    constant. A non-zero float literal is meaningful on its own, so it is
    reported.
    """
    if value == 0:
        return True
    if not isinstance(value, int) or isinstance(value, bool):
        return False
    return abs(value) < magic_number_ignore_below(config) or value in magic_number_allowed_values(config)


def _add_magic_number_issue(
    self: VariablesAnalyzer,
    path: list[str],
    value: int | float,
    span: SourceSpan | None,
) -> None:
    if _is_exempt_magic_number(value, getattr(self, "_config", None)):
        return
    if not _should_collect_issue_kind(self, IssueKind.MAGIC_NUMBER):
        return
    # A diverted walk discards the issues it collects. Recording the literal as
    # seen would make a later collected walk skip a finding it must report.
    if getattr(self, "_issue_collection_diversion_depth", 0) > 0:
        return
    if span is not None:
        literal_key = (span.start, span.end, span.line, span.column, value)
        if literal_key in self._seen_magic_numbers:
            return
        self._seen_magic_numbers.add(literal_key)

    self.append_issue(
        MagicNumberIssue(
            module_path=path.copy(),
            role="literal",
            literal_value=value,
            literal_span=span,
            site=self.site_str(),
            context=getattr(self, "_current_stmt_text", "") or str(value),
        )
    )


def _collect_issues_from_module(
    self: VariablesAnalyzer,
    mod: SingleModule | FrameModule | ModuleTypeInstance,
    path: list[str],
    current_library: str | None = None,
    current_file: str | None = None,
) -> None:
    def _resolve_for_issue_scan(
        bp: BasePicture,
        name: str,
        current_library: str | None = None,
        current_file: str | None = None,
        unavailable_libraries: object | None = None,
    ) -> ModuleTypeDef:
        if resolve_moduletype_def_strict is not _default_resolve_moduletype_def_strict:
            return resolve_moduletype_def_strict(
                bp,
                name,
                current_library=current_library,
                current_file=current_file,
                unavailable_libraries=unavailable_libraries,
                library_dependencies=getattr(self, "library_dependencies", None),
                source_dependencies=getattr(self, "source_dependencies", None),
                respect_privacy=False,
            )
        resolved = self.context_builder.session.resolve_moduletype(
            name,
            current_library=current_library,
            current_file=current_file,
        )
        definition = resolved.moduletype
        if definition is None:
            raise ValueError(resolved.outcome.detail or f"Unknown moduletype {name!r}")
        return definition

    collect_issues_from_module(
        self,
        mod,
        path,
        current_library=current_library,
        current_file=current_file,
        resolve_moduletype_def=_resolve_for_issue_scan,
    )


class VariablesIssueCollectionMixin(Protocol):
    #: Access summaries per root variable, rebuilt when the access graph changes.
    _root_variable_access_summary_cache: dict[str, _RootVariableAccessSummary]
    _datatype_record_type_cache: _RecordTypeCache | None = None
    _datatype_nested_steps_cache: _NestedStepsCache | None = None

    def _add_field_usage_asymmetry_issues(
        self: VariablesAnalyzer,
        variables: list[_DatatypeFieldVariable] | None = None,
    ) -> None:
        _add_field_usage_asymmetry_issues(self, variables)

    def _build_root_variable_access_summaries(self: VariablesAnalyzer) -> dict[str, _RootVariableAccessSummary]:
        return _build_root_variable_access_summaries(self)

    def iter_variables_for_datatype_field_analysis(
        self: VariablesAnalyzer,
    ) -> list[_DatatypeFieldVariable]:
        return iter_variables_for_datatype_field_analysis(self)

    def _add_unused_datatype_field_issues(
        self: VariablesAnalyzer,
        variables: list[_DatatypeFieldVariable] | None = None,
    ) -> None:
        _add_unused_datatype_field_issues(self, variables)

    def _add_hidden_global_coupling_issues(self: VariablesAnalyzer) -> None:
        _add_hidden_global_coupling_issues(self)

    def _add_high_fan_in_out_issues(self: VariablesAnalyzer) -> None:
        _add_high_fan_in_out_issues(self)

    def _add_global_scope_minimization_issues(self: VariablesAnalyzer) -> None:
        _add_global_scope_minimization_issues(self)

    def _add_magic_number_issue(
        self: VariablesAnalyzer,
        path: list[str],
        value: int | float,
        span: SourceSpan | None,
    ) -> None:
        _add_magic_number_issue(self, path, value, span)

    def _collect_issues_from_module(
        self: VariablesAnalyzer,
        mod: SingleModule | FrameModule | ModuleTypeInstance,
        path: list[str],
        current_library: str | None = None,
        current_file: str | None = None,
    ) -> None:
        _collect_issues_from_module(self, mod, path, current_library, current_file)
