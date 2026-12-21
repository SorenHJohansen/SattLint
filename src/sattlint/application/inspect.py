"""Read-only project queries behind the ``sattlint inspect`` commands.

The inspect commands answer structural questions from the same loaded project
view, semantic snapshot, and AST helpers the analyzers use. They never run an
analyzer or write to the project, and they add no stored findings.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    MappingSource,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    SingleModule,
    Variable,
)

from ..analyzers.shared.dependency_moduletype_usage import dependency_parameter_usage
from ..config.types import ConfigDict
from ..core.semantic import SemanticSnapshot, build_snapshot_from_loaded_project
from ..models.project_graph import ProjectGraph, program_identity
from ..resolution.common import resolve_moduletype_def_strict, varname_base, varname_full
from ..resolution.moduletype_index import build_moduletype_index
from ..types import JsonValue
from ..utils.casefolding import identifier_key, unit_key
from .project import load_project

type ModuleKind = Literal["single_module", "frame_module", "moduletype_instance"]
type MappingDirection = Literal["input", "output", "inout", "unknown"]
type MappingSourceKind = Literal["variable", "literal", "global", "unknown"]
type NestedModule = SingleModule | FrameModule | ModuleTypeInstance


@dataclass(frozen=True, slots=True)
class InspectTarget:
    """One configured target loaded through the production project loader."""

    target_name: str
    base_picture: BasePicture
    graph: ProjectGraph
    entry_file: Path
    workspace_root: Path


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
        status_update_fn=lambda _line: None,
    )
    workspace_root = Path(str(cfg.get("program_dir") or "."))
    entry_file = _resolve_entry_file(target_name, base_picture, graph, workspace_root)
    return InspectTarget(
        target_name=target_name,
        base_picture=base_picture,
        graph=graph,
        entry_file=entry_file,
        workspace_root=workspace_root,
    )


def build_snapshot(
    target: InspectTarget,
    *,
    collect_references: bool = True,
    collect_call_signatures: bool = True,
) -> SemanticSnapshot:
    """Build the symbol/reference/call snapshot for an inspected target."""
    return build_snapshot_from_loaded_project(
        target.base_picture,
        target.graph,
        entry_file=target.entry_file,
        workspace_root=target.workspace_root,
        include_dependency_modules=True,
        collect_references=collect_references,
        collect_call_signatures=collect_call_signatures,
    )


def collect_inspect_facts(target: InspectTarget) -> InspectFacts:
    """Collect module-instance and parameter-mapping records from one target."""
    picture = target.base_picture
    root_name = program_identity(target.base_picture)
    root_library = target.graph.root_library_name_for_basepicture(target.base_picture)
    root_file = target.entry_file.name
    resolver = _InstanceResolver(target.base_picture, target.graph)
    collector = _FactsCollector(target, resolver)
    root_env = _variable_env(picture.moduleparameters, picture.localvariables)
    collector.walk_modules(
        picture.submodules or (),
        parent_path=(root_name,),
        env_chain=(root_env,),
        current_library=root_library,
        current_file=root_file,
        source_file=str(target.entry_file),
    )
    return InspectFacts(
        modules=tuple(collector.modules),
        mappings=tuple(collector.mappings),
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


def _variable_env(
    moduleparameters: Sequence[Variable] | None,
    localvariables: Sequence[Variable] | None,
) -> dict[str, Variable]:
    env: dict[str, Variable] = {}
    for variable in (*(moduleparameters or ()), *(localvariables or ())):
        env[identifier_key(variable.name)] = variable
    return env


class _InstanceResolver:
    """Resolve module-type instances and their declared parameter direction."""

    def __init__(self, base_picture: BasePicture, graph: ProjectGraph) -> None:
        self._base_picture = base_picture
        self._graph = graph
        self._index = build_moduletype_index(base_picture, graph, dedupe_artifacts=False)
        self._usage_cache: dict[tuple[str, str, str], tuple[frozenset[str], frozenset[str]]] = {}

    def resolve(
        self,
        instance: ModuleTypeInstance,
        *,
        current_library: str | None,
        current_file: str | None,
    ) -> ModuleTypeDef | None:
        try:
            return resolve_moduletype_def_strict(
                self._base_picture,
                instance.moduletype_name,
                current_library=current_library,
                current_file=current_file,
                unavailable_libraries=self._graph.diagnostics.unavailable_libraries,
                moduletype_index=self._index,
                library_dependencies=self._graph.library_dependencies,
                source_dependencies=self._graph.source_dependencies,
                respect_privacy=False,
            )
        except ValueError:
            return None

    def direction(self, moduletype: ModuleTypeDef, formal_name: str) -> MappingDirection:
        key = (
            identifier_key(moduletype.origin_lib or ""),
            identifier_key(moduletype.name),
            identifier_key(moduletype.origin_file or ""),
        )
        cached = self._usage_cache.get(key)
        if cached is None:
            usage = dependency_parameter_usage(
                self._base_picture,
                moduletype,
                unavailable_libraries=self._graph.diagnostics.unavailable_libraries,
            )
            cached = (usage.reads, usage.writes)
            self._usage_cache[key] = cached
        reads, writes = cached
        formal_key = identifier_key(formal_name)
        is_read = formal_key in reads
        is_write = formal_key in writes
        if is_read and is_write:
            return "inout"
        if is_write:
            return "output"
        if is_read:
            return "input"
        return "unknown"


class _FactsCollector:
    """Walk the module tree once and build module and mapping records."""

    def __init__(self, target: InspectTarget, resolver: _InstanceResolver) -> None:
        self._target = target
        self._resolver = resolver
        self.modules: list[InspectModuleRecord] = []
        self.mappings: list[InspectMappingRecord] = []

    def walk_modules(
        self,
        modules: Sequence[NestedModule],
        *,
        parent_path: tuple[str, ...],
        env_chain: tuple[Mapping[str, Variable], ...],
        current_library: str | None,
        current_file: str | None,
        source_file: str,
    ) -> None:
        for module in modules:
            child_path = (*parent_path, module.header.name)
            if isinstance(module, ModuleTypeInstance):
                resolved = self._resolver.resolve(
                    module,
                    current_library=current_library,
                    current_file=current_file,
                )
                formal_parameters = resolved.moduleparameters if resolved is not None else []
                record_mappings = self._mapping_records(
                    module.parametermappings or [],
                    formal_parameters=formal_parameters or [],
                    module_path=child_path,
                    instance_name=module.header.name,
                    moduletype_name=module.moduletype_name,
                    env_chain=env_chain,
                    resolver=self._resolver,
                    moduletype=resolved,
                    source_file=source_file,
                )
                self._append_module(
                    module,
                    child_path=child_path,
                    kind="moduletype_instance",
                    moduletype_name=module.moduletype_name,
                    moduletype_origin_file=None if resolved is None else resolved.origin_file,
                    moduletype_origin_library=None if resolved is None else resolved.origin_lib,
                    source_file=source_file,
                    mappings=record_mappings,
                )
                continue

            kind: ModuleKind = "single_module" if isinstance(module, SingleModule) else "frame_module"
            record_mappings = self._mapping_records(
                module.parametermappings or [],
                formal_parameters=module.moduleparameters or [],
                module_path=child_path,
                instance_name=module.header.name,
                moduletype_name=None,
                env_chain=env_chain,
                resolver=None,
                moduletype=None,
                source_file=source_file,
            )
            self._append_module(
                module,
                child_path=child_path,
                kind=kind,
                moduletype_name=None,
                moduletype_origin_file=None,
                moduletype_origin_library=None,
                source_file=source_file,
                mappings=record_mappings,
            )
            child_env = _variable_env(module.moduleparameters, module.localvariables)
            self.walk_modules(
                module.submodules or [],
                parent_path=child_path,
                env_chain=(child_env, *env_chain),
                current_library=current_library,
                current_file=current_file,
                source_file=source_file,
            )

    def _append_module(
        self,
        module: NestedModule,
        *,
        child_path: tuple[str, ...],
        kind: ModuleKind,
        moduletype_name: str | None,
        moduletype_origin_file: str | None,
        moduletype_origin_library: str | None,
        source_file: str,
        mappings: tuple[InspectMappingRecord, ...],
    ) -> None:
        span = module.header.declaration_span
        self.modules.append(
            InspectModuleRecord(
                module_path=child_path,
                instance_name=module.header.name,
                kind=kind,
                moduletype_name=moduletype_name,
                moduletype_origin_file=moduletype_origin_file,
                moduletype_origin_library=moduletype_origin_library,
                source_file=source_file,
                line=None if span is None else span.line,
                column=None if span is None else span.column,
                mappings=mappings,
            )
        )
        self.mappings.extend(mappings)

    def _mapping_records(
        self,
        parameter_mappings: Sequence[ParameterMapping],
        *,
        formal_parameters: Sequence[Variable],
        module_path: tuple[str, ...],
        instance_name: str,
        moduletype_name: str | None,
        env_chain: tuple[Mapping[str, Variable], ...],
        resolver: _InstanceResolver | None,
        moduletype: ModuleTypeDef | None,
        source_file: str,
    ) -> tuple[InspectMappingRecord, ...]:
        if not parameter_mappings:
            return ()
        formals = {identifier_key(variable.name): variable for variable in formal_parameters}
        records: list[InspectMappingRecord] = []
        for mapping in parameter_mappings:
            target_name = varname_full(mapping.target) or ""
            formal_key = varname_base(mapping.target) or identifier_key(target_name)
            formal = formals.get(formal_key)
            source_ref = varname_full(mapping.source)
            source_kind = _mapping_source_kind(mapping, source_ref)
            source_var = _find_source_variable(source_ref, env_chain)
            direction: MappingDirection = "unknown"
            if resolver is not None and moduletype is not None and formal_key:
                direction = resolver.direction(moduletype, formal_key)
            span = mapping.span
            records.append(
                InspectMappingRecord(
                    module_path=module_path,
                    instance_name=instance_name,
                    moduletype_name=moduletype_name,
                    source_file=source_file,
                    target=target_name,
                    source=source_ref,
                    source_kind=source_kind,
                    source_literal=_source_literal(mapping.source_literal),
                    is_global=bool(mapping.is_source_global),
                    is_duration=bool(mapping.is_duration),
                    declared_datatype=None if formal is None else formal.datatype_text,
                    source_datatype=None if source_var is None else source_var.datatype_text,
                    target_direction=direction,
                    line=None if span is None else span.line,
                    column=None if span is None else span.column,
                )
            )
        return tuple(records)


def _mapping_source_kind(mapping: ParameterMapping, source_ref: str | None) -> MappingSourceKind:
    if mapping.is_source_global:
        return "global"
    if mapping.source_type is MappingSource.VALUE or mapping.source_literal is not None:
        return "literal"
    if source_ref:
        return "variable"
    return "unknown"


def _find_source_variable(
    source_ref: str | None,
    env_chain: tuple[Mapping[str, Variable], ...],
) -> Variable | None:
    if not source_ref:
        return None
    base = varname_base(source_ref) or identifier_key(source_ref)
    for env in env_chain:
        variable = env.get(base)
        if variable is not None:
            return variable
    return None


def _source_literal(value: object) -> JsonValue:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)


__all__ = [
    "InspectFacts",
    "InspectMappingRecord",
    "InspectModuleRecord",
    "InspectTarget",
    "build_snapshot",
    "collect_inspect_facts",
    "load_inspect_target",
]
