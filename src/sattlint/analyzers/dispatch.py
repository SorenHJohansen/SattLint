"""Compatibility re-export for registry-backed analysis dispatch.

The implementation lives in :mod:`sattlint.analyzers.registry`. This module
keeps the historical import path working for callers outside the analyzer
layer.
"""

from __future__ import annotations

from .registry import (
    get_cli_dispatch_analyzers,
    get_registry_analyzer_spec,
    resolve_selected_analyzers,
    run_registry_analyzer,
    run_variables_registry_report,
)

__all__ = [
    "get_cli_dispatch_analyzers",
    "get_registry_analyzer_spec",
    "resolve_selected_analyzers",
    "run_registry_analyzer",
    "run_variables_registry_report",
]
