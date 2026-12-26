"""Canonical, presentation-independent ``ChangeReview`` model.

The review is organized around equation blocks and sequences as the units of
behavioural context: for every change it includes the complete containing
block, the related blocks that read/write the changed variables, and the
definitions of all variables involved. It never depends on how it will be
presented (TUI, JSON, Markdown, or an AI consumer).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime

from ..parser_api import split_source_lines
from ..utils.casefolding import identifier_key
from . import review_work
from ._code_model import BlockModel
from ._project_view import ReviewDefinition
from .facts import BlockContext, RelevanceResult, SymbolFact
from .loader import VersionSnapshot, version_definitions_by_key
from .semantic_diff import ChangeChange
from .source import SourceTextProvider
from .structure import ReviewChangeGroup, group_changes


@dataclass(frozen=True)
class ReviewMetadata:
    project: str
    official_revision: str
    draft_revision: str
    generated_at: str


@dataclass(frozen=True)
class ReviewSizeStats:
    total_project_source_size: int
    selected_source_size: int
    metadata_size: int
    artifact_size: int
    source_reduction_percent: float
    semantic_change_count: int
    relevant_block_count: int
    relevant_variable_count: int
    contextual_block_count: int


@dataclass(frozen=True)
class ReviewContextBlock:
    """One complete equation block or sequence selected as review context."""

    symbol: str
    module_path: tuple[str, ...]
    kind: str
    name: str
    role: str
    reasons: tuple[str, ...]
    reads: tuple[str, ...]
    writes: tuple[str, ...]
    file: str | None
    line_start: int | None
    line_end: int | None
    official_file: str | None = None
    official_line_start: int | None = None
    official_line_end: int | None = None
    draft_file: str | None = None
    draft_line_start: int | None = None
    draft_line_end: int | None = None
    official_source: str | None = None
    draft_source: str | None = None
    source: str | None = None
    sequence_name: str | None = None
    previous_state: str | None = None
    next_state: str | None = None


@dataclass(frozen=True)
class ChangeReview:
    metadata: ReviewMetadata
    changes: tuple[ChangeChange, ...]
    context: tuple[ReviewContextBlock, ...]
    variable_definitions: tuple[SymbolFact, ...]
    size_stats: ReviewSizeStats
    change_groups: tuple[ReviewChangeGroup, ...] = ()


def _end_line_for_span(
    provider: SourceTextProvider,
    file_name: str | None,
    span_line: int | None,
    start: int | None,
    end: int | None,
    *,
    library: str | None = None,
) -> int | None:
    if span_line is None:
        return None
    if start is None or end is None or end <= start:
        return span_line
    text = provider.text(file_name, library=library)
    if text is None or start < 0 or end > len(text):
        return span_line
    # The parser ends a line at CRLF, LF, or a lone CR, so counting only LF
    # collapses a CR-delimited block onto its first line.
    span_text = text[start:end]
    if not span_text:  # pragma: no cover - earlier guards bound the span
        return span_line
    return span_line + len(split_source_lines(span_text)) - 1


def _block_source(
    provider: SourceTextProvider,
    block: BlockModel,
) -> tuple[str | None, str | None, int | None, int | None]:
    if block.source_file is None:
        return None, None, None, None
    if block.declaration_span is not None:
        start_line = block.declaration_span.line
        computed_end = _end_line_for_span(
            provider,
            block.source_file,
            block.declaration_span.line,
            block.declaration_span.start,
            block.declaration_span.end,
            library=block.source_library,
        )
        end_line = start_line if computed_end is None else max(start_line, computed_end)
        source = provider.lines(block.source_file, start_line, end_line, library=block.source_library)
        return source, block.source_file, start_line, end_line
    spans = [statement.span for statement in block.statements if statement.span is not None]
    last_span = block.last_span
    if last_span is None and spans:
        last_span = max(spans, key=lambda span: (span.line, span.start))
    start_line = block.line_start
    if start_line is None and spans:
        start_line = min(spans, key=lambda span: (span.line, span.start)).line
    if start_line is None:
        return None, block.source_file, None, None
    end_line = start_line
    if last_span is not None:
        computed_end = _end_line_for_span(
            provider,
            block.source_file,
            last_span.line,
            last_span.start,
            last_span.end,
            library=block.source_library,
        )
        if computed_end is not None:
            end_line = max(start_line, computed_end)
    source = provider.lines(block.source_file, start_line, end_line, library=block.source_library)
    return source, block.source_file, start_line, end_line


def _version_block(version: VersionSnapshot, identity: tuple[tuple[str, ...], str, str]) -> BlockModel | None:
    return version.code_model.blocks_by_key.get(identity)


def _definition_map(version: VersionSnapshot) -> dict[tuple[str, ...], ReviewDefinition]:
    return dict(version_definitions_by_key(version))


def _definition_source_map(
    provider: SourceTextProvider,
    version: VersionSnapshot,
    *,
    keys: set[tuple[str, ...]] | None = None,
) -> dict[tuple[str, ...], str]:
    """Index the first assignment source for each needed produced definition key.

    With ``keys`` only those definition keys are sliced, using the code
    model's producer index when it was built. Without ``keys`` every produced
    key in block order is scanned, preserving the original whole-model query.
    """
    sources: dict[tuple[str, ...], str] = {}
    if keys is not None:
        review_work.record_definition_source_keys(len(keys))
        producer_index = version.code_model.producer_statements_by_key
        if producer_index:
            for key in keys:
                statement = producer_index.get(key)
                if statement is None or statement.span is None or statement.source_file is None:
                    continue
                review_work.record_definition_source_slice()
                source = provider.snippet(
                    statement.source_file,
                    statement.span.start,
                    statement.span.end,
                    library=statement.source_library,
                )
                if source is not None:
                    sources[key] = source
            return sources
    wanted = keys
    for block in version.code_model.blocks_by_key.values():
        for statement in block.statements:
            if statement.span is None or statement.source_file is None:
                continue
            for key in statement.produced_keys:
                if wanted is not None and key not in wanted:
                    continue
                if key in sources:
                    continue
                review_work.record_definition_source_slice()
                source = provider.snippet(
                    statement.source_file,
                    statement.span.start,
                    statement.span.end,
                    library=statement.source_library,
                )
                if source is not None:
                    sources[key] = source
    return sources


def _variable_declaration_source(
    provider: SourceTextProvider,
    fact: SymbolFact,
    official_definitions: dict[tuple[str, ...], ReviewDefinition],
    draft_definitions: dict[tuple[str, ...], ReviewDefinition],
) -> str | None:
    """Return the actual declaration line(s) of a variable, if available.

    The declaration is the line that declares the variable (``Level: integer;``),
    distinct from the statements that assign its value.
    """
    key = tuple(identifier_key(segment) for segment in fact.symbol.split("."))
    for definitions in (draft_definitions, official_definitions):
        definition = definitions.get(key)
        if definition is None or definition.declaration_span is None:
            continue
        line = definition.declaration_span.line
        if definition.source_file:
            end_line = _end_line_for_span(
                provider,
                definition.source_file,
                line,
                definition.declaration_span.start,
                definition.declaration_span.end,
                library=definition.source_library,
            )
            source = provider.lines(
                definition.source_file,
                line,
                end_line if end_line is not None else line,
                library=definition.source_library,
            )
            if source:
                return source
        source = provider.snippet(
            definition.source_file,
            definition.declaration_span.start,
            definition.declaration_span.end,
            library=definition.source_library,
        )
        if source:
            return source
    return None


def _attach_variable_sources(
    variables: tuple[SymbolFact, ...],
    *,
    official: VersionSnapshot,
    draft: VersionSnapshot,
    provider: SourceTextProvider,
) -> tuple[SymbolFact, ...]:
    official_definitions = _definition_map(official)
    draft_definitions = _definition_map(draft)
    official_keys = {
        tuple(identifier_key(segment) for segment in fact.symbol.split("."))
        for fact in variables
        if fact.official_definition_source is None
    }
    draft_keys = {
        tuple(identifier_key(segment) for segment in fact.symbol.split("."))
        for fact in variables
        if fact.draft_definition_source is None
    }
    official_sources = _definition_source_map(provider, official, keys=official_keys) if official_keys else {}
    draft_sources = _definition_source_map(provider, draft, keys=draft_keys) if draft_keys else {}
    enriched: list[SymbolFact] = []
    for fact in variables:
        if fact.declaration_source is None:
            source = _variable_declaration_source(
                provider,
                fact,
                official_definitions,
                draft_definitions,
            )
            if source is not None:
                fact = replace(fact, declaration_source=source)
        if fact.official_definition_source is None:
            source = official_sources.get(tuple(identifier_key(segment) for segment in fact.symbol.split(".")))
            if source is not None:
                fact = replace(fact, official_definition_source=source)
        if fact.draft_definition_source is None:
            source = draft_sources.get(tuple(identifier_key(segment) for segment in fact.symbol.split(".")))
            if source is not None:
                fact = replace(fact, draft_definition_source=source)
        enriched.append(fact)
    return tuple(enriched)


def _context_block_for(
    context: BlockContext,
    *,
    official: VersionSnapshot,
    draft: VersionSnapshot,
    provider: SourceTextProvider,
) -> ReviewContextBlock | None:
    identity = (context.module_path, context.kind, context.name)
    official_block = _version_block(official, identity)
    draft_block = _version_block(draft, identity)
    if official_block is None and draft_block is None:
        return None

    official_location = _block_source(provider, official_block) if official_block is not None else None
    draft_location = _block_source(provider, draft_block) if draft_block is not None else None

    official_source = None
    draft_source = None
    source = None
    file_name = None
    line_start = None
    line_end = None

    if context.role == "changed":
        if official_location is not None:
            official_source, file_name, line_start, line_end = official_location
        if draft_location is not None:
            draft_source, draft_file, draft_start, draft_end = draft_location
            if file_name is None:
                file_name = draft_file
            if line_start is None:
                line_start = draft_start
            if line_end is None:
                line_end = draft_end
    else:
        preferred = draft_location if draft_location is not None else official_location
        if preferred is not None:  # pragma: no branch - one of the two locations exists
            source, file_name, line_start, line_end = preferred

    if file_name is None:
        fallback_block = draft_block if draft_block is not None else official_block
        if fallback_block is not None:  # pragma: no branch - file_name is set when a block exists
            file_name = fallback_block.source_file
            line_start = line_start if line_start is not None else fallback_block.line_start
            if line_end is None and fallback_block.last_span is not None:
                line_end = fallback_block.last_span.line

    official_file = official_location[1] if official_location is not None else None
    draft_file = draft_location[1] if draft_location is not None else None
    return ReviewContextBlock(
        symbol=context.symbol,
        module_path=context.module_path,
        kind=context.kind,
        name=context.name,
        role=context.role,
        reasons=context.reasons,
        reads=context.reads,
        writes=context.writes,
        file=file_name,
        line_start=line_start,
        line_end=line_end,
        official_file=official_file,
        official_line_start=official_location[2] if official_location is not None else None,
        official_line_end=official_location[3] if official_location is not None else None,
        draft_file=draft_file,
        draft_line_start=draft_location[2] if draft_location is not None else None,
        draft_line_end=draft_location[3] if draft_location is not None else None,
        official_source=official_source,
        draft_source=draft_source,
        source=source,
        sequence_name=context.sequence_name,
        previous_state=context.previous_state,
        next_state=context.next_state,
    )


def _attach_contexts(
    changes: list[ChangeChange],
    relevance: RelevanceResult,
) -> tuple[ChangeChange, ...]:
    context_by_index = dict(relevance.change_contexts)
    enriched: list[ChangeChange] = []
    for index, change in enumerate(changes):
        context = context_by_index.get(index)
        enriched.append(replace(change, semantic_context=context) if context is not None else change)
    return tuple(enriched)


def _source_size(source: str | None) -> int:
    """UTF-8 byte size, the same unit the project source size is measured in."""
    return 0 if source is None else len(source.encode("utf-8"))


def build_change_review(
    official: VersionSnapshot,
    draft: VersionSnapshot,
    changes: list[ChangeChange],
    relevance: RelevanceResult,
    *,
    snippet_provider: SourceTextProvider,
) -> ChangeReview:
    """Assemble the canonical review from the semantic diff and relevance sets."""
    enriched_changes = _attach_contexts(changes, relevance)

    context: list[ReviewContextBlock] = []
    for block_context in relevance.relevant_blocks:
        block = _context_block_for(
            block_context,
            official=official,
            draft=draft,
            provider=snippet_provider,
        )
        if block is not None:
            context.append(block)

    total_size = official.total_source_size + draft.total_source_size
    selected_source_size = sum(
        _source_size(block.source) + _source_size(block.official_source) + _source_size(block.draft_source)
        for block in context
    )
    reduction = 1.0 - (selected_source_size / total_size) if total_size else 0.0

    variable_definitions = _attach_variable_sources(
        relevance.relevant_variables,
        official=official,
        draft=draft,
        provider=snippet_provider,
    )

    changed_count = sum(1 for block in context if block.role == "changed")
    contextual_count = len(context) - changed_count

    metadata = ReviewMetadata(
        project=official.entry_file.stem or official.program_name,
        official_revision=official.label,
        draft_revision=draft.label,
        generated_at=datetime.now(UTC).isoformat(timespec="microseconds"),
    )
    size_stats = ReviewSizeStats(
        total_project_source_size=total_size,
        selected_source_size=selected_source_size,
        metadata_size=0,
        artifact_size=0,
        source_reduction_percent=round(reduction * 100.0, 2),
        semantic_change_count=len(changes),
        relevant_block_count=len(context),
        relevant_variable_count=len(relevance.relevant_variables),
        contextual_block_count=contextual_count,
    )

    return ChangeReview(
        metadata=metadata,
        changes=enriched_changes,
        context=tuple(context),
        variable_definitions=variable_definitions,
        size_stats=size_stats,
        change_groups=group_changes(official, draft, enriched_changes),
    )
