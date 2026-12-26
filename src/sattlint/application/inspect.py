"""Read-only project queries behind the ``sattlint inspect`` commands.

The inspect commands answer structural questions from the loaded parser
project: resolved definitions, references, calls, module trees, parameter
bindings, and module contracts. They never run an analyzer or write to the
project, and they add no stored findings.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, cast

from sattlint.parser_api import (
    AccessMode,
    AccessRole,
    BasePicture,
    LexicalScope,
    LoadValidation,
    ProjectIndex,
    ResolvedCall,
    ResolvedDefinition,
    ResolvedParameterBinding,
    ResolvedReference,
    SattLineProject,
    ScopeGraph,
    ScopeMapping,
    SourceSpan,
    StorageBudget,
    SymbolKind,
)
from sattlint.parser_api import MappingSourceKind as ParserMappingSourceKind

from ..config.types import ConfigDict
from ..core.instrumentation import track_stage
from ..models.measurements import PipelineStage
from ..models.project_graph import ProjectGraph
from ..types import JsonValue
from ..utils.casefolding import identifier_key, unit_key
from .project import load_project

type ModuleKind = Literal["single_module", "frame_module", "moduletype_instance"]
type MappingDirection = Literal["input", "output", "inout", "unknown"]
type MappingSourceKind = Literal["variable", "literal", "global", "unknown"]
type ModulePathFilter = Callable[[tuple[str, ...]], bool]


class _InstanceKind(Protocol):
    @property
    def value(self) -> str: ...


class _ExpandedInstance(Protocol):
    @property
    def path(self) -> tuple[str, ...]: ...

    @property
    def name(self) -> str: ...

    @property
    def kind(self) -> _InstanceKind: ...

    @property
    def moduletype_name(self) -> str | None: ...

    @property
    def moduletype_key(self) -> str | None: ...

    @property
    def span(self) -> SourceSpan | None: ...

    @property
    def file(self) -> str | None: ...

    @property
    def program(self) -> str: ...

    @property
    def parameter_bindings(self) -> tuple[ResolvedParameterBinding, ...]: ...


@dataclass(frozen=True, slots=True)
class InspectTarget:
    """One configured target loaded through the production project loader."""

    target_name: str
    base_picture: BasePicture
    graph: ProjectGraph
    entry_file: Path
    workspace_root: Path
    project: SattLineProject

    @property
    def index(self) -> ProjectIndex:
        with track_stage(PipelineStage.SNAPSHOT_QUERY_BUILD):
            return self.project.index


@dataclass(frozen=True, slots=True)
class InspectMappingRecord:
    """One parameter mapping with its resolved formal and source details."""

    module_path: tuple[str, ...]
    instance_name: str
    moduletype_name: str | None
    source_file: str | None
    target: str
    source: str | None
    source_kind: MappingSourceKind
    source_literal: JsonValue
    is_global: bool
    is_duration: bool
    declared_datatype: str | None
    source_datatype: str | None
    target_direction: MappingDirection
    line: int | None
    column: int | None


@dataclass(frozen=True, slots=True)
class InspectModuleRecord:
    """One module or module-type instance in the target tree."""

    module_path: tuple[str, ...]
    instance_name: str
    kind: ModuleKind
    moduletype_name: str | None
    moduletype_origin_file: str | None
    moduletype_origin_library: str | None
    source_file: str | None
    line: int | None
    column: int | None
    mappings: tuple[InspectMappingRecord, ...]


@dataclass(frozen=True, slots=True)
class InspectFacts:
    """Module and mapping records for one target."""

    modules: tuple[InspectModuleRecord, ...]
    mappings: tuple[InspectMappingRecord, ...]


def load_inspect_target(
    cfg: ConfigDict,
    target_name: str,
    *,
    refresh_ast: bool = False,
) -> InspectTarget:
    """Load one configured target for inspect queries without running analyses."""
    base_picture, graph = load_project(
        cfg,
        target_name,
        refresh_ast=refresh_ast,
        load_graphics=False,
        load_distribution=False,
        validate=LoadValidation.NONE,
        status_update_fn=None,
        live_status=False,
    )
    project = graph.project
    if not project.programs():
        raise RuntimeError(f"Inspect load did not retain a parser project for {target_name!r}.")
    workspace_root = Path(str(cfg.get("program_dir") or "."))
    entry_file = _resolve_entry_file(target_name, base_picture, graph, workspace_root)
    return InspectTarget(
        target_name=target_name,
        base_picture=base_picture,
        graph=graph,
        entry_file=entry_file,
        workspace_root=workspace_root,
        project=project,
    )


def _resolve_entry_file(
    target_name: str,
    base_picture: BasePicture,
    graph: ProjectGraph,
    workspace_root: Path,
) -> Path:
    origin = graph.view.origin_for_basepicture(base_picture) or graph.view.origin_for_name(target_name)
    if origin is not None and origin.source_path is not None:
        return origin.source_path
    wanted = unit_key(target_name)
    for path in sorted(graph.view.source_files(), key=str):
        if unit_key(path.stem) == wanted:
            return path
    return workspace_root / f"{target_name}.s"


def _normalized_module_path(path: Sequence[str]) -> tuple[str, ...]:
    if not any(segment.startswith("TypeDef:") for segment in path):
        return tuple(path)
    segments = list(path)
    if len(segments) > 1 and not segments[0].startswith("TypeDef:"):
        segments = segments[1:]
    return tuple(segment.split(":", 1)[1] if segment.startswith("TypeDef:") else segment for segment in segments)


def definition_canonical_path(definition: ResolvedDefinition) -> str:
    """The stable dotted path shown for one parser definition."""
    normalized = _normalized_module_path(definition.module_path)
    if definition.kind is SymbolKind.PROGRAM:
        return ".".join(normalized)
    if definition.kind is SymbolKind.FIELD:
        return ".".join((*normalized, *(definition.field_path or (definition.name,))))
    if definition.kind in {SymbolKind.MODULETYPE, SymbolKind.DATATYPE}:
        return definition.display_path
    return ".".join((*normalized, definition.name))


def find_definitions(
    target: InspectTarget,
    query: str,
    *,
    limit: int | None = None,
) -> tuple[ResolvedDefinition, ...]:
    """Resolve one symbol query against the parser index definitions."""
    raw = query.strip()
    if not raw:
        return ()
    segments = tuple(segment for segment in raw.split(".") if segment)
    if not segments:
        return ()
    key = tuple(identifier_key(segment) for segment in segments)
    with track_stage(PipelineStage.REFERENCES_ON_BUILD):
        candidates = target.index.definitions_by_suffix(segments[-1])
    folded_candidates: list[tuple[ResolvedDefinition, tuple[str, ...], str]] = []
    direct: ResolvedDefinition | None = None
    for definition in candidates:
        canonical = definition_canonical_path(definition)
        definition_key = tuple(identifier_key(segment) for segment in canonical.split("."))
        folded_candidates.append((definition, definition_key, canonical))
        if definition_key == key:
            direct = definition
    if direct is not None:
        return (direct,)
    matches: list[tuple[int, int, str, ResolvedDefinition]] = []
    for definition, definition_key, canonical in folded_candidates:
        if definition_key[-len(key) :] == key:
            matches.append((len(key), len(definition_key), canonical.casefold(), definition))
    matches.sort(key=lambda item: (-item[0], item[1], item[2]))
    results = tuple(item[3] for item in matches)
    if limit is not None:
        return results[:limit]
    return results


def find_references(
    target: InspectTarget,
    definition: ResolvedDefinition,
    *,
    limit: int | None = None,
) -> tuple[ResolvedReference, ...]:
    """Return resolved references to one parser definition."""
    if limit is not None and limit <= 0:
        return ()
    with track_stage(PipelineStage.REFERENCES_ON_BUILD):
        return target.index.references_to(definition.key, limit=limit)


def find_calls(
    target: InspectTarget,
    query: str = "",
    *,
    limit: int | None = None,
) -> tuple[ResolvedCall, ...]:
    """Return resolved calls with a known builtin signature."""
    raw_query = query.strip()
    if limit is not None and limit <= 0:
        return ()
    matches: list[ResolvedCall] = []
    with track_stage(PipelineStage.REFERENCES_OFF_BUILD):
        calls = target.index.calls_by_name(raw_query) if raw_query else target.index.calls
        for call in calls:
            if call.signature is None:
                continue
            matches.append(call)
            if limit is not None and len(matches) >= limit:
                break
    return tuple(matches)


def collect_inspect_facts(target: InspectTarget) -> InspectFacts:
    """Collect module-instance and parameter-mapping records from one target."""
    collector = _InspectFactsCollector(target)
    modules = collector.module_records()
    mappings = tuple(mapping for record in modules for mapping in record.mappings)
    return InspectFacts(modules=modules, mappings=mappings)


def collect_module_records(
    target: InspectTarget,
    *,
    module_filter: ModulePathFilter | None = None,
    limit: int | None = None,
) -> tuple[InspectModuleRecord, ...]:
    """Collect module-instance records, applying a path filter and limit early."""
    return _InspectFactsCollector(target).module_records(module_filter=module_filter, limit=limit)


def collect_mapping_records(
    target: InspectTarget,
    *,
    module_filter: ModulePathFilter | None = None,
    limit: int | None = None,
) -> tuple[InspectMappingRecord, ...]:
    """Collect mapping records, applying a path filter and limit early."""
    return _InspectFactsCollector(target).mapping_records(module_filter=module_filter, limit=limit)


def _module_kind(instance: _ExpandedInstance) -> ModuleKind | None:
    kind = instance.kind.value
    if kind == "module":
        return "single_module"
    if kind == "frame":
        return "frame_module"
    if kind == "module_type":
        return "moduletype_instance"
    return None


def _source_file_for_instance(target: InspectTarget, instance: _ExpandedInstance) -> str:
    try:
        program = target.project.get(instance.program)
    except KeyError:
        program = None
    if program is not None and program.source_path is not None:
        return str(program.source_path)
    if instance.file is not None:
        return instance.file
    return str(target.entry_file)


def _mapping_target_references(target: InspectTarget) -> dict[tuple[str, ...], list[ResolvedReference]]:
    grouped: dict[tuple[str, ...], list[ResolvedReference]] = {}
    with track_stage(PipelineStage.REFERENCES_ON_BUILD):
        references = target.index.references_for(target.target_name)
    for reference in references:
        if reference.access_role is not AccessRole.MAPPING_TARGET:
            continue
        grouped.setdefault(tuple(reference.module_path), []).append(reference)
    for references in grouped.values():
        references.sort(key=lambda reference: (reference.line, reference.column))
    return grouped


def _source_fields(
    source_kind: MappingSourceKind,
    source_text: str | None,
    literal_value: object,
) -> tuple[str | None, bool, JsonValue]:
    if source_kind == "global":
        return _strip_global_prefix(source_text), True, None
    if source_kind == "literal":
        return None, False, _source_literal(literal_value)
    if source_kind == "variable":
        return source_text, False, None
    return source_text, False, None


_INSPECT_STORAGE_BUDGET = StorageBudget(
    max_locations=1,
    max_calls=1,
    max_assignments=1,
    max_code_blocks=1,
)


@dataclass(frozen=True, slots=True)
class _InstanceScope:
    """Lexical mapping scope and direction context for one expanded instance."""

    mapping_scope: LexicalScope
    owner_unit: str
    tree_module_path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _OwnerAccessData:
    parameter_flags: dict[tuple[tuple[str, ...], str], int]


def _folded_path_segments(path: Sequence[str]) -> tuple[str, ...]:
    return tuple(identifier_key(segment) for segment in path)


class _InspectIndex:
    """One target's expanded index facts with per-definition caches.

    The expanded instance inventory is read once with a storage budget that
    keeps module instances and parameter bindings without expanded locations,
    calls, or assignments; inspect never reads those. Mapping rows follow the
    instance's lexical mapping scope, and formal directions come from resolved
    index references once per owning unit rather than a contract expansion per
    instance path.
    """

    def __init__(self, target: InspectTarget) -> None:
        self._target = target
        self._index = target.index
        programs_by_unit = target.index.programs_by_unit()
        self._unit_by_identity = {
            identifier_key(program.name): unit_identity for unit_identity, program in programs_by_unit.items()
        }
        self._root_unit = self._unit_by_identity[identifier_key(target.target_name)]
        with track_stage(PipelineStage.SNAPSHOT_QUERY_BUILD):
            self._instances = target.index.expanded_module_instances(
                target.target_name,
                budget=_INSPECT_STORAGE_BUDGET,
            )
        self._instances_by_path = {tuple(instance.path): instance for instance in self._instances}
        self._scope_graphs: dict[str, ScopeGraph] = {}
        self._moduletype_definitions: dict[str, ResolvedDefinition] = {}
        self._access_data: dict[str, _OwnerAccessData] = {}
        self._directions: dict[tuple[str, tuple[str, ...], str], MappingDirection] = {}
        self._mapping_references: dict[tuple[str, ...], list[ResolvedReference]] | None = None

    @property
    def instances(self) -> tuple[_ExpandedInstance, ...]:
        return self._instances

    def source_file(self, instance: _ExpandedInstance) -> str:
        return _source_file_for_instance(self._target, instance)

    def _canonical_unit(self, unit: str) -> str:
        return self._unit_by_identity.get(identifier_key(unit), unit)

    def _scope_graph(self, unit: str) -> ScopeGraph:
        canonical = self._canonical_unit(unit)
        cached = self._scope_graphs.get(canonical)
        if cached is None:
            cached = self._index.scope_graph(canonical)
            self._scope_graphs[canonical] = cached
        return cached

    def _required_moduletype_definition(
        self,
        instance: _ExpandedInstance,
        *,
        role: str,
    ) -> ResolvedDefinition:
        key = instance.moduletype_key
        if key is None:
            raise RuntimeError(f"{role} instance {'.'.join(instance.path)!r} has no module-type definition key")
        definition = self._moduletype_definitions.get(key)
        if definition is None:
            definition = self._index.definition(key)
            if definition is None:
                raise RuntimeError(f"{role} instance {'.'.join(instance.path)!r} references missing definition {key!r}")
            self._moduletype_definitions[key] = definition
        return definition

    def _enclosing_moduletype(self, path: Sequence[str]) -> _ExpandedInstance | None:
        candidate = tuple(path)
        while len(candidate) > 1:
            candidate = candidate[:-1]
            instance = self._instances_by_path.get(candidate)
            if instance is not None and instance.kind.value == "module_type":
                return instance
        return None

    def _context_for(self, instance: _ExpandedInstance) -> _InstanceScope | None:
        root_path = tuple(instance.path)
        direct_scope = self._scope_graph(self._root_unit).scope_at(root_path).scope
        if direct_scope is not None:
            if instance.kind.value == "module_type" and instance.moduletype_key is not None:
                definition = self._required_moduletype_definition(instance, role="module-type")
                return _InstanceScope(
                    mapping_scope=direct_scope,
                    owner_unit=definition.owner,
                    tree_module_path=definition.module_path,
                )
            return _InstanceScope(
                mapping_scope=direct_scope,
                owner_unit=self._root_unit,
                tree_module_path=root_path,
            )
        parent = self._enclosing_moduletype(root_path)
        if parent is None:
            return None
        parent_definition = self._required_moduletype_definition(parent, role="enclosing module-type")
        relative = root_path[len(parent.path) :]
        declaration_scope = (
            self._scope_graph(parent_definition.owner).scope_at((parent_definition.name, *relative)).scope
        )
        if declaration_scope is None:
            raise RuntimeError(
                f"instance {'.'.join(root_path)!r} has no declaration scope under module type "
                f"{parent_definition.name!r} in unit {parent_definition.owner!r}"
            )
        if instance.kind.value == "module_type" and instance.moduletype_key is not None:
            own_definition = self._required_moduletype_definition(instance, role="module-type")
            return _InstanceScope(
                mapping_scope=declaration_scope,
                owner_unit=own_definition.owner,
                tree_module_path=own_definition.module_path,
            )
        return _InstanceScope(
            mapping_scope=declaration_scope,
            owner_unit=parent_definition.owner,
            tree_module_path=(*parent_definition.module_path, *relative),
        )

    def moduletype_origin(self, instance: _ExpandedInstance) -> tuple[str | None, str | None]:
        if instance.moduletype_key is None:
            return None, None
        definition = self._required_moduletype_definition(instance, role="module-type")
        return definition.file, definition.library

    def mapping_references(self) -> dict[tuple[str, ...], list[ResolvedReference]]:
        if self._mapping_references is None:
            self._mapping_references = _mapping_target_references(self._target)
        return self._mapping_references

    def direction_for(self, context: _InstanceScope, formal_name: str) -> MappingDirection:
        owner_unit = self._canonical_unit(context.owner_unit)
        folded_tree_path = _folded_path_segments(context.tree_module_path)
        name = identifier_key(formal_name)
        cache_key = (owner_unit, folded_tree_path, name)
        cached = self._directions.get(cache_key)
        if cached is not None:
            return cached
        owner_data = self._owner_access_data(owner_unit)
        flags = owner_data.parameter_flags.get((folded_tree_path, name), 0)
        if flags == 3:
            direction: MappingDirection = "inout"
        elif flags == 1:
            direction = "input"
        elif flags == 2:
            direction = "output"
        else:
            direction = "unknown"
        self._directions[cache_key] = direction
        return direction

    def _owner_access_data(self, owner_unit: str) -> _OwnerAccessData:
        canonical = self._canonical_unit(owner_unit)
        cached = self._access_data.get(canonical)
        if cached is not None:
            return cached
        parameter_flags: dict[tuple[tuple[str, ...], str], int] = {}
        with track_stage(PipelineStage.REFERENCES_ON_BUILD):
            references = self._index.references_for(canonical)
        for reference in references:
            if reference.access_role is AccessRole.MAPPING_TARGET:
                continue
            target_key = reference.target_key
            if target_key is None:
                continue
            definition = self._index.definition(target_key)
            if definition is None or definition.kind is not SymbolKind.PARAMETER or definition.owner != canonical:
                continue
            target = (_folded_path_segments(definition.module_path), identifier_key(definition.name))
            flags = parameter_flags.get(target, 0)
            mode = reference.mode
            if mode in {AccessMode.READ, AccessMode.READ_WRITE}:
                flags |= 1
            if mode in {AccessMode.WRITE, AccessMode.READ_WRITE}:
                flags |= 2
            parameter_flags[target] = flags
        data = _OwnerAccessData(parameter_flags=parameter_flags)
        self._access_data[canonical] = data
        return data

    def mapping_records_for_instance(
        self,
        instance: _ExpandedInstance,
        *,
        module_kind: ModuleKind,
        source_file: str,
        mapping_references: dict[tuple[str, ...], list[ResolvedReference]] | None = None,
    ) -> tuple[InspectMappingRecord, ...]:
        context = self._context_for(instance)
        if context is None:
            raise RuntimeError(
                f"instance {'.'.join(instance.path)!r} has no lexical mapping scope in unit {self._root_unit!r}"
            )
        scope = context.mapping_scope
        if not scope.mappings:
            return ()
        bindings_by_key = {
            (identifier_key(binding.formal_name), binding.position): binding for binding in instance.parameter_bindings
        }
        references = self.mapping_references() if mapping_references is None else mapping_references
        picker = _ReferencePicker(references.get(tuple(instance.path), ()))
        records: list[InspectMappingRecord] = []
        for mapping in scope.mappings:
            formal_name = None if mapping.target_declaration is None else mapping.target_declaration.name
            target_name = mapping.target_name
            binding = (
                bindings_by_key.get((identifier_key(target_name), mapping.occurrence_index + 1))
                if mapping.selected
                else None
            )
            if binding is not None:
                source_text = binding.source_text
                literal_value = binding.literal_value
            else:
                source_text = _mapping_source_text(mapping)
                literal_value = scope.resolve_mapping(
                    target_name,
                    occurrence_index=mapping.occurrence_index,
                ).literal_value
            source_kind = cast(MappingSourceKind, mapping.source_kind.value)
            literal = literal_value if literal_value is not None else mapping.source_literal
            source, is_global, source_literal = _source_fields(source_kind, source_text, literal)
            datatype_binding = bindings_by_key.get(
                (identifier_key(formal_name or target_name), mapping.occurrence_index + 1)
            )
            records.append(
                _mapping_record(
                    instance=instance,
                    module_kind=module_kind,
                    source_file=source_file,
                    target_name=target_name,
                    source=source,
                    source_kind=source_kind,
                    source_literal=source_literal,
                    is_global=is_global,
                    declared_datatype=mapping.target_datatype_text,
                    source_datatype=None
                    if source_kind == "literal"
                    else (None if datatype_binding is None else datatype_binding.source_datatype),
                    target_direction=self.direction_for(context, formal_name or target_name),
                    reference=picker.take(target_name),
                )
            )
        return tuple(records)


class _InspectFactsCollector:
    """Lazy record collector shared by the inspect queries."""

    def __init__(self, target: InspectTarget) -> None:
        self._target = target
        self._index = _InspectIndex(target)

    def module_records(
        self,
        *,
        module_filter: ModulePathFilter | None = None,
        limit: int | None = None,
    ) -> tuple[InspectModuleRecord, ...]:
        if limit is not None and limit <= 0:
            return ()
        records: list[InspectModuleRecord] = []
        for instance in self._index.instances:
            kind = _module_kind(instance)
            if kind is None:
                continue
            module_path = tuple(instance.path)
            if module_filter is not None and not module_filter(module_path):
                continue
            source_file = self._index.source_file(instance)
            module_mappings = self._index.mapping_records_for_instance(
                instance,
                module_kind=kind,
                source_file=source_file,
            )
            origin_file, origin_library = self._index.moduletype_origin(instance)
            span = instance.span
            records.append(
                InspectModuleRecord(
                    module_path=module_path,
                    instance_name=instance.name,
                    kind=kind,
                    moduletype_name=instance.moduletype_name,
                    moduletype_origin_file=origin_file,
                    moduletype_origin_library=origin_library,
                    source_file=source_file,
                    line=None if span is None else span.line,
                    column=None if span is None else span.column,
                    mappings=module_mappings,
                )
            )
            if limit is not None and len(records) >= limit:
                break
        return tuple(records)

    def mapping_records(
        self,
        *,
        module_filter: ModulePathFilter | None = None,
        limit: int | None = None,
    ) -> tuple[InspectMappingRecord, ...]:
        if limit is not None and limit <= 0:
            return ()
        records: list[InspectMappingRecord] = []
        for instance in self._index.instances:
            kind = _module_kind(instance)
            if kind is None:
                continue
            module_path = tuple(instance.path)
            if module_filter is not None and not module_filter(module_path):
                continue
            source_file = self._index.source_file(instance)
            module_mappings = self._index.mapping_records_for_instance(
                instance,
                module_kind=kind,
                source_file=source_file,
            )
            if limit is not None:
                remaining = limit - len(records)
                module_mappings = module_mappings[:remaining]
            records.extend(module_mappings)
            if limit is not None and len(records) >= limit:
                break
        return tuple(records)


def _mapping_source_text(mapping: ScopeMapping) -> str | None:
    if mapping.source_kind is ParserMappingSourceKind.LITERAL:
        return None if mapping.source_literal is None else repr(mapping.source_literal)
    if not mapping.source_path:
        return None
    text = ".".join(mapping.source_path)
    if mapping.source_kind is ParserMappingSourceKind.GLOBAL:
        return f"GLOBAL {text}"
    return text


class _ReferencePicker:
    def __init__(self, references: Sequence[ResolvedReference]) -> None:
        self._references = list(references)
        self._used: set[int] = set()

    def take(self, target_name: str) -> ResolvedReference | None:
        wanted = identifier_key(target_name)
        for index, reference in enumerate(self._references):
            if index in self._used:
                continue
            if identifier_key(reference.text) == wanted:
                self._used.add(index)
                return reference
        for index, reference in enumerate(self._references):
            if index in self._used:
                continue
            self._used.add(index)
            return reference
        return None


def _mapping_record(
    *,
    instance: _ExpandedInstance,
    module_kind: ModuleKind,
    source_file: str,
    target_name: str,
    source: str | None,
    source_kind: MappingSourceKind,
    source_literal: JsonValue,
    is_global: bool,
    declared_datatype: str | None,
    source_datatype: str | None,
    target_direction: MappingDirection,
    reference: ResolvedReference | None,
) -> InspectMappingRecord:
    return InspectMappingRecord(
        module_path=tuple(instance.path),
        instance_name=instance.name,
        moduletype_name=instance.moduletype_name if module_kind == "moduletype_instance" else None,
        source_file=source_file,
        target=target_name,
        source=source,
        source_kind=source_kind,
        source_literal=source_literal,
        is_global=is_global,
        is_duration=False,
        declared_datatype=declared_datatype,
        source_datatype=source_datatype,
        target_direction=target_direction,
        line=None if reference is None else reference.line,
        column=None if reference is None else reference.column,
    )


def _strip_global_prefix(text: str | None) -> str | None:
    if text is None:
        return None
    prefix = "GLOBAL "
    return text[len(prefix) :] if text.startswith(prefix) else text


def _source_literal(value: object) -> JsonValue:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)


__all__ = [
    "InspectFacts",
    "InspectMappingRecord",
    "InspectModuleRecord",
    "InspectTarget",
    "collect_inspect_facts",
    "collect_mapping_records",
    "collect_module_records",
    "definition_canonical_path",
    "find_calls",
    "find_definitions",
    "find_references",
    "load_inspect_target",
]
