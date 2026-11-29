"""Compatibility re-export for the analyzer catalog and selection helpers.

The implementation lives in :mod:`sattlint.analyzers.registry`. This module
keeps the historical import path working for callers outside the analyzer
layer.
"""

from __future__ import annotations

from .registry import (
    AnalyzerCatalog,
    AnalyzerMetadata,
    AnalyzerMetadataDict,
    canonicalize_analyzer_key,
    canonicalize_analyzer_keys,
    get_default_analyzer_catalog,
    get_selectable_analyzer_keys,
    get_selectable_analyzers,
)

__all__ = [
    "AnalyzerCatalog",
    "AnalyzerMetadata",
    "AnalyzerMetadataDict",
    "canonicalize_analyzer_key",
    "canonicalize_analyzer_keys",
    "get_default_analyzer_catalog",
    "get_selectable_analyzer_keys",
    "get_selectable_analyzers",
]
