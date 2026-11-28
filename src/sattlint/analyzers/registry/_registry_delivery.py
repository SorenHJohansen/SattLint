"""Delivery metadata helpers extracted from the analyzer registry."""

from __future__ import annotations

from dataclasses import dataclass

from ...models.severity import Severity
from ..framework import AnalyzerSpec

#: Default severity for findings whose kind has no curated entry. It is the
#: analyzer's broad posture, not a copy of its category. An analyzer that mixes
#: advice into its output still defaults to ``warning``; the per-kind table in
#: the findings layer names the advice kinds explicitly.
_DEFAULT_SEVERITY_BY_ANALYZER: dict[str, Severity] = {
    "variables": "warning",
    "datatype-fields": "warning",
    "moduletype-usage": "warning",
    "module-layout": "warning",
    "picture-display-paths": "warning",
    "string-capacity": "warning",
    "string-style": "info",
    "icf": "warning",
    "sfc": "warning",
    "comment-code": "info",
    "alarm-integrity": "warning",
    "cyclomatic-complexity": "info",
    "same-cycle": "warning",
    "dataflow": "warning",
}


@dataclass(frozen=True)
class AnalyzerDeliveryMetadata:
    severity: Severity = "warning"


def build_delivery_metadata(spec: AnalyzerSpec) -> AnalyzerDeliveryMetadata:
    return AnalyzerDeliveryMetadata(severity=_DEFAULT_SEVERITY_BY_ANALYZER.get(spec.key, "warning"))


__all__ = [
    "AnalyzerDeliveryMetadata",
    "build_delivery_metadata",
]
