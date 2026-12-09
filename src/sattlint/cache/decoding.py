"""Compatibility re-export of the narrowing accessors in :mod:`sattlint.utils.decoding`.

The accessors moved out of the cache package so layers that read untrusted
values no longer depend on cache storage. Callers should import from
:mod:`sattlint.utils.decoding`; this module stays only for the modules that
still import the old path.
"""

from __future__ import annotations

from ..utils.decoding import (
    as_bool,
    as_int,
    as_json_array,
    as_json_object,
    as_mapping,
    as_number,
    as_object_collection,
    as_object_dict,
    as_object_list,
    as_object_mapping,
    as_object_set,
    as_sequence,
    as_str,
    known_value,
)

__all__ = [
    "as_bool",
    "as_int",
    "as_json_array",
    "as_json_object",
    "as_mapping",
    "as_number",
    "as_object_collection",
    "as_object_dict",
    "as_object_list",
    "as_object_mapping",
    "as_object_set",
    "as_sequence",
    "as_str",
    "known_value",
]
