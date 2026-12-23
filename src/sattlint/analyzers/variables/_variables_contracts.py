"""Contract, mapping, and index helpers for variable analysis."""

# pyright: reportPrivateUsage=false
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol, cast

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
    VarRef,
)
from sattlint.parser_api import split_dotted_name as _split_dotted_name

from ...core.string_inference import is_string_datatype
from ...reporting.variables_report import IssueKind
from ...resolution import (
    AmbiguousRecordInfo,
    ScopeContext,
    resolve_record_field_datatype,
    varname_base,
    varname_full,
)
from ...utils.casefolding import identifier_key
from ..shared._walk_utils import iter_nested_modules
from ..shared.variable_utils import mapping_target_name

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
    del unavailable_libraries, moduletype_index, library_dependencies, source_dependencies, respect_privacy
    from ...resolution import SemanticSession  # noqa: PLC0415

    result = SemanticSession(base_picture).resolve_moduletype(
        moduletype_name,
        current_library=current_library,
        current_file=current_file,
    )
    if result.moduletype is None:
        raise ValueError(result.outcome.detail or f"Unknown moduletype {moduletype_name!r}")
    return result.moduletype


resolve_moduletype_def_strict = _default_resolve_moduletype_def_strict


_PARAM_MAPPING_CHECK_ISSUE_KINDS: frozenset[IssueKind] = frozenset(
    {
        IssueKind.STRING_MAPPING_MISMATCH,
        IssueKind.MIN_MAX_MAPPING_MISMATCH,
    }
)


@dataclass(frozen=True, slots=True)
class TypedefUsageKey:
    """Per-file identity for a module type's usage facts.

    A module type name is only unique inside its library, and one library can
    hold several files that declare the same name. The library and the file
    therefore both participate, so usage facts never merge across definitions.
    Root-owned types carry no library and share the empty string; a definition
    without a source file shares the empty file.
    """

    library: str
    name: str
    file: str = ""


@dataclass(frozen=True, slots=True)
class TypedefParameterUsageSnapshot:
    """One module parameter's usage flags at a typedef walk boundary."""

    name: str
    read: bool
    ui_read: bool
    non_ui_read: bool
    written: bool


def typedef_usage_key(moduletype: ModuleTypeDef) -> TypedefUsageKey:
    return TypedefUsageKey(
        library=identifier_key(moduletype.origin_lib or ""),
        name=identifier_key(moduletype.name),
        file=identifier_key(moduletype.origin_file or ""),
    )


def moduletype_resolution_key(
    moduletype_name: str,
    current_library: str | None,
    current_file: str | None,
) -> tuple[str, str, str]:
    """Cache key for one module-type name resolved in a declaring scope."""
    return (
        identifier_key(moduletype_name),
        identifier_key(current_library) if current_library else "",
        identifier_key(current_file) if current_file else "",
    )


class IssueKindSelection(Protocol):
    """Suppression gate view over the analyzer's selected issue kinds."""

    _selected_issue_kinds: frozenset[IssueKind] | None


def selected_issue_kinds(self: IssueKindSelection) -> frozenset[IssueKind] | None:
    return self._selected_issue_kinds


def should_collect_issue_kind(self: IssueKindSelection, kind: IssueKind) -> bool:
    selected_kinds = selected_issue_kinds(self)
    return selected_kinds is None or kind in selected_kinds


def should_collect_any_issue_kinds(self: IssueKindSelection, kinds: frozenset[IssueKind]) -> bool:
    selected_kinds = selected_issue_kinds(self)
    return selected_kinds is None or bool(selected_kinds & kinds)


def explicitly_selected_issue_kinds(self: IssueKindSelection, kinds: frozenset[IssueKind]) -> bool:
    selected_kinds = selected_issue_kinds(self)
    return selected_kinds is not None and bool(selected_kinds & kinds)


_selected_issue_kinds = selected_issue_kinds
_should_collect_issue_kind = should_collect_issue_kind
_should_collect_any_issue_kinds = should_collect_any_issue_kinds
_explicitly_selected_issue_kinds = explicitly_selected_issue_kinds


def _resolve_variable_field_datatype(
    variable: Variable,
    field_path: tuple[str, ...],
    record_graph: object,
    *,
    library: str | None = None,
    on_ambiguity: Callable[[AmbiguousRecordInfo], None] | None = None,
) -> ScalarDatatype | str | None:
    return resolve_record_field_datatype(
        record_graph,
        variable,
        field_path,
        library=library,
        on_ambiguity=on_ambiguity,
    )


def _collect_module_vars(
    mods: list[SingleModule | FrameModule | ModuleTypeInstance],
    index: dict[str, list[Variable]],
) -> None:
    for module, _module_path in iter_nested_modules(mods, parent_path=[]):
        if not isinstance(module, SingleModule):
            continue
        for variable in module.moduleparameters or []:
            index.setdefault(identifier_key(variable.name), []).append(variable)
        for variable in module.localvariables or []:
            index.setdefault(identifier_key(variable.name), []).append(variable)


def _mapping_source_ref(mapping: ParameterMapping) -> str | VarRef | None:
    source = getattr(mapping, "source", None)
    if isinstance(source, VarRef):
        return source.name
    return source


def _check_param_mappings_for_single(
    self: VariablesAnalyzer,
    mod: SingleModule,
    child_env: dict[str, Variable],
    parent_env: dict[str, Variable],
    parent_context: ScopeContext,
    parent_path: list[str],
) -> None:
    if getattr(self, "_suppress_param_mapping_validation_depth", 0) > 0:
        return

    if not _should_collect_any_issue_kinds(self, _PARAM_MAPPING_CHECK_ISSUE_KINDS):
        return

    params_by_name = {identifier_key(v.name): v for v in (mod.moduleparameters or [])}
    for pm in mod.parametermappings or []:
        tgt_name = mapping_target_name(pm)
        tgt_var = params_by_name.get(tgt_name) if tgt_name else None
        self.check_param_mapping(pm, tgt_var, parent_env, parent_context, parent_path)


def _check_param_mappings_for_type_instance(
    self: VariablesAnalyzer,
    inst: ModuleTypeInstance,
    parent_env: dict[str, Variable],
    parent_context: ScopeContext,
    parent_path: list[str],
    current_library: str | None = None,
) -> None:
    if getattr(self, "_suppress_param_mapping_validation_depth", 0) > 0:
        return

    if not _should_collect_any_issue_kinds(self, _PARAM_MAPPING_CHECK_ISSUE_KINDS):
        return

    resolution_cache = self.moduletype_resolution_cache
    has_cached_moduletype = False
    cached_moduletype: ModuleTypeDef | None = None
    parent_file = getattr(parent_context, "current_file", None)
    candidate_libraries = [current_library]
    parent_library = getattr(parent_context, "current_library", None)
    if parent_library != current_library:
        candidate_libraries.append(parent_library)
    for library in candidate_libraries:
        key = moduletype_resolution_key(inst.moduletype_name, library, parent_file)
        if key in resolution_cache:
            cached_moduletype = resolution_cache[key]
            has_cached_moduletype = True
            break
    if not has_cached_moduletype:
        if resolve_moduletype_def_strict is not _default_resolve_moduletype_def_strict:
            try:
                mt = resolve_moduletype_def_strict(
                    self.bp,
                    inst.moduletype_name,
                    current_library=current_library,
                    current_file=getattr(parent_context, "current_file", None),
                    unavailable_libraries=self.unavailable_libraries,
                    moduletype_index=getattr(self, "typedef_index", None),
                    library_dependencies=getattr(self, "library_dependencies", None),
                    source_dependencies=getattr(self, "source_dependencies", None),
                    respect_privacy=False,
                )
            except ValueError:
                return
        else:
            mt = self.context_builder.resolve_moduletype(
                inst.moduletype_name,
                current_library=current_library,
                current_file=getattr(parent_context, "current_file", None),
            )
            if mt is None:
                return
    else:
        if cached_moduletype is None:
            return
        mt = cached_moduletype
    params_by_name = {identifier_key(v.name): v for v in (mt.moduleparameters or [])}
    for pm in inst.parametermappings or []:
        tgt_name = mapping_target_name(pm)
        tgt_var = params_by_name.get(tgt_name) if tgt_name else None
        self.check_param_mapping(
            pm,
            tgt_var,
            parent_env,
            parent_context,
            parent_path,
            owner_contract_id=id(mt),
        )


@dataclass(frozen=True, slots=True)
class SourceIssueMetadata:
    """Issue fields derived from a mapping source reference."""

    variable: Variable | None
    declaration_path: list[str] | None
    role: str | None
    display_name: str | None


@dataclass(frozen=True, slots=True)
class ValidationSourceMetadata:
    """Validation fields derived from a mapping source reference."""

    variable: Variable | None
    module_path: list[str] | None


def _source_issue_metadata(
    self: VariablesAnalyzer,
    source_context: ScopeContext | None,
    source_ref: object,
    source_var: Variable | None,
) -> SourceIssueMetadata:
    _missing = object()

    def _issue_variable(variable: Variable, field_path: str) -> Variable:
        if not field_path:
            return variable

        field_segments = tuple(segment for segment in field_path.split(".") if segment)
        if not field_segments:
            return variable
        cache = self._field_datatype_cache
        cache_key = (
            str(variable.datatype),
            ".".join(field_segments),
            str(source_context.current_library or "") if source_context is not None else "",
        )
        cached = cache.get(cache_key, _missing)
        if cached is not _missing:
            datatype = cast(ScalarDatatype | str | None, cached)
        else:
            try:
                datatype = _resolve_variable_field_datatype(
                    variable,
                    field_segments,
                    self.record_graph,
                    library=source_context.current_library if source_context is not None else None,
                    on_ambiguity=self._warn_ambiguous_record,
                )
            except AmbiguousRecordInfo as exc:
                self._warn_ambiguous_record(exc)
                return variable
            cache[cache_key] = datatype
        return Variable(
            name=f"{variable.name}.{field_path}",
            datatype=datatype or variable.datatype,
        )

    if source_context is None:
        if source_var is not None:
            full_source_name = varname_full(source_ref)
            if isinstance(full_source_name, str) and "." in full_source_name:
                issue_var = _issue_variable(source_var, full_source_name.split(".", 1)[1])
                return SourceIssueMetadata(issue_var, None, None, issue_var.name)
        return SourceIssueMetadata(
            source_var,
            None,
            None,
            source_var.name if source_var is not None else None,
        )

    full_source_name = varname_full(source_ref)
    if not full_source_name:
        return SourceIssueMetadata(
            source_var,
            None,
            None,
            source_var.name if source_var is not None else None,
        )

    resolved_var, field_prefix, decl_path, _decl_display_path = source_context.resolve_variable(full_source_name)
    effective_var = resolved_var or source_var
    if effective_var is None:
        return SourceIssueMetadata(None, None, None, None)

    declaring_context = self.contexts_by_module_path.get(tuple(decl_path))
    if declaring_context is None and decl_path == source_context.module_path:
        declaring_context = source_context

    source_role: str | None = None
    if declaring_context is not None:
        source_key = identifier_key(effective_var.name)
        source_role = "moduleparameter" if source_key in declaring_context.moduleparameter_keys else "localvariable"

    issue_var = _issue_variable(effective_var, field_prefix)
    return SourceIssueMetadata(issue_var, list(decl_path), source_role, issue_var.name)


def _validation_source_metadata(
    self: VariablesAnalyzer,
    source_context: ScopeContext | None,
    source_ref: object,
    source_var: Variable | None,
) -> ValidationSourceMetadata:
    root_name = getattr(getattr(getattr(self, "bp", None), "header", None), "name", None)
    root_module_path = [root_name] if isinstance(root_name, str) else None

    if source_var is None:
        return ValidationSourceMetadata(None, None)

    full_source_name = varname_full(source_ref)
    if not full_source_name:
        module_path = list(source_context.module_path) if source_context is not None else root_module_path
        return ValidationSourceMetadata(source_var, module_path)

    if source_context is None:
        return ValidationSourceMetadata(source_var, root_module_path)

    base_name = varname_base(full_source_name)
    if base_name and identifier_key(base_name) in source_context.env:
        return ValidationSourceMetadata(source_var, list(source_context.module_path))

    root_var = self.root_env.get(base_name) if base_name is not None else None
    if root_var is source_var:
        return ValidationSourceMetadata(source_var, [self.bp.header.name])

    return ValidationSourceMetadata(source_var, list(source_context.module_path))


_MISSING_MAPPING_DATATYPE = object()


def _cached_target_mapping_datatype(
    self: VariablesAnalyzer,
    target_name: str,
    target_variable: Variable,
) -> tuple[ScalarDatatype | str | None, str | None]:
    _base_name, field_path = _split_dotted_name(target_name)
    if not field_path:
        return target_variable.datatype, None
    resolver = self.contract_validator.resolve_target_datatype
    field_text = ".".join(field_path)
    cache = self._mapping_datatype_cache
    key = ("field", str(target_variable.datatype), field_text)
    cached = cache.get(key, _MISSING_MAPPING_DATATYPE)
    if cached is not _MISSING_MAPPING_DATATYPE:
        return cast(ScalarDatatype | str | None, cached), field_text
    resolved = resolver(target_name, target_variable)
    cache[key] = resolved[0]
    return resolved[0], field_text


def _cached_source_mapping_datatype(
    self: VariablesAnalyzer,
    mapping: ParameterMapping,
    source_variable: Variable,
) -> tuple[ScalarDatatype | str | None, str | None]:
    resolver = self.contract_validator.resolve_source_datatype
    source_name = varname_full(mapping.source)
    if mapping.source_literal is not None or not source_name:
        resolved = resolver(mapping, source_variable)
        return resolved[0], source_name
    _base_name, field_path = _split_dotted_name(source_name)
    if not field_path:
        return source_variable.datatype, source_name
    field_text = ".".join(field_path)
    cache = self._mapping_datatype_cache
    key = ("field", str(source_variable.datatype), field_text)
    cached = cache.get(key, _MISSING_MAPPING_DATATYPE)
    if cached is not _MISSING_MAPPING_DATATYPE:
        return cast(ScalarDatatype | str | None, cached), source_name
    resolved = resolver(mapping, source_variable)
    cache[key] = resolved[0]
    return resolved[0], source_name


def _check_param_mapping(
    self: VariablesAnalyzer,
    pm: ParameterMapping,
    tgt_var: Variable | None,
    parent_env: dict[str, Variable],
    source_context: ScopeContext | None,
    path: list[str],
    *,
    owner_contract_id: int | None = None,
) -> None:
    if not _should_collect_any_issue_kinds(self, _PARAM_MAPPING_CHECK_ISSUE_KINDS):
        return

    if tgt_var is None:
        return
    if pm.is_source_global:
        return

    source_ref = _mapping_source_ref(pm)
    # Keep the immediate scope's declaration when there is one: it is the actual at
    # this seam. A frame's environment holds only its own declarations, so an actual
    # declared in an ancestor is resolved through the scope chain; the root index is
    # the last resort.
    src_var = self.lookup_env_var_from_varname_dict(source_ref, parent_env)
    full_source = varname_full(source_ref)
    if src_var is None and source_context is not None and full_source:
        src_var, _field_path, _decl_path, _decl_display_path = source_context.resolve_variable(full_source)
    if src_var is None:
        source_base = varname_base(source_ref)
        src_var = self.root_env.get(source_base) if source_base is not None else None

    target_name = varname_full(getattr(pm, "target", None)) or tgt_var.name
    target_datatype, target_field_path = _cached_target_mapping_datatype(self, target_name, tgt_var)
    target_issue_var = (
        Variable(name=target_name, datatype=target_datatype)
        if target_field_path and target_datatype is not None
        else tgt_var
    )

    if src_var is None:
        if pm.source_literal is not None:
            for issue in self.string_validator.check_string_literal_mapping(
                target_issue_var,
                pm.source_literal,
                path,
                is_duration=bool(pm.is_duration),
            ):
                self.append_param_mapping_issue(
                    pm,
                    replace(
                        issue,
                        source_decl_module_path=list(path),
                        source_role="literal",
                        target_display_name=target_name,
                    ),
                )
        return

    current_source_var = src_var
    string_issues = []
    if is_string_datatype(target_issue_var.datatype):
        current_source_datatype, current_source_name = _cached_source_mapping_datatype(self, pm, src_var)
        current_source_var = (
            Variable(
                name=current_source_name,
                datatype=src_var.datatype if current_source_datatype is None else current_source_datatype,
            )
            if current_source_name is not None
            and (current_source_name != src_var.name or current_source_datatype not in {None, src_var.datatype})
            else src_var
        )
        string_issues = self.string_validator.check_string_mapping(target_issue_var, current_source_var, path)
    min_max_issues = self.min_max_validator.check_min_max_mapping(pm, tgt_var, src_var, path)
    if string_issues:
        source_metadata = _source_issue_metadata(self, source_context, source_ref, src_var)
        validation_metadata = _validation_source_metadata(
            self,
            source_context,
            source_ref,
            current_source_var,
        )
        source_issue_var = source_metadata.variable
        source_display_name = source_metadata.display_name
        preferred_source_issue_var = source_issue_var or current_source_var
        if "." in current_source_var.name and (
            source_issue_var is None
            or "." not in source_issue_var.name
            or source_issue_var.datatype_text == src_var.datatype_text
        ):
            preferred_source_issue_var = current_source_var
            source_display_name = current_source_var.name

        for issue in string_issues:
            self.append_param_mapping_issue(
                pm,
                replace(
                    issue,
                    source_variable=preferred_source_issue_var,
                    source_decl_module_path=source_metadata.declaration_path,
                    source_role=source_metadata.role,
                    source_display_name=source_display_name,
                    target_display_name=target_name,
                    validation_source_variable=validation_metadata.variable,
                    validation_source_module_path=validation_metadata.module_path,
                ),
            )
    for issue in min_max_issues:
        self.append_param_mapping_issue(pm, issue)


def _index_all_variables(self: VariablesAnalyzer) -> None:
    index = self.any_var_index

    for variable in self.bp.localvariables or []:
        index.setdefault(identifier_key(variable.name), []).append(variable)

    _collect_module_vars(self.bp.submodules or [], index)

    for moduletype in self.bp.moduletype_defs or []:
        for variable in moduletype.moduleparameters or []:
            index.setdefault(identifier_key(variable.name), []).append(variable)
        for variable in moduletype.localvariables or []:
            index.setdefault(identifier_key(variable.name), []).append(variable)


class VariablesContractsMixin(Protocol):
    def _check_param_mappings_for_single(
        self: VariablesAnalyzer,
        mod: SingleModule,
        child_env: dict[str, Variable],
        parent_env: dict[str, Variable],
        parent_context: ScopeContext,
        parent_path: list[str],
    ) -> None:
        _check_param_mappings_for_single(self, mod, child_env, parent_env, parent_context, parent_path)

    def _check_param_mappings_for_type_instance(
        self: VariablesAnalyzer,
        inst: ModuleTypeInstance,
        parent_env: dict[str, Variable],
        parent_context: ScopeContext,
        parent_path: list[str],
        current_library: str | None = None,
    ) -> None:
        _check_param_mappings_for_type_instance(
            self,
            inst,
            parent_env,
            parent_context,
            parent_path,
            current_library=current_library,
        )

    def _check_param_mapping(
        self: VariablesAnalyzer,
        pm: ParameterMapping,
        tgt_var: Variable | None,
        parent_env: dict[str, Variable],
        source_context: ScopeContext | None,
        path: list[str],
        *,
        owner_contract_id: int | None = None,
    ) -> None:
        _check_param_mapping(
            self,
            pm,
            tgt_var,
            parent_env,
            source_context,
            path,
            owner_contract_id=owner_contract_id,
        )

    def _index_all_variables(self: VariablesAnalyzer) -> None:
        _index_all_variables(self)


check_param_mapping = _check_param_mapping
check_param_mappings_for_single = _check_param_mappings_for_single
check_param_mappings_for_type_instance = _check_param_mappings_for_type_instance
index_all_variables = _index_all_variables

__all__ = [
    "VariablesContractsMixin",
    "check_param_mapping",
    "check_param_mappings_for_single",
    "check_param_mappings_for_type_instance",
    "index_all_variables",
]
