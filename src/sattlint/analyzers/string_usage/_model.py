"""Shared datatype view and finding shape for the string checks."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from sattlint.parser_api import ModuleTypeDef, RecordGraph, ScalarDatatype

from ...config.string_capacities import StringCapacities
from ...core.string_inference import (
    StringModuleContext,
    StringSlot,
    capacity_for_datatype,
    is_string_datatype,
)
from ...models.finding_span import FindingSpan

type _DatatypeCacheKey = tuple[ScalarDatatype | str | None, str]


def _datatype_cache_factory() -> dict[_DatatypeCacheKey, ScalarDatatype | str | None]:
    return {}


@dataclass(frozen=True, slots=True)
class SlotTypes:
    """Resolve a slot's leaf datatype through record fields."""

    capacities: StringCapacities
    record_graph: RecordGraph
    _datatypes: dict[_DatatypeCacheKey, ScalarDatatype | str | None] = field(
        default_factory=_datatype_cache_factory,
        init=False,
        compare=False,
        repr=False,
    )

    @property
    def type_graph(self) -> RecordGraph:
        return self.record_graph

    def datatype(self, slot: StringSlot) -> ScalarDatatype | str | None:
        field_path = slot.key.field_path
        if not field_path:
            return slot.variable.datatype
        cache_key = (slot.variable.datatype, field_path)
        if cache_key in self._datatypes:
            return self._datatypes[cache_key]
        resolution = self.record_graph.lookup_field_path(
            slot.variable.datatype,
            tuple(segment for segment in field_path.split(".") if segment),
        )
        resolved = resolution.fields[-1].datatype if resolution.resolved and resolution.fields else None
        self._datatypes[cache_key] = resolved
        return resolved

    def capacity(self, slot: StringSlot) -> int | None:
        return capacity_for_datatype(self.capacities, self.datatype(slot))

    def is_string(self, slot: StringSlot) -> bool:
        return is_string_datatype(self.datatype(slot))


@dataclass(frozen=True, slots=True)
class StringUsageFinding:
    kind: str
    message: str
    module_path: tuple[str, ...]
    site: str
    details: tuple[tuple[str, str | int | None], ...] = ()
    explanation: str | None = None
    suggestion: str | None = None
    #: The statement or declaration the finding points at. A finding about a
    #: whole module has no single site and leaves this unset.
    span: FindingSpan | None = None


@dataclass(frozen=True, slots=True)
class OverflowFact:
    """A write whose length is known and exceeds the target's capacity."""

    module_path: tuple[str, ...]
    site: str
    operation: str
    target: str
    capacity: int
    length: int
    source: str | None = None
    span: FindingSpan | None = None


def statement_path(context: StringModuleContext) -> tuple[str, ...]:
    """The module path a statement in *context* is reported against.

    A module type's declarations are reported once at the declaration path, not
    once per instance, so instance contexts resolve to the same location.
    """
    path = display_path(context.path)
    if isinstance(context.node, ModuleTypeDef):
        return (*path[:1], context.node.name)
    return path


def display_path(path: tuple[str, ...]) -> tuple[str, ...]:
    """Drop the internal module type-root prefix from a user-facing path."""
    return tuple(segment.removeprefix("TypeDef:") for segment in path)


def dedupe_findings(findings: Iterable[StringUsageFinding]) -> list[StringUsageFinding]:
    unique: dict[tuple[str | tuple[str, ...], ...], StringUsageFinding] = {}
    for finding in findings:
        key = (finding.kind, finding.module_path, finding.site, finding.message)
        unique.setdefault(key, finding)
    return sorted(unique.values(), key=lambda item: (item.module_path, item.site, item.kind, item.message))


__all__ = [
    "OverflowFact",
    "SlotTypes",
    "StringUsageFinding",
    "dedupe_findings",
    "display_path",
    "statement_path",
]
