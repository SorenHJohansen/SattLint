"""Compatibility shim: the capacity helpers moved to :mod:`sattlint.core.string_inference`."""

from __future__ import annotations

from sattlint.core.string_inference.capacity import STRING_DATATYPES, capacity_for_datatype, is_string_datatype

__all__ = ["STRING_DATATYPES", "capacity_for_datatype", "is_string_datatype"]
