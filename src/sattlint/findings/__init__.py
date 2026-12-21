"""Neutral finding models shared across SattLint layers.

The package holds the issue records analyzers emit, the curated per-kind
metadata, and the normalized analysis finding. Reporting and run history read
these without importing the analyzer or application layers.
"""

from __future__ import annotations

from .analysis import AnalysisFinding, FindingDataValue, finding_data_key, optional_text
from .issue import Findings, Issue, ReportIssue, empty_issues, format_report_header
from .kinds import (
    FINDING_KINDS,
    FindingKindMetadata,
    clear_registered_finding_kinds,
    finding_kind_metadata,
    finding_kinds,
    register_finding_kinds,
)

__all__ = [
    "FINDING_KINDS",
    "AnalysisFinding",
    "FindingDataValue",
    "FindingKindMetadata",
    "Findings",
    "Issue",
    "ReportIssue",
    "clear_registered_finding_kinds",
    "empty_issues",
    "finding_data_key",
    "finding_kind_metadata",
    "finding_kinds",
    "format_report_header",
    "optional_text",
    "register_finding_kinds",
]
