"""Runtime narrowing guards for configuration values.

Configuration arrives as untrusted TOML, so a value is only known to be an
``object`` until it is checked. ``isinstance`` alone narrows a container to an
unknown element type under strict analysis; these guards pin the elements to
``object`` so callers can read or copy them without a cast.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypeIs


def is_str_keyed_dict(value: object) -> TypeIs[dict[str, object]]:
    """Whether *value* is a dict with string keys, narrowed to ``object`` values."""
    return is_object_dict(value) and all(isinstance(key, str) for key in value)


def is_object_dict(value: object) -> TypeIs[dict[object, object]]:
    """Whether *value* is a dict, narrowed to ``object`` keys and values."""
    return isinstance(value, dict)


def is_object_mapping(value: object) -> TypeIs[Mapping[object, object]]:
    """Whether *value* is a mapping, narrowed to ``object`` keys and values."""
    return isinstance(value, Mapping)


def is_object_list(value: object) -> TypeIs[list[object]]:
    """Whether *value* is a list, narrowed to ``object`` elements."""
    return isinstance(value, list)


def is_object_sequence(value: object) -> TypeIs[list[object] | tuple[object, ...]]:
    """Whether *value* is a list or tuple, narrowed to ``object`` elements."""
    return isinstance(value, list | tuple)


__all__ = [
    "is_object_dict",
    "is_object_list",
    "is_object_mapping",
    "is_object_sequence",
    "is_str_keyed_dict",
]
