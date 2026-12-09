"""Compatibility shim: the context model moved to :mod:`sattlint.core.string_inference`."""

from __future__ import annotations

from sattlint.core.string_inference.contexts import (
    AnalysisOriginScope,
    LiteralBinding,
    StringModuleContext,
    declared_variables,
    is_in_analyzed_origin,
    module_code,
    resolve_string_slot,
    resolve_string_target,
)

__all__ = [
    "AnalysisOriginScope",
    "LiteralBinding",
    "StringModuleContext",
    "declared_variables",
    "is_in_analyzed_origin",
    "module_code",
    "resolve_string_slot",
    "resolve_string_target",
]
