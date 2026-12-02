"""Shared finding-id extraction for the corpus harnesses.

An analyzer report carries rule-backed issues, rule-less issues, and raw
analyzer hits. The corpus harnesses assert and count under one identifier per
finding, this module decides which identifier that is.

The project family consumes normalized ``AnalysisFinding`` values rather than
analyzer reports, so :class:`FindingRecord` is the same "one identifier, one
site" view in the shape the checks pipeline produces.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sattlint.analyzers.framework import Report
from sattlint.application.findings import AnalysisFinding
from sattlint.models._variable_issues import VariableIssueBase


@dataclass(frozen=True, slots=True)
class FindingRecord:
    """One finding as the corpus asserts it.

    ``finding_id`` is the rule identifier when the finding has one and the kind
    otherwise, matching :func:`analyzer_finding_id`. ``module_path`` and
    ``file`` identify the site a manifest pins.
    """

    finding_id: str
    module_path: tuple[str, ...]
    file: str | None


def analysis_finding_id(finding: AnalysisFinding) -> str:
    """The one identifier a normalized finding is asserted under."""
    return finding.rule_id or finding.kind


def analysis_finding_record(finding: AnalysisFinding) -> FindingRecord:
    """Project one normalized finding onto the corpus assertion shape."""
    return FindingRecord(
        finding_id=analysis_finding_id(finding),
        module_path=finding.module_path,
        file=finding.file,
    )


def analysis_finding_records(findings: Iterable[AnalysisFinding]) -> tuple[FindingRecord, ...]:
    """Project a finding sequence onto the corpus assertion shape."""
    return tuple(analysis_finding_record(finding) for finding in findings)


def analyzer_finding_id(issue: object) -> str | None:
    """The one identifier a finding is asserted and counted under.

    A rule-backed finding uses its rule id; a finding without a rule uses its
    own id, then the variable issue kind, then the issue kind. Only this first
    identifier is used, so a manifest cannot pass by pinning a coarse kind
    while the analyzer actually fired a different rule.
    """
    rule = getattr(issue, "rule", None)
    if rule is not None and getattr(rule, "id", None):
        return str(rule.id)

    rule_id = getattr(issue, "rule_id", None)
    if rule_id:
        return str(rule_id)

    if isinstance(issue, VariableIssueBase):
        kind_value = getattr(issue.kind, "value", None)
        if isinstance(kind_value, str):
            return kind_value

    kind = getattr(issue, "kind", None)
    if isinstance(kind, str):
        return kind
    return None


def report_finding_ids(report: Report) -> tuple[list[str], set[str]]:
    """Return ``(counted, emitted)`` ids for one analyzer report.

    ``counted`` holds exactly one id per issue, which is what a summary count
    describes. ``emitted`` also includes the ids carried by raw analyzer hits,
    which are evidence for presence checks but never contribute to a count.
    """
    counted: list[str] = []
    emitted: set[str] = set()
    for issue in getattr(report, "issues", ()) or ():
        finding_id = analyzer_finding_id(issue)
        assert finding_id, f"finding has no rule id or kind: {issue!r}"
        counted.append(finding_id)
        emitted.add(finding_id)
    for hit in getattr(report, "hits", ()) or ():
        hit_id = analyzer_finding_id(hit)
        if hit_id:
            emitted.add(hit_id)
    return counted, emitted


__all__ = [
    "FindingRecord",
    "analysis_finding_id",
    "analysis_finding_record",
    "analysis_finding_records",
    "analyzer_finding_id",
    "report_finding_ids",
]
