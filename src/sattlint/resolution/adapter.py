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
    DataType,
    FrameModule,
    LeafExpansionIssue,
    LeafIssueKind,
    LexicalScope,
    MappingSourceKind,
    ModuleTypeDef,
    ModuleTypeInstance,
    OutcomeKind,
    OutcomeStorage,
    ProjectIndex,
    RecordGraph,
    RecordOwner,
    RecordOwnerKind,
    SattLineProgram,
    ScalarDatatype,
    ScopeGraph,
    ScopeModuleTypeResolution,
    ScopeVariableResolution,
    SingleModule,
    Variable,
    VarRef,
    VisibleDefinitions,
    expand_leaf_paths,
    split_dotted_name,
)
from sattlint.parser_api import (
    resolve_variable_field_datatype as _parser_resolve_variable_field_datatype,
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
        self._unit_name: str | None = None
        self._unit_names_by_key: dict[str, str] = {}
        self._program_pictures: dict[str, BasePicture] = {}
        self._raw_scope_graph: ScopeGraph | None = None
        self._record_graph: RecordGraph | None = None
        self._record_graph_by_unit: dict[str, RecordGraph] = {}
        self._scope_graph: ScopeGraph | None = None
        self._build()

    # ------------------------------------------------------------------
    # Index construction
    # ------------------------------------------------------------------
    def _build(self) -> None:
        if self._build_from_graph():
            return
        self._build_from_picture()

    def _build_from_graph(self) -> bool:
        graph = self.graph
        if graph is None or not graph.ast_by_name:
            return False
        programs: dict[str, SattLineProgram] = {}
        name_by_key: dict[str, str] = {}
        for name in graph.ast_by_name:
            name_by_key.setdefault(unit_key(name), name)
        for name, picture in graph.ast_by_name.items():
            dependency_keys = graph.source_dependencies.get(unit_key(name), ())
            dependency_names = tuple(
                sorted(
                    (name_by_key.get(unit_key(dep), dep) for dep in dependency_keys),
                    key=unit_key,
                )
            )
            library = getattr(picture, "origin_lib", None) or graph.root_library_name_for_name(name)
            programs[name] = SattLineProgram(
                name=name,
                code=picture,
                dependencies=dependency_names,
                library=library,
            )
        target_name = self._find_target_name(programs=programs)
        if target_name is None:
            return False
        index = self._project_index(programs)
        if index is None:
            return False
        self._index = index
        self._program_pictures = dict(graph.ast_by_name)
        self._unit_name = target_name
        self._unit_names_by_key = {unit_key(name): name for name in programs}
        self._record_graph = index.type_graph(target_name)
        self._scope_graph = index.scope_graph(target_name)
        self._scope_graph_by_unit[target_name] = self._scope_graph
        self._record_graph_by_unit[target_name] = self._record_graph
        return True

    def _project_index(self, programs: Mapping[str, SattLineProgram]) -> ProjectIndex | None:
        project = None if self.graph is None else self.graph.parser_project
        if project is not None:
            project_programs = project.programs()
            wanted = {unit_key(name) for name in programs}
            available = {unit_key(program.name) for program in project_programs.values()}
            if len(project_programs) == len(programs) and available == wanted:
                return project.index
        try:
            return ProjectIndex(programs)
        except (ValueError, TypeError, KeyError):
            return None

    def _find_target_name(self, *, programs: Mapping[str, SattLineProgram]) -> str | None:
        graph = self.graph
        base_picture = self.base_picture
        if graph is not None:
            try:
                identity = graph.program_name_for(base_picture)
            except (AttributeError, KeyError, TypeError, ValueError):
                identity = None
            if identity in programs:
                return identity
        for candidate in (base_picture.program_name, base_picture.name, base_picture.header.name):
            if not candidate:
                continue
            if candidate in programs:
                return candidate
            for name in programs:
                if unit_key(name) == unit_key(candidate):
                    return name
        root_file = base_picture.origin_file
        root_lib = base_picture.origin_lib
        if graph is not None and (root_file or root_lib):
            matches = [
                name
                for name, picture in graph.ast_by_name.items()
                if (root_file is None or _is_local_origin(picture.origin_file, picture.origin_lib, root_file, root_lib))
                and (root_lib is None or unit_equal(picture.origin_lib or root_lib, root_lib))
            ]
            if len(matches) == 1:
                return matches[0]
        return None

    def _build_from_picture(self) -> None:  # noqa: PLR0915
        picture = self.base_picture
        root_file = picture.origin_file
        root_lib = picture.origin_lib
        root_origin_unknown = root_file is None and root_lib is None
        local_datatypes: list[DataType] = []
        dependency_datatypes: list[DataType] = []
        datatype_keys: set[tuple[str, str, str]] = set()

        def _append_datatype(datatype: DataType) -> None:
            if root_origin_unknown:
                local = datatype.origin_file is None and datatype.origin_lib is None
            else:
                local = _is_local_origin(datatype.origin_file, datatype.origin_lib, root_file, root_lib)
            target = local_datatypes if local else dependency_datatypes
            target.append(datatype)

        for datatype in picture.datatype_defs or []:
            datatype_keys.add(
                (
                    identifier_key(datatype.name),
                    identifier_key(datatype.origin_file or ""),
                    identifier_key(datatype.origin_lib or ""),
                )
            )
            _append_datatype(datatype)
        if self.graph is not None:
            for datatype in self.graph.datatype_defs.values():
                key = (
                    identifier_key(datatype.name),
                    identifier_key(datatype.origin_file or ""),
                    identifier_key(datatype.origin_lib or ""),
                )
                if key in datatype_keys:
                    continue
                datatype_keys.add(key)
                _append_datatype(datatype)
        local_moduletypes: list[ModuleTypeDef] = []
        dependency_moduletypes: list[ModuleTypeDef] = []
        moduletype_keys: set[tuple[str, str, str]] = set()

        def _append_moduletype(moduletype: ModuleTypeDef) -> None:
            if root_origin_unknown:
                local = moduletype.origin_file is None and moduletype.origin_lib is None
            else:
                local = _is_local_origin(moduletype.origin_file, moduletype.origin_lib, root_file, root_lib)
            target = local_moduletypes if local else dependency_moduletypes
            target.append(moduletype)

        for moduletype in picture.moduletype_defs or []:
            moduletype_keys.add(
                (
                    identifier_key(moduletype.name),
                    identifier_key(moduletype.origin_file or ""),
                    identifier_key(moduletype.origin_lib or ""),
                )
            )
            _append_moduletype(moduletype)
        if self.graph is not None:
            for moduletype in self.graph.moduletype_defs.values():
                key = (
                    identifier_key(moduletype.name),
                    identifier_key(moduletype.origin_file or ""),
                    identifier_key(moduletype.origin_lib or ""),
                )
                if key in moduletype_keys:
                    continue
                moduletype_keys.add(key)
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
            raise RuntimeError("semantic session has no record graph")
        return self._record_graph

    @property
    def scope_graph(self) -> ScopeGraph:
        if self._scope_graph is None:
            raise RuntimeError("semantic session has no scope graph")
        return self._scope_graph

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
        if self._index is not None:
            try:
                graph = self._index.type_graph(unit_name)
            except KeyError:
                graph = self.record_graph
        else:
            graph = self.record_graph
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
        local_defs: list[ModuleTypeDef] = [moduletype]
        dependency_defs: list[ModuleTypeDef] = [
            definition for definition in (self.base_picture.moduletype_defs or []) if definition is not moduletype
        ]
        synthetic = replace(self.base_picture, moduletype_defs=local_defs)
        scope_graph = ScopeGraph.from_basepicture(
            synthetic,
            record_graph=self.record_graph_for(moduletype),
            visible_definitions=VisibleDefinitions(moduletypes=dependency_defs),
            owner=self.base_picture.program_name or self.base_picture.header.name,
        )
        self._typedef_scope_cache[id(moduletype)] = scope_graph
        return scope_graph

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
        if self._index is not None:
            try:
                graph = self._index.scope_graph(unit_name)
            except KeyError:
                graph = self.scope_graph
        else:
            graph = self.scope_graph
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
        return self._scope_graph_for_unit(unit).resolve_moduletype(name)

    def scope_for_moduletype(self, moduletype: ModuleTypeDef) -> LexicalScope | None:
        scope_graph = self.scope_graph_for(moduletype)
        return scope_graph.scope_at((moduletype.name,)).scope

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
        for graph in self._scope_graph_by_unit.values():
            found = graph.scope_at(path).scope
            if found is not None:
                return found
        if self._index is not None:
            for unit_name in self._index.programs_by_unit():
                graph = self._scope_graph_for_unit(unit_name)
                found = graph.scope_at(path).scope
                if found is not None:
                    return found
        if self._raw_scope_graph is None:
            self._raw_scope_graph = ScopeGraph.from_basepicture(
                self.base_picture,
                record_graph=RecordGraph.from_basepicture(self.base_picture),
                owner=self.base_picture.program_name or self.base_picture.header.name,
            )
        return self._raw_scope_graph.scope_at(path).scope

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
        session: SemanticSession | None = None,
        primary: LexicalScope | None = None,
        fallback: LexicalScope | None = None,
        module_path: Sequence[str],
        display_module_path: Sequence[str],
        current_library: str | None = None,
        current_file: str | None = None,
        parent_context: ScopeContext | None = None,
        moduleparameter_keys: frozenset[str] | None = None,
        submodule_mapped_source_keys: set[tuple[str, ...]] | None = None,
        env: dict[str, Variable] | None = None,
        param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]] | None = None,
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
        self.current_library = current_library
        self.current_file = current_file
        self.parent_context = parent_context
        self.submodule_mapped_source_keys: set[tuple[str, ...]] = (
            set() if submodule_mapped_source_keys is None else submodule_mapped_source_keys
        )
        self._resolve_cache: dict[str, tuple[Variable | None, str, list[str], list[str]]] = {}
        self.nearest_declaration_cache: dict[str, tuple[Variable, list[str], list[str]] | None] = {}
        self._mapping_overrides: dict[str, tuple[Variable, str, list[str], list[str]]] = (
            {} if mapping_overrides is None else dict(mapping_overrides)
        )
        self._legacy = primary is None
        self._moduleparameter_keys: frozenset[str]
        if self._legacy:
            self._moduleparameter_keys = frozenset(moduleparameter_keys or ())
            self._env = {} if env is None else env
            self._param_mappings = {} if param_mappings is None else param_mappings
        else:
            if session is None:
                raise RuntimeError("parser-backed scope requires a semantic session")
            if moduleparameter_keys is not None:
                self._moduleparameter_keys = frozenset(moduleparameter_keys)
            elif primary is not None and primary.parameter_names:
                self._moduleparameter_keys = frozenset(primary.parameter_names)
            elif fallback is not None:
                self._moduleparameter_keys = frozenset(fallback.parameter_names)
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
    def param_mappings(self) -> dict[str, tuple[Variable, str, list[str], list[str]]]:
        if self._legacy:
            mappings = self._param_mappings
            return {} if mappings is None else mappings
        mappings = self._param_mappings
        if mappings is None:
            if self._primary is None:
                raise RuntimeError("scope context has no lexical scope")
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
        if primary is not None and primary.module_path == backend_path:
            return list(self.module_path)
        fallback = self._fallback
        if (
            fallback is not None
            and fallback.module_path == backend_path
            and primary is not None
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

    def _some_scope(self) -> LexicalScope | None:
        return self._primary if self._primary is not None else self._fallback

    def _record_graph(self) -> RecordGraph:
        for scope in (self._primary, self._fallback):
            if scope is None:
                continue
            graph = getattr(scope, "_graph", None)
            record_graph = getattr(graph, "record_graph", None)
            if isinstance(record_graph, RecordGraph):
                return record_graph
        if self.session is None:
            raise RuntimeError("scope context has no semantic session")
        return self.session.record_graph

    def _source_variable(self, storage: OutcomeStorage, lexical: LexicalScope | None) -> Variable | None:
        if self.session is None:
            return None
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
        if self.session is not None:
            library = (storage.library if storage is not None else None) or self.current_library
            resolution = self.session.record_graph.lookup_field_path(
                source_var.datatype,
                offset,
                library=library,
            )
            if resolution.resolved and resolution.fields:
                return ".".join(field.name for field in resolution.fields)
        return ".".join(offset)

    def _legacy_from_resolution(
        self,
        resolution: ScopeVariableResolution,
        lexical: LexicalScope,
    ) -> tuple[Variable | None, str, list[str], list[str]]:
        storage = resolution.storage or resolution.outcome.source_storage
        if storage is not None and resolution.outcome.kind in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}:
            source_var = self._source_variable(storage, lexical)
            if source_var is not None:
                field_prefix = self._field_path_text(source_var, resolution.field_offset, storage)
                if self.session is not None:
                    logical = self.session.logical_path_for_storage(storage, current_context=self)
                    display = self.session.display_for_logical(logical, current_context=self)
                else:
                    logical = list(self.module_path)
                    display = list(self.display_module_path)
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
                base_var, base_field, base_logical, base_display = self._legacy_from_resolution(base_result, lexical)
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
                if mapped is None and self.session is not None:
                    mapped = list(self.session.backend_to_logical(declaring_path))
                if mapped is not None and mapped != logical:
                    logical = mapped
                    if self.session is not None:
                        display = self.session.display_for_logical(logical, current_context=self)
            return declaration.declaration, field, logical, display
        ref_text = resolution.outcome.target or ""
        _base, field = split_dotted_name(ref_text)
        return None, ".".join(field), list(self.module_path), list(self.display_module_path)

    def _resolution_variable(
        self,
        value: object,
    ) -> tuple[ScopeVariableResolution, LexicalScope] | None:
        primary = self._primary
        if primary is None:
            return None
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
            ):
                return fallback_result, fallback
        return result, primary

    def _build_param_mappings(self) -> dict[str, tuple[Variable, str, list[str], list[str]]]:
        mappings: dict[str, tuple[Variable, str, list[str], list[str]]] = {}
        primary = self._primary
        if primary is None or self.session is None:
            return mappings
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
        if self._legacy:
            return self._legacy_resolve_variable(var_ref)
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
        resolved = self._resolution_variable(var_ref)
        if resolved is None:
            result = (
                None,
                ".".join(split_dotted_name(var_ref)[1]),
                list(self.module_path),
                list(self.display_module_path),
            )
        else:
            resolution, lexical = resolved
            result = self._legacy_from_resolution(resolution, lexical)
        self._resolve_cache[cache_key] = result
        return result

    def resolve_global_name(self, base_name: str) -> tuple[Variable | None, list[str], list[str]]:
        if self._legacy:
            return self._legacy_resolve_global_name(base_name)
        if not base_name:
            return None, list(self.module_path), list(self.display_module_path)
        if self.session is None:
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
        if self._legacy:
            if cache_key in cache:
                return cache[cache_key]
            result = self._legacy_nearest_declaration(base_name)
            cache[cache_key] = result
            return result
        if self.session is None:
            return None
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
        if self._legacy:
            context = ScopeContext(
                env=self._env,
                param_mappings=self._param_mappings,
                module_path=module_path,
                display_module_path=display_module_path,
                moduleparameter_keys=self._moduleparameter_keys,
                current_library=self.current_library,
                current_file=self.current_file,
                parent_context=self,
            )
            context.submodule_mapped_source_keys = self.submodule_mapped_source_keys
            return context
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

    # ------------------------------------------------------------------
    # Hand-built analyzer fixtures (no parser picture behind them)
    # ------------------------------------------------------------------
    def _legacy_resolve_variable(self, var_ref: str) -> tuple[Variable | None, str, list[str], list[str]]:
        cache_key = identifier_key(var_ref)
        cached = self._resolve_cache.get(cache_key)
        if cached is not None:
            return cached
        parts = tuple(segment for segment in var_ref.split(".") if segment)
        base = identifier_key(parts[0]) if parts else ""
        field_path = ".".join(parts[1:])
        param_mappings = self._param_mappings
        if param_mappings is not None and base in param_mappings:
            source_var, prefix, decl_path, display_path = param_mappings[base]
            if prefix and field_path:
                full_field_path = f"{prefix}.{field_path}"
            elif prefix:
                full_field_path = prefix
            else:
                full_field_path = field_path
            result = (source_var, full_field_path, list(decl_path), list(display_path))
            self._resolve_cache[cache_key] = result
            return result
        variable = self._env.get(base)
        if variable is not None:
            result = (variable, field_path, list(self.module_path), list(self.display_module_path))
            self._resolve_cache[cache_key] = result
            return result
        if len(parts) > 1:
            ancestor = self
            while ancestor is not None:
                if len(parts) > len(ancestor.module_path) and all(
                    identifier_key(segment) == identifier_key(reference)
                    for reference, segment in zip(parts, ancestor.module_path, strict=False)
                ):
                    scoped_ref = ".".join(parts[len(ancestor.module_path) :])
                    if identifier_key(scoped_ref) != cache_key:
                        result = (
                            ancestor._legacy_resolve_variable(scoped_ref)
                            if ancestor._legacy
                            else ancestor.resolve_variable(scoped_ref)
                        )
                        if result[0] is not None:
                            self._resolve_cache[cache_key] = result
                            return result
                ancestor = ancestor.parent_context
        if self.parent_context is not None:
            parent = self.parent_context
            result = parent._legacy_resolve_variable(var_ref) if parent._legacy else parent.resolve_variable(var_ref)
            self._resolve_cache[cache_key] = result
            return result
        result = (None, field_path, list(self.module_path), list(self.display_module_path))
        self._resolve_cache[cache_key] = result
        return result

    def _legacy_resolve_global_name(self, base_name: str) -> tuple[Variable | None, list[str], list[str]]:
        if not base_name:
            return None, list(self.module_path), list(self.display_module_path)
        variable = self._env.get(identifier_key(base_name))
        if variable is not None:
            return variable, list(self.module_path), list(self.display_module_path)
        if self.parent_context is not None:
            return self.parent_context._legacy_resolve_global_name(base_name)
        return None, list(self.module_path), list(self.display_module_path)

    def _legacy_nearest_declaration(self, base_name: str) -> tuple[Variable, list[str], list[str]] | None:
        key = identifier_key(base_name)
        current: ScopeContext | None = self
        while current is not None:
            variable = current._env.get(key)
            if variable is not None:
                return variable, list(current.module_path), list(current.display_module_path)
            current = current.parent_context
        return None


def find_nearest_declaration(
    context: object,
    base_name: str,
) -> tuple[Variable, list[str], list[str]] | None:
    """Return the nearest declaration a reference names, ignoring aliases."""
    if isinstance(context, ScopeContext):
        return context.nearest_declaration(base_name)
    key = identifier_key(base_name)
    current: object | None = context
    while current is not None:
        env = getattr(current, "env", None)
        if isinstance(env, Mapping):
            env_mapping = cast(Mapping[object, object], env)
            variable = env_mapping.get(key)
            if isinstance(variable, Variable):
                raw_module_path = getattr(current, "module_path", ())
                raw_display_path = getattr(current, "display_module_path", raw_module_path)
                module_path = [str(segment) for segment in cast(Iterable[object], raw_module_path)]
                display_path = [str(segment) for segment in cast(Iterable[object], raw_display_path)]
                return variable, module_path, display_path
        current = getattr(current, "parent_context", None)
    return None


def build_frame_scope(
    frame: FrameModule,
    parent_context: ScopeContext,
    module_path: list[str],
    display_module_path: list[str],
) -> ScopeContext:
    """Return the parser frame scope with the analyzer parent link retained."""
    session = parent_context.session
    lexical = session.scope_at_logical(module_path) if session is not None else None
    if lexical is None or lexical.kind.value != "frame":
        return ScopeContext(
            session=session,
            primary=lexical,
            module_path=module_path,
            display_module_path=display_module_path,
            current_library=parent_context.current_library,
            current_file=parent_context.current_file,
            parent_context=parent_context,
            env={},
            param_mappings={},
        )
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
        env: dict[str, Variable] | None = None,
        param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]] | None = None,
        mapping_overrides: dict[str, tuple[Variable, str, list[str], list[str]]] | None = None,
        session: SemanticSession | None = None,
    ) -> ScopeContext:
        return ScopeContext(
            session=self.session if session is None else session,
            primary=primary,
            fallback=fallback,
            module_path=module_path,
            display_module_path=display_module_path,
            current_library=current_library,
            current_file=current_file,
            parent_context=parent_context,
            env=env,
            param_mappings=param_mappings,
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

    def _synthetic_scope(
        self,
        *,
        module_path: Sequence[str],
        submodules: Sequence[object],
        moduletype_defs: Sequence[ModuleTypeDef],
        parent_context: ScopeContext | None = None,
    ) -> tuple[LexicalScope | None, LexicalScope | None]:
        root_variables = (
            list(parent_context.env.values()) if parent_context is not None else list(self.bp.localvariables or [])
        )
        # Preserve declaration order and identity from the source declarations.
        seen: set[int] = set()
        unique_locals: list[Variable] = []
        for variable in root_variables:
            if id(variable) not in seen:
                seen.add(id(variable))
                unique_locals.append(variable)
        picture = BasePicture(
            header=self.bp.header,
            name=self.bp.name,
            program_name=self.bp.program_name,
            origin_file=self.bp.origin_file,
            origin_lib=self.bp.origin_lib,
            datatype_defs=list(self.bp.datatype_defs or []),
            moduletype_defs=[*list(self.bp.moduletype_defs or []), *moduletype_defs],
            localvariables=unique_locals,
            submodules=list(submodules),  # pyright: ignore[reportArgumentType]
        )
        synthetic_session = SemanticSession(picture)
        target = list(module_path)
        lexical = synthetic_session.scope_at_logical(target)
        if lexical is None:
            target = [self.bp.header.name, *list(module_path)[1:]]
            lexical = synthetic_session.scope_at_logical(target)
        fallback = None
        if moduletype_defs:
            definition = moduletype_defs[-1]
            fallback = synthetic_session.scope_for_moduletype(definition)
        return lexical, fallback

    def _nested_scope(
        self,
        *,
        parent_context: ScopeContext,
        child_name: str,
        expected_kind: str,
    ) -> tuple[LexicalScope | None, SemanticSession | None]:
        """Find a child scope inside the parent scope's own scope graph.

        Dependency module types keep their nested submodule scopes under the
        module-type template path in the owning unit's graph, not under the
        invocation path in the target graph. Looking the child up relative to
        the parent lexical scope finds those scopes before falling back to a
        synthetic picture.
        """
        for candidate_session in (self.session, parent_context.session):
            if candidate_session is None:
                continue
            for parent_scope in (parent_context._primary, parent_context._fallback):
                if parent_scope is None:
                    continue
                path = (*parent_scope.module_path, child_name)
                graph = getattr(parent_scope, "_graph", None)
                child = graph.scope_at(path).scope if graph is not None else candidate_session.scope_at_backend(path)
                if child is not None and child.kind.value == expected_kind:
                    return child, candidate_session
        return None, None

    def build_for_single(
        self,
        mod: SingleModule,
        parent_context: ScopeContext,
        module_path: list[str],
        display_module_path: list[str],
    ) -> ScopeContext:
        session = self.session
        primary = session.scope_at_logical(module_path)
        if primary is None or primary.kind.value != "single_module":
            nested, nested_session = self._nested_scope(
                parent_context=parent_context,
                child_name=mod.header.name,
                expected_kind="single_module",
            )
            if nested is not None and nested_session is not None:
                primary, session = nested, nested_session
            else:
                primary, session = self._adopt_synthetic_scope(
                    module_path=module_path,
                    submodules=[mod],
                    moduletype_defs=[],
                    parent_context=parent_context,
                )
        return self._wrap(
            primary=primary,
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
        if primary is None or primary.kind.value != "frame":
            nested, nested_session = self._nested_scope(
                parent_context=parent_context,
                child_name=frame.header.name,
                expected_kind="frame",
            )
            if nested is not None and nested_session is not None:
                primary, session = nested, nested_session
            else:
                primary, session = self._adopt_synthetic_scope(
                    module_path=module_path,
                    submodules=[frame],
                    moduletype_defs=[],
                    parent_context=parent_context,
                )
        return self._wrap(
            primary=primary,
            module_path=module_path,
            display_module_path=display_module_path,
            current_library=parent_context.current_library,
            current_file=parent_context.current_file,
            parent_context=parent_context,
            session=session,
        )

    def _adopt_synthetic_scope(
        self,
        *,
        module_path: Sequence[str],
        submodules: Sequence[object],
        moduletype_defs: Sequence[ModuleTypeDef],
        parent_context: ScopeContext | None,
    ) -> tuple[LexicalScope | None, SemanticSession]:
        root_variables = (
            list(parent_context.env.values())
            if parent_context is not None and parent_context.session is None
            else list(self.bp.localvariables or [])
        )
        seen: set[int] = set()
        unique_locals: list[Variable] = []
        for variable in root_variables:
            if id(variable) not in seen:
                seen.add(id(variable))
                unique_locals.append(variable)
        picture = BasePicture(
            header=self.bp.header,
            name=self.bp.name,
            program_name=self.bp.program_name,
            origin_file=self.bp.origin_file,
            origin_lib=self.bp.origin_lib,
            datatype_defs=list(self.bp.datatype_defs or []),
            moduletype_defs=[*list(self.bp.moduletype_defs or []), *moduletype_defs],
            localvariables=unique_locals,
            submodules=list(submodules),  # pyright: ignore[reportArgumentType]
        )
        synthetic_session = SemanticSession(picture)
        lexical = synthetic_session.scope_at_logical(module_path)
        return lexical, synthetic_session

    def _concrete_param_mappings(
        self,
        moduletype: ModuleTypeDef,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext | None,
    ) -> dict[str, tuple[Variable, str, list[str], list[str]]] | None:
        if parent_context is None or getattr(parent_context, "_legacy", True):
            return None
        template_scope: LexicalScope | None = None
        for parent_scope in (parent_context._fallback, parent_context._primary):
            if parent_scope is None or parent_scope.kind.value not in {"module_type", "base_picture"}:
                continue
            candidate = self.session.scope_at_backend((*parent_scope.module_path, instance.header.name))
            if candidate is not None and candidate.kind.value == "module_type_instance":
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
            nested, nested_session = (
                self._nested_scope(
                    parent_context=parent_context,
                    child_name=instance.header.name,
                    expected_kind="module_type_instance",
                )
                if parent_context is not None
                else (None, None)
            )
            if nested is not None and nested_session is not None:
                primary = nested
                session = nested_session
        fallback = session.scope_for_moduletype(moduletype)
        if (primary is None or primary.kind.value != "module_type_instance") and fallback is None:
            lexical, synthetic_session = self._adopt_synthetic_scope(
                module_path=module_path,
                submodules=[instance],
                moduletype_defs=[moduletype],
                parent_context=parent_context,
            )
            if lexical is not None:
                primary = lexical
                session = synthetic_session
                fallback = session.scope_for_moduletype(moduletype)
        current_library = moduletype.origin_lib or (
            parent_context.current_library if parent_context is not None else None
        )
        current_file = moduletype.origin_file or (parent_context.current_file if parent_context is not None else None)
        if primary is None or primary.kind.value != "module_type_instance":
            primary = fallback
            fallback = None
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
        root_library: str | None = None,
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
        builder = ContextBuilder(base_picture, root_library=root_library, graph=graph)
        context = builder.context_at_logical_path(module_path)
        if context is None:
            return None
        variable, _decl_path, _display = context.resolve_global_name(var_name)
        return variable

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


class _LegacyRecordView:
    """Translate a legacy record object into the parser record field shape."""

    def __init__(self, record: object, library: str | None) -> None:
        self._record = record
        self.name = str(getattr(record, "name", ""))
        self.owner = _RecordOwnerView(library)
        raw_fields = getattr(record, "fields_by_key", None)
        fields_by_key: dict[str, _FieldLike] = {}
        if isinstance(raw_fields, Mapping):
            mapping = cast(Mapping[object, object], raw_fields)
            for key, value in mapping.items():
                fields_by_key[str(key)] = cast(_FieldLike, value)
        self.fields_by_key = fields_by_key
        self.fields = tuple(fields_by_key.values())
        self.field_names = tuple(str(getattr(field, "name", "")) for field in self.fields)

    def field(self, field_name: str) -> _FieldLike | None:
        return self.fields_by_key.get(identifier_key(field_name))


_AmbiguityCallback = Callable[[AmbiguousRecordInfo], None]


def resolve_record_type(
    record_graph: object,
    type_name: str,
    *,
    library: str | None = None,
    on_ambiguity: _AmbiguityCallback | None = None,
) -> _RecordLike | None:
    """Resolve a record type through the parser graph, reporting ambiguity."""
    if isinstance(record_graph, RecordGraph):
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
    legacy_record = getattr(record_graph, "record", None)
    if callable(legacy_record):
        try:
            record: object = legacy_record(type_name, library=library)
        except ValueError as exc:
            libraries = getattr(exc, "libraries", None)
            if libraries is not None and on_ambiguity is not None:
                on_ambiguity(AmbiguousRecordInfo(type_name, tuple(libraries)))
            return None
        if record is None:
            return None
        if hasattr(record, "field") and hasattr(record, "owner"):
            return cast(_RecordLike, record)
        return _LegacyRecordView(record, getattr(record, "library", library))
    return None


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
    if isinstance(record_graph, RecordGraph):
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
    try:
        return _parser_resolve_variable_field_datatype(variable, tuple(field_path), record_graph)  # type: ignore[arg-type]
    except ValueError as exc:
        libraries = getattr(exc, "libraries", None)
        if libraries is not None and on_ambiguity is not None:
            on_ambiguity(AmbiguousRecordInfo(str(variable.datatype), tuple(libraries)))
        return None


@dataclass(frozen=True, slots=True)
class _LegacyCandidate:
    library: str | None


@dataclass(frozen=True, slots=True)
class _LegacyLeafIssue:
    kind: LeafIssueKind
    record: str | None
    path: tuple[str, ...]
    candidates: tuple[_LegacyCandidate, ...] = ()


_LEGACY_ISSUE_KINDS: dict[str, LeafIssueKind] = {
    "cycle": LeafIssueKind.CYCLE,
    "unknown_record": LeafIssueKind.UNKNOWN_RECORD,
    "ambiguous_record": LeafIssueKind.AMBIGUOUS_RECORD,
    "opaque_type": LeafIssueKind.OPAQUE_TYPE,
    "unknown_field": LeafIssueKind.UNKNOWN_FIELD,
    "unproven_shape": LeafIssueKind.UNPROVEN_SHAPE,
}


class _LegacyPolicy:
    def __init__(
        self,
        *,
        is_opaque: Callable[[str], bool] | None,
        on_issue: Callable[[LeafExpansionIssue], None] | None,
    ) -> None:
        self._is_opaque = is_opaque
        self._on_issue = on_issue

    def is_opaque(self, type_name: str) -> bool:
        return bool(self._is_opaque(type_name)) if callable(self._is_opaque) else False

    def on_issue(self, issue: object) -> None:
        if not callable(self._on_issue):
            return
        legacy_issue = _LegacyLeafIssue(
            kind=_LEGACY_ISSUE_KINDS.get(str(getattr(issue, "kind", "")), LeafIssueKind.UNKNOWN_RECORD),
            record=str(getattr(issue, "type_name", None)) if getattr(issue, "type_name", None) is not None else None,
            path=(),
            candidates=tuple(
                _LegacyCandidate(library=library) for library in tuple(getattr(issue, "libraries", ()) or ())
            ),
        )
        cast(Callable[[object], None], self._on_issue)(legacy_issue)


def expand_leaf_paths_for(
    record_graph: object,
    root_type: object,
    *,
    library: str | None = None,
    on_issue: Callable[[LeafExpansionIssue], None] | None = None,
    is_opaque: Callable[[str], bool] | None = None,
) -> list[tuple[str, ...]]:
    """Expand leaf paths through the parser graph or a legacy test graph."""
    if isinstance(record_graph, RecordGraph):
        expansion = expand_leaf_paths(
            record_graph,
            cast(ScalarDatatype | str, root_type),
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
    legacy_expand = getattr(record_graph, "expand_leaf_paths", None)
    if callable(legacy_expand):
        expand_fn = cast(Callable[..., Iterable[Sequence[str]]], legacy_expand)
        try:
            rows = expand_fn(
                root_type,
                library=library,
                policy=_LegacyPolicy(is_opaque=is_opaque, on_issue=on_issue),
            )
        except TypeError:
            rows = expand_fn(root_type)
        return [tuple(row) for row in rows]
    legacy_iter = getattr(record_graph, "iter_leaf_field_paths", None)
    if callable(legacy_iter):
        iterate_fn = cast(Callable[..., Iterable[Sequence[str]]], legacy_iter)
        return [tuple(row) for row in iterate_fn(root_type, library=library)]
    return []
