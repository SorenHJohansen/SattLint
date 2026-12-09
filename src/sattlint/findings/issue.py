"""The neutral issue model shared by analyzers and reporting.

The model lives here rather than under the analyzer layer so reporting and run
history can consume analyzer output without depending on the analyzers
themselves. Analyzers re-export these names through ``analyzers.framework``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from ..models._variable_issues import IssueKind
from ..models.finding_span import FindingSpan
from ..models.severity import Severity

type Findings[T] = list[T]


def format_report_header(report_type: str, target: str, status: str | None = None) -> list[str]:
    lines = [f"Report: {report_type}", f"Target: {target}"]
    if status:
        lines.append(f"Status: {status}")
    return lines


def empty_issues() -> list[Issue]:
    return []


@runtime_checkable
class ReportIssue(Protocol):
    """The finding fields every analyzer issue record exposes.

    Analyzer reports carry two disjoint issue models: the framework
    :class:`Issue` for structure findings and the variable issue records for
    the variables analyzer. Both satisfy this contract, so a report can be
    consumed without probing its issue objects.

    ``issue_kind`` is the contract view of the kind. The variable records keep
    a literal ``kind`` class variable so their union stays discriminated, and
    :class:`Issue` derives ``issue_kind`` from its ``kind`` field.
    """

    @property
    def issue_kind(self) -> str | IssueKind: ...

    @property
    def message(self) -> str: ...

    @property
    def severity(self) -> Severity | None: ...

    @property
    def module_path(self) -> Sequence[str] | None: ...

    @property
    def data(self) -> Mapping[str, Any] | None: ...

    @property
    def span(self) -> FindingSpan | None:
        """The source site the finding names, or ``None`` when it names none."""
        ...


@dataclass(frozen=True)
class Issue:
    kind: str
    message: str
    module_path: list[str] | None = None
    data: dict[str, Any] | None = None
    rule_id: str | None = None
    explanation: str | None = None
    suggestion: str | None = None
    #: The statement or declaration the finding points at. A finding about a
    #: whole module has no single site and leaves this unset.
    span: FindingSpan | None = None

    @property
    def issue_kind(self) -> str:
        """The kind text, as the common finding contract reads it."""
        return self.kind

    @property
    def severity(self) -> Severity | None:
        """A per-finding severity; structure findings take the kind table's."""
        return None


__all__ = [
    "Findings",
    "Issue",
    "ReportIssue",
    "empty_issues",
    "format_report_header",
]
