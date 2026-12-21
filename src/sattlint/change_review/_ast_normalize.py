"""Span-normalized fingerprints and coarse statement shapes for Change Review.

Semantic equality comes from the parser's canonical ``semantic_fingerprint``.
The parser field-role registry decides which model fields are presentation and
therefore excluded. This module only adds the coarse shape classification the
diff uses to distinguish an expression edit from a statement edit.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from enum import Enum
from typing import TypeGuard

from sattlint.parser_api import (
    Assignment,
    BinOp,
    BoolOp,
    Compare,
    FieldRole,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarRef,
    field_role,
    semantic_fingerprint,
)

#: A canonical semantic fingerprint produced by the parser.
type AstFragment = bytes

#: One coarse structural shape: a node kind and its recursively shaped parts.
type StatementShape = tuple[object, ...]


def normalize_ast_value(value: object) -> AstFragment:
    """Return the parser's canonical semantic fingerprint for *value*."""
    return semantic_fingerprint(value)


def _field_is_presentation(owner: type[object], field_name: str, metadata: Mapping[object, object]) -> bool:
    if metadata.get("layout") is True:
        return True
    try:
        return field_role(owner, field_name) is FieldRole.PRESENTATION
    except (AttributeError, TypeError, ValueError):
        return False


def _is_object_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _is_object_sequence(value: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(value, (list, tuple))


def statement_shape(value: object) -> StatementShape:
    """Return the coarse structural shape of one statement or expression value.

    Leaf values collapse to their type so two statements with the same skeleton
    and different literals share a shape. Equal shapes classify a change as an
    expression-level edit; differing shapes classify it as a statement-level
    change.
    """
    if value is None:
        return ("none",)
    if isinstance(value, VarRef):
        return ("varref", value.name)
    if isinstance(value, Assignment):
        return ("assignment", statement_shape(value.target), statement_shape(value.value))
    if isinstance(value, FuncCallStmt):
        return ("callstmt", statement_shape(value.call))
    if isinstance(value, IfStmt):
        return ("if", statement_shape(value.branches), statement_shape(value.else_block))
    if isinstance(value, FuncCall):
        return ("call", value.name, len(value.args))
    if isinstance(value, (BoolOp, NotOp, Compare, BinOp, UnaryOp, TernaryOp)):
        return ("expr", type(value).__name__, statement_shape(getattr(value, "op", None)))
    if isinstance(value, Enum):
        return ("enum", type(value).__name__)
    if isinstance(value, (bool, int, float, str)):
        return ("value", type(value).__name__)
    if _is_object_sequence(value):
        tag = "tuple" if isinstance(value, tuple) else "list"
        return (tag, tuple(statement_shape(item) for item in value))
    if _is_object_mapping(value):
        raw_pairs = [(statement_shape(key), statement_shape(item)) for key, item in value.items()]
        return ("dict", tuple(sorted(raw_pairs, key=repr)))
    if is_dataclass(value) and not isinstance(value, type):
        shaped_fields: list[tuple[str, StatementShape]] = []
        for model_field in fields(value):
            if _field_is_presentation(type(value), model_field.name, model_field.metadata):
                continue
            shaped_fields.append((model_field.name, statement_shape(getattr(value, model_field.name))))
        return ("dc", type(value).__name__, tuple(shaped_fields))
    return ("other", type(value).__name__)


__all__ = ["AstFragment", "StatementShape", "normalize_ast_value", "statement_shape"]
