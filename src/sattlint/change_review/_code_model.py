# pyright: reportPrivateUsage=false
"""Semantic code model built from parser resolved facts.

The Change Review is driven by semantic structure, not raw text. This module
walks one version's ``BasePicture`` module tree once and records, per module,
the code statements (with span-normalized fingerprints, original source
locations, referenced definition keys, and produced/assigned definition keys),
the instance parameter connections, and the sequence structure (for
state/transition context). Dependencies are derived from each module's own
matches against parser resolved definitions and references, never from shared
source lines.

``ModuleTypeInstance`` code is attributed through its resolved module type, so
the model's definition keys line up with the resolved parser definitions.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from sattlint.parser_api import (
    Assignment,
    BasePicture,
    CodeComment,
    CodeItem,
    Equation,
    ExpressionKind,
    FrameModule,
    ModuleCode,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    SFCAlternative,
    SFCBodyItem,
    SFCFork,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    SingleModule,
    SLExpression,
    SourceSpan,
    StatementKind,
    Variable,
    VarRef,
    expression_kind,
    parse_identifier_segments,
    statement_kind,
    walk,
)
from sattlint.parser_api import (
    Sequence as ParserSequence,
)

from ..core.ast_tools import iter_variable_refs
from ..core.origin import is_root_origin
from ..models.program_identity import program_identity
from ..utils.casefolding import identifier_key
from ._ast_normalize import AstFragment, StatementShape, normalize_ast_value, statement_shape
from ._project_view import ProjectVersionView
from .source import SourceKey, source_key

_StatementKey = tuple[str | int, ...]
_DefinitionKey = tuple[str, ...]

#: One item the sequence/equation walk yields for review: a code statement, an
#: SFC guard expression, or a parser ``SFCFork`` representation of a jump.
type _ReviewedCodeNode = CodeItem | SLExpression | SFCFork | None

#: One reviewed item together with its statement key, node kind, and span.
type _ReviewedCodeEntry = tuple[_StatementKey, _ReviewedCodeNode, str, SourceSpan | None]


@dataclass(frozen=True)
class StatementModel:
    """A single code statement (or transition condition) inside a module."""

    key: _StatementKey
    node_type: str
    fingerprint: AstFragment
    span: SourceSpan | None
    source_file: str | None
    referenced_keys: tuple[_DefinitionKey, ...] = ()
    produced_keys: tuple[_DefinitionKey, ...] = ()
    source_library: str | None = None
    statement_kind: StatementKind | None = None
    expression_kind: ExpressionKind | None = None
    shape: StatementShape = ()


@dataclass(frozen=True)
class ConnectionModel:
    """One parameter mapping on a module instance or inline module definition.

    A connection wires the instance's module parameter to the expression or
    literal the surrounding module supplies. It is part of the module's
    behaviour even though it is not a code statement, so it is modeled
    separately from ``StatementModel``.
    """

    target: str
    source_type: str
    source_name: str | None
    source_literal: object | None
    is_global: bool
    is_duration: bool
    span: SourceSpan | None
    source_file: str | None
    source_library: str | None


@dataclass(frozen=True)
class BlockModel:
    """A complete equation block or sequence within a module.

    Equation blocks and sequences are the natural behavioural context boundary
    for a change: the surrounding statements determine what the changed code
    means. This model keeps the complete block's statements plus the aggregate
    set of definition keys it reads and writes.
    """

    module_path: tuple[str, ...]
    kind: str  # "equation" | "sequence"
    name: str
    statements: tuple[StatementModel, ...]
    reads_keys: frozenset[_DefinitionKey]
    writes_keys: frozenset[_DefinitionKey]
    line_start: int | None
    last_span: SourceSpan | None
    source_file: str | None
    source_library: str | None = None
    declaration_span: SourceSpan | None = None

    @property
    def identity(self) -> tuple[tuple[str, ...], str, str]:
        return (self.module_path, self.kind, self.name)


@dataclass(frozen=True)
class GraphObjectModel:
    name: str
    fingerprint: AstFragment
    span: SourceSpan | None


@dataclass(frozen=True)
class RecordFieldOwner:
    record: str
    field: str
    library: str | None

    @property
    def key(self) -> tuple[str, str, str]:
        return (identifier_key(self.library or ""), identifier_key(self.record), identifier_key(self.field))


@dataclass(frozen=True)
class RecordFieldModel:
    owner: RecordFieldOwner
    source_file: str | None
    span: SourceSpan | None
    declaration: str
    fingerprint: AstFragment


def _record_field_model(owner: RecordFieldOwner, variable: Variable, source_file: str | None) -> RecordFieldModel:
    modifiers = "".join(f" {attribute.upper()}" for attribute in variable.attribute_order)
    description = f" {variable.description!r}" if variable.description is not None else ""
    initializer = variable.init_value
    value = ""
    if initializer is not None:
        value = f" := {str(initializer).upper() if isinstance(initializer, bool) else repr(initializer)}"
    return RecordFieldModel(
        owner,
        source_file,
        variable.declaration_span,
        f"{variable.name}{description}: {variable.datatype_text}{modifiers}{value};",
        normalize_ast_value(
            (
                identifier_key(variable.datatype_text),
                initializer,
                variable.init_is_duration,
                variable.attribute_order,
                variable.description,
            )
        ),
    )


@dataclass(frozen=True)
class ModuleModel:
    """Semantic view of one module/function-block in the project."""

    module_path: tuple[str, ...]
    kind: str
    name: str
    origin_file: str | None
    origin_library: str | None
    statements: tuple[StatementModel, ...]
    blocks: tuple[BlockModel, ...]
    dependency_keys: frozenset[_DefinitionKey]
    declaration_span: SourceSpan | None
    sequence_structure: dict[str, tuple[tuple[str, str | None], ...]] = field(compare=False)
    code_source_id: int = field(compare=False, repr=False)
    #: Every SFC step reachable in this module, as ``(sequence, step)`` pairs.
    #: Unlike ``statements`` this includes steps with empty blocks, and it
    #: descends into alternative/parallel branches and nested subsequences.
    sequence_steps: tuple[tuple[str, str], ...] = ()
    #: Parameter mappings supplied by the instance that owns this module.
    connections: tuple[ConnectionModel, ...] = ()
    type_definition: str | None = None
    graph_objects: tuple[GraphObjectModel, ...] = field(default=(), metadata={"layout": True})


def _record_field_index() -> dict[tuple[SourceKey, int], RecordFieldOwner]:
    return {}


def _producer_statement_index() -> dict[_DefinitionKey, StatementModel]:
    return {}


@dataclass(frozen=True)
class CodeModel:
    """Indexes over every module in a single loaded project version."""

    modules: tuple[ModuleModel, ...]
    modules_by_path: dict[tuple[str, ...], ModuleModel] = field(compare=False)
    producers_by_key: dict[_DefinitionKey, tuple[tuple[str, ...], ...]] = field(compare=False)
    blocks_by_key: dict[tuple[tuple[str, ...], str, str], BlockModel] = field(compare=False)
    blocks_touching_key: dict[_DefinitionKey, tuple[tuple[tuple[str, ...], str, str], ...]] = field(compare=False)
    type_definitions: tuple[str, ...] = ()
    record_fields: dict[tuple[SourceKey, int], RecordFieldOwner] = field(default_factory=_record_field_index)
    declared_record_fields: tuple[RecordFieldModel, ...] = ()
    producer_statements_by_key: dict[_DefinitionKey, StatementModel] = field(
        default_factory=_producer_statement_index, compare=False, repr=False
    )


def _iter_sfc_items(path: _StatementKey, items: list[SFCBodyItem] | None) -> Iterator[_ReviewedCodeEntry]:
    # Comments are presentation only. Filtering them before enumerate keeps the
    # statement keys stable when someone adds or edits a comment.
    code_items = [item for item in (items or []) if not isinstance(item, CodeComment)]
    for index, item in enumerate(code_items):
        if isinstance(item, SFCStep):
            # The three block lists are named explicitly: ``getattr`` would
            # erase the item type that the review model records.
            for block, block_items in (
                ("enter", item.code.enter),
                ("active", item.code.active),
                ("exit", item.code.exit),
            ):
                block_code = [statement for statement in block_items if not isinstance(statement, CodeComment)]
                for block_index, statement in enumerate(block_code):
                    yield (
                        (*path, "step", item.name or "", block, block_index),
                        statement,
                        "statement",
                        None,
                    )
            if item.fork is not None:
                yield (
                    (*path, "fork", "step", item.name or ""),
                    SFCFork(
                        targets=tuple(identifier_key(target) for target in item.fork.targets),
                        has_break=item.fork.has_break,
                    ),
                    "fork",
                    item.span,
                )
        elif isinstance(item, SFCTransition):
            transition_span = item.span if isinstance(item.span, SourceSpan) else None
            if transition_span is None:
                condition_span = getattr(item.condition, "span", None)
                transition_span = condition_span if isinstance(condition_span, SourceSpan) else None
            yield (
                (*path, "transition", index),
                item.condition,
                "transition",
                transition_span,
            )
            if item.fork is not None:
                yield (
                    (*path, "fork", "transition", index),
                    SFCFork(
                        targets=tuple(identifier_key(target) for target in item.fork.targets),
                        has_break=item.fork.has_break,
                    ),
                    "fork",
                    item.span,
                )
        elif isinstance(item, SFCAlternative | SFCParallel):
            for branch_index, branch in enumerate(item.branches or []):
                for child in _iter_sfc_items((*path, "branch", branch_index), branch):
                    yield child
        elif isinstance(item, SFCSubsequence):
            for child in _iter_sfc_items((*path, "subsequence", item.name or "", index), item.body):
                yield child
        else:
            for child in _iter_sfc_items((*path, "transition-sub", item.name or "", index), item.body):
                yield child
        # Fork suffixes carry no reviewable code; comments were skipped above.


def _module_code_items(module_code: ModuleCode) -> tuple[ParserSequence | Equation, ...]:
    if module_code.items is not None:
        return tuple(module_code.items)
    return (*(module_code.sequences or ()), *(module_code.equationblocks or ()))


def _iter_code_statements(module_code: ModuleCode | None) -> Iterator[_ReviewedCodeEntry]:
    if module_code is None:
        return
    for item in _module_code_items(module_code):
        if isinstance(item, Equation):
            prefix = ("equation", item.name or "")
            statements = [statement for statement in item.code or [] if not isinstance(statement, CodeComment)]
            for index, statement in enumerate(statements):
                yield ((*prefix, index), statement, "statement", None)
        else:
            prefix = ("sequence", item.name or "")
            yield from _iter_sfc_items(prefix, item.code or [])


def _collect_sequence_structure(
    module_code: ModuleCode | None,
) -> dict[str, tuple[tuple[str, str | None], ...]]:
    """Record the ordered node kinds per sequence, aligned to statement keys.

    Every entry corresponds to one non-comment item in ``seq.code`` (the same
    filtered order ``_iter_sfc_items`` enumerates) so a transition's statement
    key can be mapped to its surrounding steps for previous/next-state context.
    """
    structures: dict[str, list[tuple[str, str | None]]] = {}
    if module_code is None:
        return {}
    for seq in module_code.sequences or []:
        nodes: list[tuple[str, str | None]] = []
        for item in seq.code or []:
            if isinstance(item, CodeComment):
                continue
            if isinstance(item, SFCStep):
                nodes.append(("step", item.name))
            elif isinstance(item, SFCTransition):
                nodes.append(("transition", item.name))
            elif isinstance(item, SFCAlternative):
                nodes.append(("alternative", None))
            elif isinstance(item, SFCParallel):
                nodes.append(("parallel", None))
            elif isinstance(item, SFCSubsequence):
                nodes.append(("subsequence", item.name))
            else:
                nodes.append(("transition-sub", item.name))
        structures[seq.name or ""] = nodes
    return {name: tuple(nodes) for name, nodes in structures.items()}


def _module_name(node: BasePicture | SingleModule | FrameModule | ModuleTypeDef) -> str:
    if isinstance(node, BasePicture):
        return program_identity(node)
    if isinstance(node, ModuleTypeDef):
        return node.name
    return node.header.name


def _module_declaration_span(node: BasePicture | SingleModule | FrameModule | ModuleTypeDef) -> SourceSpan | None:
    if isinstance(node, ModuleTypeDef):
        return node.declaration_span
    span = getattr(node.header, "declaration_span", None)
    return span if isinstance(span, SourceSpan) else None


def _iter_assignment_targets(node: object) -> Iterator[VarRef]:
    """Yield ``VarRef`` targets assigned anywhere inside *node*."""
    for event in walk(node):
        if isinstance(event.node, Assignment):
            yield event.node.target


def _node_declared_variables(
    node: BasePicture | SingleModule | FrameModule | ModuleTypeDef,
) -> list[Variable]:
    return list(node.moduleparameters or []) + list(node.localvariables or [])


def _node_scope_keys(
    node: BasePicture | SingleModule | FrameModule | ModuleTypeDef,
    module_path: tuple[str, ...],
) -> dict[str, _DefinitionKey]:
    """Map a declared variable name to its canonical definition key.

    Direct reads/writes of a statement are resolved against the module that
    *declares* the code's variables. For a typedef's code this is the typedef
    itself (``ValveType``), not the instance path, so a parameter mapping such
    as ``Open => StartCmd`` is treated as a broader connection rather than a
    direct read of the changed expression.
    """
    if isinstance(node, ModuleTypeDef):
        scope_base = (identifier_key(node.name),)
    else:
        scope_base = tuple(identifier_key(segment) for segment in module_path)
    scope_keys: dict[str, _DefinitionKey] = {}
    for variable in _node_declared_variables(node):
        name = getattr(variable, "name", None)
        if isinstance(name, str) and name:
            scope_keys[identifier_key(name)] = (*scope_base, identifier_key(name))
    return scope_keys


def _var_ref_segments(ref: VarRef) -> tuple[str, ...]:
    return tuple(segment.spelling for segment in parse_identifier_segments(ref.name) if segment.spelling)


def _resolve_var_ref(
    ref: VarRef,
    *,
    scope_keys: dict[str, _DefinitionKey],
    view: ProjectVersionView | None = None,
    source_file: str | None = None,
    source_library: str | None = None,
) -> frozenset[_DefinitionKey]:
    """Resolve one variable reference to definition keys.

    Scope resolution is tried first (the variable declared by the code's owning
    module); the parser's resolved references are the fallback for references
    to variables outside the owning scope.
    """
    span = getattr(ref, "span", None)
    if not isinstance(span, SourceSpan):
        return frozenset()
    name = getattr(ref, "name", None)
    if isinstance(name, str):
        segments = [identifier_key(segment) for segment in _var_ref_segments(ref)]
        if segments and segments[0] in scope_keys:
            base = scope_keys[segments[0]]
            return frozenset({(*base, *segments[1:])})
    if view is None:
        return frozenset()
    keys: set[_DefinitionKey] = set()
    for occurrence in view.references_at(source_file, source_library, span):
        canonical = view.canonical_key_for_parser_key(occurrence.target_key)
        if canonical is not None:
            keys.add(canonical)
    return frozenset(keys)


def _iter_sfc_steps(items: list[SFCBodyItem] | None) -> Iterator[str]:
    for item in items or ():
        if isinstance(item, SFCStep):
            yield item.name or ""
        elif isinstance(item, (SFCAlternative, SFCParallel)):
            for branch in item.branches or []:
                yield from _iter_sfc_steps(branch)
        elif isinstance(item, (SFCSubsequence, SFCTransitionSub)):
            yield from _iter_sfc_steps(item.body)


def _collect_sequence_steps(module_code: ModuleCode | None) -> tuple[tuple[str, str], ...]:
    """Record every step name per sequence, including empty and nested steps."""
    steps: list[tuple[str, str]] = []
    if module_code is None:
        return ()
    for seq in module_code.sequences or []:
        steps.extend((seq.name or "", step_name) for step_name in _iter_sfc_steps(seq.code))
    return tuple(steps)


def _connection_source_type(mapping: ParameterMapping) -> str:
    return mapping.source_type.value


def _collect_connections(
    module: SingleModule | ModuleTypeInstance,
    *,
    source_file: str | None,
    source_library: str | None,
) -> tuple[ConnectionModel, ...]:
    """Record the parameter mappings supplied by one module instance."""
    connections: list[ConnectionModel] = []
    for mapping in module.parametermappings or []:
        target = mapping.target.name
        if not target:
            continue
        connections.append(
            ConnectionModel(
                target=target,
                source_type=_connection_source_type(mapping),
                source_name=mapping.source.name if mapping.source is not None else None,
                source_literal=mapping.source_literal,
                is_global=mapping.is_source_global,
                is_duration=mapping.is_duration,
                span=mapping.span if isinstance(mapping.span, SourceSpan) else None,
                source_file=source_file,
                source_library=source_library,
            )
        )
    return tuple(connections)


def _node_statement_kind(node: _ReviewedCodeNode) -> StatementKind | None:
    try:
        return statement_kind(node)
    except TypeError:
        return None


def _node_expression_kind(node: _ReviewedCodeNode) -> ExpressionKind | None:
    try:
        return expression_kind(node)
    except TypeError:
        return None


def _collect_statements(
    code_node: ModuleCode | None,
    *,
    source_file: str | None,
    source_library: str | None,
    scope_keys: dict[str, _DefinitionKey],
    view: ProjectVersionView | None = None,
) -> tuple[tuple[StatementModel, ...], frozenset[tuple[str, int, int]], frozenset[str]]:
    statements: list[StatementModel] = []
    ref_sites: set[tuple[str, int, int]] = set()
    files: set[str] = set()
    file_key = identifier_key(Path(source_file).name) if source_file is not None else None

    for key, node, node_type, span_override in _iter_code_statements(code_node):
        span = span_override if isinstance(span_override, SourceSpan) else getattr(node, "span", None)
        normalized = normalize_ast_value(node)
        referenced_keys: set[_DefinitionKey] = set()
        produced_keys: set[_DefinitionKey] = set()
        if file_key is not None:
            for ref in iter_variable_refs(node):
                ref_span = getattr(ref, "span", None)
                if isinstance(ref_span, SourceSpan):
                    ref_sites.add((file_key, ref_span.line, ref_span.column))
                    referenced_keys.update(
                        _resolve_var_ref(
                            ref,
                            scope_keys=scope_keys,
                            view=view,
                            source_file=source_file,
                            source_library=source_library,
                        )
                    )
            for target in _iter_assignment_targets(node):
                produced_keys.update(
                    _resolve_var_ref(
                        target,
                        scope_keys=scope_keys,
                        view=view,
                        source_file=source_file,
                        source_library=source_library,
                    )
                )
        statements.append(
            StatementModel(
                key=key,
                node_type=node_type,
                fingerprint=normalized,
                span=span if isinstance(span, SourceSpan) else None,
                source_file=source_file,
                referenced_keys=tuple(sorted(referenced_keys)),
                produced_keys=tuple(sorted(produced_keys)),
                source_library=source_library,
                statement_kind=_node_statement_kind(node),
                expression_kind=_node_expression_kind(node),
                shape=statement_shape(node),
            )
        )
        if source_file is not None:
            files.add(source_file)

    return tuple(statements), frozenset(ref_sites), frozenset(files)


def _collect_block_spans(module_code: ModuleCode | None) -> dict[tuple[str, str], SourceSpan]:
    """Map each equation or sequence name to its parser declaration span."""
    spans: dict[tuple[str, str], SourceSpan] = {}
    if module_code is None:
        return spans
    for item in _module_code_items(module_code):
        key = ("equation", item.name or "") if isinstance(item, Equation) else ("sequence", item.name or "")
        span = item.declaration_span
        if isinstance(span, SourceSpan):
            spans.setdefault(key, span)
    return spans


def _group_blocks(
    module_path: tuple[str, ...],
    statements: tuple[StatementModel, ...],
    source_file: str | None,
    source_library: str | None,
    *,
    block_spans: dict[tuple[str, str], SourceSpan] | None = None,
) -> tuple[BlockModel, ...]:
    """Group statements into their containing equation blocks and sequences."""
    groups: dict[tuple[str, str], list[StatementModel]] = {}
    for statement in statements:
        if not statement.key or statement.key[0] not in {"equation", "sequence"}:
            continue
        groups.setdefault((str(statement.key[0]), str(statement.key[1])), []).append(statement)

    blocks: list[BlockModel] = []
    for (kind, name), grouped in groups.items():
        reads: set[_DefinitionKey] = set()
        writes: set[_DefinitionKey] = set()
        for statement in grouped:
            writes.update(statement.produced_keys)
            reads.update(key for key in statement.referenced_keys if key not in statement.produced_keys)
        spans = [statement.span for statement in grouped if statement.span is not None]
        first_span = min(spans, key=lambda span: (span.line, span.start)) if spans else None
        last_span = max(spans, key=lambda span: (span.line, span.start)) if spans else None
        blocks.append(
            BlockModel(
                module_path=module_path,
                kind=kind,
                name=name,
                statements=tuple(grouped),
                reads_keys=frozenset(reads),
                writes_keys=frozenset(writes),
                line_start=first_span.line if first_span is not None else None,
                last_span=last_span,
                source_file=source_file,
                source_library=source_library,
                declaration_span=None if block_spans is None else block_spans.get((kind, name)),
            )
        )
    blocks.sort(key=lambda block: (block.kind, identifier_key(block.name)))
    return tuple(blocks)


class _ModuleTreeWalker:
    def __init__(self, view: ProjectVersionView, *, include_dependency_modules: bool = True):
        self._view = view
        self._include_dependency_modules = include_dependency_modules
        self._root_origin_file = view.root_origin_file
        self._root_origin_library = view.root_origin_library
        self._modules: list[ModuleModel] = []
        self._produced_keys_by_module: dict[tuple[str, ...], set[_DefinitionKey]] = {}
        # Every instance of the same typedef shares its statement models and
        # fingerprints. Rebuilding them per instance multiplies a large project's
        # memory by its instance count without changing one byte of the diff.
        self._typedef_statements: dict[int, tuple[StatementModel, ...]] = {}
        self._typedef_graph_objects: dict[int, tuple[GraphObjectModel, ...]] = {}
        self._typedef_sequence_structure: dict[
            int, tuple[ModuleTypeDef, dict[str, tuple[tuple[str, str | None], ...]]]
        ] = {}
        self._typedef_sequence_steps: dict[int, tuple[ModuleTypeDef, tuple[tuple[str, str], ...]]] = {}
        self._typedef_block_spans: dict[int, tuple[ModuleTypeDef, dict[tuple[str, str], SourceSpan]]] = {}

    def _is_root_origin(self, origin_file: str | None, origin_lib: str | None) -> bool:
        if self._include_dependency_modules:
            return True
        return is_root_origin(
            origin_file,
            origin_lib,
            root_origin_file=self._root_origin_file,
            root_origin_library=self._root_origin_library,
        )

    def _add_module(
        self,
        node: BasePicture | SingleModule | FrameModule | ModuleTypeDef,
        *,
        module_path: tuple[str, ...],
        kind: str,
        origin_file: str | None,
        origin_library: str | None,
        connections: tuple[ConnectionModel, ...] = (),
    ) -> None:
        if isinstance(node, ModuleTypeDef):
            statements = self._typedef_statements.get(id(node))
            if statements is None:
                statements = _collect_statements(
                    node.modulecode,
                    source_file=origin_file,
                    source_library=origin_library,
                    scope_keys=_node_scope_keys(node, module_path),
                    view=self._view,
                )[0]
                self._typedef_statements[id(node)] = statements
        else:
            statements = _collect_statements(
                getattr(node, "modulecode", None),
                source_file=origin_file,
                source_library=origin_library,
                scope_keys=_node_scope_keys(node, module_path),
                view=self._view,
            )[0]
        produced: set[_DefinitionKey] = set()
        for statement in statements:
            produced.update(statement.produced_keys)
        blocks = _group_blocks(
            module_path,
            statements,
            origin_file,
            origin_library,
            block_spans=self._block_spans_for(node),
        )
        self._produced_keys_by_module[module_path] = produced
        graph_objects = self._typedef_graph_objects.get(id(node))
        if graph_objects is None:
            graph_objects = tuple(
                GraphObjectModel(obj.type, normalize_ast_value(dict(obj.properties)), obj.span)
                for obj in (node.moduledef.graph_objects if node.moduledef is not None else ())
            )
            if isinstance(node, ModuleTypeDef):
                self._typedef_graph_objects[id(node)] = graph_objects
        self._modules.append(
            ModuleModel(
                module_path=module_path,
                kind=kind,
                name=_module_name(node),
                origin_file=origin_file,
                origin_library=origin_library,
                statements=statements,
                blocks=blocks,
                dependency_keys=frozenset(),
                declaration_span=_module_declaration_span(node),
                sequence_structure=self._sequence_structure_for(node),
                code_source_id=id(node),
                sequence_steps=self._sequence_steps_for(node),
                connections=connections,
                type_definition=node.name if isinstance(node, ModuleTypeDef) else None,
                graph_objects=graph_objects,
            )
        )

    def _block_spans_for(
        self,
        node: BasePicture | SingleModule | FrameModule | ModuleTypeDef,
    ) -> dict[tuple[str, str], SourceSpan]:
        if not isinstance(node, ModuleTypeDef):
            return _collect_block_spans(getattr(node, "modulecode", None))
        cached = self._typedef_block_spans.get(id(node))
        if cached is not None and cached[0] is node:
            return cached[1]
        spans = _collect_block_spans(node.modulecode)
        self._typedef_block_spans[id(node)] = (node, spans)
        return spans

    def _sequence_structure_for(
        self,
        node: BasePicture | SingleModule | FrameModule | ModuleTypeDef,
    ) -> dict[str, tuple[tuple[str, str | None], ...]]:
        if not isinstance(node, ModuleTypeDef):
            return _collect_sequence_structure(getattr(node, "modulecode", None))
        cached = self._typedef_sequence_structure.get(id(node))
        if cached is not None and cached[0] is node:
            return cached[1]
        structure = _collect_sequence_structure(node.modulecode)
        self._typedef_sequence_structure[id(node)] = (node, structure)
        return structure

    def _sequence_steps_for(
        self,
        node: BasePicture | SingleModule | FrameModule | ModuleTypeDef,
    ) -> tuple[tuple[str, str], ...]:
        if not isinstance(node, ModuleTypeDef):
            return _collect_sequence_steps(getattr(node, "modulecode", None))
        cached = self._typedef_sequence_steps.get(id(node))
        if cached is not None and cached[0] is node:
            return cached[1]
        steps = _collect_sequence_steps(node.modulecode)
        self._typedef_sequence_steps[id(node)] = (node, steps)
        return steps

    def _add_instance_module(
        self,
        instance: ModuleTypeInstance,
        *,
        module_path: tuple[str, ...],
        origin_file: str | None,
        origin_library: str | None,
        connections: tuple[ConnectionModel, ...],
    ) -> None:
        """Record an instance whose typedef code is outside the reviewed origin.

        The connection list still belongs to the reviewed project even when the
        type's implementation lives in a dependency library, so the instance is
        kept as a connection-only module instead of being dropped.
        """
        self._modules.append(
            ModuleModel(
                module_path=module_path,
                kind="MT",
                name=instance.header.name,
                origin_file=origin_file,
                origin_library=origin_library,
                statements=(),
                blocks=(),
                dependency_keys=frozenset(),
                declaration_span=None,
                sequence_structure={},
                code_source_id=id(instance),
                sequence_steps=(),
                connections=connections,
            )
        )

    def _walk_submodules(
        self,
        modules: list[SingleModule | FrameModule | ModuleTypeInstance],
        *,
        module_path: tuple[str, ...],
        origin_file: str | None,
        origin_library: str | None,
    ) -> None:
        for module in modules:
            if isinstance(module, SingleModule):
                child_path = (*module_path, module.header.name)
                self._add_module(
                    module,
                    module_path=child_path,
                    kind="SM",
                    origin_file=origin_file,
                    origin_library=origin_library,
                    connections=_collect_connections(
                        module,
                        source_file=origin_file,
                        source_library=origin_library,
                    ),
                )
                self._walk_submodules(
                    module.submodules or [],
                    module_path=child_path,
                    origin_file=origin_file,
                    origin_library=origin_library,
                )
            elif isinstance(module, FrameModule):
                child_path = (*module_path, module.header.name)
                self._add_module(
                    module,
                    module_path=child_path,
                    kind="FM",
                    origin_file=origin_file,
                    origin_library=origin_library,
                )
                self._walk_submodules(
                    module.submodules or [],
                    module_path=child_path,
                    origin_file=origin_file,
                    origin_library=origin_library,
                )
            else:
                child_path = (*module_path, module.header.name)
                typedef = self._resolve_typedef(module)
                if typedef is None or not self._is_root_origin(typedef.origin_file, typedef.origin_lib):
                    self._add_instance_module(
                        module,
                        module_path=child_path,
                        origin_file=origin_file,
                        origin_library=origin_library,
                        connections=_collect_connections(
                            module,
                            source_file=origin_file,
                            source_library=origin_library,
                        ),
                    )
                    continue
                self._add_module(
                    typedef,
                    module_path=child_path,
                    kind="MT",
                    origin_file=typedef.origin_file,
                    origin_library=typedef.origin_lib,
                    connections=_collect_connections(
                        module,
                        source_file=origin_file,
                        source_library=origin_library,
                    ),
                )
                self._walk_submodules(
                    typedef.submodules or [],
                    module_path=child_path,
                    origin_file=typedef.origin_file,
                    origin_library=typedef.origin_lib,
                )

    def _resolve_typedef(self, instance: ModuleTypeInstance) -> ModuleTypeDef | None:
        resolved = self._view.resolve_moduletype(instance.moduletype_name)
        if resolved is not None:
            return resolved
        return None

    def build(self) -> CodeModel:
        root = self._view.root_picture
        # The review diffs two versions of one configured unit, so the root
        # module path is the loader unit name. A source header may carry a
        # different spelling, and following it would make identical code look
        # like one module removed and another added.
        root_path = (self._view.root_name,)
        root_file = root.origin_file or self._view.entry_file.name
        root_library = root.origin_lib or self._view.root_origin_library
        self._add_module(
            root,
            module_path=root_path,
            kind="BP",
            origin_file=root_file,
            origin_library=root_library,
        )
        self._walk_submodules(
            root.submodules or [],
            module_path=root_path,
            origin_file=root_file,
            origin_library=root_library,
        )

        producers_by_key: dict[_DefinitionKey, set[tuple[str, ...]]] = {}
        for module_path, produced_keys in self._produced_keys_by_module.items():
            for key in produced_keys:
                producers_by_key.setdefault(key, set()).add(module_path)

        # Dependencies belong to the module whose own statements reference the
        # definition. Attributing a reference by source line would give every
        # instance that shares the same type code every instance-specific key.
        dependency_keys_by_module: dict[tuple[str, ...], set[_DefinitionKey]] = {}
        for module in self._modules:
            dependency_keys_by_module[module.module_path] = {
                key for statement in module.statements for key in statement.referenced_keys
            }

        modules: list[ModuleModel] = []
        for module in self._modules:
            modules.append(
                ModuleModel(
                    module_path=module.module_path,
                    kind=module.kind,
                    name=module.name,
                    origin_file=module.origin_file,
                    origin_library=module.origin_library,
                    statements=module.statements,
                    blocks=module.blocks,
                    dependency_keys=frozenset(dependency_keys_by_module.get(module.module_path, ())),
                    declaration_span=module.declaration_span,
                    sequence_structure=module.sequence_structure,
                    code_source_id=module.code_source_id,
                    sequence_steps=module.sequence_steps,
                    connections=module.connections,
                    type_definition=module.type_definition,
                    graph_objects=module.graph_objects,
                )
            )

        blocks_by_key: dict[tuple[tuple[str, ...], str, str], BlockModel] = {}
        blocks_touching_key: dict[_DefinitionKey, set[tuple[tuple[str, ...], str, str]]] = {}
        producer_statements_by_key: dict[_DefinitionKey, StatementModel] = {}
        for module in modules:
            for block in module.blocks:
                blocks_by_key[block.identity] = block
                for statement in block.statements:
                    if statement.span is None or statement.source_file is None:
                        continue
                    for key in statement.produced_keys:
                        producer_statements_by_key.setdefault(key, statement)
                for key in (*block.reads_keys, *block.writes_keys):
                    blocks_touching_key.setdefault(key, set()).add(block.identity)

        record_fields: dict[tuple[SourceKey, int], RecordFieldOwner] = {}
        declared_record_fields: list[RecordFieldModel] = []
        for datatype_name, variable, origin_file, origin_lib in self._view.record_field_declarations:
            owner = RecordFieldOwner(datatype_name, variable.name, origin_lib)
            if origin_file is not None and variable.declaration_span is not None:
                record_fields[(source_key(origin_file, origin_lib), variable.declaration_span.start)] = owner
            if self._is_root_origin(origin_file, origin_lib):
                declared_record_fields.append(_record_field_model(owner, variable, origin_file))

        return CodeModel(
            modules=tuple(modules),
            modules_by_path={module.module_path: module for module in modules},
            producers_by_key={key: tuple(owners) for key, owners in producers_by_key.items()},
            blocks_by_key=blocks_by_key,
            blocks_touching_key={key: tuple(identities) for key, identities in blocks_touching_key.items()},
            type_definitions=tuple(
                definition.name
                for definition in self._view.moduletype_nodes
                if self._is_root_origin(definition.origin_file, definition.origin_lib)
            ),
            record_fields=record_fields,
            declared_record_fields=tuple(declared_record_fields),
            producer_statements_by_key=producer_statements_by_key,
        )


def build_code_model(view: ProjectVersionView, *, include_dependency_modules: bool = True) -> CodeModel:
    """Build the per-module semantic code model for one project version."""
    return _ModuleTreeWalker(view, include_dependency_modules=include_dependency_modules).build()
