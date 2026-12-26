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
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import cast

from sattlint.parser_api import (
    BUILTIN_RECORD_SPECS,
    BasePicture,
    DeclarationRevision,
    Equation,
    ModuleCode,
    ModuleNode,
    ModuleNodeKind,
    ModuleTypeDef,
    ProjectIndex,
    ResolvedCall,
    ResolvedDefinition,
    ResolvedReference,
    SattLineProgram,
    SattLineProject,
    Sequence,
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
from . import review_work
from ._declaration_revisions import DeclarationRevisionIndex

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
    declaration_revision: DeclarationRevision | None = field(default=None, compare=False, repr=False)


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


@cache
def _builtin_field_parser_keys() -> Mapping[str, _DefinitionKey]:
    """Stable parser definition keys for lazily registered builtin record fields."""
    keys: dict[str, _DefinitionKey] = {}
    for record_name, fields in BUILTIN_RECORD_SPECS.items():
        record_key = identifier_key(record_name)
        typedef_key = identifier_key(f"TypeDef:{record_name}")
        for field_name, _datatype in fields:
            field_key = identifier_key(field_name)
            parser_key = f"<builtin>|field|field:{field_key}|{record_key}/{typedef_key}|{field_key}|0"
            keys.setdefault(parser_key, (record_key, field_key))
    return keys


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
class _ExpandedFieldTemplate:
    """Definition-independent facts for one expanded leaf field."""

    path: tuple[str, ...]
    datatype: str | None
    has_declaration: bool
    declaration_span: SourceSpan | None
    initializer: str | None
    modifiers: tuple[str, ...]
    has_matched_definition: bool
    source_file: str | None
    source_library: str | None


@dataclass(frozen=True, slots=True)
class _TypedefDeclarationTemplate:
    relative_path: tuple[str, ...]
    normalized_path: tuple[str, ...]
    definition: ReviewDefinition


type _ExpansionBindingKey = tuple[str, str, str]


class _FieldDefinitionIndex:
    """Ordered span lookup for parser field definitions."""

    def __init__(self, definitions: tuple[ResolvedDefinition, ...]) -> None:
        indexed: dict[tuple[SourceSpan, str], list[ResolvedDefinition]] = {}
        for definition in definitions:
            span = definition.span
            if span is None:
                continue
            indexed.setdefault((span, identifier_key(definition.name)), []).append(definition)
        self._by_span_name = {key: tuple(value) for key, value in indexed.items()}

    def match(self, declaration: Variable, library: str | None) -> ResolvedDefinition | None:
        span = declaration.declaration_span
        if span is None:
            return None
        candidates = self._by_span_name.get((span, identifier_key(declaration.name)))
        if not candidates:
            return None
        if library is not None:
            for candidate in candidates:
                if candidate.library is not None and identifier_key(candidate.library) == identifier_key(library):
                    return candidate
        return candidates[0]


def _expansion_binding_key(
    *,
    root_name: str,
    datatype: str,
    source_library: str | None,
) -> _ExpansionBindingKey:
    """Identity of the resolved record binding an expansion reads from."""
    return (
        identifier_key(root_name),
        identifier_key(datatype),
        identifier_key(source_library or ""),
    )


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
    moduletype_nodes_by_name: dict[str, tuple[ModuleTypeDef, ...]]
    declaration_revisions: DeclarationRevisionIndex = field(
        default_factory=DeclarationRevisionIndex, compare=False, repr=False
    )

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
        matches = self.moduletype_nodes_by_name.get(folded, ())
        review_work.record_moduletype_nodes_scanned(len(matches))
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
    def from_project(  # noqa: PLR0915 - one view build owns its indexed projections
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
        declaration_revisions = DeclarationRevisionIndex.from_project(project)

        with track_stage(PipelineStage.REFERENCES_OFF_BUILD):
            moduletype_nodes, field_definitions = _collect_declaration_nodes(project)
            field_definition_index = _FieldDefinitionIndex(field_definitions)
        with track_stage(PipelineStage.REFERENCES_ON_BUILD):
            definitions_snapshot = _collect_unit_definitions(index)
        review_work.record_definition_scans(len(definitions_snapshot))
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
        parser_key_to_canonical.update(_builtin_field_parser_keys())

        base_declarations: list[_BaseDeclaration] = []
        definitions_by_key: dict[_DefinitionKey, ReviewDefinition] = {}
        expansion_cache: dict[_ExpansionBindingKey, tuple[_ExpandedFieldTemplate, ...]] = {}
        for definition in definitions_snapshot:
            if not allowed_definition(definition):
                continue
            if definition.kind not in {SymbolKind.VARIABLE, SymbolKind.PARAMETER}:
                continue
            normalized = _normalized_module_path(definition.module_path)
            declaration_revision = declaration_revisions.owning_revision(
                source_file=definition.file,
                source_library=definition.library,
                span=definition.span,
            )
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
                declaration_revision=declaration_revision,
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
                field_definition_index=field_definition_index,
                expansion_cache=expansion_cache,
                declaration_revisions=declaration_revisions,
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
                root_name=None if include_dependency_modules else resolved_root_name,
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

        moduletype_nodes_tuple = tuple(all_moduletype_nodes)
        moduletype_nodes_by_name: dict[str, list[ModuleTypeDef]] = {}
        for node in moduletype_nodes_tuple:
            moduletype_nodes_by_name.setdefault(identifier_key(node.name), []).append(node)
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
            moduletype_nodes=moduletype_nodes_tuple,
            moduletype_nodes_by_name={name: tuple(nodes) for name, nodes in moduletype_nodes_by_name.items()},
            declaration_revisions=declaration_revisions,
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


_DECLARATION_WALK_PRUNE_TYPES = (Equation, ModuleCode, Sequence)


def _collect_unit_definitions(index: ProjectIndex) -> tuple[ResolvedDefinition, ...]:
    """Every unit declaration without forcing the project reference index."""
    definitions: list[ResolvedDefinition] = []
    for unit_name in index.programs_by_unit():
        definitions.extend(index.definitions_for(unit_name))
    definitions.sort(key=lambda definition: (definition.owner, definition.offset, definition.key))
    return tuple(definitions)


def _collect_declaration_nodes(
    project: SattLineProject,
) -> tuple[tuple[ModuleTypeDef, ...], tuple[ResolvedDefinition, ...]]:
    moduletypes: list[ModuleTypeDef] = []
    for program in project.programs().values():
        for event in walk(
            program.code,
            prune=lambda node: isinstance(node, _DECLARATION_WALK_PRUNE_TYPES),
        ):
            if isinstance(event.node, ModuleTypeDef):
                moduletypes.append(event.node)
    field_defs = tuple(
        definition for definition in _collect_unit_definitions(project.index) if definition.kind is SymbolKind.FIELD
    )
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
    field_definition_index: _FieldDefinitionIndex | None = None,
    expansion_cache: dict[_ExpansionBindingKey, tuple[_ExpandedFieldTemplate, ...]] | None = None,
    declaration_revisions: DeclarationRevisionIndex | None = None,
) -> None:
    datatype = definition.datatype
    if datatype is None:
        return
    binding_key = _expansion_binding_key(
        root_name=root_name,
        datatype=datatype,
        source_library=base.source_library,
    )
    templates = None if expansion_cache is None else expansion_cache.get(binding_key)
    if templates is None:
        templates = _build_expansion_templates(
            datatype,
            index=index,
            root_name=root_name,
            field_definitions=field_definitions,
            field_definition_index=field_definition_index,
        )
        if expansion_cache is not None:
            expansion_cache[binding_key] = templates
    for template in templates:
        source_file = base.source_file
        source_library = base.source_library
        declaration_span = base.declaration_span
        initializer = base.initializer
        modifiers = base.modifiers
        if template.has_declaration:
            declaration_span = template.declaration_span
            initializer = template.initializer
            modifiers = template.modifiers
            if template.has_matched_definition:
                source_file = template.source_file
                source_library = template.source_library
        canonical_segments = (*normalized, definition.name, *template.path)
        canonical_path = ".".join(canonical_segments)
        declaration_revision = (
            declaration_revisions.owning_revision(
                source_file=source_file,
                source_library=source_library,
                span=declaration_span,
            )
            if declaration_revisions is not None
            else None
        )
        field_definition = ReviewDefinition(
            canonical_path=canonical_path,
            kind="field",
            datatype=template.datatype,
            declaration_module_path=normalized,
            display_module_path=normalized,
            field_path=".".join(template.path),
            source_file=source_file,
            source_library=source_library,
            declaration_span=declaration_span,
            initializer=initializer,
            modifiers=modifiers,
            declaration_revision=declaration_revision,
        )
        base_declarations.append(_BaseDeclaration(normalized, field_definition))
        definitions_by_key.setdefault(_folded_key(canonical_path), field_definition)


def _build_expansion_templates(
    datatype: str,
    *,
    index: ProjectIndex,
    root_name: str,
    field_definitions: tuple[ResolvedDefinition, ...],
    field_definition_index: _FieldDefinitionIndex | None,
) -> tuple[_ExpandedFieldTemplate, ...]:
    record_graph = index.type_graph(root_name)
    try:
        expansion = expand_leaf_paths(record_graph, datatype, unit=root_name)
    except (AttributeError, KeyError, TypeError, ValueError):
        return ()
    templates: list[_ExpandedFieldTemplate] = []
    for leaf in expansion.leaves:
        if not leaf.path:
            continue
        declaration = leaf.declaration
        if declaration is None:
            templates.append(
                _ExpandedFieldTemplate(
                    path=tuple(leaf.path),
                    datatype=leaf.datatype_text,
                    has_declaration=False,
                    declaration_span=None,
                    initializer=None,
                    modifiers=(),
                    has_matched_definition=False,
                    source_file=None,
                    source_library=None,
                )
            )
            continue
        owner_library = leaf.owner.library if leaf.owner else None
        if field_definition_index is not None:
            matched = field_definition_index.match(declaration, owner_library)
        else:
            matched = _match_field_definition(field_definitions, declaration, owner_library)
        templates.append(
            _ExpandedFieldTemplate(
                path=tuple(leaf.path),
                datatype=leaf.datatype_text,
                has_declaration=True,
                declaration_span=matched.span if matched is not None else declaration.declaration_span,
                initializer=_initializer_text(declaration.init_value),
                modifiers=variable_modifiers(declaration),
                has_matched_definition=matched is not None,
                source_file=matched.file if matched is not None else None,
                source_library=matched.library if matched is not None else None,
            )
        )
    return tuple(templates)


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
        self._declaration_templates: dict[tuple[str, tuple[str, ...]], tuple[_TypedefDeclarationTemplate, ...]] = {}
        self._tree_nodes: tuple[ModuleNode, ...] = index.module_tree(root_name).nodes
        self._children_by_path: dict[tuple[str, ...], list[ModuleNode]] = {}
        self._definitions_by_type_key: dict[str, ResolvedDefinition | None] = {}
        for node in self._tree_nodes:
            if node.kind is ModuleNodeKind.MODULE_TYPE and node.definition_key is not None:
                self._nodes_by_type_key[node.definition_key] = node
            elif node.kind is ModuleNodeKind.INSTANCE:
                self._instance_nodes.append(node)
            self._children_by_path.setdefault(node.path[:-1], []).append(node)
        self._declaration_index = self._build_declaration_index()
        review_work.record_tree_nodes_indexed(len(self._tree_nodes))

    def _build_declaration_index(self) -> dict[tuple[str, ...], tuple[_TypedefDeclarationTemplate, ...]]:
        grouped: dict[tuple[str, ...], list[_TypedefDeclarationTemplate]] = {}
        for base in self._base_declarations:
            review_work.record_declaration_index_candidates(1)
            path = base.normalized_module_path
            if not path:
                continue
            for depth in range(1, len(path) + 1):
                grouped.setdefault(path[:depth], []).append(
                    _TypedefDeclarationTemplate(
                        relative_path=path[depth:],
                        normalized_path=path,
                        definition=base.definition,
                    )
                )
        return {prefix: tuple(entries) for prefix, entries in grouped.items()}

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
        folded = _folded_key(canonical_path)
        if folded in self._definitions_by_key:
            return
        projected = replace(
            definition,
            canonical_path=canonical_path,
            declaration_module_path=new_module_path,
            display_module_path=new_module_path,
        )
        self._definitions_by_key[folded] = projected

    def _declarations_for_type(
        self,
        type_key: str,
        decl_path: tuple[str, ...],
    ) -> tuple[_TypedefDeclarationTemplate, ...]:
        cache_key = (type_key, decl_path)
        cached = self._declaration_templates.get(cache_key)
        if cached is not None:
            return cached
        review_work.record_declaration_index_lookup()
        if not decl_path:
            resolved = tuple(
                _TypedefDeclarationTemplate(
                    relative_path=base.normalized_module_path,
                    normalized_path=base.normalized_module_path,
                    definition=base.definition,
                )
                for base in self._base_declarations
            )
        else:
            resolved = self._declaration_index.get(decl_path, ())
        self._declaration_templates[cache_key] = resolved
        return resolved

    def _project_type(
        self,
        type_key: str,
        instance_path: tuple[str, ...],
        seen: frozenset[tuple[str, tuple[str, ...]]],
    ) -> None:
        marker = (type_key, instance_path)
        if marker in seen:
            return
        if type_key in self._definitions_by_type_key:
            definition = self._definitions_by_type_key[type_key]
        else:
            definition = self._index.definition(type_key)
            if definition is not None:
                self._definitions_by_type_key[type_key] = definition
        if definition is None:
            return
        decl_path = _normalized_module_path(definition.module_path)
        template = self._declarations_for_type(type_key, decl_path)
        if not template:
            return
        for entry in template:
            review_work.record_declaration_entries_projected(1)
            self._project_definition(
                entry.definition,
                (*instance_path, *entry.relative_path),
                entry.normalized_path,
            )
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
        stack = list(reversed(self._children_by_path.get(node.path, ())))
        while stack:
            candidate = stack.pop()
            review_work.record_descendant_nodes_visited(1)
            yield candidate
            stack.extend(reversed(self._children_by_path.get(candidate.path, ())))


def _collect_calls(
    index: ProjectIndex,
    *,
    root_origin_file: str | None,
    root_origin_library: str | None,
    include_dependency_modules: bool,
    root_name: str | None = None,
) -> tuple[ResolvedCall, ...]:
    base_calls = index.calls
    if root_name is None:
        instance_calls = index.semantic_facts.instance_calls
    else:
        has_typedef_calls = any(
            not call.instance_path and any(segment.startswith("TypeDef:") for segment in call.module_path)
            for call in base_calls
        )
        if has_typedef_calls:
            expansion = index.storage_expansion(root_name)
            instance_calls = index.instance_calls_for_expansion(expansion)
        else:
            instance_calls = ()
    candidates: list[ResolvedCall] = [*base_calls, *instance_calls]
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
