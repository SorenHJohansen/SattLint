"""Read-only project queries behind the ``sattlint inspect`` commands.

The inspect commands answer structural questions from the loaded parser
project: resolved definitions, references, calls, module trees, parameter
bindings, and module contracts. They never run an analyzer or write to the
project, and they add no stored findings.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, cast

from sattlint.parser_api import (
    AccessRole,
    BasePicture,
    ContractDirection,
    ContractMapping,
    ContractOptionError,
    ContractQueryError,
    LoadValidation,
    ModuleContract,
    ProjectIndex,
    ResolvedCall,
    ResolvedDefinition,
    ResolvedParameterBinding,
    ResolvedReference,
    SattLineProject,
    SourceSpan,
    SymbolKind,
    module_contract,
)

from ..config.types import ConfigDict
from ..core.instrumentation import track_stage
from ..models.measurements import CounterSnapshot, PipelineStage
from ..models.project_graph import ProjectGraph
from ..types import JsonValue
from ..utils.casefolding import identifier_key, unit_key
from .project import load_project

type ModuleKind = Literal["single_module", "frame_module", "moduletype_instance"]
type MappingDirection = Literal["input", "output", "inout", "unknown"]
type MappingSourceKind = Literal["variable", "literal", "global", "unknown"]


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
    load_counters: CounterSnapshot = field(default_factory=CounterSnapshot)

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
        validate=LoadValidation.NONE,
        status_update_fn=lambda _line: None,
    )
    project = graph.parser_project
    if project is None:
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
        load_counters=graph.counters,
    )


def _resolve_entry_file(
    target_name: str,
    base_picture: BasePicture,
    graph: ProjectGraph,
    workspace_root: Path,
) -> Path:
    origin = graph.root_origin_for_basepicture(base_picture) or graph.root_origin_for_name(target_name)
    if origin is not None and origin.source_path is not None:
        return origin.source_path
    wanted = unit_key(target_name)
    for path in sorted(graph.source_files, key=str):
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
    key = tuple(identifier_key(segment) for segment in segments)
    with track_stage(PipelineStage.REFERENCES_ON_BUILD):
        definitions = target.index.definitions
    folded_paths = {
        tuple(identifier_key(segment) for segment in definition_canonical_path(definition).split(".")): definition
        for definition in definitions
    }
    direct = folded_paths.get(key)
    if direct is not None:
        return (direct,)
    matches: list[tuple[int, int, str, ResolvedDefinition]] = []
    for definition in definitions:
        definition_key = tuple(identifier_key(segment) for segment in definition_canonical_path(definition).split("."))
        if segments and definition_key[-len(key) :] == key:
            matches.append(
                (len(key), len(definition_key), definition_canonical_path(definition).casefold(), definition)
            )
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
    with track_stage(PipelineStage.REFERENCES_ON_BUILD):
        references = target.index.references_to(definition.key)
    if limit is not None:
        return references[:limit]
    return references


def find_calls(
    target: InspectTarget,
    query: str = "",
    *,
    limit: int | None = None,
) -> tuple[ResolvedCall, ...]:
    """Return resolved calls with a known builtin signature."""
    needle = identifier_key(query.strip()) if query.strip() else ""
    matches: list[ResolvedCall] = []
    with track_stage(PipelineStage.REFERENCES_OFF_BUILD):
        calls = target.index.calls
    for call in calls:
        if call.signature is None:
            continue
        if needle and identifier_key(call.name) != needle:
            continue
        matches.append(call)
    if limit is not None:
        return tuple(matches[:limit])
    return tuple(matches)


def collect_inspect_facts(target: InspectTarget) -> InspectFacts:
    """Collect module-instance and parameter-mapping records from one target."""
    with track_stage(PipelineStage.SNAPSHOT_QUERY_BUILD):
        instances = target.index.expanded_module_instances(target.target_name)
    mapping_references = _mapping_target_references(target)
    modules: list[InspectModuleRecord] = []
    mappings: list[InspectMappingRecord] = []
    for instance in instances:
        kind = _module_kind(instance)
        if kind is None:
            continue
        source_file = _source_file_for_instance(target, instance)
        module_mappings = _mapping_records_for_instance(
            target,
            instance,
            module_kind=kind,
            source_file=source_file,
            mapping_references=mapping_references,
        )
        origin = target.index.definition(instance.moduletype_key) if instance.moduletype_key is not None else None
        span = instance.span
        modules.append(
            InspectModuleRecord(
                module_path=tuple(instance.path),
                instance_name=instance.name,
                kind=kind,
                moduletype_name=instance.moduletype_name,
                moduletype_origin_file=None if origin is None else origin.file,
                moduletype_origin_library=None if origin is None else origin.library,
                source_file=source_file,
                line=None if span is None else span.line,
                column=None if span is None else span.column,
                mappings=module_mappings,
            )
        )
        mappings.extend(module_mappings)
    return InspectFacts(modules=tuple(modules), mappings=tuple(mappings))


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


def _contract_direction(direction: ContractDirection) -> MappingDirection:
    if direction is ContractDirection.INPUT:
        return "input"
    if direction is ContractDirection.OUTPUT:
        return "output"
    if direction is ContractDirection.INOUT:
        return "inout"
    return "unknown"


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


def _contract_directions(
    target: InspectTarget,
    instance: _ExpandedInstance,
) -> tuple[ModuleContract | None, dict[str, MappingDirection]]:
    try:
        contract = module_contract(target.index, unit=target.target_name, instance_path=instance.path)
    except (ContractQueryError, ContractOptionError):
        return None, {}
    directions: dict[str, MappingDirection] = {
        identifier_key(formal.name): _contract_direction(formal.direction) for formal in contract.formals
    }
    return contract, directions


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


def _mapping_records_for_instance(
    target: InspectTarget,
    instance: _ExpandedInstance,
    *,
    module_kind: ModuleKind,
    source_file: str,
    mapping_references: dict[tuple[str, ...], list[ResolvedReference]],
) -> tuple[InspectMappingRecord, ...]:
    bindings = instance.parameter_bindings
    if not bindings and instance.moduletype_name is None:
        return ()
    contract, directions = _contract_directions(target, instance)
    bindings_by_key = {(identifier_key(binding.formal_name), binding.position): binding for binding in bindings}
    picker = _ReferencePicker(mapping_references.get(tuple(instance.path), ()))
    if contract is not None and contract.mappings:
        contract_records: list[InspectMappingRecord] = [
            _contract_row_record(
                row,
                instance=instance,
                module_kind=module_kind,
                source_file=source_file,
                directions=directions,
                binding=bindings_by_key.get(
                    (identifier_key(row.formal_name or row.target_name), row.occurrence_index + 1)
                ),
                reference=picker.take(row.target_name),
            )
            for row in contract.mappings
        ]
        return tuple(contract_records)
    records: list[InspectMappingRecord] = []
    for binding in bindings:
        source_kind = cast(MappingSourceKind, binding.source_kind.value)
        source, is_global, source_literal = _source_fields(
            source_kind,
            binding.source_text,
            binding.literal_value,
        )
        reference = picker.take(binding.formal_name)
        records.append(
            _mapping_record(
                instance=instance,
                module_kind=module_kind,
                source_file=source_file,
                target_name=binding.formal_name,
                source=source,
                source_kind=source_kind,
                source_literal=source_literal,
                is_global=is_global,
                declared_datatype=binding.formal_datatype,
                source_datatype=None if source_kind == "literal" else binding.source_datatype,
                target_direction=directions.get(identifier_key(binding.formal_name), "unknown"),
                reference=reference,
            )
        )
    return tuple(records)


def _contract_row_record(
    row: ContractMapping,
    *,
    instance: _ExpandedInstance,
    module_kind: ModuleKind,
    source_file: str,
    directions: dict[str, MappingDirection],
    binding: ResolvedParameterBinding | None,
    reference: ResolvedReference | None,
) -> InspectMappingRecord:
    formal_key = identifier_key(row.formal_name or row.target_name)
    source_kind = cast(MappingSourceKind, row.source_kind.value)
    literal = row.literal_value if row.literal_value is not None else row.source_literal
    source, is_global, source_literal = _source_fields(source_kind, row.source_text, literal)
    source_datatype = None if source_kind == "literal" else (None if binding is None else binding.source_datatype)
    return _mapping_record(
        instance=instance,
        module_kind=module_kind,
        source_file=source_file,
        target_name=row.target_name,
        source=source,
        source_kind=source_kind,
        source_literal=source_literal,
        is_global=is_global,
        declared_datatype=row.target_datatype,
        source_datatype=source_datatype,
        target_direction=directions.get(formal_key, "unknown"),
        reference=reference,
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
    "definition_canonical_path",
    "find_calls",
    "find_definitions",
    "find_references",
    "load_inspect_target",
]
