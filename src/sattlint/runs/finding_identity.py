"""The identity that collapses repeated analyzer findings for reporting.

A stored run keeps every finding an analyzer reported. The CLI and the Results
pane present the same set collapsed by identity, with an occurrence count, so
both sides must agree on what makes two findings the same one.
"""

from __future__ import annotations

from ..application.findings import AnalysisFinding, finding_data_key

type FindingIdentity = tuple[str, str, str, str | None, tuple[str, ...], str | None, str | None, str, str]


def finding_site(finding: AnalysisFinding) -> str | None:
    raw = finding.data.get("site")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def finding_context(finding: AnalysisFinding) -> str | None:
    raw = finding.data.get("relation", finding.data.get("context"))
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def finding_identity_key(
    *,
    target: str,
    analyzer_key: str,
    finding: AnalysisFinding,
) -> FindingIdentity:
    """The identity two findings must share to be reported once.

    The target and analyzer are part of the identity, so two analyzers that
    report the same defect stay separate entries. The message and data payload
    keep findings with the same site but different detail apart.
    """
    return (
        target,
        analyzer_key,
        finding.kind,
        finding.rule_id,
        finding.module_path,
        finding_site(finding),
        finding_context(finding),
        finding.message,
        finding_data_key(finding),
    )


__all__ = [
    "FindingIdentity",
    "finding_context",
    "finding_identity_key",
    "finding_site",
]
