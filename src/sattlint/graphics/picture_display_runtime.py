# pyright: reportPrivateUsage=false
"""PictureDisplay runtime-tree construction and placeholder correlation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from sattlint.parser_api import BasePicture, FrameModule, ModuleTypeDef, ModuleTypeInstance, SingleModule
from sattlint.parser_api import constants as const

from ..resolution import SemanticSession
from ..utils.casefolding import unit_key
from .picture_display_runtime_helpers import (
    CompositePlaceholder,
    CompositeRecordOccurrence,
    RuntimeModuleNode,
    RuntimeTree,
    _CompositePlaceholder,
    _index_runtime_tree,
    _is_local_moduletype_def,
    _local_moduletype_defs,
    consume_name,
    find_best_suffix_node,
    find_nearest_descendant,
    find_node,
    find_parent_node,
    find_suffix_nodes,
    suffix_candidates_are_ambiguous,
)
from .validation import GraphicsCompositeRecord

__all__ = [
    "CompositeRecordOccurrence",
    "RuntimeModuleNode",
    "RuntimeTree",
    "build_runtime_tree",
    "collect_concrete_composite_placeholders",
    "consume_name",
    "correlate_composite_records",
    "find_best_suffix_node",
    "find_nearest_descendant",
    "find_node",
    "find_parent_node",
    "find_suffix_nodes",
    "suffix_candidates_are_ambiguous",
]

if TYPE_CHECKING:
    from ..models.project_graph import ProjectGraph


type _ModuletypeKey = tuple[str, str, str]
type _ResolutionKey = tuple[str, str | None, str | None]


@dataclass(frozen=True, slots=True)
class _CollectPlaceholderRun:
    relative_path: tuple[str, ...]
    count: int


@dataclass(frozen=True, slots=True)
class _CollectLocalRegistration:
    moduletype_name: str
    relative_path: tuple[str, ...]
    relative_instance_path: tuple[str, ...]
    parent_step_adjustment: int = -1


@dataclass(frozen=True, slots=True)
class _CollectModuletypeExpansion:
    relative_path: tuple[str, ...]
    resolved_moduletype: ModuleTypeDef
    effective_library: str | None
    effective_file: str | None
    cycle_key: _ModuletypeKey


type _CollectTemplateStep = _CollectPlaceholderRun | _CollectLocalRegistration | _CollectModuletypeExpansion


@dataclass(frozen=True, slots=True)
class _CollectTemplate:
    steps: tuple[_CollectTemplateStep, ...]


@dataclass(frozen=True, slots=True)
class _RuntimeTreeExpansion:
    resolved_moduletype: ModuleTypeDef
    effective_library: str | None
    effective_file: str | None
    cycle_key: _ModuletypeKey


@dataclass(frozen=True, slots=True)
class _RuntimeTreeTemplateNode:
    name: str
    current_library: str | None
    current_file: str | None
    resolved_moduletype_name: str | None
    children: tuple[_RuntimeTreeTemplateNode, ...] = ()
    expansion: _RuntimeTreeExpansion | None = None


class _RuntimeModuletypeResolver:
    """Per-walk resolver cache shared by the serialized and tree expansions."""

    def __init__(
        self,
        base_picture: BasePicture,
        *,
        graph: ProjectGraph | None,
        session: SemanticSession,
    ) -> None:
        self._base_picture = base_picture
        self._graph = graph
        self._session = session
        self._resolution_cache: dict[_ResolutionKey, ModuleTypeDef | None] = {}
        self._local_cache: dict[int, bool] = {}

    def resolve(
        self,
        child: ModuleTypeInstance,
        *,
        current_library: str | None,
        current_file: str | None,
        inside_moduletype: bool,
    ) -> ModuleTypeDef | None:
        key: _ResolutionKey = (child.moduletype_name, current_library, current_file)
        if key in self._resolution_cache:
            return self._resolution_cache[key]
        resolved = _resolve_runtime_moduletype(
            self._base_picture,
            child,
            current_library=current_library,
            current_file=current_file,
            graph=self._graph,
            session=self._session,
            inside_moduletype=inside_moduletype,
        )
        self._resolution_cache[key] = resolved
        return resolved

    def is_local(self, moduletype: ModuleTypeDef) -> bool:
        key = id(moduletype)
        cached = self._local_cache.get(key)
        if cached is not None:
            return cached
        local = _is_local_moduletype_def(self._base_picture, moduletype)
        self._local_cache[key] = local
        return local


def _composite_object_count(moduledef: object) -> int:
    graph_objects = getattr(moduledef, "graph_objects", None)
    if not isinstance(graph_objects, Sequence) or isinstance(graph_objects, (str, bytes)):
        return 0
    count = 0
    for graph_object in cast(Sequence[object], graph_objects):
        object_type = getattr(graph_object, "type", None)
        if isinstance(object_type, str) and object_type.casefold() == const.GRAMMAR_VALUE_COMPOSITEOBJECT.casefold():
            count += 1
    return count


def _has_composite_object(moduledef: object) -> bool:
    graph_objects = getattr(moduledef, "graph_objects", None)
    if not isinstance(graph_objects, Sequence) or isinstance(graph_objects, (str, bytes)):
        return False
    for graph_object in cast(Sequence[object], graph_objects):
        object_type = getattr(graph_object, "type", None)
        if isinstance(object_type, str) and object_type.casefold() == const.GRAMMAR_VALUE_COMPOSITEOBJECT.casefold():
            return True
    return False


def _moduletype_cycle_key(
    moduletype: ModuleTypeDef,
    *,
    effective_library: str | None,
    effective_file: str | None,
) -> _ModuletypeKey:
    return (
        unit_key(effective_library or ""),
        unit_key(moduletype.name),
        unit_key(effective_file or ""),
    )


def _local_registration_descriptors(
    moduletype: ModuleTypeDef,
) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
    """Registration entries for one local moduletype relative to its instance path."""
    descriptors: list[tuple[tuple[str, ...], tuple[str, ...]]] = []

    def visit_moduledef(
        moduledef: object,
        *,
        relative_path: tuple[str, ...],
        current_path: tuple[str, ...],
    ) -> None:
        if _has_composite_object(moduledef):
            descriptors.append((relative_path, current_path))

    def visit_child(
        child: SingleModule | FrameModule,
        *,
        relative_path: tuple[str, ...],
        current_path: tuple[str, ...],
    ) -> None:
        for nested in child.submodules or []:
            if not isinstance(nested, SingleModule | FrameModule):
                continue
            visit_child(
                nested,
                relative_path=(*relative_path, nested.header.name),
                current_path=(*current_path, nested.header.name),
            )
        visit_moduledef(child.moduledef, relative_path=relative_path, current_path=current_path)

    visit_moduledef(moduletype.moduledef, relative_path=(), current_path=())
    for nested in moduletype.submodules or []:
        if not isinstance(nested, SingleModule | FrameModule):
            continue
        visit_child(
            nested,
            relative_path=(nested.header.name,),
            current_path=(nested.header.name,),
        )
    return tuple(descriptors)


def _resolve_runtime_moduletype(
    base_picture: BasePicture,
    child: ModuleTypeInstance,
    *,
    current_library: str | None,
    current_file: str | None,
    graph: ProjectGraph | None,
    session: SemanticSession,
    inside_moduletype: bool,
) -> ModuleTypeDef | None:
    del base_picture, graph, inside_moduletype
    return session.resolve_moduletype(
        child.moduletype_name,
        current_library=current_library,
        current_file=current_file,
    ).moduletype


def correlate_composite_records(
    base_picture: BasePicture,
    records: tuple[GraphicsCompositeRecord, ...],
    *,
    graph: ProjectGraph | None = None,
    placeholders: Sequence[CompositePlaceholder] | None = None,
) -> tuple[CompositeRecordOccurrence, ...]:
    resolved_placeholders = (
        collect_concrete_composite_placeholders(base_picture, graph=graph) if placeholders is None else placeholders
    )
    placeholders_by_index = {placeholder.record_index: placeholder for placeholder in resolved_placeholders}
    return tuple(
        CompositeRecordOccurrence(
            record_index=record.record_index,
            declaring_module_path=placeholder.module_path,
            record_start_line=record.record_start_line,
            record_end_line=record.record_end_line,
            parent_step_adjustment=placeholder.parent_step_adjustment,
        )
        for record in records
        if (placeholder := placeholders_by_index.get(record.record_index)) is not None
    )


def collect_concrete_composite_placeholders(  # noqa: PLR0915
    base_picture: BasePicture,
    *,
    graph: ProjectGraph | None,
) -> tuple[_CompositePlaceholder, ...]:
    placeholders: list[_CompositePlaceholder] = []
    local_instance_resolution_paths: dict[tuple[str, tuple[str, ...]], tuple[tuple[str, ...], int]] = {}
    session = SemanticSession(base_picture, graph=graph)
    resolver = _RuntimeModuletypeResolver(base_picture, graph=graph, session=session)
    record_index = 0
    root_path = (base_picture.header.name,)
    local_descriptor_cache: dict[int, tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]] = {}
    collect_template_cache: dict[tuple[int, str | None, str | None], _CollectTemplate] = {}

    def _local_instance_key(moduletype_name: str, relative_path: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
        return (unit_key(moduletype_name), tuple(unit_key(segment) for segment in relative_path))

    def register_local_instance_path(
        moduletype_name: str,
        *,
        relative_path: tuple[str, ...],
        instance_path: tuple[str, ...],
        parent_step_adjustment: int,
    ) -> None:
        key = _local_instance_key(moduletype_name, relative_path)
        local_instance_resolution_paths.setdefault(key, (instance_path, parent_step_adjustment))

    def local_descriptors(
        moduletype: ModuleTypeDef,
    ) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
        key = id(moduletype)
        cached = local_descriptor_cache.get(key)
        if cached is not None:
            return cached
        descriptors = _local_registration_descriptors(moduletype)
        local_descriptor_cache[key] = descriptors
        return descriptors

    def register_local_instance_resolution_paths(
        moduletype: ModuleTypeDef,
        *,
        instance_path: tuple[str, ...],
    ) -> None:
        for relative_path, internal_instance_path in local_descriptors(moduletype):
            register_local_instance_path(
                moduletype.name,
                relative_path=relative_path,
                instance_path=(*instance_path, *internal_instance_path),
                parent_step_adjustment=-1,
            )

    def emit_placeholders(
        moduledef: object,
        path: tuple[str, ...],
        *,
        parent_step_adjustment: int,
        moduletype_name: str | None = None,
        moduletype_relative_path: tuple[str, ...] = (),
        resolution_module_path: tuple[str, ...] | None = None,
        resolution_parent_step_adjustment: int | None = None,
    ) -> None:
        nonlocal record_index
        count = _composite_object_count(moduledef)
        for _ in range(count):
            record_index += 1
            placeholders.append(
                _CompositePlaceholder(
                    record_index=record_index,
                    module_path=path,
                    moduletype_name=moduletype_name,
                    moduletype_relative_path=moduletype_relative_path,
                    parent_step_adjustment=parent_step_adjustment,
                    resolution_module_path=resolution_module_path,
                    resolution_parent_step_adjustment=resolution_parent_step_adjustment,
                )
            )

    def collect_template_for(
        resolved_moduletype: ModuleTypeDef,
        *,
        effective_library: str | None,
        effective_file: str | None,
    ) -> _CollectTemplate:
        base_key = (id(resolved_moduletype), effective_library, effective_file)
        cached = collect_template_cache.get(base_key)
        if cached is not None:
            return cached

        steps: list[_CollectTemplateStep] = []

        def visit_children(
            children: Sequence[SingleModule | FrameModule | ModuleTypeInstance],
            *,
            relative_path: tuple[str, ...],
        ) -> None:
            for child in children:
                visit_child(
                    child,
                    relative_path=(*relative_path, child.header.name),
                )

        def visit_child(
            child: SingleModule | FrameModule | ModuleTypeInstance,
            *,
            relative_path: tuple[str, ...],
        ) -> None:
            if isinstance(child, SingleModule | FrameModule):
                visit_children(child.submodules or [], relative_path=relative_path)
                count = _composite_object_count(child.moduledef)
                if count:
                    steps.append(_CollectPlaceholderRun(relative_path=relative_path, count=count))
                return

            resolved = resolver.resolve(
                child,
                current_library=effective_library,
                current_file=effective_file,
                inside_moduletype=True,
            )
            if resolved is None:
                return
            if resolver.is_local(resolved):
                for descriptor_path, internal_instance_path in local_descriptors(resolved):
                    steps.append(
                        _CollectLocalRegistration(
                            moduletype_name=resolved.name,
                            relative_path=descriptor_path,
                            relative_instance_path=(*relative_path, *internal_instance_path),
                        )
                    )
                return

            child_library = resolved.origin_lib or effective_library
            child_file = resolved.origin_file or effective_file
            steps.append(
                _CollectModuletypeExpansion(
                    relative_path=relative_path,
                    resolved_moduletype=resolved,
                    effective_library=child_library,
                    effective_file=child_file,
                    cycle_key=_moduletype_cycle_key(
                        resolved,
                        effective_library=child_library,
                        effective_file=child_file,
                    ),
                )
            )

        visit_children(resolved_moduletype.submodules or [], relative_path=())
        final_count = _composite_object_count(resolved_moduletype.moduledef)
        if final_count:
            steps.append(_CollectPlaceholderRun(relative_path=(), count=final_count))

        template = _CollectTemplate(steps=tuple(steps))
        collect_template_cache[base_key] = template
        return template

    def apply_collect_template(
        template: _CollectTemplate,
        *,
        prefix_path: tuple[str, ...],
        active_keys: frozenset[_ModuletypeKey],
        parent_step_adjustment: int,
    ) -> None:
        nonlocal record_index
        for step in template.steps:
            if isinstance(step, _CollectPlaceholderRun):
                path = (*prefix_path, *step.relative_path)
                for _ in range(step.count):
                    record_index += 1
                    placeholders.append(
                        _CompositePlaceholder(
                            record_index=record_index,
                            module_path=path,
                            parent_step_adjustment=parent_step_adjustment,
                        )
                    )
            elif isinstance(step, _CollectLocalRegistration):
                register_local_instance_path(
                    step.moduletype_name,
                    relative_path=step.relative_path,
                    instance_path=(*prefix_path, *step.relative_instance_path),
                    parent_step_adjustment=step.parent_step_adjustment,
                )
            else:
                if step.cycle_key in active_keys:
                    continue
                child_template = collect_template_for(
                    step.resolved_moduletype,
                    effective_library=step.effective_library,
                    effective_file=step.effective_file,
                )
                apply_collect_template(
                    child_template,
                    prefix_path=(*prefix_path, *step.relative_path),
                    active_keys=active_keys | {step.cycle_key},
                    parent_step_adjustment=parent_step_adjustment,
                )

    def visit_runtime_child(
        child: SingleModule | FrameModule | ModuleTypeInstance,
        *,
        path: tuple[str, ...],
        current_library: str | None,
        current_file: str | None,
        parent_step_adjustment: int,
        inside_moduletype: bool,
    ) -> None:
        if isinstance(child, SingleModule | FrameModule):
            for nested in child.submodules or []:
                visit_runtime_child(
                    nested,
                    path=(*path, nested.header.name),
                    current_library=current_library,
                    current_file=current_file,
                    parent_step_adjustment=parent_step_adjustment,
                    inside_moduletype=inside_moduletype,
                )
            emit_placeholders(child.moduledef, path, parent_step_adjustment=parent_step_adjustment)
            return

        resolved_moduletype = resolver.resolve(
            child,
            current_library=current_library,
            current_file=current_file,
            inside_moduletype=inside_moduletype,
        )
        if resolved_moduletype is None:
            return

        if resolver.is_local(resolved_moduletype):
            register_local_instance_resolution_paths(resolved_moduletype, instance_path=path)
            return

        effective_library = resolved_moduletype.origin_lib or current_library
        effective_file = resolved_moduletype.origin_file or current_file
        moduletype_key = _moduletype_cycle_key(
            resolved_moduletype,
            effective_library=effective_library,
            effective_file=effective_file,
        )
        template = collect_template_for(
            resolved_moduletype,
            effective_library=effective_library,
            effective_file=effective_file,
        )
        apply_collect_template(
            template,
            prefix_path=path,
            active_keys=frozenset({moduletype_key}),
            parent_step_adjustment=parent_step_adjustment,
        )

    def visit_local_moduletype_def(moduletype: ModuleTypeDef) -> None:
        moduletype_path = (*root_path, moduletype.name)

        def resolution_context(relative_path: tuple[str, ...]) -> tuple[tuple[str, ...] | None, int | None]:
            return local_instance_resolution_paths.get(
                _local_instance_key(moduletype.name, relative_path), (None, None)
            )

        def visit_template_moduledef(
            moduledef: object, *, relative_path: tuple[str, ...], current_path: tuple[str, ...]
        ) -> None:
            resolution_module_path, resolution_parent_step_adjustment = resolution_context(relative_path)
            emit_placeholders(
                moduledef,
                current_path,
                parent_step_adjustment=0,
                moduletype_name=moduletype.name,
                moduletype_relative_path=relative_path,
                resolution_module_path=resolution_module_path,
                resolution_parent_step_adjustment=resolution_parent_step_adjustment,
            )

        def visit_template_child(
            child: SingleModule | FrameModule, *, relative_path: tuple[str, ...], current_path: tuple[str, ...]
        ) -> None:
            for nested in child.submodules or []:
                if not isinstance(nested, SingleModule | FrameModule):
                    continue
                visit_template_child(
                    nested,
                    relative_path=(*relative_path, nested.header.name),
                    current_path=(*current_path, nested.header.name),
                )
            visit_template_moduledef(child.moduledef, relative_path=relative_path, current_path=current_path)

        for nested in moduletype.submodules or []:
            if not isinstance(nested, SingleModule | FrameModule):
                continue
            visit_template_child(
                nested,
                relative_path=(nested.header.name,),
                current_path=(*moduletype_path, nested.header.name),
            )
        visit_template_moduledef(moduletype.moduledef, relative_path=(), current_path=moduletype_path)

    for child in base_picture.submodules or []:
        visit_runtime_child(
            child,
            path=(*root_path, child.header.name),
            current_library=getattr(base_picture, "origin_lib", None),
            current_file=getattr(base_picture, "origin_file", None),
            parent_step_adjustment=0,
            inside_moduletype=False,
        )
    for moduletype in _local_moduletype_defs(base_picture):
        visit_local_moduletype_def(moduletype)
    emit_placeholders(base_picture.moduledef, root_path, parent_step_adjustment=0)
    return tuple(placeholders)


class _RuntimeTreeBuilder:
    """Build one runtime tree with shared resolution and direct expansion templates."""

    def __init__(self, base_picture: BasePicture, *, graph: ProjectGraph | None) -> None:
        self._base_picture = base_picture
        self._graph = graph
        self._session = SemanticSession(base_picture, graph=graph)
        self._resolver = _RuntimeModuletypeResolver(base_picture, graph=graph, session=self._session)
        self._template_cache: dict[tuple[int, str | None, str | None], tuple[_RuntimeTreeTemplateNode, ...]] = {}

    def build(self) -> RuntimeTree:
        root_path = (self._base_picture.header.name,)
        current_library = getattr(self._base_picture, "origin_lib", None)
        current_file = getattr(self._base_picture, "origin_file", None)
        local_children = [
            self._build_moduletype_node(
                moduletype,
                path=(*root_path, moduletype.name),
            )
            for moduletype in _local_moduletype_defs(self._base_picture)
        ]
        root_template = self._build_template_siblings(
            self._base_picture.submodules or [],
            walk_library=current_library,
            walk_file=current_file,
            inside_moduletype=False,
        )
        runtime_children = self._materialize_template_nodes(
            root_template,
            prefix_path=root_path,
            active_keys=frozenset(),
        )
        return _index_runtime_tree(
            RuntimeModuleNode(
                name=self._base_picture.header.name,
                path=root_path,
                current_library=current_library,
                current_file=current_file,
                resolved_moduletype_name=None,
                children=(*local_children, *runtime_children),
            )
        )

    def _build_moduletype_node(
        self,
        moduletype: ModuleTypeDef,
        *,
        path: tuple[str, ...],
    ) -> RuntimeModuleNode:
        current_library = moduletype.origin_lib or self._base_picture.origin_lib
        current_file = moduletype.origin_file or self._base_picture.origin_file
        local_template = self._build_template_siblings(
            moduletype.submodules or [],
            walk_library=current_library,
            walk_file=current_file,
            inside_moduletype=True,
        )
        children = self._materialize_template_nodes(
            local_template,
            prefix_path=path,
            active_keys=frozenset(),
        )
        return RuntimeModuleNode(
            name=path[-1],
            path=path,
            current_library=current_library,
            current_file=current_file,
            resolved_moduletype_name=None,
            children=children,
        )

    def _direct_template_for(
        self,
        moduletype: ModuleTypeDef,
        *,
        effective_library: str | None,
        effective_file: str | None,
    ) -> tuple[_RuntimeTreeTemplateNode, ...]:
        base_key = (id(moduletype), effective_library, effective_file)
        cached = self._template_cache.get(base_key)
        if cached is not None:
            return cached
        template = self._build_template_siblings(
            moduletype.submodules or [],
            walk_library=effective_library,
            walk_file=effective_file,
            inside_moduletype=True,
        )
        self._template_cache[base_key] = template
        return template

    def _build_template_siblings(
        self,
        children: Sequence[SingleModule | FrameModule | ModuleTypeInstance],
        *,
        walk_library: str | None,
        walk_file: str | None,
        inside_moduletype: bool,
    ) -> tuple[_RuntimeTreeTemplateNode, ...]:
        return tuple(
            self._build_template_node(
                child,
                walk_library=walk_library,
                walk_file=walk_file,
                inside_moduletype=inside_moduletype,
            )
            for child in children
        )

    def _build_template_node(
        self,
        child: SingleModule | FrameModule | ModuleTypeInstance,
        *,
        walk_library: str | None,
        walk_file: str | None,
        inside_moduletype: bool,
    ) -> _RuntimeTreeTemplateNode:
        if isinstance(child, SingleModule | FrameModule):
            return _RuntimeTreeTemplateNode(
                name=child.header.name,
                current_library=walk_library,
                current_file=walk_file,
                resolved_moduletype_name=None,
                children=self._build_template_siblings(
                    child.submodules or [],
                    walk_library=walk_library,
                    walk_file=walk_file,
                    inside_moduletype=inside_moduletype,
                ),
            )

        resolved_moduletype = self._resolver.resolve(
            child,
            current_library=walk_library,
            current_file=walk_file,
            inside_moduletype=inside_moduletype,
        )
        if resolved_moduletype is None:
            return _RuntimeTreeTemplateNode(
                name=child.header.name,
                current_library=walk_library,
                current_file=walk_file,
                resolved_moduletype_name=None,
            )

        effective_library = resolved_moduletype.origin_lib or walk_library
        effective_file = resolved_moduletype.origin_file or walk_file
        return _RuntimeTreeTemplateNode(
            name=child.header.name,
            current_library=effective_library,
            current_file=effective_file,
            resolved_moduletype_name=resolved_moduletype.name,
            expansion=_RuntimeTreeExpansion(
                resolved_moduletype=resolved_moduletype,
                effective_library=effective_library,
                effective_file=effective_file,
                cycle_key=_moduletype_cycle_key(
                    resolved_moduletype,
                    effective_library=effective_library,
                    effective_file=effective_file,
                ),
            ),
        )

    def _materialize_template_nodes(
        self,
        nodes: tuple[_RuntimeTreeTemplateNode, ...],
        *,
        prefix_path: tuple[str, ...],
        active_keys: frozenset[_ModuletypeKey],
    ) -> tuple[RuntimeModuleNode, ...]:
        materialized: list[RuntimeModuleNode] = []
        for node in nodes:
            node_path = (*prefix_path, node.name)
            expansion = node.expansion
            if expansion is not None:
                if expansion.cycle_key in active_keys:
                    children: tuple[RuntimeModuleNode, ...] = ()
                else:
                    child_template = self._direct_template_for(
                        expansion.resolved_moduletype,
                        effective_library=expansion.effective_library,
                        effective_file=expansion.effective_file,
                    )
                    children = self._materialize_template_nodes(
                        child_template,
                        prefix_path=node_path,
                        active_keys=active_keys | {expansion.cycle_key},
                    )
            else:
                children = self._materialize_template_nodes(
                    node.children,
                    prefix_path=node_path,
                    active_keys=active_keys,
                )
            materialized.append(
                RuntimeModuleNode(
                    name=node.name,
                    path=node_path,
                    current_library=node.current_library,
                    current_file=node.current_file,
                    resolved_moduletype_name=node.resolved_moduletype_name,
                    children=children,
                )
            )
        return tuple(materialized)


def build_runtime_tree(base_picture: BasePicture, *, graph: ProjectGraph | None) -> RuntimeTree:
    return _RuntimeTreeBuilder(base_picture, graph=graph).build()
