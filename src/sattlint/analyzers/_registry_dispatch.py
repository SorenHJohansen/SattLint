"""Shared analyzer registry dispatch helpers."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from typing import cast

from ..reporting.variables_report import VariablesReport
from .framework import AnalysisContext, AnalyzerSpec, Report


def _canonical_key(key: str) -> str:
    from .registry import canonicalize_analyzer_key  # noqa: PLC0415 - avoid registry package init cycles

    return canonicalize_analyzer_key(key)


def resolve_selected_analyzers(
    *,
    selected_keys: Collection[str] | None,
    get_enabled_analyzers_fn: Callable[[], Sequence[AnalyzerSpec]],
) -> tuple[AnalyzerSpec, ...]:
    """Return exactly the selected analyzers, in their declared order.

    Selection is exact: no analyzer is added, dropped, reordered, or collapsed,
    and there is no default set. An empty selection is an error, so a caller
    cannot silently run every analyzer.
    """
    if not selected_keys:
        from .registry import get_selectable_analyzer_keys  # noqa: PLC0415 - avoid registry package init cycles

        available = ", ".join(get_selectable_analyzer_keys())
        raise ValueError(f"No analyzers selected. Selectable analyzers: {available}.")
    enabled = get_enabled_analyzers_fn()
    selected = {_canonical_key(key) for key in selected_keys}
    return tuple(spec for spec in enabled if _canonical_key(spec.key) in selected)


def get_cli_dispatch_analyzers(
    *,
    selected_keys: Collection[str] | None,
    get_enabled_analyzers_fn: Callable[[], Sequence[AnalyzerSpec]],
) -> tuple[AnalyzerSpec, ...]:
    return resolve_selected_analyzers(
        selected_keys=selected_keys,
        get_enabled_analyzers_fn=get_enabled_analyzers_fn,
    )


def get_registry_analyzer_spec(key: str) -> AnalyzerSpec:
    from .registry import get_default_analyzer_catalog  # noqa: PLC0415 - avoid registry package init cycles

    canonical_key = _canonical_key(key)
    for analyzer in get_default_analyzer_catalog().analyzers:
        if _canonical_key(analyzer.spec.key) == canonical_key:
            return analyzer.spec
    raise KeyError(key)


def run_registry_analyzer(
    spec: AnalyzerSpec,
    context: AnalysisContext,
) -> Report:
    return spec.run(context)


def run_variables_registry_report(
    context: AnalysisContext,
) -> VariablesReport:
    variables_spec = get_registry_analyzer_spec("variables")  # pragma: no cover - registry wrapper
    return cast(VariablesReport, run_registry_analyzer(variables_spec, context))  # pragma: no cover


__all__ = [
    "get_cli_dispatch_analyzers",
    "get_registry_analyzer_spec",
    "resolve_selected_analyzers",
    "run_registry_analyzer",
    "run_variables_registry_report",
]
