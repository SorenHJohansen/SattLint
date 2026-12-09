from __future__ import annotations

from typing import TypeIs

from sattlint.core.string_inference.statement_sites import if_branches, if_else_block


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


__all__ = ["if_branches", "if_else_block", "is_object_mapping", "is_object_sequence", "is_object_tuple"]
