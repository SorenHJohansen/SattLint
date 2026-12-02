"""Delivery metadata helpers extracted from the analyzer registry."""

from __future__ import annotations

from dataclasses import dataclass

from ...models.severity import Severity
from ..framework import AnalyzerSpec


@dataclass(frozen=True)
class AnalyzerDeliveryMetadata:
    severity: Severity = "warning"


def build_delivery_metadata(spec: AnalyzerSpec) -> AnalyzerDeliveryMetadata:
    """The spec's declared fallback severity for kinds the kind table does not name."""
    return AnalyzerDeliveryMetadata(severity=spec.default_severity)


__all__ = [
    "AnalyzerDeliveryMetadata",
    "build_delivery_metadata",
]
