from __future__ import annotations

from typing import TypeIs

from sattlint.parser_api import CodeItem, IfStmt, SLExpression


def is_object_sequence(value: object) -> TypeIs[list[object] | tuple[object, ...]]:
    """Whether a value is a list or tuple, narrowed to ``object`` elements.

    Analyzer helpers receive parser nodes, plain sequences, and occasionally a
    caller-supplied double. ``isinstance`` alone narrows the value to a
    container with an unknown element type, so this pins the elements to
    ``object`` and lets each caller branch read them without a cast.
    """
    return isinstance(value, list | tuple)


def is_object_tuple(value: object) -> TypeIs[tuple[object, ...]]:
    """Whether a value is a tuple, narrowed to ``object`` elements."""
    return isinstance(value, tuple)


def is_object_mapping(value: object) -> TypeIs[dict[object, object]]:
    """Whether a value is a mapping, narrowed to ``object`` keys and values."""
    return isinstance(value, dict)


def if_branches(node: CodeItem | SLExpression) -> list[tuple[SLExpression, list[CodeItem]]]:
    if isinstance(node, IfStmt):
        return [(cond, list(body)) for cond, body in node.branches]
    return []


def if_else_block(node: CodeItem | SLExpression) -> list[CodeItem] | None:
    if isinstance(node, IfStmt):
        return list(node.else_block) if node.else_block is not None else None
    return None
