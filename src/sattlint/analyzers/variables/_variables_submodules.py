"""Submodule traversal helpers for variable analysis."""

# pyright: reportPrivateUsage=false
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Protocol, cast

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    SingleModule,
    Variable,
)

from ...reporting.variables_report import NestedRecordCandidateIssue
from ...resolution import (
    ScopeContext,
    decorate_segment,
    varname_base,
    varname_full,
)
from ...resolution import resolve_moduletype_def_strict as _resolve_moduletype_def_strict
from ...resolution.paths import path_startswith_casefold
from ...utils.casefolding import identifier_key
from ..shared.foundation import typedef_usage_key
from ..shared.variable_utils import external_mapping_usage
from ._variables_contracts import moduletype_resolution_key
from ._variables_dependency_usage import (
    apply_dependency_parameter_facts,
    build_dependency_instance_context,
    walk_dependency_typedef_once,
    walk_dependency_typedef_secure_only,
)
from ._variables_effect_flow import MappingPropagation
from ._variables_mapping_refs import ResolvedMappingEntry, resolve_mapping_entry

if TYPE_CHECKING:
    from . import VariablesAnalyzer


def _default_resolve_moduletype_def_strict(
    base_picture: BasePicture,
    moduletype_name: str,
    *,
    current_library: str | None = None,
    current_file: str | None = None,
    unavailable_libraries: set[str] | None = None,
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


type ResolveVariableFn = Callable[[str], tuple[Variable | None, str, list[str], list[str]]]


_UNSET_STATUS_SINK = object()


def _status_updates_enabled(self: object) -> bool:
    update_status = getattr(self, "_update_status", None)
    if not callable(update_status):
        return False
    sink = getattr(self, "_status_update_fn", _UNSET_STATUS_SINK)
    if sink is _UNSET_STATUS_SINK:
        return True
    return sink is not None


def _maybe_update_status(self: object, detail: str) -> None:
    if not _status_updates_enabled(self):
        return
    update_status = cast(Callable[[str], None], getattr(self, "_update_status", None))
    update_status(detail)


def _mapping_source_full_ref(mapping: ParameterMapping) -> str | None:
    return varname_full(getattr(mapping, "source", None))


def _emit_alias_link(
    self: VariablesAnalyzer,
    source_var: Variable,
    target_var: Variable,
    mapping_name: str,
) -> None:
    """Emit one mapping alias link once per resolved binding shape."""
    cache = getattr(self, "_alias_link_emission_cache", None)
    if cache is not None:
        key = (id(source_var), id(target_var), mapping_name)
        if key in cache:
            return
        cache.add(key)
    self.alias_links.append((source_var, target_var, mapping_name))


def _should_walk_submodule_path(self: VariablesAnalyzer, child_path: list[str]) -> bool:
    if self.limit_to_module_path is None:
        return True
    return path_startswith_casefold(self.limit_to_module_path, child_path) or path_startswith_casefold(
        child_path, self.limit_to_module_path
    )


def _display_path_for_child(
    self: VariablesAnalyzer,
    child: SingleModule | FrameModule | ModuleTypeInstance,
    parent_context: ScopeContext,
) -> list[str]:
    child_name = child.header.name
    if isinstance(child, SingleModule):
        return [*parent_context.display_module_path, decorate_segment(child_name, "SM")]
    if isinstance(child, FrameModule):
        return [*parent_context.display_module_path, decorate_segment(child_name, "FM")]
    return [
        *parent_context.display_module_path,
        decorate_segment(child_name, "MT", moduletype_name=child.moduletype_name),
    ]


def _walk_submodule_headers(
    self: VariablesAnalyzer,
    child: SingleModule | FrameModule | ModuleTypeInstance,
    inst_context: ScopeContext,
    child_path: list[str],
) -> None:
    walk_header_enable = getattr(self, "walk_header_enable", None)
    if callable(walk_header_enable):
        walk_header_enable(child.header, inst_context, path=child_path)

    walk_header_invoke_tails = getattr(self, "walk_header_invoke_tails", None)
    if callable(walk_header_invoke_tails):
        walk_header_invoke_tails(child.header, inst_context, path=child_path)

    walk_header_groupconn = getattr(self, "walk_header_groupconn", None)
    if callable(walk_header_groupconn):
        walk_header_groupconn(child.header, inst_context, path=child_path)


def _build_header_context(
    child_context: ScopeContext,
    parent_context: ScopeContext,
    child_path: list[str],
    child_display_path: list[str],
) -> ScopeContext:
    """Resolve invocation-header references in the child and caller scopes."""
    return ScopeContext(
        session=child_context.session,
        primary=child_context._primary,
        fallback=parent_context._primary,
        module_path=child_path,
        display_module_path=child_display_path,
        current_library=child_context.current_library or parent_context.current_library,
        current_file=child_context.current_file or parent_context.current_file,
        parent_context=parent_context,
    )


def _resolved_mapping_entries(
    self: VariablesAnalyzer,
    mappings: list[ParameterMapping] | None,
    parent_context: ScopeContext,
    parent_path: list[str],
) -> list[ResolvedMappingEntry]:
    lookup_global = getattr(self, "_lookup_global_variable", None)
    if not callable(lookup_global):
        tracker = getattr(self, "effect_flow_tracker", None)
        lookup_global = getattr(tracker, "_lookup_global_variable", None)
    resolved_lookup: Callable[[str], Variable | None] | None = (
        cast(Callable[[str], Variable | None], lookup_global) if callable(lookup_global) else None
    )
    return [
        resolve_mapping_entry(
            mapping,
            parent_env=parent_context.env,
            parent_path=parent_path,
            parent_context=parent_context,
            lookup_global_variable=resolved_lookup,
        )
        for mapping in mappings or []
    ]


def _walk_singlemodule_subtree(
    self: VariablesAnalyzer,
    child: SingleModule,
    parent_context: ScopeContext,
    parent_path: list[str],
    child_path: list[str],
    child_display_path: list[str],
) -> None:
    child_context = self.context_builder.build_for_single(
        child,
        parent_context,
        module_path=child_path,
        display_module_path=child_display_path,
    )
    self.contexts_by_module_path[tuple(child_path)] = child_context

    if getattr(self, "_secure_only_dependency_depth", 0) > 0:
        self.walk_module_code(child.modulecode, child_context, child_path)
        _walk_submodules(self, child.submodules or [], child_context, child_path)
        return

    header_context = _build_header_context(
        child_context,
        parent_context,
        child_path,
        child_display_path,
    )
    _walk_submodule_headers(self, child, header_context, child_path)
    self.walk_moduledef(child.moduledef, child_context, child_path)
    self.walk_module_code(child.modulecode, child_context, child_path)
    _walk_submodules(self, child.submodules or [], child_context, child_path)

    used_reads = {
        identifier_key(variable.name) for variable in (child.moduleparameters or []) if self.get_usage(variable).read
    }
    used_ui_reads = {
        identifier_key(variable.name) for variable in (child.moduleparameters or []) if self.get_usage(variable).ui_read
    }
    used_non_ui_reads = {
        identifier_key(variable.name)
        for variable in (child.moduleparameters or [])
        if self.get_usage(variable).non_ui_read
    }
    used_writes = {
        identifier_key(variable.name) for variable in (child.moduleparameters or []) if self.get_usage(variable).written
    }

    mapping_entries = _resolved_mapping_entries(self, child.parametermappings, parent_context, parent_path)
    for entry in mapping_entries:
        full_source_name = entry.full_source_name
        target_name = entry.target_name
        source_name = varname_base(full_source_name) if full_source_name is not None else None

        if full_source_name is None:
            continue
        if source_name and target_name and not entry.mapping.is_source_global:
            source_var = entry.context_resolved_variable
            target_var = child_context.env.get(identifier_key(target_name))

            if source_var and target_var:
                mapping_name = entry.context_resolved_field_path or ""
                _emit_alias_link(self, source_var, target_var, mapping_name)

    for entry in mapping_entries:
        _propagate_mapping_to_parent(
            self,
            _mapping_propagation(
                mapping=entry.mapping,
                child_used_reads=used_reads,
                child_ui_reads=used_ui_reads,
                child_non_ui_reads=used_non_ui_reads,
                child_used_writes=used_writes,
                parent_env=parent_context.env,
                parent_path=parent_path,
                external_typename=None,
                parent_context=parent_context,
                child_context=child_context,
                source_resolution=entry,
            ),
        )

    self.check_param_mappings_for_single(
        child,
        child_env=child_context.env,
        parent_env=parent_context.env,
        parent_context=parent_context,
        parent_path=child_path,
    )


def _walk_framemodule_subtree(
    self: VariablesAnalyzer,
    child: FrameModule,
    frame_context: ScopeContext,
    child_path: list[str],
) -> None:
    self.contexts_by_module_path[tuple(child_path)] = frame_context
    if getattr(self, "_secure_only_dependency_depth", 0) == 0:
        self.walk_moduledef(child.moduledef, frame_context, child_path)
    self.walk_module_code(child.modulecode, frame_context, child_path)
    _walk_submodules(self, child.submodules or [], frame_context, child_path)


def _walk_moduletype_instance_subtree(  # noqa: PLR0915
    self: VariablesAnalyzer,
    child: ModuleTypeInstance,
    parent_context: ScopeContext,
    parent_path: list[str],
    child_path: list[str],
    child_display_path: list[str],
    header_context: ScopeContext | None = None,
) -> None:
    child_name = child.header.name
    secure_only = getattr(self, "_secure_only_dependency_depth", 0) > 0
    if secure_only:
        pass
    elif header_context is None:
        repath_context = getattr(self, "repath_context", None)
        if callable(repath_context):
            resolved_header_context = cast(
                ScopeContext,
                repath_context(
                    parent_context,
                    module_path=child_path,
                    display_module_path=child_display_path,
                ),
            )
        else:
            resolved_header_context = parent_context
        _walk_submodule_headers(self, child, resolved_header_context, child_path)
    else:
        resolved_header_context = header_context

    external = self.is_external_typename(child.moduletype_name)
    moduletype: ModuleTypeDef | None = None

    if not external:
        resolution_cache = self.moduletype_resolution_cache
        current_file = getattr(parent_context, "current_file", None)
        resolution_key = moduletype_resolution_key(
            child.moduletype_name,
            parent_context.current_library,
            current_file,
        )
        if resolution_key in resolution_cache:
            moduletype = resolution_cache[resolution_key]
            if moduletype is None:
                external = True
        elif resolve_moduletype_def_strict is not _default_resolve_moduletype_def_strict:
            try:
                moduletype = resolve_moduletype_def_strict(
                    self.bp,
                    child.moduletype_name,
                    current_library=parent_context.current_library,
                    current_file=current_file,
                    unavailable_libraries=self.unavailable_libraries,
                    moduletype_index=getattr(self, "typedef_index", None),
                    library_dependencies=getattr(self, "library_dependencies", None),
                    source_dependencies=getattr(self, "source_dependencies", None),
                    respect_privacy=False,
                )
            except ValueError:
                moduletype = None
                external = True
            resolution_cache[resolution_key] = moduletype
        else:
            moduletype = self.context_builder.resolve_moduletype(
                child.moduletype_name,
                current_library=parent_context.current_library,
                current_file=current_file,
            )
            if moduletype is None:
                external = True
            resolution_cache[resolution_key] = moduletype

    reads: set[str] | None = None
    ui_reads: set[str] | None = None
    non_ui_reads: set[str] | None = None
    writes: set[str] | None = None
    typedef_context: ScopeContext | None = None
    effect_child_context: ScopeContext | None = None
    dependency_owned_moduletype = False

    if moduletype is not None and not self.is_from_root_origin(
        getattr(moduletype, "origin_file", None),
        getattr(moduletype, "origin_lib", None),
    ):
        dependency_owned_moduletype = True
        if self.analyzed_target_is_library and not self.include_dependency_moduletype_usage:
            moduletype = None
            external = True

    mapping_entries = (
        [] if secure_only else _resolved_mapping_entries(self, child.parametermappings, parent_context, parent_path)
    )
    if moduletype:
        mt_key = typedef_usage_key(moduletype)
        if dependency_owned_moduletype:
            typedef_path = [self.bp.header.name, f"TypeDef:{moduletype.name}"]
            if secure_only:
                neutral_context = walk_dependency_typedef_secure_only(self, moduletype, typedef_path)
            else:
                neutral_context = walk_dependency_typedef_once(self, moduletype, typedef_path)
            typedef_context = build_dependency_instance_context(
                neutral_context,
                parent_context,
                child_path,
                child_display_path,
            )
            self.contexts_by_module_path[tuple(child_path)] = typedef_context
            if not secure_only and not self._typedef_issue_scan_usage_already_recorded:
                apply_dependency_parameter_facts(
                    self,
                    moduletype,
                    parent_context,
                    typedef_context,
                    child_path,
                    mapping_entries,
                )
            # Effect-flow keys for a dependency type body are shared across
            # its instances and keyed at the definition path captured during
            # the one-time walk.
            effect_child_context = neutral_context
        else:
            typedef_context = self.context_builder.build_for_typedef(
                moduletype,
                child,
                parent_context,
                module_path=child_path,
                display_module_path=child_display_path,
            )
            self.contexts_by_module_path[tuple(child_path)] = typedef_context
            effect_child_context = typedef_context

            # The first instance records the type uses and collects the type-level
            # findings. Every later instance must still record its own access
            # events, or a global used by instance 2 looks unused or confined to
            # instance 1. Suppress issue collection on those later walks so the
            # findings stay per declaration, not per instance. A recursive type is
            # already stopped by analyze_typedef_with_context's active-type guard.
            if secure_only:
                self.analyze_typedef_with_context(moduletype, typedef_context, path=child_path)
            else:
                first_walk = mt_key not in self.param_reads_by_typedef
                if not first_walk:
                    # Traverse dependency typedefs for usage propagation, but keep
                    # findings on the edge mapping.
                    with self.divert_issue_collection():
                        self.analyze_typedef_with_context(moduletype, typedef_context, path=child_path)
                else:
                    self.analyze_typedef_with_context(moduletype, typedef_context, path=child_path)

        if not dependency_owned_moduletype and not secure_only:
            for entry in mapping_entries:
                full_source_name = entry.full_source_name
                target_name = entry.target_name
                source_name = varname_base(full_source_name) if full_source_name is not None else None

                if full_source_name is None:
                    continue
                if source_name and target_name and not entry.mapping.is_source_global:
                    source_var = entry.context_resolved_variable
                    target_var = typedef_context.env.get(identifier_key(target_name))

                    if source_var and target_var:
                        mapping_name = entry.context_resolved_field_path or ""
                        _emit_alias_link(self, source_var, target_var, mapping_name)

        if secure_only:
            return
        reads = self.param_reads_by_typedef.get(mt_key, set())
        ui_reads = self.param_ui_reads_by_typedef.get(mt_key, set())
        non_ui_reads = self.param_non_ui_reads_by_typedef.get(mt_key, set())
        writes = self.param_writes_by_typedef.get(mt_key, set())

    if secure_only:
        return

    for entry in mapping_entries:
        full_source_name = entry.full_source_name
        target_name = entry.target_name
        mapping = entry.mapping
        if external or dependency_owned_moduletype:
            _record_out_of_origin_consumer_actual(self, mapping, parent_context, parent_context.env)
        mapping_reads = reads
        mapping_writes = writes
        known_external_usage = external_mapping_usage(child.moduletype_name, target_name) if external else None
        needs_dependency_field_propagation = (
            dependency_owned_moduletype and full_source_name is not None and "." in full_source_name
        )
        if known_external_usage is not None and target_name is not None:
            reads_from_source, writes_to_source = known_external_usage
            mapping_reads = set(reads or set())
            mapping_writes = set(writes or set())
            if reads_from_source:
                mapping_reads.add(target_name)
            if writes_to_source:
                mapping_writes.add(target_name)
        if dependency_owned_moduletype and mapping_reads is not None and target_name in mapping_reads:
            self.effect_flow_tracker.record_external_mapping_input(
                mapping,
                parent_context.env,
                parent_context,
                source_resolution=entry,
            )
        _propagate_mapping_to_parent(
            self,
            _mapping_propagation(
                mapping=mapping,
                child_used_reads=mapping_reads,
                child_ui_reads=ui_reads,
                child_non_ui_reads=non_ui_reads,
                child_used_writes=mapping_writes,
                parent_env=parent_context.env,
                parent_path=parent_path,
                external_typename=(
                    child.moduletype_name
                    if (external or needs_dependency_field_propagation) and known_external_usage is None
                    else None
                ),
                parent_context=parent_context,
                child_context=effect_child_context or typedef_context,
                source_resolution=entry,
            ),
        )

    if moduletype is not None:
        self.check_param_mappings_for_type_instance(
            child,
            parent_env=parent_context.env,
            parent_context=parent_context,
            parent_path=[*parent_path, child_name],
            current_library=moduletype.origin_lib or parent_context.current_library,
        )


def _walk_submodules(
    self: VariablesAnalyzer,
    children: list[SingleModule | FrameModule | ModuleTypeInstance],
    parent_context: ScopeContext,
    parent_path: list[str],
) -> None:
    for child in children:
        child_name = child.header.name
        child_path = [*parent_path, child_name]
        if not _should_walk_submodule_path(self, child_path):
            continue

        if getattr(self, "debug", False) and _status_updates_enabled(self):
            display_path = " > ".join(child_path[-4:])
            if len(child_path) > 4:
                display_path = f"... > {display_path}"
            _maybe_update_status(self, f"walking module path {display_path}")

        child_display_path = _display_path_for_child(self, child, parent_context)
        secure_only = getattr(self, "_secure_only_dependency_depth", 0) > 0

        if isinstance(child, SingleModule):
            _walk_singlemodule_subtree(self, child, parent_context, parent_path, child_path, child_display_path)
        elif isinstance(child, FrameModule):
            frame_context = self.context_builder.build_for_frame(
                child,
                parent_context,
                module_path=child_path,
                display_module_path=child_display_path,
            )
            if not secure_only:
                header_context = _build_header_context(
                    frame_context,
                    parent_context,
                    child_path,
                    child_display_path,
                )
                _walk_submodule_headers(self, child, header_context, child_path)
            _walk_framemodule_subtree(self, child, frame_context, child_path)
        else:
            inst_context = self.repath_context(
                parent_context,
                module_path=child_path,
                display_module_path=child_display_path,
            )
            if not secure_only:
                _walk_submodule_headers(self, child, inst_context, child_path)
            _walk_moduletype_instance_subtree(
                self,
                child,
                parent_context,
                parent_path,
                child_path,
                child_display_path,
                inst_context,
            )


def _mapping_propagation(
    *,
    mapping: ParameterMapping,
    child_used_reads: set[str] | None,
    child_ui_reads: set[str] | None,
    child_non_ui_reads: set[str] | None,
    child_used_writes: set[str] | None,
    parent_env: dict[str, Variable],
    parent_path: list[str],
    external_typename: str | None,
    parent_context: ScopeContext | None = None,
    child_context: ScopeContext | None = None,
    source_resolution: ResolvedMappingEntry | None = None,
) -> MappingPropagation:
    """Build the request that propagates one mapping into the parent scope."""
    return MappingPropagation(
        mapping=mapping,
        child_used_reads=child_used_reads,
        child_ui_reads=child_ui_reads,
        child_non_ui_reads=child_non_ui_reads,
        child_used_writes=child_used_writes,
        parent_env=parent_env,
        parent_path=parent_path,
        external_typename=external_typename,
        parent_context=parent_context,
        child_context=child_context,
        source_resolution=source_resolution,
    )


def _propagate_mapping_to_parent(self: VariablesAnalyzer, request: MappingPropagation) -> None:
    self.effect_flow_tracker.propagate_mapping_to_parent(request)


def _record_out_of_origin_consumer_actual(
    self: VariablesAnalyzer,
    mapping: ParameterMapping,
    parent_context: ScopeContext,
    parent_env: dict[str, Variable],
) -> None:
    """Record the variable a child outside the analyzed origin consumes.

    A mapping declares that the child's contract uses the value. When that contract
    is unresolved or belongs to another origin, the analyzer cannot see the read,
    so the absence of a read is not evidence that the variable is dead. Resolving
    through the scope context finds ancestors, which a frame's own scope cannot.
    """
    full_source = _mapping_source_full_ref(mapping)
    if full_source is None:
        return

    source_var: Variable | None = None
    resolve_variable = cast(
        "ResolveVariableFn | None",
        getattr(parent_context, "resolve_variable", None),
    )
    if resolve_variable is not None:
        source_var, _field_path, _decl_path, _decl_display_path = resolve_variable(full_source)

    if source_var is None:
        source_base = varname_base(full_source)
        if source_base is not None:
            source_var = parent_env.get(source_base)
            if source_var is None:
                lookup_global = cast(
                    "Callable[[str], Variable | None] | None",
                    getattr(self, "lookup_global_variable", None),
                )
                if lookup_global is not None:
                    source_var = lookup_global(source_base)

    if source_var is not None:
        self.out_of_origin_consumer_variable_ids.add(id(source_var))


def _lookup_env_var_from_varname_dict(
    self: VariablesAnalyzer,
    var_dict_or_other: object,
    env: dict[str, Variable],
) -> Variable | None:
    base = varname_base(var_dict_or_other)
    if base is None:
        return None
    return env.get(base)


_MIN_NESTED_RECORD_FIELDS = 3
_MAX_NESTED_RECORD_FIELDS = 32

type _FieldSignature = tuple[str, str, bool, bool]


def _empty_record_names() -> set[str]:
    return set()


@dataclass
class _FieldWindow:
    records: set[str] = field(default_factory=_empty_record_names)
    display_fields: tuple[str, ...] = ()


def _field_signature(field: Variable) -> _FieldSignature:
    return (
        identifier_key(field.name),
        identifier_key(str(field.datatype_text)),
        bool(field.state),
        bool(field.const),
    )


def _contains_window(long: tuple[_FieldSignature, ...], short: tuple[_FieldSignature, ...]) -> bool:
    if len(short) > len(long):
        return False
    return any(long[index : index + len(short)] == short for index in range(len(long) - len(short) + 1))


def _detect_datatype_duplications(self: VariablesAnalyzer) -> None:
    """Report shared field groups that can become a nested record."""
    records = [
        datatype
        for datatype in self.bp.datatype_defs or []
        if self.is_from_root_origin(
            getattr(datatype, "origin_file", None),
            getattr(datatype, "origin_lib", None),
        )
        and _MIN_NESTED_RECORD_FIELDS <= len(datatype.var_list or []) <= _MAX_NESTED_RECORD_FIELDS
    ]
    fields_by_record = {
        datatype.name: tuple(_field_signature(field) for field in (datatype.var_list or [])) for datatype in records
    }

    fields_display = {record.name: tuple(field.name for field in (record.var_list or [])) for record in records}
    shared: dict[tuple[_FieldSignature, ...], _FieldWindow] = {}
    record_names = list(fields_by_record)
    for left_index, left_name in enumerate(record_names):
        for right_name in record_names[left_index + 1 :]:
            matcher = SequenceMatcher(
                a=fields_by_record[left_name],
                b=fields_by_record[right_name],
                autojunk=False,
            )
            for block in matcher.get_matching_blocks():
                if block.size < _MIN_NESTED_RECORD_FIELDS:
                    continue
                window = fields_by_record[left_name][block.a : block.a + block.size]
                candidate = shared.setdefault(window, _FieldWindow())
                candidate.records.update((left_name, right_name))
                if not candidate.display_fields:
                    candidate.display_fields = fields_display[left_name][block.a : block.a + block.size]

    candidates = sorted(
        ((window, candidate) for window, candidate in shared.items() if len(candidate.records) >= 2),
        key=lambda item: (-len(item[0]), tuple(identifier_key(name) for name in sorted(item[1].records))),
    )

    kept: list[tuple[tuple[_FieldSignature, ...], set[str]]] = []
    for window, candidate in candidates:
        if all(len(fields_by_record[record_name]) == len(window) for record_name in candidate.records):
            # Identical whole layouts should reuse one record, not nest a copy.
            continue
        if any(
            _contains_window(kept_window, window) and candidate.records <= kept_records
            for kept_window, kept_records in kept
        ):
            continue
        kept.append((window, candidate.records))
        self.append_issue(
            NestedRecordCandidateIssue(
                module_path=[self.bp.header.name],
                field_names=candidate.display_fields,
                record_names=tuple(sorted(candidate.records, key=str.casefold)),
            )
        )


class VariablesSubmodulesMixin(Protocol):
    def _should_walk_submodule_path(self: VariablesAnalyzer, child_path: list[str]) -> bool:
        return _should_walk_submodule_path(self, child_path)

    def _display_path_for_child(
        self: VariablesAnalyzer,
        child: SingleModule | FrameModule | ModuleTypeInstance,
        parent_context: ScopeContext,
    ) -> list[str]:
        return _display_path_for_child(self, child, parent_context)

    def _walk_submodule_headers(
        self: VariablesAnalyzer,
        child: SingleModule | FrameModule | ModuleTypeInstance,
        inst_context: ScopeContext,
        child_path: list[str],
    ) -> None:
        _walk_submodule_headers(self, child, inst_context, child_path)

    def _resolved_mapping_entries(
        self: VariablesAnalyzer,
        mappings: list[ParameterMapping] | None,
        parent_context: ScopeContext,
        parent_path: list[str],
    ) -> list[ResolvedMappingEntry]:
        return _resolved_mapping_entries(self, mappings, parent_context, parent_path)

    def _walk_singlemodule_subtree(
        self: VariablesAnalyzer,
        child: SingleModule,
        parent_context: ScopeContext,
        parent_path: list[str],
        child_path: list[str],
        child_display_path: list[str],
    ) -> None:
        _walk_singlemodule_subtree(self, child, parent_context, parent_path, child_path, child_display_path)

    def _walk_framemodule_subtree(
        self: VariablesAnalyzer,
        child: FrameModule,
        frame_context: ScopeContext,
        child_path: list[str],
    ) -> None:
        _walk_framemodule_subtree(self, child, frame_context, child_path)

    def _walk_moduletype_instance_subtree(
        self: VariablesAnalyzer,
        child: ModuleTypeInstance,
        parent_context: ScopeContext,
        parent_path: list[str],
        child_path: list[str],
        child_display_path: list[str],
        header_context: ScopeContext | None = None,
    ) -> None:
        _walk_moduletype_instance_subtree(
            self,
            child,
            parent_context,
            parent_path,
            child_path,
            child_display_path,
            header_context=header_context,
        )

    def _walk_submodules(
        self: VariablesAnalyzer,
        children: list[SingleModule | FrameModule | ModuleTypeInstance],
        parent_context: ScopeContext,
        parent_path: list[str],
    ) -> None:
        _walk_submodules(self, children, parent_context, parent_path)

    def _propagate_mapping_to_parent(
        self: VariablesAnalyzer,
        request: MappingPropagation,
    ) -> None:
        _propagate_mapping_to_parent(self, request)

    def _lookup_env_var_from_varname_dict(
        self: VariablesAnalyzer,
        var_dict_or_other: object,
        env: dict[str, Variable],
    ) -> Variable | None:
        return _lookup_env_var_from_varname_dict(self, var_dict_or_other, env)

    def _detect_datatype_duplications(self: VariablesAnalyzer) -> None:
        _detect_datatype_duplications(self)


detect_datatype_duplications = _detect_datatype_duplications
display_path_for_child = _display_path_for_child
lookup_env_var_from_varname_dict = _lookup_env_var_from_varname_dict
propagate_mapping_to_parent = _propagate_mapping_to_parent
should_walk_submodule_path = _should_walk_submodule_path
walk_framemodule_subtree = _walk_framemodule_subtree
walk_moduletype_instance_subtree = _walk_moduletype_instance_subtree
walk_singlemodule_subtree = _walk_singlemodule_subtree
walk_submodule_headers = _walk_submodule_headers
walk_submodules = _walk_submodules

__all__ = [
    "VariablesSubmodulesMixin",
    "detect_datatype_duplications",
    "display_path_for_child",
    "lookup_env_var_from_varname_dict",
    "propagate_mapping_to_parent",
    "should_walk_submodule_path",
    "walk_framemodule_subtree",
    "walk_moduletype_instance_subtree",
    "walk_singlemodule_subtree",
    "walk_submodule_headers",
    "walk_submodules",
]
