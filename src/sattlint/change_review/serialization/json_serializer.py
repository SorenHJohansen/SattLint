"""JSON serialization of a ``ChangeReview``.

The JSON payload is a direct, stable projection of the canonical review model:
metadata, changes (each with direct semantic context and containing/related
blocks), the selected equation blocks/sequences with complete source and
reasons, variable definitions with real source, and size statistics.
"""

from __future__ import annotations

import dataclasses
import json
from enum import Enum
from pathlib import Path
from typing import TypedDict, TypeIs

from ...types import JsonValue
from ..facts import BlockContext, ChangeSemanticContext, SymbolFact
from ..review import ChangeReview, ReviewContextBlock
from ..semantic_diff import SourceLocation


def _is_sequence(value: object) -> TypeIs[list[object] | tuple[object, ...]]:
    """Whether a value is a list or tuple, with ``object`` elements."""
    return isinstance(value, list | tuple)


def _is_mapping(value: object) -> TypeIs[dict[object, object]]:
    """Whether a value is a dict, with ``object`` keys and values."""
    return isinstance(value, dict)


def _jsonable(value: object) -> JsonValue:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, Path):
        return str(value)
    if _is_sequence(value):
        return [_jsonable(item) for item in value]
    if _is_mapping(value):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {field.name: _jsonable(getattr(value, field.name)) for field in dataclasses.fields(value) if field.repr}
    return str(value)


class _LocationDict(TypedDict, total=False):
    file: str | None
    line: int | None
    column: int | None


def _location_dict(location: SourceLocation | None) -> _LocationDict:
    if location is None:
        return {}
    return {
        "file": location.file,
        "line": location.line,
        "column": location.column,
    }


class _SymbolFactDict(TypedDict):
    symbol: str
    name: str
    role: str
    reason: str
    kind: str | None
    datatype: str | None
    declared_by: str | None
    written_by: list[str]
    read_by: list[str]
    declaration_source: str | None
    official_definition_source: str | None
    draft_definition_source: str | None


def _symbol_fact_dict(fact: SymbolFact) -> _SymbolFactDict:
    return {
        "symbol": fact.symbol,
        "name": fact.name,
        "role": fact.role,
        "reason": fact.reason,
        "kind": fact.kind,
        "datatype": fact.datatype,
        "declared_by": fact.declared_by,
        "written_by": list(fact.written_by),
        "read_by": list(fact.read_by),
        "declaration_source": fact.declaration_source,
        "official_definition_source": fact.official_definition_source,
        "draft_definition_source": fact.draft_definition_source,
    }


class _BlockContextDict(TypedDict):
    symbol: str
    role: str
    reasons: list[str]


def _block_context_dict(block: BlockContext) -> _BlockContextDict:
    return {
        "symbol": block.symbol,
        "role": block.role,
        "reasons": list(block.reasons),
    }


class _SemanticContextDict(TypedDict):
    direct_reads: list[str]
    direct_writes: list[str]
    callees: list[str]
    containing_object: str | None
    sequence_name: str | None
    previous_state: str | None
    next_state: str | None
    containing_block: _BlockContextDict | None
    related_blocks: list[_BlockContextDict]


def _semantic_context_dict(context: ChangeSemanticContext) -> _SemanticContextDict:
    return {
        "direct_reads": [fact.symbol for fact in context.reads],
        "direct_writes": [fact.symbol for fact in context.produces],
        "callees": [fact.symbol for fact in context.callees],
        "containing_object": context.containing_object,
        "sequence_name": context.sequence_name,
        "previous_state": context.previous_state,
        "next_state": context.next_state,
        "containing_block": (
            _block_context_dict(context.containing_block) if context.containing_block is not None else None
        ),
        "related_blocks": [_block_context_dict(block) for block in context.related_blocks],
    }


class _ContextBlockDict(TypedDict):
    symbol: str
    module_path: list[str]
    kind: str
    name: str
    role: str
    reasons: list[str]
    reads: list[str]
    writes: list[str]
    file: str | None
    line_start: int | None
    line_end: int | None
    official_file: str | None
    official_line_start: int | None
    official_line_end: int | None
    draft_file: str | None
    draft_line_start: int | None
    draft_line_end: int | None
    official_source: str | None
    draft_source: str | None
    source: str | None
    sequence_name: str | None
    previous_state: str | None
    next_state: str | None


def _context_block_dict(block: ReviewContextBlock) -> _ContextBlockDict:
    return {
        "symbol": block.symbol,
        "module_path": list(block.module_path),
        "kind": block.kind,
        "name": block.name,
        "role": block.role,
        "reasons": list(block.reasons),
        "reads": list(block.reads),
        "writes": list(block.writes),
        "file": block.file,
        "line_start": block.line_start,
        "line_end": block.line_end,
        "official_file": block.official_file,
        "official_line_start": block.official_line_start,
        "official_line_end": block.official_line_end,
        "draft_file": block.draft_file,
        "draft_line_start": block.draft_line_start,
        "draft_line_end": block.draft_line_end,
        "official_source": block.official_source,
        "draft_source": block.draft_source,
        "source": block.source,
        "sequence_name": block.sequence_name,
        "previous_state": block.previous_state,
        "next_state": block.next_state,
    }


class _MetadataDict(TypedDict):
    project: str
    official_revision: str
    draft_revision: str
    generated_at: str


class _SizeStatsDict(TypedDict):
    total_project_source_size: int
    selected_source_size: int
    metadata_size: int
    artifact_size: int
    source_reduction_percent: float
    semantic_change_count: int
    relevant_block_count: int
    relevant_variable_count: int
    contextual_block_count: int


class _ChangeDict(TypedDict):
    symbol: str
    module_path: list[str]
    kind: str
    detail: str
    official: JsonValue
    draft: JsonValue
    location: _LocationDict
    draft_location: _LocationDict
    containing_symbol: str | None
    statement_context: str | None
    semantic_context: _SemanticContextDict | None


class ReviewDocument(TypedDict):
    """The stable JSON schema of a Change Review document."""

    metadata: _MetadataDict
    size_stats: _SizeStatsDict
    changes: list[_ChangeDict]
    context: list[_ContextBlockDict]
    variable_definitions: list[_SymbolFactDict]


def review_to_dict(review: ChangeReview) -> ReviewDocument:
    """Project the canonical review model onto the stable JSON schema."""
    return {
        "metadata": {
            "project": review.metadata.project,
            "official_revision": review.metadata.official_revision,
            "draft_revision": review.metadata.draft_revision,
            "generated_at": review.metadata.generated_at,
        },
        "size_stats": {
            "total_project_source_size": review.size_stats.total_project_source_size,
            "selected_source_size": review.size_stats.selected_source_size,
            "metadata_size": review.size_stats.metadata_size,
            "artifact_size": review.size_stats.artifact_size,
            "source_reduction_percent": review.size_stats.source_reduction_percent,
            "semantic_change_count": review.size_stats.semantic_change_count,
            "relevant_block_count": review.size_stats.relevant_block_count,
            "relevant_variable_count": review.size_stats.relevant_variable_count,
            "contextual_block_count": review.size_stats.contextual_block_count,
        },
        "changes": [
            {
                "symbol": change.symbol,
                "module_path": list(change.module_path),
                "kind": change.kind.value,
                "detail": change.detail,
                "official": _jsonable(change.official),
                "draft": _jsonable(change.draft),
                "location": _location_dict(change.location),
                "draft_location": _location_dict(change.draft_location),
                "containing_symbol": change.containing_symbol,
                "statement_context": change.statement_context,
                "semantic_context": (
                    _semantic_context_dict(change.semantic_context) if change.semantic_context is not None else None
                ),
            }
            for change in review.changes
        ],
        "context": [_context_block_dict(block) for block in review.context],
        "variable_definitions": [_symbol_fact_dict(fact) for fact in review.variable_definitions],
    }


def review_to_json(review: ChangeReview) -> str:
    """Serialize the review as indented JSON text."""
    return json.dumps(review_to_dict(review), indent=2, ensure_ascii=False)
