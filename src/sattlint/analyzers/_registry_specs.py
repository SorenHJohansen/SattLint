"""Build the built-in analyzer specs from their declared templates.

Each template names the module that owns the analyzer and the entrypoint that
implements ``run(context) -> Report``. The module is imported lazily, when the
analyzer actually runs, so importing the registry never imports every analyzer
module and its project-loader dependencies.
"""

from __future__ import annotations

from importlib import import_module
from typing import cast

from ._registry_spec_templates import AnalyzerSpecTemplate, default_spec_templates
from .framework import AnalysisContext, Analyzer, AnalyzerSpec, Report


def _build_runner(template: AnalyzerSpecTemplate) -> Analyzer:
    def _run(context: AnalysisContext) -> Report:
        analyzer_module = import_module(template.module)
        entrypoint = cast(Analyzer, getattr(analyzer_module, template.entrypoint))
        return entrypoint(context)

    return _run


def build_default_analyzers() -> list[AnalyzerSpec]:
    return [
        AnalyzerSpec(
            key=template.key,
            name=template.name,
            description=template.description,
            run=_build_runner(template),
            version=template.version,
            category=template.category,
            enabled=template.enabled,
            scope=template.scope,
            slow=template.slow,
            default_severity=template.default_severity,
            kinds=template.kinds,
            input_scope=template.input_scope,
            output_granularity=template.output_granularity,
            input_artifacts=template.input_artifacts,
            result_cache_version=template.result_cache_version,
            min_cache_runtime_ms=template.min_cache_runtime_ms,
        )
        for template in default_spec_templates()
    ]


__all__ = [
    "AnalyzerSpec",
    "AnalyzerSpecTemplate",
    "build_default_analyzers",
    "default_spec_templates",
]
