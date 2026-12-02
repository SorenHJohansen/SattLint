"""Narrowing helpers for corpus manifest tables decoded from JSON.

A manifest is decoded JSON, so every node is ``object`` until a check proves its
shape. These helpers keep that proof in one place, so the runners and the schema
checks return typed views instead of casting at every access.
"""

from __future__ import annotations

from typing import TypeIs


def is_object_table(value: object) -> TypeIs[dict[str, object]]:
    """Whether *value* is a decoded JSON object."""
    return isinstance(value, dict)


def is_object_list(value: object) -> TypeIs[list[object]]:
    """Whether *value* is a decoded JSON array."""
    return isinstance(value, list)


def object_table(value: object, *, context: str) -> dict[str, object]:
    """Return *value* as a manifest object table, failing on any other shape."""
    assert is_object_table(value), f"{context} is not a JSON object"
    return value


def object_list(value: object, *, context: str) -> list[object]:
    """Return *value* as a manifest array, failing on any other shape."""
    assert is_object_list(value), f"{context} is not a JSON array"
    return value


def string_list(value: object, *, context: str) -> list[str]:
    """Return *value* as a string array, failing on a non-string entry."""
    items: list[str] = []
    for item in object_list(value, context=context):
        assert isinstance(item, str), f"{context} contains a non-string entry"
        items.append(item)
    return items


__all__ = [
    "is_object_list",
    "is_object_table",
    "object_list",
    "object_table",
    "string_list",
]
