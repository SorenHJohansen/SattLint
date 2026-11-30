"""Narrowing accessors for values decoded from JSON and cache payloads.

A run record, a baseline document, and a cache manifest all arrive as decoded
JSON, and a cache payload arrives as a pickle. Their leaves are untrusted until
a reader proves them, so each field is narrowed once with one of these
accessors. ``TypeIs`` keeps the proof and the narrowed type together, which
replaces the ``cast`` a reader would otherwise repeat after every field.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import TypeIs


def as_object_mapping(value: object) -> TypeIs[Mapping[object, object]]:
    """Whether *value* is a mapping, with object keys and values."""
    return isinstance(value, Mapping)


def as_mapping(value: object) -> TypeIs[Mapping[str, object]]:
    """Whether *value* is a mapping whose keys are strings.

    Decoded JSON always carries string keys, but a cache payload is not JSON:
    it is a pickle this build wrote and a later build may read. The keys are
    proof, so they are checked rather than assumed, and a corrupt manifest still
    fails closed instead of reaching ``Path`` with a non-string key.
    """
    if not as_object_mapping(value):
        return False
    return all(isinstance(key, str) for key in value)


def as_sequence(value: object) -> TypeIs[Sequence[object]]:
    """Whether *value* is a list or tuple.

    Text and bytes are sequences too, but a payload field holds a list; treating
    a string as a sequence of one-character entries would accept a corrupt
    record instead of rejecting or skipping it.
    """
    return isinstance(value, list | tuple)


def as_object_collection(value: object) -> TypeIs[Iterable[object]]:
    """Whether *value* is a list, tuple, set, or frozenset.

    A configuration list arrives in any of these shapes. Text and mappings are
    excluded: iterating those yields characters or keys, which is never a list
    of paths.
    """
    return isinstance(value, list | tuple | set | frozenset)


def as_str(value: object) -> TypeIs[str]:
    """Whether *value* is text."""
    return isinstance(value, str)


def as_int(value: object) -> TypeIs[int]:
    """Whether *value* is an integer.

    A JSON ``true`` decodes to ``bool``, which is an ``int`` subclass; a payload
    field that counts something must not accept a flag in its place.
    """
    return isinstance(value, int) and not isinstance(value, bool)


def as_number(value: object) -> TypeIs[int | float]:
    """Whether *value* is a number, excluding the ``bool`` subclass."""
    return isinstance(value, int | float) and not isinstance(value, bool)


def as_bool(value: object) -> TypeIs[bool]:
    """Whether *value* is a boolean."""
    return isinstance(value, bool)


def known_value[ValueT: str](value: str, known: tuple[ValueT, ...], *, error: str) -> ValueT:
    """*value* proven to be one of *known*, or *error* raised.

    Membership in a tuple of literal strings is the proof a decoder needs for a
    stored alias: it narrows the value to the alias without casting the text it
    just checked.
    """
    for candidate in known:
        if candidate == value:
            return candidate
    raise ValueError(error)


__all__ = [
    "as_bool",
    "as_int",
    "as_mapping",
    "as_number",
    "as_object_collection",
    "as_sequence",
    "as_str",
    "known_value",
]
