"""Compatibility shim: the builtin argument semantics moved to :mod:`sattlint.core.string_inference`."""

from __future__ import annotations

from sattlint.core.string_inference.operations import insert_string_copied_length

__all__ = ["insert_string_copied_length"]
