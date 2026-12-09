"""Neutral finding models shared across SattLint layers.

The package holds the issue records analyzers emit, the curated per-kind
metadata, and the normalized analysis finding. Reporting and run history read
these without importing the analyzer or application layers.
"""

from __future__ import annotations

from .analysis import AnalysisFinding, FindingDataValue, finding_data_key, optional_text
from .issue import Findings, Issue, ReportIssue, empty_issues, format_report_header
from .kinds import FINDING_KINDS, FindingKindMetadata

__all__ = [
    "FINDING_KINDS",
    "AnalysisFinding",
    "FindingDataValue",
    "FindingKindMetadata",
    "Findings",
    "Issue",
    "ReportIssue",
    "empty_issues",
    "finding_data_key",
    "format_report_header",
    "optional_text",
]
