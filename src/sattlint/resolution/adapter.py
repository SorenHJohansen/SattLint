"""Analyzer-facing adapter over the parser's shared semantic APIs.

The parser owns record lookup, leaf expansion, lexical scopes, aliases,
mappings, ``GLOBAL`` climbing, and module-type selection. This module only
translates those public results into the call shapes SattLint's analyzer
traversal still uses: a ``(variable, field_path, declaration_path,
display_path)`` tuple, a declaration environment, and the source path of a
resolved module's variable.
"""

# pyright: reportPrivateUsage=false
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from sattlint.parser_api import (
    BasePicture,
    ConcreteInstanceScopes,
    DataType,
    FrameModule,
    InstanceBindingResolution,
    InstanceVariableResolution,
    LeafExpansionIssue,
    LexicalScope,
    MappingSourceKind,
    ModuleTypeDef,
    ModuleTypeInstance,
    OutcomeKind,
    OutcomeOrigin,
    OutcomeReason,
    OutcomeStorage,
    ProjectIndex,
    RecordGraph,
    RecordOwner,
    RecordOwnerKind,
    ResolutionOutcome,
    SattLineProgram,
    ScalarDatatype,
    ScopeGraph,
    ScopeModuleTypeResolution,
    ScopeVariableResolution,
    SingleModule,
    StorageExpansionScope,
    Variable,
    VarRef,
    VisibleDefinitions,
    expand_leaf_paths,
    split_dotted_name,
)

from ..utils.casefolding import identifier_key, unit_equal, unit_key
from .paths import decorate_segment

if TYPE_CHECKING:
    from ..models.project_graph import ProjectGraph

type SubmoduleNode = SingleModule | FrameModule | ModuleTypeInstance
type ModuleNode = BasePicture | SubmoduleNode
type ModuleTreeParent = BasePicture | SingleModule | FrameModule | ModuleTypeDef

__all__ = [
    "AmbiguousRecordInfo",
    "ContextBuilder",
    "ResolvedModulePath",
    "ScopeContext",
    "SemanticSession",
    "build_frame_scope",
    "build_record_graph",
    "expand_leaf_paths_for",
    "find_nearest_declaration",
    "find_var_in_scope",
    "moduletype_label",
    "resolve_module_path",
    "resolve_moduletype_def",
    "resolve_moduletype_def_strict",
    "resolve_record_field_datatype",
    "resolve_record_type",
    "varname_base",
    "varname_full",
]


def varname_full(value: object) -> str | None:
    """The full reference text of a ``VarRef`` or string, else ``None``."""
    if isinstance(value, VarRef):
        return value.name
    if isinstance(value, str):
        return value
    return None


def varname_base(value: object) -> str | None:
    """The folded base identifier of a variable reference, else ``None``."""
    full = varname_full(value)
    if full is None:
        return None
    base, _field_path = split_dotted_name(full)
    return identifier_key(base) if base else None


def moduletype_label(moduletype: ModuleTypeDef) -> str:
    """The human label for a module-type definition, matching reports."""
    file_label = f" ({moduletype.origin_file})" if moduletype.origin_file else ""
    if moduletype.origin_lib:
        return f"{moduletype.origin_lib}:{moduletype.name}{file_label}"
    return moduletype.name


def _same_stem(left: str, right: str) -> bool:
    try:
        return unit_equal(Path(left).stem, Path(right).stem)
    except (TypeError, ValueError):
        return unit_equal(left, right)


def _is_local_origin(
    origin_file: str | None,
    origin_lib: str | None,
    root_file: str | None,
    root_lib: str | None,
) -> bool:
    if root_file is None and root_lib is None:
        return True
    if origin_file and root_file:
        return _same_stem(origin_file, root_file)
    if origin_lib and root_lib:
        return unit_equal(origin_lib, root_lib)
    return origin_file is None


def _owner_for(datatype: DataType, local: bool, *, root_file: str | None, root_lib: str | None) -> RecordOwner:
    origin_file = getattr(datatype, "origin_file", None)
    origin_lib = getattr(datatype, "origin_lib", None)
    return RecordOwner(
        unit=origin_file or (root_file if local else None),
        library=origin_lib or (root_lib if local else None),
        kind=RecordOwnerKind.LOCAL if local else RecordOwnerKind.DEPENDENCY,
    )


def build_record_graph(
    base_picture: BasePicture,
    *,
    graph: ProjectGraph | None = None,
) -> RecordGraph:
    """The parser record graph for *base_picture* in its project context."""
    return SemanticSession(base_picture, graph=graph).record_graph


class SemanticSession:
    """One parser semantic view for a target picture and its project graph."""

    def __init__(self, base_picture: BasePicture, *, graph: ProjectGraph | None = None) -> None:
        self.base_picture = base_picture
        self.graph = graph
        self._logical_root = base_picture.header.name
        self._display_by_logical: dict[tuple[str, ...], tuple[str, ...]] = {}
        self._scope_graph_by_unit: dict[str, ScopeGraph] = {}
        self._typedef_scope_cache: dict[int, ScopeGraph] = {}
        self._index: ProjectIndex | None = None
        self._use_index_resolution = False
        self._unit_name: str | None = None
        self._unit_names_by_key: dict[str, str] = {}
        self._program_pictures: dict[str, BasePicture] = {}
        self._record_graph: RecordGraph | None = None
        self._record_graph_by_unit: dict[str, RecordGraph] = {}
        self._field_path_cache: dict[
            tuple[RecordGraph, ScalarDatatype | str, tuple[str, ...], str | None],
            str,
        ] = {}
        self._scope_graph: ScopeGraph | None = None
        self._build()

    # ------------------------------------------------------------------
    # Index construction
    # ------------------------------------------------------------------
    def _build(self) -> None:
        if self.graph is None:
            self._build_from_picture()
            return
        self._build_from_graph(self.graph)

    def _build_from_graph(self, graph: ProjectGraph) -> None:
        project = graph.project
        programs = project.programs()
        if not programs:
            raise RuntimeError("project graph has no loaded parser programs")
        accepted_pictures = graph.view.program_pictures()
        target_name = self._find_target_name(accepted_pictures=accepted_pictures)
        if target_name is None:
            raise RuntimeError("project graph does not contain the base picture's program")
        self._index = project.index
        self._use_index_resolution = True
        self._program_pictures = accepted_pictures
        self._unit_name = target_name
        self._unit_names_by_key = {unit_key(name): name for name in accepted_pictures}

    def _find_target_name(self, *, accepted_pictures: Mapping[str, BasePicture]) -> str | None:
        graph = self.graph
        base_picture = self.base_picture
        pictures = dict(accepted_pictures)
        if graph is not None:
            try:
                identity = graph.program_name_for(base_picture)
            except (AttributeError, KeyError, TypeError, ValueError):
                identity = None
            if identity in pictures:
                return identity
        for candidate in (base_picture.program_name, base_picture.name, base_picture.header.name):
            if not candidate:
                continue
            if candidate in pictures:
                return candidate
            for name in pictures:
                if unit_key(name) == unit_key(candidate):
                    return name
        root_file = base_picture.origin_file
        root_lib = base_picture.origin_lib
        if graph is not None and (root_file or root_lib):
            matches = [
                name
                for name, picture in pictures.items()
                if (root_file is None or _is_local_origin(picture.origin_file, picture.origin_lib, root_file, root_lib))
                and (root_lib is None or unit_equal(picture.origin_lib or root_lib, root_lib))
            ]
            if len(matches) == 1:
                return matches[0]
        return None

    def _build_from_picture(self) -> None:
        picture = self.base_picture
        root_file = picture.origin_file
        root_lib = picture.origin_lib
        root_origin_unknown = root_file is None and root_lib is None
        local_datatypes: list[DataType] = []
        dependency_datatypes: list[DataType] = []

        def _append_datatype(datatype: DataType) -> None:
            if root_origin_unknown:
                local = datatype.origin_file is None and datatype.origin_lib is None
            else:
                local = _is_local_origin(datatype.origin_file, datatype.origin_lib, root_file, root_lib)
            target = local_datatypes if local else dependency_datatypes
            target.append(datatype)

        for datatype in picture.datatype_defs or []:
            _append_datatype(datatype)
        local_moduletypes: list[ModuleTypeDef] = []
        dependency_moduletypes: list[ModuleTypeDef] = []

        def _append_moduletype(moduletype: ModuleTypeDef) -> None:
            if root_origin_unknown:
                local = moduletype.origin_file is None and moduletype.origin_lib is None
            else:
                local = _is_local_origin(moduletype.origin_file, moduletype.origin_lib, root_file, root_lib)
            target = local_moduletypes if local else dependency_moduletypes
            target.append(moduletype)

        for moduletype in picture.moduletype_defs or []:
            _append_moduletype(moduletype)
        local_picture = replace(
            picture,
            datatype_defs=local_datatypes,
            moduletype_defs=local_moduletypes,
        )

        def owner_of(datatype: DataType, local: bool) -> RecordOwner:
            return _owner_for(datatype, local, root_file=root_file, root_lib=root_lib)

        self._record_graph = RecordGraph.from_datatypes(
            local_datatypes,
            fallback=dependency_datatypes,
            owner_of=owner_of,
        )
        visible = VisibleDefinitions(
            datatypes=dependency_datatypes,
            moduletypes=dependency_moduletypes,
        )
        self._scope_graph = ScopeGraph.from_basepicture(
            local_picture,
            record_graph=self._record_graph,
            visible_definitions=visible,
            owner=picture.program_name or picture.header.name,
        )
        unit_name = picture.program_name or picture.header.name
        self._unit_name = unit_name
        self._scope_graph_by_unit[unit_name] = self._scope_graph
        self._record_graph_by_unit[unit_name] = self._record_graph
        self._program_pictures = {unit_name: local_picture}
        self._unit_names_by_key = {unit_key(unit_name): unit_name}
        program = SattLineProgram(
            name=unit_name,
            code=picture,
            library=picture.origin_lib,
        )
        self._index = ProjectIndex({unit_name: program})

    # ------------------------------------------------------------------
    # Parser accessors
    # ------------------------------------------------------------------
    @property
    def record_graph(self) -> RecordGraph:
        if self._record_graph is None:
            self._load_record_graph()
        if self._record_graph is None:
            raise RuntimeError("semantic session has no record graph")
        return self._record_graph

    def _load_record_graph(self) -> None:
        index = self._index
        unit_name = self._unit_name
        if index is None or unit_name is None:
            return
        graph = index.type_graph(unit_name)
        self._record_graph = graph
        self._record_graph_by_unit.setdefault(unit_name, graph)

    @property
    def scope_graph(self) -> ScopeGraph:
        if self._scope_graph is None:
            self._load_scope_graph()
        if self._scope_graph is None:
            raise RuntimeError("semantic session has no scope graph")
        return self._scope_graph

    def _load_scope_graph(self) -> None:
        index = self._index
        unit_name = self._unit_name
        if index is None or unit_name is None:
            return
        graph = index.scope_graph(unit_name)
        self._scope_graph = graph
        self._scope_graph_by_unit.setdefault(unit_name, graph)

    @property
    def index(self) -> ProjectIndex | None:
        return self._index

    @property
    def unit_name(self) -> str:
        if self._unit_name is None:
            raise RuntimeError("semantic session has no unit name")
        return self._unit_name

    @property
    def root_backend_path(self) -> tuple[str, ...]:
        return self.scope_graph.root.module_path

    def instance_scopes(
        self,
        *,
        scope: StorageExpansionScope | None = None,
    ) -> ConcreteInstanceScopes:
        """Return the parser's cached concrete instance scopes for this unit.

        A ``scope`` selects one parser-owned targeted expansion; the parser
        caches each scoped view for the index lifetime.
        """
        if self._index is None:
            raise RuntimeError("instance scopes require a parser project index")
        return self._index.instance_scopes(self.unit_name, scope=scope)

    def resolve_instance_variable(
        self,
        instance_path: Sequence[str],
        source: object,
    ) -> InstanceVariableResolution:
        """Resolve one variable reference through the parser's concrete scopes."""
        return self.instance_scopes().resolve_variable(instance_path, source)

    def resolve_instance_global(
        self,
        instance_path: Sequence[str],
        source: object,
    ) -> InstanceVariableResolution:
        """Resolve one global source through the parser's concrete scopes."""
        return self.instance_scopes().resolve_global(instance_path, source)

    def resolve_instance_mapping(
        self,
        instance_path: Sequence[str],
        formal: object,
        *,
        occurrence_index: int | None = None,
    ) -> InstanceBindingResolution:
        """Resolve one formal mapping through the parser's concrete scopes."""
        return self.instance_scopes().resolve_mapping(
            instance_path,
            formal,
            occurrence_index=occurrence_index,
        )

    def record_graph_for(self, moduletype: ModuleTypeDef | None = None) -> RecordGraph:
        if moduletype is not None:
            unit = self._unit_for_definition(moduletype.origin_file, moduletype.origin_lib)
            if unit is not None:
                return self._record_graph_for_unit(unit)
        return self.record_graph

    def _record_graph_for_unit(self, unit_name: str) -> RecordGraph:
        cached = self._record_graph_by_unit.get(unit_name)
        if cached is not None:
            return cached
        if self._index is None:
            raise RuntimeError("semantic session has no parser project index")
        graph = self._index.type_graph(unit_name)
        self._record_graph_by_unit[unit_name] = graph
        return graph

    def scope_graph_for(self, moduletype: ModuleTypeDef) -> ScopeGraph:
        cached = self._typedef_scope_cache.get(id(moduletype))
        if cached is not None:
            return cached
        unit = self._unit_for_definition(moduletype.origin_file, moduletype.origin_lib)
        if unit is not None:
            scope_graph = self._scope_graph_for_unit(unit)
            if self._scope_has_moduletype(scope_graph, moduletype.name):
                self._typedef_scope_cache[id(moduletype)] = scope_graph
                return scope_graph
        elif self.graph is None and self._index is not None:
            # An AST-only session carries merged dependency definitions in its
            # single parser unit, so the base unit's index scope graph owns them.
            scope_graph = self._index.scope_graph(self.unit_name)
            if self._scope_has_moduletype(scope_graph, moduletype.name):
                self._typedef_scope_cache[id(moduletype)] = scope_graph
                return scope_graph
        if unit is None:
            raise RuntimeError(f"module type {moduletype.name!r} has no owning loaded unit")
        raise RuntimeError(f"module type {moduletype.name!r} has no parser scope in unit {unit!r}")

    @staticmethod
    def _scope_has_moduletype(scope_graph: ScopeGraph, name: str) -> bool:
        wanted = identifier_key(name)
        for path, scope in scope_graph.scopes.items():
            if len(path) == 1 and identifier_key(path[0]) == wanted and scope.kind.value == "module_type":
                return True
        return False

    def _scope_graph_for_unit(self, unit_name: str) -> ScopeGraph:
        cached = self._scope_graph_by_unit.get(unit_name)
        if cached is not None:
            return cached
        if self._index is None:
            raise RuntimeError("semantic session has no parser project index")
        graph = self._index.scope_graph(unit_name)
        self._scope_graph_by_unit[unit_name] = graph
        return graph

    def _unit_for_definition(self, origin_file: str | None, origin_lib: str | None) -> str | None:
        if self._index is None:
            return None
        if origin_file or origin_lib:
            for name, picture in self._program_pictures.items():
                same_file = bool(origin_file and picture.origin_file and _same_stem(origin_file, picture.origin_file))
                same_lib = bool(origin_lib and picture.origin_lib and unit_equal(origin_lib, picture.origin_lib))
                if same_file and (
                    not origin_lib or not picture.origin_lib or same_lib or unit_equal(origin_lib, picture.origin_lib)
                ):
                    return name
                if same_lib and (not origin_file or not picture.origin_file or same_file):
                    return name
        if origin_file:
            key = unit_key(Path(origin_file).stem)
            if key in self._unit_names_by_key:
                return self._unit_names_by_key[key]
        if origin_lib:
            key = unit_key(origin_lib)
            if key in self._unit_names_by_key:
                return self._unit_names_by_key[key]
        return None

    def resolve_moduletype(
        self,
        name: str,
        *,
        current_library: str | None = None,
        current_file: str | None = None,
    ) -> ScopeModuleTypeResolution:
        unit = self._unit_for_definition(current_file, current_library)
        if unit is None:
            unit = self.unit_name
        if self._use_index_resolution:
            # ``_use_index_resolution`` is only set together with the parser index.
            index = cast(ProjectIndex, self._index)
            return self._resolve_moduletype_from_index(index, unit, name, current_library=current_library)
        return self._scope_graph_for_unit(unit).resolve_moduletype(name)

    def _resolve_moduletype_from_index(
        self,
        index: ProjectIndex,
        unit: str,
        name: str,
        *,
        current_library: str | None,
    ) -> ScopeModuleTypeResolution:
        view = index.target_view(unit)
        lookup = view.lookup_moduletype_origin(name)
        if lookup is None or lookup.moduletype is None:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.UNRESOLVED,
                reason=OutcomeReason.UNKNOWN_MODULE_TYPE,
                target=name,
                owner=unit,
                unit=unit,
                library=current_library,
                path=(name,),
                scope="target_view",
                detail=f"unknown module type {name!r}",
            )
            return ScopeModuleTypeResolution(outcome=outcome, moduletype=None, source=None)
        definition = lookup.moduletype
        owner = lookup.owner
        library = lookup.library if lookup.library is not None else current_library
        local = owner == view.unit
        if local:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.RESOLVED,
                target=definition.name,
                owner=owner,
                unit=owner,
                library=library,
                path=(definition.name,),
                span=definition.declaration_span,
                detail="local",
            )
            return ScopeModuleTypeResolution(outcome=outcome, moduletype=definition, source="local")
        origin = OutcomeOrigin(
            owner=owner,
            library=library,
            unit=owner,
            target=definition.name,
            path=(definition.name,),
            span=definition.declaration_span,
        )
        outcome = ResolutionOutcome(
            kind=OutcomeKind.INHERITED,
            target=definition.name,
            owner=owner,
            unit=owner,
            library=library,
            inherited_from=origin,
            path=(definition.name,),
            span=definition.declaration_span,
            detail=lookup.source or "target_view",
            provenance=(origin,),
        )
        return ScopeModuleTypeResolution(outcome=outcome, moduletype=definition, source=lookup.source)

    def scope_for_moduletype(self, moduletype: ModuleTypeDef) -> LexicalScope:
        scope_graph = self.scope_graph_for(moduletype)
        # ``scope_graph_for`` guarantees this module-type scope exists.
        return cast(LexicalScope, scope_graph.scope_at((moduletype.name,)).scope)

    # ------------------------------------------------------------------
    # Path translation and display registration
    # ------------------------------------------------------------------
    def register_context(self, module_path: Sequence[str], display_module_path: Sequence[str]) -> None:
        self._display_by_logical[tuple(module_path)] = tuple(display_module_path)

    def logical_to_backend(self, module_path: Sequence[str]) -> tuple[str, ...]:
        path = tuple(module_path)
        if not path:
            return ()
        root = self._logical_root
        root_backend = self.root_backend_path
        first_is_root = identifier_key(path[0]) == identifier_key(root)
        if not first_is_root and len(root_backend) == 1:
            first_is_root = identifier_key(path[0]) == identifier_key(root_backend[0])
        rest = path[1:] if first_is_root else path
        if not rest:
            return root_backend
        if identifier_key(rest[0]).startswith("TYPEDEF:"):
            return (rest[0].split(":", 1)[1], *rest[1:])
        return (*root_backend, *rest)

    def backend_to_logical(self, backend_path: Sequence[str]) -> tuple[str, ...]:
        path = tuple(backend_path)
        root_backend = self.root_backend_path
        if path[: len(root_backend)] == root_backend:
            return (self._logical_root, *path[len(root_backend) :])
        if not path:
            return (self._logical_root,)
        return (self._logical_root, f"TypeDef:{path[0]}", *path[1:])

    def module_tree_path(self, module_path: Sequence[str]) -> tuple[str, ...]:
        path = tuple(module_path)
        if path and identifier_key(path[0]) == identifier_key(self._logical_root):
            return (*self.root_backend_path, *path[1:])
        return (*self.root_backend_path, *path)

    def scope_at_logical(self, module_path: Sequence[str]) -> LexicalScope | None:
        if not module_path:
            return self.scope_graph.root
        backend = self.logical_to_backend(module_path)
        return self.scope_graph.scope_at(backend).scope

    def _loaded_scope_graphs(self) -> tuple[ScopeGraph, ...]:
        graphs: list[ScopeGraph] = []
        seen: set[int] = set()
        candidates = (
            self._scope_graph,
            *self._scope_graph_by_unit.values(),
            *self._typedef_scope_cache.values(),
        )
        for graph in candidates:
            if graph is None or id(graph) in seen:
                continue
            seen.add(id(graph))
            graphs.append(graph)
        return tuple(graphs)

    def child_scope_of(
        self,
        parent_scopes: Iterable[LexicalScope | None],
        child_name: str,
    ) -> LexicalScope | None:
        """Return one child scope from the same graph as one of *parent_scopes*."""
        for parent_scope in parent_scopes:
            if parent_scope is None:
                continue
            parent_path = tuple(parent_scope.module_path)
            child_path = (*parent_path, child_name)
            for graph in self._loaded_scope_graphs():
                if graph.scope_at(parent_path).scope is not parent_scope:
                    continue
                child = graph.scope_at(child_path).scope
                if child is not None:
                    return child
        return None

    def scope_at_backend(
        self,
        backend_path: Sequence[str],
        *,
        fallback_scopes: Sequence[LexicalScope | None] = (),
    ) -> LexicalScope | None:
        path = tuple(backend_path)
        for scope in fallback_scopes:
            if scope is not None and scope.module_path == path:
                return scope
        for graph in self._loaded_scope_graphs():
            found = graph.scope_at(path).scope
            if found is not None:
                return found
        if self._index is not None:
            for unit_name in self._index.programs_by_unit():
                graph = self._scope_graph_for_unit(unit_name)
                found = graph.scope_at(path).scope
                if found is not None:
                    return found
        return None

    def logical_path_for_storage(
        self,
        storage: OutcomeStorage,
        *,
        current_context: ScopeContext | None = None,
    ) -> list[str]:
        backend = tuple(storage.module_path)
        if current_context is not None:
            mapped = current_context.logical_path_for_backend(backend)
            if mapped is not None:
                return mapped
        return list(self.backend_to_logical(backend))

    def display_for_storage(
        self,
        storage: OutcomeStorage,
        *,
        current_context: ScopeContext | None = None,
    ) -> tuple[list[str], list[str]]:
        logical = self.logical_path_for_storage(storage, current_context=current_context)
        display = self.display_for_logical(logical, current_context=current_context)
        return logical, display

    def display_for_logical(
        self,
        module_path: Sequence[str],
        *,
        current_context: ScopeContext | None = None,
    ) -> list[str]:
        path = tuple(module_path)
        if current_context is not None and tuple(current_context.module_path) == path:
            return list(current_context.display_module_path)
        registered = self._display_by_logical.get(path)
        if registered is not None:
            return list(registered)
        if not path:
            return []
        display = [decorate_segment(path[0], "BP")]
        for segment in path[1:]:
            if identifier_key(segment).startswith("TYPEDEF:"):
                display.append(decorate_segment(segment, "TD"))
            else:
                display.append(segment)
        return display


class ScopeContext:
    """Parser-backed lexical scope with SattLint's analyzer-facing shape."""

    def __init__(
        self,
        *,
        session: SemanticSession,
        primary: LexicalScope,
        fallback: LexicalScope | None = None,
        module_path: Sequence[str],
        display_module_path: Sequence[str],
        current_library: str | None = None,
        current_file: str | None = None,
        parent_context: ScopeContext | None = None,
        moduleparameter_keys: frozenset[str] | None = None,
        submodule_mapped_source_keys: set[tuple[str, ...]] | None = None,
        mapping_overrides: dict[str, tuple[Variable, str, list[str], list[str]]] | None = None,
        owns_lexical_scopes: bool = True,
    ) -> None:
        self.session = session
        self._primary = primary
        self._fallback = fallback
        self._owns_lexical_scopes = owns_lexical_scopes
        self.module_path = list(module_path)
        self.display_module_path = list(display_module_path)
        self.module_path_tuple = tuple(self.module_path)
        self.display_module_path_tuple = tuple(self.display_module_path)
        self._folded_module_path: tuple[str, ...] | None = None
        self.current_library = current_library
        self.current_file = current_file
        self.parent_context = parent_context
        self.submodule_mapped_source_keys: set[tuple[str, ...]] = (
            set() if submodule_mapped_source_keys is None else submodule_mapped_source_keys
        )
        self._resolve_cache: dict[str, tuple[Variable | None, str, list[str], list[str]]] = {}
        self._field_path_cache: dict[
            tuple[object, ScalarDatatype | str, tuple[str, ...], str | None],
            str,
        ] = {}
        self.nearest_declaration_cache: dict[str, tuple[Variable, list[str], list[str]] | None] = {}
        self._mapping_overrides: dict[str, tuple[Variable, str, list[str], list[str]]] = (
            {} if mapping_overrides is None else dict(mapping_overrides)
        )
        self._moduleparameter_keys: frozenset[str]
        if moduleparameter_keys is not None:
            self._moduleparameter_keys = frozenset(moduleparameter_keys)
        elif primary.parameter_names:
            self._moduleparameter_keys = primary.parameter_names
        elif fallback is not None:
            self._moduleparameter_keys = fallback.parameter_names
        else:
            self._moduleparameter_keys = frozenset()
        self._env = self._build_env()
        self._param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]] | None = (
            dict(self._mapping_overrides) if self._mapping_overrides else None
        )
        session.register_context(module_path, display_module_path)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------
    @property
    def env(self) -> dict[str, Variable]:
        return self._env

    @property
    def folded_module_path(self) -> tuple[str, ...]:
        """Identifier keys of this scope's module path, computed once."""
        folded = self._folded_module_path
        if folded is None:
            folded = tuple(identifier_key(segment) for segment in self.module_path)
            self._folded_module_path = folded
        return folded

    @property
    def param_mappings(self) -> dict[str, tuple[Variable, str, list[str], list[str]]]:
        mappings = self._param_mappings
        if mappings is None:
            mappings = self._build_param_mappings()
            self._param_mappings = mappings
        return mappings

    @property
    def moduleparameter_keys(self) -> frozenset[str]:
        return self._moduleparameter_keys

    # ------------------------------------------------------------------
    # Canonical parser-backed helpers
    # ------------------------------------------------------------------
    def _build_env(self) -> dict[str, Variable]:
        env: dict[str, Variable] = {}
        for source in (self._fallback, self._primary):
            if source is None:
                continue
            for key, declaration in source.declarations.items():
                variable = declaration.declaration
                if variable is not None:
                    env[key] = variable
        return env

    def _own_logical_path(self, backend_path: tuple[str, ...]) -> list[str] | None:
        if not self._owns_lexical_scopes:
            return None
        primary = self._primary
        if primary.module_path == backend_path:
            return list(self.module_path)
        fallback = self._fallback
        if (
            fallback is not None
            and fallback.module_path == backend_path
            and primary.kind.value == "module_type_instance"
            and fallback.kind.value == "module_type"
        ):
            return list(self.module_path)
        return None

    def logical_path_for_backend(self, backend_path: Sequence[str]) -> list[str] | None:
        """Logical path owned by this context or one of its ancestors."""
        path = tuple(backend_path)
        mapped = self._own_logical_path(path)
        if mapped is not None:
            return mapped
        ancestor = self.parent_context
        while isinstance(ancestor, ScopeContext):
            mapped = ancestor._own_logical_path(path)
            if mapped is not None:
                return mapped
            ancestor = ancestor.parent_context
        return None

    def _record_graph(self) -> RecordGraph:
        return self.session.record_graph

    def _source_variable(self, storage: OutcomeStorage, lexical: LexicalScope | None) -> Variable | None:
        root_name = storage.segments[0] if storage.segments else ""
        if not root_name:
            return None
        scope = self.session.scope_at_backend(
            storage.module_path,
            fallback_scopes=(self._primary, self._fallback, lexical),
        )
        if scope is not None:
            lookup = scope.lookup(root_name)
            if lookup.declaration is not None and lookup.declaration.declaration is not None:
                return lookup.declaration.declaration
            declaration = scope.declarations.get(identifier_key(root_name))
            if declaration is not None and declaration.declaration is not None:
                return declaration.declaration
        return self._env.get(identifier_key(root_name))

    def _field_path_text(
        self,
        source_var: Variable,
        field_offset: Sequence[str],
        storage: OutcomeStorage | None = None,
    ) -> str:
        offset = tuple(field_offset)
        if not offset and storage is not None:
            offset = tuple(storage.field_offset)
        if not offset:
            return ""
        library = (storage.library if storage is not None else None) or self.current_library
        record_graph = self.session.record_graph
        cache = getattr(self.session, "_field_path_cache", None)
        if cache is None:
            cache = self._field_path_cache
        cache_key = (record_graph, source_var.datatype, offset, library)
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
        resolution = record_graph.lookup_field_path(
            source_var.datatype,
            offset,
            library=library,
        )
        if resolution.resolved and resolution.fields:
            field_path = ".".join(field.name for field in resolution.fields)
        else:
            field_path = ".".join(offset)
        cache[cache_key] = field_path
        return field_path

    def _resolution_result(
        self,
        resolution: ScopeVariableResolution,
        lexical: LexicalScope,
    ) -> tuple[Variable | None, str, list[str], list[str]]:
        storage = resolution.storage or resolution.outcome.source_storage
        if storage is not None and resolution.outcome.kind in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}:
            source_var = self._source_variable(storage, lexical)
            if source_var is not None:
                field_prefix = self._field_path_text(source_var, resolution.field_offset, storage)
                logical = self.session.logical_path_for_storage(storage, current_context=self)
                display = self.session.display_for_logical(logical, current_context=self)
                return source_var, field_prefix, logical, display
        if (
            storage is None
            and resolution.outcome.kind in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}
            and resolution.literal_value is not None
            and resolution.declaration is not None
            and resolution.declaration.declaration is not None
        ):
            return (
                resolution.declaration.declaration,
                ".".join(resolution.field_offset),
                list(self.module_path),
                list(self.display_module_path),
            )
        declaration = resolution.declaration
        reference_path = resolution.outcome.path
        if resolution.mapping is not None and len(reference_path) > 1:
            base_result = lexical.resolve_variable(reference_path[0], record_graph=self._record_graph())
            if base_result is not resolution and (
                base_result.resolved or base_result.alias_chain or base_result.outcome.source_storage is not None
            ):
                base_var, base_field, base_logical, base_display = self._resolution_result(base_result, lexical)
                if base_var is not None:
                    tail_field = ".".join(reference_path[1:])
                    field = ".".join(part for part in (base_field, tail_field) if part)
                    return base_var, field, base_logical, base_display
        if declaration is not None and declaration.declaration is not None:
            field = ".".join(reference_path[1:]) if len(reference_path) > 1 else ".".join(resolution.field_offset)
            logical = list(self.module_path)
            display = list(self.display_module_path)
            root_name = reference_path[0] if reference_path else ""
            lookup = lexical.lookup(root_name) if root_name else None
            if lookup is not None and lookup.resolved and lookup.scope is not None:
                declaring_path = lookup.scope.module_path
                mapped = self.logical_path_for_backend(declaring_path)
                if mapped is None:
                    mapped = list(self.session.backend_to_logical(declaring_path))
                if mapped != logical:
                    logical = mapped
                    display = self.session.display_for_logical(logical, current_context=self)
            return declaration.declaration, field, logical, display
        ref_text = resolution.outcome.target or ""
        _base, field = split_dotted_name(ref_text)
        return None, ".".join(field), list(self.module_path), list(self.display_module_path)

    def _resolution_variable(self, value: object) -> tuple[ScopeVariableResolution, LexicalScope]:
        primary = self._primary
        record_graph = self._record_graph()
        result = primary.resolve_variable(value, record_graph=record_graph)
        root_name = ""
        if isinstance(value, VarRef):
            root_name = value.name.split(".", 1)[0]
        elif isinstance(value, str):
            root_name = value.split(".", 1)[0]
        root_key = identifier_key(root_name)
        declared_here = root_key in primary.declarations or root_key in primary.parameter_names
        if result.resolved or result.alias_chain or result.outcome.source_storage is not None:
            return result, primary
        if declared_here:
            return result, primary
        fallback = self._fallback
        if fallback is not None and (root_key in fallback.declarations or root_key in fallback.parameter_names):
            fallback_result = fallback.resolve_variable(value, record_graph=record_graph)
            if (
                fallback_result.resolved
                or fallback_result.alias_chain
                or fallback_result.outcome.source_storage is not None
                or fallback_result.declaration is not None
            ):
                return fallback_result, fallback
        return result, primary

    def _build_param_mappings(self) -> dict[str, tuple[Variable, str, list[str], list[str]]]:
        mappings: dict[str, tuple[Variable, str, list[str], list[str]]] = {}
        primary = self._primary
        record_graph = self._record_graph()
        for mapping in primary.mappings:
            if not mapping.selected:
                continue
            if mapping.source_kind is MappingSourceKind.GLOBAL or mapping.source_kind is MappingSourceKind.LITERAL:
                continue
            result = primary.resolve_variable(mapping.target_name, record_graph=record_graph)
            storage = result.storage or result.outcome.source_storage
            if storage is None or result.outcome.kind not in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}:
                continue
            source_var = self._source_variable(storage, primary)
            if source_var is None:
                continue
            field_prefix = self._field_path_text(source_var, result.field_offset, storage)
            logical = self.session.logical_path_for_storage(storage, current_context=self)
            display = self.session.display_for_logical(logical, current_context=self)
            mappings[identifier_key(mapping.target_name)] = (source_var, field_prefix, logical, display)
        return mappings

    # ------------------------------------------------------------------
    # Analyzer-facing lookup API
    # ------------------------------------------------------------------
    def resolve_variable(self, var_ref: str) -> tuple[Variable | None, str, list[str], list[str]]:
        cache_key = identifier_key(var_ref)
        cached = self._resolve_cache.get(cache_key)
        if cached is not None:
            return cached
        if self._mapping_overrides:
            base, _separator, field = var_ref.partition(".")
            override = self._mapping_overrides.get(identifier_key(base))
            if override is not None:
                source_var, prefix, decl_path, display_path = override
                if prefix and field:
                    field = f"{prefix}.{field}"
                elif prefix:
                    field = prefix
                result = (source_var, field, list(decl_path), list(display_path))
                self._resolve_cache[cache_key] = result
                return result
        resolution, lexical = self._resolution_variable(var_ref)
        result = self._resolution_result(resolution, lexical)
        self._resolve_cache[cache_key] = result
        return result

    def resolve_global_name(self, base_name: str) -> tuple[Variable | None, list[str], list[str]]:
        if not base_name:
            return None, list(self.module_path), list(self.display_module_path)
        record_graph = self._record_graph()
        candidates = [scope for scope in (self._primary, self._fallback) if scope is not None]
        for lexical in candidates:
            result = lexical.resolve_global(base_name, record_graph=record_graph)
            if result.resolved and result.declaration is not None:
                variable = result.declaration.declaration
                storage = result.storage or result.outcome.source_storage
                if storage is not None:
                    if variable is None:
                        variable = self._source_variable(storage, lexical)
                    logical = self.session.logical_path_for_storage(storage, current_context=self)
                elif result.scope is not None:
                    mapped = self.logical_path_for_backend(result.scope.module_path)
                    logical = (
                        mapped
                        if mapped is not None
                        else list(self.session.backend_to_logical(result.scope.module_path))
                    )
                else:
                    logical = list(self.module_path)
                display = self.session.display_for_logical(logical, current_context=self)
                return variable, logical, display
        return None, list(self.module_path), list(self.display_module_path)

    def nearest_declaration(self, base_name: str) -> tuple[Variable, list[str], list[str]] | None:
        cache_key = identifier_key(base_name)
        cache = self.nearest_declaration_cache
        if cache_key in cache:
            return cache[cache_key]
        for lexical in (self._primary, self._fallback):
            if lexical is None:
                continue
            result = lexical.lookup(base_name)
            if result.resolved and result.declaration is not None and result.declaration.declaration is not None:
                declaring = result.scope or lexical
                mapped = self.logical_path_for_backend(declaring.module_path)
                logical = mapped if mapped is not None else list(self.session.backend_to_logical(declaring.module_path))
                display = self.session.display_for_logical(logical, current_context=self)
                found = (result.declaration.declaration, logical, display)
                cache[cache_key] = found
                return found
        cache[cache_key] = None
        return None

    def with_path(self, module_path: Sequence[str], display_module_path: Sequence[str]) -> ScopeContext:
        context = ScopeContext(
            session=self.session,
            primary=self._primary,
            fallback=self._fallback,
            module_path=module_path,
            display_module_path=display_module_path,
            current_library=self.current_library,
            current_file=self.current_file,
            parent_context=self,
            moduleparameter_keys=self._moduleparameter_keys,
            owns_lexical_scopes=False,
        )
        context.submodule_mapped_source_keys = self.submodule_mapped_source_keys
        return context


def find_nearest_declaration(
    context: ScopeContext,
    base_name: str,
) -> tuple[Variable, list[str], list[str]] | None:
    """Return the nearest declaration a reference names, ignoring aliases."""
    return context.nearest_declaration(base_name)


def build_frame_scope(
    frame: FrameModule,
    parent_context: ScopeContext,
    module_path: list[str],
    display_module_path: list[str],
) -> ScopeContext:
    """Return the parser frame scope with the analyzer parent link retained."""
    session = parent_context.session
    lexical = session.scope_at_logical(module_path)
    if lexical is None or lexical.kind.value != "frame":
        child = session.child_scope_of((parent_context._primary, parent_context._fallback), frame.header.name)
        if child is not None and child.kind.value == "frame":
            lexical = child
    if lexical is None or lexical.kind.value != "frame":
        raise RuntimeError(f"parser scope missing for frame module {frame.header.name!r} at {'.'.join(module_path)}")
    return ScopeContext(
        session=session,
        primary=lexical,
        module_path=module_path,
        display_module_path=display_module_path,
        current_library=parent_context.current_library,
        current_file=parent_context.current_file,
        parent_context=parent_context,
    )


class ContextBuilder:
    """Build analyzer scope contexts from the parser's immutable scopes."""

    def __init__(
        self,
        base_picture: BasePicture,
        symbol_table: object | None = None,
        type_graph: object | None = None,
        issues: list[object] | None = None,
        global_lookup_fn: Callable[[str], Variable | None] | None = None,
        root_library: str | None = None,
        *,
        graph: ProjectGraph | None = None,
        session: SemanticSession | None = None,
    ):
        self.bp = base_picture
        self.symbol_table = symbol_table
        self.issues = [] if issues is None else issues
        self.global_lookup_fn = global_lookup_fn
        self.root_library = root_library if root_library is not None else getattr(base_picture, "origin_lib", None)
        self.session = session if session is not None else SemanticSession(base_picture, graph=graph)
        if isinstance(type_graph, RecordGraph):
            self.session._record_graph = type_graph
        self.type_graph = self.session.record_graph
        self._context_cache: dict[tuple[str, ...], ScopeContext] = {}
        self._typedef_context_cache: dict[tuple[int, int, int, tuple[str, ...], tuple[str, ...]], ScopeContext] = {}
        self._typedef_static_env_cache: dict[int, tuple[ModuleTypeDef, dict[str, Variable]]] = {}

    def _wrap(
        self,
        *,
        primary: LexicalScope | None,
        fallback: LexicalScope | None = None,
        module_path: Sequence[str],
        display_module_path: Sequence[str],
        current_library: str | None,
        current_file: str | None,
        parent_context: ScopeContext | None = None,
        mapping_overrides: dict[str, tuple[Variable, str, list[str], list[str]]] | None = None,
        session: SemanticSession | None = None,
    ) -> ScopeContext:
        if primary is None:
            raise RuntimeError(f"parser scope missing for module path {'.'.join(module_path)}")
        return ScopeContext(
            session=self.session if session is None else session,
            primary=primary,
            fallback=fallback,
            module_path=module_path,
            display_module_path=display_module_path,
            current_library=current_library,
            current_file=current_file,
            parent_context=parent_context,
            mapping_overrides=mapping_overrides,
        )

    def resolve_moduletype(
        self,
        name: str,
        *,
        current_library: str | None = None,
        current_file: str | None = None,
    ) -> ModuleTypeDef | None:
        """Resolve a module-type name through the parser project visibility."""
        return self.session.resolve_moduletype(
            name,
            current_library=current_library,
            current_file=current_file,
        ).moduletype

    def build_for_basepicture(self) -> ScopeContext:
        key = (self.bp.header.name,)
        cached = self._context_cache.get(key)
        if cached is not None:
            return cached
        root = self.session.scope_graph.root
        display = [decorate_segment(self.bp.header.name, "BP")]
        context = self._wrap(
            primary=root,
            module_path=[self.bp.header.name],
            display_module_path=display,
            current_library=self.root_library,
            current_file=self.bp.origin_file,
            parent_context=None,
        )
        self._context_cache[key] = context
        return context

    @staticmethod
    def _parent_scopes(parent_context: ScopeContext | None) -> tuple[LexicalScope | None, ...]:
        if parent_context is None:
            return ()
        return (parent_context._primary, parent_context._fallback)

    def _find_child_scope(
        self,
        parent_context: ScopeContext | None,
        parent_scopes: Sequence[LexicalScope | None],
        child_name: str,
        expected_kind: str,
    ) -> tuple[LexicalScope | None, SemanticSession]:
        if parent_context is None:
            return None, self.session
        sessions: list[SemanticSession] = [self.session]
        parent_session = parent_context.session
        if parent_session is not self.session:
            sessions.insert(0, parent_session)
        for session in sessions:
            child = session.child_scope_of(parent_scopes, child_name)
            if child is not None and child.kind.value == expected_kind:
                return child, session
        return None, self.session

    def _resolve_scope_in_moduletype_expansion(
        self,
        parent_context: ScopeContext,
        module_path: list[str],
        expected_kind: str,
    ) -> tuple[LexicalScope | None, LexicalScope | None, SemanticSession]:
        """Resolve a scope deep inside a moduletype reached through instance expansion.

        The parser does not expand ModuleTypeInstance children inline in the
        target's scope graph. When a path navigates through a ModuleTypeInstance
        into the moduletype's internal structure (for example through intermediate
        FrameModules), the target scope exists only in the moduletype's own scope
        graph at the moduletype-relative path. Walk up the parent context chain to
        find the ModuleTypeInstance expansion point, compute the relative path
        within the moduletype, and look up the scope there.

        Two context shapes represent a moduletype expansion point:
        - ``build_for_typedef`` sets primary=module_type_instance and
          fallback=module_type (root-owned moduletypes).
        - ``build_dependency_instance_context`` sets primary=module_type and
          fallback=None (dependency-owned moduletypes from libraries).

        Only contexts with ``owns_lexical_scopes=True`` are considered, because
        repathed frame contexts (``with_path``) inherit the same primary and
        fallback scopes but must not be treated as the expansion point.
        """
        ancestor = parent_context
        while ancestor is not None:
            if not ancestor._owns_lexical_scopes:
                ancestor = ancestor.parent_context
                continue
            primary = ancestor._primary
            fallback = ancestor._fallback
            moduletype_scope: LexicalScope | None = None
            if (
                primary.kind.value == "module_type_instance"
                and fallback is not None
                and fallback.kind.value == "module_type"
            ):
                moduletype_scope = fallback
            elif primary.kind.value == "module_type":
                moduletype_scope = primary
            if moduletype_scope is not None:
                ancestor_depth = len(ancestor.module_path)
                if len(module_path) <= ancestor_depth:
                    return None, None, self.session
                relative_path = module_path[ancestor_depth:]
                backend_path = (*moduletype_scope.module_path, *relative_path)
                scope = ancestor.session.scope_at_backend(backend_path)
                if scope is not None and scope.kind.value == expected_kind:
                    return scope, moduletype_scope, ancestor.session
                return None, None, self.session
            ancestor = ancestor.parent_context
        return None, None, self.session

    def build_for_single(
        self,
        mod: SingleModule,
        parent_context: ScopeContext,
        module_path: list[str],
        display_module_path: list[str],
    ) -> ScopeContext:
        session = self.session
        primary = session.scope_at_logical(module_path)
        fallback = None
        if primary is None or primary.kind.value != "single_module":
            relative, relative_session = self._find_child_scope(
                parent_context,
                self._parent_scopes(parent_context),
                mod.header.name,
                "single_module",
            )
            if relative is not None:
                primary = relative
                session = relative_session
                fallback = parent_context._fallback
        if primary is None or primary.kind.value != "single_module":
            primary, fallback, session = self._resolve_scope_in_moduletype_expansion(
                parent_context,
                module_path,
                "single_module",
            )
        if primary is None or primary.kind.value != "single_module":
            raise RuntimeError(f"parser scope missing for single module {mod.header.name!r} at {'.'.join(module_path)}")
        return self._wrap(
            primary=primary,
            fallback=fallback,
            module_path=module_path,
            display_module_path=display_module_path,
            current_library=parent_context.current_library,
            current_file=parent_context.current_file or getattr(self.bp, "origin_file", None),
            parent_context=parent_context,
            session=session,
        )

    def build_for_frame(
        self,
        frame: FrameModule,
        parent_context: ScopeContext,
        module_path: list[str],
        display_module_path: list[str],
    ) -> ScopeContext:
        session = self.session
        primary = session.scope_at_logical(module_path)
        fallback = None
        if primary is None or primary.kind.value != "frame":
            relative, relative_session = self._find_child_scope(
                parent_context,
                self._parent_scopes(parent_context),
                frame.header.name,
                "frame",
            )
            if relative is not None:
                primary = relative
                session = relative_session
                fallback = parent_context._fallback
        if primary is None or primary.kind.value != "frame":
            primary, fallback, session = self._resolve_scope_in_moduletype_expansion(
                parent_context,
                module_path,
                "frame",
            )
        if primary is None or primary.kind.value != "frame":
            raise RuntimeError(
                f"parser scope missing for frame module {frame.header.name!r} at {'.'.join(module_path)}"
            )
        return self._wrap(
            primary=primary,
            fallback=fallback,
            module_path=module_path,
            display_module_path=display_module_path,
            current_library=parent_context.current_library,
            current_file=parent_context.current_file,
            parent_context=parent_context,
            session=session,
        )

    def _concrete_param_mappings(
        self,
        moduletype: ModuleTypeDef,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext | None,
    ) -> dict[str, tuple[Variable, str, list[str], list[str]]] | None:
        if parent_context is None:
            return None
        template_scope: LexicalScope | None = None
        for parent_scope in (parent_context._fallback, parent_context._primary):
            if parent_scope is None or parent_scope.kind.value not in {"module_type", "base_picture"}:
                continue
            candidate, _session = self._find_child_scope(
                parent_context,
                (parent_scope,),
                instance.header.name,
                "module_type_instance",
            )
            if candidate is not None:
                template_scope = candidate
                break
        if template_scope is None:
            return None
        mappings: dict[str, tuple[Variable, str, list[str], list[str]]] = {}
        for mapping in template_scope.mappings:
            if not mapping.selected or "." in mapping.target_name:
                continue
            source_path = mapping.source_path
            if not source_path:
                continue
            if mapping.source_kind is MappingSourceKind.VARIABLE:
                source_ref = ".".join(source_path)
                source_var, field_prefix, decl_path, display_path = parent_context.resolve_variable(source_ref)
            elif mapping.source_kind is MappingSourceKind.GLOBAL:
                source_var, decl_path, display_path = parent_context.resolve_global_name(source_path[0])
                field_prefix = ".".join(source_path[1:])
            else:
                continue
            if source_var is None:
                continue
            mappings[identifier_key(mapping.target_name)] = (
                source_var,
                field_prefix,
                list(decl_path),
                list(display_path),
            )
        return mappings or None

    def build_for_unresolved_instance(
        self,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext,
        module_path: Sequence[str],
        display_module_path: Sequence[str],
    ) -> ScopeContext:
        session = self.session
        primary = session.scope_at_logical(module_path)
        fallback = None
        if primary is None or primary.kind.value != "module_type_instance":
            relative, relative_session = self._find_child_scope(
                parent_context,
                self._parent_scopes(parent_context),
                instance.header.name,
                "module_type_instance",
            )
            if relative is not None:
                primary = relative
                session = relative_session
                fallback = parent_context._fallback
        if primary is None or primary.kind.value != "module_type_instance":
            resolved, resolved_fallback, resolved_session = self._resolve_scope_in_moduletype_expansion(
                parent_context,
                list(module_path),
                "module_type_instance",
            )
            if resolved is not None:
                primary = resolved
                fallback = resolved_fallback
                session = resolved_session
        if primary is None or primary.kind.value != "module_type_instance":
            raise RuntimeError(
                f"parser scope missing for module type instance {instance.header.name!r} at {'.'.join(module_path)}"
            )
        context = self._wrap(
            primary=primary,
            fallback=fallback,
            module_path=module_path,
            display_module_path=display_module_path,
            current_library=parent_context.current_library,
            current_file=parent_context.current_file,
            parent_context=parent_context,
            session=session,
        )
        if fallback is not None:
            # An unresolved instance declares no names of its own, but a
            # reference still resolves through the enclosing lexical scope.
            context._env = {}
        return context

    def build_for_typedef(
        self,
        moduletype: ModuleTypeDef,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext | None = None,
        module_path: list[str] | None = None,
        display_module_path: list[str] | None = None,
    ) -> ScopeContext:
        module_path = module_path or []
        display_module_path = display_module_path or []
        cache_key = (
            id(moduletype),
            id(instance),
            id(parent_context),
            tuple(module_path),
            tuple(display_module_path),
        )
        cached_context = self._typedef_context_cache.get(cache_key)
        if cached_context is not None:
            return cached_context
        session = self.session
        mapping_overrides = self._concrete_param_mappings(moduletype, instance, parent_context)
        primary = session.scope_at_logical(module_path) if module_path else None
        if primary is None or primary.kind.value != "module_type_instance":
            relative, relative_session = self._find_child_scope(
                parent_context,
                self._parent_scopes(parent_context),
                instance.header.name,
                "module_type_instance",
            )
            if relative is not None:
                primary = relative
                session = relative_session
        if (primary is None or primary.kind.value != "module_type_instance") and parent_context is not None:
            resolved, _moduletype_scope, resolved_session = self._resolve_scope_in_moduletype_expansion(
                parent_context,
                list(module_path),
                "module_type_instance",
            )
            if resolved is not None:
                primary = resolved
                session = resolved_session
        if primary is None or primary.kind.value != "module_type_instance":
            raise RuntimeError(
                f"parser scope missing for module type instance {instance.header.name!r} at {'.'.join(module_path)}"
            )
        fallback = session.scope_for_moduletype(moduletype)
        current_library = moduletype.origin_lib or (
            parent_context.current_library if parent_context is not None else None
        )
        current_file = moduletype.origin_file or (parent_context.current_file if parent_context is not None else None)
        context = self._wrap(
            primary=primary,
            fallback=fallback,
            module_path=module_path,
            display_module_path=display_module_path,
            current_library=current_library,
            current_file=current_file,
            parent_context=parent_context,
            mapping_overrides=mapping_overrides,
            session=session,
        )
        shared = self._typedef_static_env_cache.get(id(moduletype))
        if shared is None:
            self._typedef_static_env_cache[id(moduletype)] = (moduletype, context._env)
        else:
            context._env = shared[1]
        self._typedef_context_cache[cache_key] = context
        return context

    def build_typedef_declaration(
        self,
        moduletype: ModuleTypeDef,
        module_path: list[str],
        display_module_path: list[str] | None = None,
    ) -> ScopeContext:
        scope = self.session.scope_for_moduletype(moduletype)
        display = (
            list(display_module_path)
            if display_module_path is not None
            else self.session.display_for_logical(module_path)
        )
        return self._wrap(
            primary=scope,
            module_path=module_path,
            display_module_path=display,
            current_library=moduletype.origin_lib or getattr(self.bp, "origin_lib", None),
            current_file=moduletype.origin_file or getattr(self.bp, "origin_file", None),
            parent_context=None,
        )

    @staticmethod
    def resolve_variable_in_scope(
        base_picture: BasePicture,
        instance_path: list[str],
        var_name: str,
        *,
        graph: ProjectGraph | None = None,
    ) -> Variable | None:
        if not var_name:
            return None
        root_name = base_picture.header.name
        raw_segments = list(instance_path)
        if raw_segments and identifier_key(raw_segments[0]) == identifier_key(root_name):
            raw_segments = raw_segments[1:]
        target_segments = raw_segments[:-1] if raw_segments else []
        module_path = [root_name, *target_segments]
        resolution = SemanticSession(base_picture, graph=graph).resolve_instance_global(module_path, var_name)
        if not resolution.resolved or resolution.declaration is None:
            return None
        return resolution.declaration.declaration

    def context_at_logical_path(self, module_path: Sequence[str]) -> ScopeContext | None:
        base_picture = self.bp
        root_name = base_picture.header.name
        segments = list(module_path)
        if segments and identifier_key(segments[0]) == identifier_key(root_name):
            segments = segments[1:]
        context = self.build_for_basepicture()
        current_node: ModuleTreeParent = base_picture
        current_path = [root_name]
        for segment in segments:
            child: SubmoduleNode | None = next(
                (
                    candidate
                    for candidate in (current_node.submodules or [])
                    if identifier_key(candidate.header.name) == identifier_key(segment)
                ),
                None,
            )
            if child is None:
                return None
            child_path = [*current_path, child.header.name]
            if isinstance(child, SingleModule):
                context = self.build_for_single(
                    child, context, child_path, [*context.display_module_path, child.header.name]
                )
                current_node = child
            elif isinstance(child, FrameModule):
                context = self.build_for_frame(
                    child, context, child_path, [*context.display_module_path, child.header.name]
                )
                current_node = child
            else:
                resolved = self.session.resolve_moduletype(
                    child.moduletype_name,
                    current_library=context.current_library,
                    current_file=context.current_file,
                )
                if not resolved.resolved or resolved.moduletype is None:
                    return None
                moduletype = resolved.moduletype
                context = self.build_for_typedef(
                    moduletype,
                    child,
                    context,
                    module_path=child_path,
                    display_module_path=[*context.display_module_path, child.header.name],
                )
                current_node = moduletype
            current_path = child_path
        return context


def find_var_in_scope(
    bp: BasePicture,
    instance_path: list[str],
    var_name: str,
    *,
    graph: ProjectGraph | None = None,
) -> Variable | None:
    return ContextBuilder.resolve_variable_in_scope(
        bp,
        instance_path,
        var_name,
        graph=graph,
    )


@dataclass(frozen=True)
class ResolvedModulePath:
    node: ModuleNode
    path: list[str]
    display_path_str: str
    current_library: str | None = None
    current_file: str | None = None


def _module_children(
    node: ModuleNode,
    session: SemanticSession,
    *,
    current_library: str | None,
    current_file: str | None,
) -> list[ModuleNode]:
    if isinstance(node, ModuleTypeInstance):
        resolved = session.resolve_moduletype(
            node.moduletype_name,
            current_library=current_library,
            current_file=current_file,
        )
        if not resolved.resolved or resolved.moduletype is None:
            raise ValueError(
                f"Unknown moduletype {node.moduletype_name!r}. Available moduletype defs: "
                f"{sorted({definition.name for definition in (session.base_picture.moduletype_defs or [])})[:50]}"
            )
        return [*resolved.moduletype.submodules]
    return [*node.submodules]


def resolve_moduletype_def(
    base_picture: BasePicture,
    moduletype_name: str,
    *,
    current_library: str | None = None,
    current_file: str | None = None,
    graph: ProjectGraph | None = None,
) -> ModuleTypeDef:
    """Resolve one module type through the parser, raising when it is unknown."""
    result = SemanticSession(base_picture, graph=graph).resolve_moduletype(
        moduletype_name,
        current_library=current_library,
        current_file=current_file,
    )
    if result.moduletype is None:
        raise ValueError(result.outcome.detail or f"Unknown moduletype {moduletype_name!r}")
    return result.moduletype


def resolve_moduletype_def_strict(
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
    """Resolver seam kept at analyzer module level for tests and plugins.

    The parser owns module-type selection through the shared semantic session;
    legacy lookup hints that the parser no longer consumes are accepted for
    call compatibility and explicitly ignored here.
    """
    del unavailable_libraries, moduletype_index, library_dependencies, source_dependencies, respect_privacy
    return resolve_moduletype_def(
        base_picture,
        moduletype_name,
        current_library=current_library,
        current_file=current_file,
    )


def resolve_module_path(  # noqa: PLR0915
    base_picture: BasePicture,
    module_path: str,
    *,
    session: SemanticSession | None = None,
    detailed: bool = True,
) -> ResolvedModulePath:
    """Resolve a strict dotted module path using parser module-type selection."""
    import difflib  # noqa: PLC0415

    raw = (module_path or "").strip()
    if not raw:
        raise ValueError("Empty module path")
    prefix = f"{base_picture.header.name}."
    if identifier_key(raw).startswith(identifier_key(prefix)):
        raw = raw[len(prefix) :].strip()
    if not raw:
        raise ValueError("Module path cannot point to BasePicture itself")
    if raw.startswith(".") or raw.endswith(".") or ".." in raw:
        raise ValueError(f"Invalid module path syntax: {module_path!r}")
    segments = raw.split(".")
    if any(not segment.strip() for segment in segments):
        raise ValueError(f"Invalid module path syntax: {module_path!r}")

    session = SemanticSession(base_picture) if session is None else session
    current: ModuleNode = base_picture
    resolved_path = [base_picture.header.name]
    current_library = base_picture.origin_lib
    current_file = base_picture.origin_file
    for segment in segments:
        wanted = segment.strip()
        candidates = _module_children(
            current,
            session,
            current_library=current_library,
            current_file=current_file,
        )
        if not candidates:
            raise ValueError(
                f"Module path {module_path!r} cannot continue past {resolved_path[-1]!r} "
                f"(node type: {type(current).__name__})."
            )
        matches = [
            candidate for candidate in candidates if identifier_key(candidate.header.name) == identifier_key(wanted)
        ]
        if not matches:
            if not detailed:
                raise ValueError(f"Unknown module path segment {wanted!r} under {'.'.join(resolved_path)!r}.")
            names = [candidate.header.name for candidate in candidates]
            close = difflib.get_close_matches(wanted, names, n=5, cutoff=0.6)
            details: list[str] = []
            for candidate in candidates:
                if isinstance(candidate, ModuleTypeInstance):
                    resolved = session.resolve_moduletype(
                        candidate.moduletype_name,
                        current_library=current_library,
                        current_file=current_file,
                    )
                    if resolved.resolved and resolved.moduletype is not None:
                        details.append(f"{candidate.header.name} ({moduletype_label(resolved.moduletype)})")
                    else:
                        details.append(f"{candidate.header.name} ({candidate.moduletype_name})")
                else:
                    details.append(candidate.header.name)
            message = (
                f"Unknown module path segment {wanted!r} under {'.'.join(resolved_path)!r}. "
                f"Valid next segments: {details[:50]}"
            )
            if close:
                message += f". Close matches: {close}"
            raise ValueError(message)
        if len(matches) > 1:
            raise ValueError(
                f"Ambiguous module path segment {wanted!r} under {'.'.join(resolved_path)!r}. "
                f"Matches: {[module.header.name for module in matches]}"
            )
        current = matches[0]
        resolved_path.append(matches[0].header.name)
        if isinstance(current, ModuleTypeInstance):
            resolved = session.resolve_moduletype(
                current.moduletype_name,
                current_library=current_library,
                current_file=current_file,
            )
            definition = resolved.moduletype
            if definition is not None:
                current_library = definition.origin_lib or current_library
                current_file = definition.origin_file or current_file
        elif isinstance(current, BasePicture):
            if current.origin_lib:
                current_library = current.origin_lib
            if current.origin_file:
                current_file = current.origin_file
    return ResolvedModulePath(
        node=current,
        path=resolved_path,
        display_path_str=".".join(resolved_path),
        current_library=current_library,
        current_file=current_file,
    )


class AmbiguousRecordInfo(ValueError):  # noqa: N818
    """The ambiguity of one record lookup, translated from parser outcomes."""

    def __init__(self, type_name: str, libraries: tuple[str | None, ...]) -> None:
        self.type_name = type_name
        self.libraries = libraries
        labels = ", ".join(sorted(library for library in libraries if library)) or "unknown libraries"
        super().__init__(
            f"Record datatype {type_name!r} is declared in more than one library ({labels}); "
            "SattLint cannot tell which layout a reference means."
        )


@dataclass(frozen=True, slots=True)
class _RecordOwnerView:
    library: str | None


class _FieldLike(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def datatype(self) -> ScalarDatatype | str: ...

    @property
    def state(self) -> bool | None: ...

    @property
    def const(self) -> bool | None: ...


class _RecordOwnerLike(Protocol):
    @property
    def library(self) -> str | None: ...


class _RecordLike(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def owner(self) -> _RecordOwnerLike: ...

    @property
    def fields(self) -> tuple[_FieldLike, ...]: ...

    @property
    def field_names(self) -> tuple[str, ...]: ...

    def field(self, field_name: str) -> _FieldLike | None: ...


_AmbiguityCallback = Callable[[AmbiguousRecordInfo], None]


def resolve_record_type(
    record_graph: object,
    type_name: str,
    *,
    library: str | None = None,
    on_ambiguity: _AmbiguityCallback | None = None,
) -> _RecordLike | None:
    """Resolve a record type through the parser graph, reporting ambiguity."""
    if not isinstance(record_graph, RecordGraph):
        raise TypeError(f"record graph must be a parser RecordGraph, got {type(record_graph).__name__}")
    resolution = record_graph.lookup_record(type_name, library=library)
    if resolution.ambiguous:
        if on_ambiguity is not None:
            on_ambiguity(
                AmbiguousRecordInfo(
                    type_name,
                    tuple(candidate.library for candidate in resolution.candidates),
                )
            )
        return None
    return resolution.record


def resolve_record_field_datatype(
    record_graph: object,
    variable: Variable,
    field_path: Sequence[str],
    *,
    library: str | None = None,
    on_ambiguity: _AmbiguityCallback | None = None,
) -> ScalarDatatype | str | None:
    """Resolve a variable's field path to its leaf datatype through the parser."""
    if not field_path:
        return variable.datatype
    if not isinstance(record_graph, RecordGraph):
        raise TypeError(f"record graph must be a parser RecordGraph, got {type(record_graph).__name__}")
    resolution = record_graph.lookup_field_path(variable.datatype, tuple(field_path), library=library)
    if resolution.outcome.kind is OutcomeKind.AMBIGUOUS and on_ambiguity is not None:
        on_ambiguity(
            AmbiguousRecordInfo(
                str(variable.datatype),
                tuple(candidate.library for candidate in resolution.candidates),
            )
        )
    if not resolution.resolved or not resolution.fields:
        return None
    return resolution.fields[-1].datatype


def expand_leaf_paths_for(
    record_graph: object,
    root_type: ScalarDatatype | str,
    *,
    library: str | None = None,
    on_issue: Callable[[LeafExpansionIssue], None] | None = None,
) -> list[tuple[str, ...]]:
    """Expand leaf paths through the parser record graph."""
    if not isinstance(record_graph, RecordGraph):
        raise TypeError(f"record graph must be a parser RecordGraph, got {type(record_graph).__name__}")
    expansion = expand_leaf_paths(
        record_graph,
        root_type,
        library=library,
        on_issue=on_issue,
    )
    paths = [tuple(path) for path in expansion.paths]
    seen = set(paths)
    for issue in expansion.issues:
        issue_path = tuple(issue.path)
        if issue_path not in seen:
            seen.add(issue_path)
            paths.append(issue_path)
    return paths if paths else [()]
