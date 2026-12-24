"""Published, immutable facts analyzers exchange through shared artifacts.

These records and protocols are analyzer-facing contracts owned by ``shared`` so
analyzers can exchange evidence without importing each other's private modules
or depending on a concrete analyzer class.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from sattlint.parser_api import BasePicture

from ...reporting.variables_report import VariablesReport
from ...resolution import AccessKind


@dataclass(frozen=True, slots=True)
class DependencyAccessFact:
    """One mapped usage imposed by a dependency module-type formal."""

    field_path: str
    kind: AccessKind
    ui_read: bool


@dataclass(frozen=True, slots=True)
class DependencyParameterFacts:
    """Deduplicated access facts for one dependency module-type formal."""

    accesses: tuple[DependencyAccessFact, ...]


@runtime_checkable
class FieldUsageEvidence(Protocol):
    """Immutable field-usage evidence published by a reduced variable run."""

    @property
    def bp(self) -> BasePicture: ...

    @property
    def field_usage_only(self) -> bool: ...

    @property
    def can_reuse_datatype_field_evidence(self) -> bool: ...

    def collect_datatype_field_report(self) -> VariablesReport: ...


def field_usage_evidence(value: object) -> FieldUsageEvidence | None:
    """Return *value* as published field evidence, or ``None`` when unusable."""
    if isinstance(value, FieldUsageEvidence):
        return value
    return None


__all__ = [
    "DependencyAccessFact",
    "DependencyParameterFacts",
    "FieldUsageEvidence",
    "field_usage_evidence",
]
