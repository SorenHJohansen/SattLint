"""Parser-backed resolved facts consumed by Change Review.

The review diff, code model, relevance analysis, and artifact assembly read
definitions, references, calls, module trees, and record declarations from the
loaded parser project through this small adapter. Nothing here resolves names:
the parser owns scope, visibility, record expansion, and storage projection.
The adapter only normalizes parser keys into the review's stable dotted paths
and projects declaration definitions onto the instance paths a change belongs
to.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from sattlint.parser_api import (
    BasePicture,
    ModuleNode,
    ModuleNodeKind,
    ModuleTypeDef,
    ProjectIndex,
    ResolvedCall,
    ResolvedDefinition,
    ResolvedReference,
    SattLineProgram,
    SattLineProject,
    SourceSpan,
    SymbolKind,
    Variable,
    expand_leaf_paths,
    variable_modifiers,
    walk,
)

from ..core.instrumentation import track_stage
from ..core.origin import is_root_origin
from ..models.measurements import PipelineStage
from ..models.program_identity import program_identity
from ..utils.casefolding import identifier_key

_DefinitionKey = tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReviewDefinition:
    """One declaration in the shape the Change Review domain expects."""

    canonical_path: str
    kind: str
    datatype: str | None
    declaration_module_path: tuple[str, ...]
    display_module_path: tuple[str, ...]
    field_path: str | None = None
    source_file: str | None = None
    source_library: str | None = None
    declaration_span: SourceSpan | None = None
    initializer: str | None = None
    modifiers: tuple[str, ...] = ()


def _initializer_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return f'"{value}"'
    if isinstance(value, dict):
        return json.dumps(
            {str(key): item for key, item in cast(dict[object, object], value).items()},
            sort_keys=True,
            ensure_ascii=True,
        )
    return repr(value)


def _folded_key(path: str) -> _DefinitionKey:
    return tuple(identifier_key(segment) for segment in path.split("."))


def _normalized_module_path(path: tuple[str, ...]) -> tuple[str, ...]:
    """Turn parser declaration paths into the review's stable module paths.

    A module-type declaration lives under a synthetic ``TypeDef:<name>``
    segment in the parser tree. The review names that declaration by the type
    name alone, without the owning program prefix, while ordinary modules keep
    the full instance path.
    """
    if not any(segment.startswith("TypeDef:") for segment in path):
        return tuple(path)
    segments = list(path)
    if len(segments) > 1 and not segments[0].startswith("TypeDef:"):
        segments = segments[1:]
    return tuple(segment.split(":", 1)[1] if segment.startswith("TypeDef:") else segment for segment in segments)


@dataclass(frozen=True, slots=True)
class _BaseDeclaration:
    normalized_module_path: tuple[str, ...]
    definition: ReviewDefinition


@dataclass(frozen=True, slots=True)
class ProjectVersionView:
    """Resolved parser facts for one loaded Change Review version."""

    project: SattLineProject
    index: ProjectIndex
    root_name: str
    entry_file: Path
    workspace_root: Path
    include_dependency_modules: bool
    root_origin_file: str | None
    root_origin_library: str | None
    definitions: tuple[ReviewDefinition, ...]
    definitions_by_key: dict[_DefinitionKey, ReviewDefinition]
    calls: tuple[ResolvedCall, ...]
    parser_key_to_canonical: dict[str, _DefinitionKey]
    record_field_declarations: tuple[tuple[str, Variable, str | None, str | None], ...]
    moduletype_nodes: tuple[ModuleTypeDef, ...]

    @property
    def root_picture(self) -> BasePicture:
        return self.project.get(self.root_name).code

    def is_root_origin(self, file: str | None, library: str | None) -> bool:
        if self.include_dependency_modules:
            return True
        return is_root_origin(
            file,
            library,
            root_origin_file=self.root_origin_file,
            root_origin_library=self.root_origin_library,
        )

    def resolve_moduletype(self, name: str | None) -> ModuleTypeDef | None:
        if not name:
            return None
        folded = identifier_key(name)
        matches = [node for node in self.moduletype_nodes if identifier_key(node.name) == folded]
        if not matches:
            return None
        if len(matches) == 1:
            return matches[0]
        root_matches = [node for node in matches if self.is_root_origin(node.origin_file, node.origin_lib)]
        if len(root_matches) == 1:
            return root_matches[0]
        if len(root_matches) > 1:
            libraries = ", ".join(sorted({candidate.origin_lib or "" for candidate in root_matches}))
            raise ValueError(
                f"Ambiguous module type '{name}' in {libraries or 'the analyzed project'}: "
                "more than one definition matches."
            )
        return None

    def canonical_key_for_parser_key(self, parser_key: str | None) -> _DefinitionKey | None:
        if parser_key is None:
            return None
        return self.parser_key_to_canonical.get(parser_key)

    def references_at(
        self,
        source_file: str | None,
        source_library: str | None,
        span: SourceSpan,
    ) -> tuple[ResolvedReference, ...]:
        if source_file is None:
            return ()
        file_key = f"{source_library}/{source_file}" if source_library else source_file
        return self.index.references_at(file_key, span.line, span.column)

    @classmethod
    def from_project(
        cls,
        project: SattLineProject,
        *,
        root_name: str,
        entry_file: Path,
        workspace_root: Path,
        include_dependency_modules: bool,
    ) -> ProjectVersionView:
        program = project.get(root_name)
        resolved_root_name = program.name
        root_picture = program.code
        root_origin_file = root_picture.origin_file or entry_file.name
        root_origin_library = root_picture.origin_lib or program.library
        index = project.index

        with track_stage(PipelineStage.REFERENCES_OFF_BUILD):
            moduletype_nodes, field_definitions = _collect_declaration_nodes(project)
        with track_stage(PipelineStage.REFERENCES_ON_BUILD):
            definitions_snapshot = index.definitions
        type_origins_by_name: dict[str, list[tuple[str | None, str | None]]] = {}
        for node in moduletype_nodes:
            type_origins_by_name.setdefault(identifier_key(node.name), []).append((node.origin_file, node.origin_lib))

        def allowed_definition(definition: ResolvedDefinition) -> bool:
            if include_dependency_modules:
                return True
            if not is_root_origin(
                definition.file,
                definition.library,
                root_origin_file=root_origin_file,
                root_origin_library=root_origin_library,
            ):
                return False
            # A declaration under a module type inherits that enclosing
            # type's AST origin. This matters for synthetic pictures whose
            # dependency type shares the root program's file.
            for segment in definition.module_path:
                if not segment.startswith("TypeDef:"):
                    continue
                type_name = segment.split(":", 1)[1]
                origins = type_origins_by_name.get(identifier_key(type_name))
                if origins is None:
                    continue
                if not any(
                    is_root_origin(
                        origin_file,
                        origin_lib,
                        root_origin_file=root_origin_file,
                        root_origin_library=root_origin_library,
                    )
                    for origin_file, origin_lib in origins
                ):
                    return False
            return True

        parser_key_to_canonical: dict[str, _DefinitionKey] = {}
        for definition in definitions_snapshot:
            segments = _raw_definition_segments(definition)
            parser_key_to_canonical[definition.key] = tuple(identifier_key(segment) for segment in segments)

        base_declarations: list[_BaseDeclaration] = []
        definitions_by_key: dict[_DefinitionKey, ReviewDefinition] = {}
        for definition in definitions_snapshot:
            if not allowed_definition(definition):
                continue
            if definition.kind not in {SymbolKind.VARIABLE, SymbolKind.PARAMETER}:
                continue
            normalized = _normalized_module_path(definition.module_path)
            review_definition = ReviewDefinition(
                canonical_path=".".join((*normalized, definition.name)),
                kind="parameter" if definition.kind is SymbolKind.PARAMETER else "local",
                datatype=definition.datatype,
                declaration_module_path=normalized,
                display_module_path=normalized,
                field_path=None,
                source_file=definition.file,
                source_library=definition.library,
                declaration_span=definition.span,
                initializer=_initializer_text(definition.initializer),
                modifiers=definition.modifiers,
            )
            parser_key_to_canonical[definition.key] = _folded_key(review_definition.canonical_path)
            base_declarations.append(_BaseDeclaration(normalized, review_definition))
            definitions_by_key.setdefault(_folded_key(review_definition.canonical_path), review_definition)
            _add_expanded_fields(
                definition,
                normalized=normalized,
                base=review_definition,
                index=index,
                root_name=resolved_root_name,
                field_definitions=field_definitions,
                base_declarations=base_declarations,
                definitions_by_key=definitions_by_key,
            )

        with track_stage(PipelineStage.SNAPSHOT_QUERY_BUILD):
            _InstanceProjector(
                index=index,
                root_name=resolved_root_name,
                base_declarations=base_declarations,
                definitions_by_key=definitions_by_key,
            ).run()

            calls = _collect_calls(
                index,
                root_origin_file=root_origin_file,
                root_origin_library=root_origin_library,
                include_dependency_modules=include_dependency_modules,
            )

        record_field_declarations: list[tuple[str, Variable, str | None, str | None]] = []
        all_moduletype_nodes: list[ModuleTypeDef] = []
        for loaded_program in project.programs().values():
            code = loaded_program.code
            for datatype in code.datatype_defs or []:
                for variable in datatype.var_list or []:
                    record_field_declarations.append(
                        (datatype.name, variable, datatype.origin_file, datatype.origin_lib)
                    )
            all_moduletype_nodes.extend(code.moduletype_defs or [])

        return cls(
            project=project,
            index=index,
            root_name=resolved_root_name,
            entry_file=entry_file,
            workspace_root=workspace_root,
            include_dependency_modules=include_dependency_modules,
            root_origin_file=root_origin_file,
            root_origin_library=root_origin_library,
            definitions=tuple(definitions_by_key.values()),
            definitions_by_key=definitions_by_key,
            calls=calls,
            parser_key_to_canonical=parser_key_to_canonical,
            record_field_declarations=tuple(record_field_declarations),
            moduletype_nodes=tuple(all_moduletype_nodes),
        )

    @classmethod
    def from_picture(
        cls,
        picture: BasePicture,
        *,
        entry_file: Path,
        workspace_root: Path,
        include_dependency_modules: bool = True,
        root_name: str | None = None,
    ) -> ProjectVersionView:
        name = root_name or program_identity(picture)
        program = SattLineProgram(
            name=name,
            code=picture,
            source_path=entry_file,
            library=picture.origin_lib,
        )
        project = SattLineProject.from_programs({name: program})
        return cls.from_project(
            project,
            root_name=name,
            entry_file=entry_file,
            workspace_root=workspace_root,
            include_dependency_modules=include_dependency_modules,
        )


def _raw_definition_segments(definition: ResolvedDefinition) -> tuple[str, ...]:
    normalized = _normalized_module_path(definition.module_path)
    if definition.kind is SymbolKind.FIELD:
        return (*normalized, *(definition.field_path or (definition.name,)))
    return (*normalized, definition.name)


def _collect_declaration_nodes(
    project: SattLineProject,
) -> tuple[tuple[ModuleTypeDef, ...], tuple[ResolvedDefinition, ...]]:
    moduletypes: list[ModuleTypeDef] = []
    for program in project.programs().values():
        for event in walk(program.code):
            if isinstance(event.node, ModuleTypeDef):
                moduletypes.append(event.node)
    field_defs = tuple(definition for definition in project.index.definitions if definition.kind is SymbolKind.FIELD)
    return tuple(moduletypes), field_defs


def _add_expanded_fields(
    definition: ResolvedDefinition,
    *,
    normalized: tuple[str, ...],
    base: ReviewDefinition,
    index: ProjectIndex,
    root_name: str,
    field_definitions: tuple[ResolvedDefinition, ...],
    base_declarations: list[_BaseDeclaration],
    definitions_by_key: dict[_DefinitionKey, ReviewDefinition],
) -> None:
    datatype = definition.datatype
    if datatype is None:
        return
    record_graph = index.type_graph(root_name)
    try:
        expansion = expand_leaf_paths(record_graph, datatype, unit=root_name)
    except (AttributeError, KeyError, TypeError, ValueError):
        return
    for leaf in expansion.leaves:
        if not leaf.path:
            continue
        source_file = base.source_file
        source_library = base.source_library
        declaration_span = base.declaration_span
        initializer = base.initializer
        modifiers = base.modifiers
        declaration = leaf.declaration
        if declaration is not None:
            declaration_span = declaration.declaration_span
            initializer = _initializer_text(declaration.init_value)
            modifiers = variable_modifiers(declaration)
            matched = _match_field_definition(
                field_definitions, declaration, leaf.owner.library if leaf.owner else None
            )
            if matched is not None:
                source_file = matched.file
                source_library = matched.library
                declaration_span = matched.span
        canonical_segments = (*normalized, definition.name, *leaf.path)
        canonical_path = ".".join(canonical_segments)
        field_definition = ReviewDefinition(
            canonical_path=canonical_path,
            kind="field",
            datatype=leaf.datatype_text,
            declaration_module_path=normalized,
            display_module_path=normalized,
            field_path=".".join(leaf.path),
            source_file=source_file,
            source_library=source_library,
            declaration_span=declaration_span,
            initializer=initializer,
            modifiers=modifiers,
        )
        base_declarations.append(_BaseDeclaration(normalized, field_definition))
        definitions_by_key.setdefault(_folded_key(canonical_path), field_definition)


def _match_field_definition(
    field_definitions: tuple[ResolvedDefinition, ...],
    declaration: Variable,
    library: str | None,
) -> ResolvedDefinition | None:
    span = declaration.declaration_span
    if span is None:
        return None
    name_key = identifier_key(declaration.name)
    candidates = [
        definition
        for definition in field_definitions
        if definition.span == span and identifier_key(definition.name) == name_key
    ]
    if not candidates:
        return None
    if library is not None:
        for candidate in candidates:
            if candidate.library is not None and identifier_key(candidate.library) == identifier_key(library):
                return candidate
    return candidates[0]


class _InstanceProjector:
    def __init__(
        self,
        *,
        index: ProjectIndex,
        root_name: str,
        base_declarations: list[_BaseDeclaration],
        definitions_by_key: dict[_DefinitionKey, ReviewDefinition],
    ) -> None:
        self._index = index
        self._base_declarations = base_declarations
        self._definitions_by_key = definitions_by_key
        self._nodes_by_type_key: dict[str, ModuleNode] = {}
        self._instance_nodes: list[ModuleNode] = []
        self._tree_nodes: tuple[ModuleNode, ...] = index.module_tree(root_name).nodes
        for node in self._tree_nodes:
            if node.kind is ModuleNodeKind.MODULE_TYPE and node.definition_key is not None:
                self._nodes_by_type_key[node.definition_key] = node
            elif node.kind is ModuleNodeKind.INSTANCE:
                self._instance_nodes.append(node)

    def run(self) -> None:
        for node in self._instance_nodes:
            target_key = node.target_key
            if target_key is None:
                continue
            if self._index.definition(target_key) is None:
                continue
            self._project_type(target_key, _normalized_module_path(node.path), frozenset())

    def _project_definition(
        self,
        definition: ReviewDefinition,
        new_module_path: tuple[str, ...],
        normalized_path: tuple[str, ...],
    ) -> None:
        original_segments = tuple(definition.canonical_path.split("."))
        tail = original_segments[len(normalized_path) :]
        canonical_path = ".".join((*new_module_path, *tail))
        projected = replace(
            definition,
            canonical_path=canonical_path,
            declaration_module_path=new_module_path,
            display_module_path=new_module_path,
        )
        self._definitions_by_key.setdefault(_folded_key(canonical_path), projected)

    def _project_type(
        self,
        type_key: str,
        instance_path: tuple[str, ...],
        seen: frozenset[tuple[str, tuple[str, ...]]],
    ) -> None:
        marker = (type_key, instance_path)
        if marker in seen:
            return
        definition = self._index.definition(type_key)
        if definition is None:
            return
        decl_path = _normalized_module_path(definition.module_path)
        matched = False
        for base in self._base_declarations:
            if base.normalized_module_path[: len(decl_path)] != decl_path:
                continue
            matched = True
            relative = base.normalized_module_path[len(decl_path) :]
            self._project_definition(base.definition, (*instance_path, *relative), base.normalized_module_path)
        if not matched:
            return
        node = self._nodes_by_type_key.get(type_key)
        if node is None:
            return
        for child in self._descendants(node):
            if child.kind is not ModuleNodeKind.INSTANCE or child.target_key is None:
                continue
            normalized_child = _normalized_module_path(child.path)
            relative_path = (
                normalized_child[len(decl_path) :]
                if normalized_child[: len(decl_path)] == decl_path
                else normalized_child
            )
            if not relative_path:
                continue
            self._project_type(child.target_key, (*instance_path, *relative_path), seen | {marker})

    def _descendants(self, node: ModuleNode) -> Iterator[ModuleNode]:
        prefix = node.path
        for candidate in self._tree_nodes:
            if len(candidate.path) > len(prefix) and candidate.path[: len(prefix)] == prefix:
                yield candidate


def _collect_calls(
    index: ProjectIndex,
    *,
    root_origin_file: str | None,
    root_origin_library: str | None,
    include_dependency_modules: bool,
) -> tuple[ResolvedCall, ...]:
    candidates: list[ResolvedCall] = [*index.calls, *index.semantic_facts.instance_calls]
    calls: list[ResolvedCall] = []
    seen: set[tuple[object, ...]] = set()
    for call in candidates:
        if not include_dependency_modules and not is_root_origin(
            call.file,
            call.library,
            root_origin_file=root_origin_file,
            root_origin_library=root_origin_library,
        ):
            continue
        key = (
            identifier_key(call.name),
            call.module_path,
            call.instance_path,
            call.file,
            call.library,
            call.line,
            call.column,
            call.length,
        )
        if key in seen:
            continue
        seen.add(key)
        calls.append(call)
    return tuple(calls)


__all__ = ["ProjectVersionView", "ReviewDefinition"]
