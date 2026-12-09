"""The normalized finding model shared by application, CLI, UI, and run history.

Analyzer reports expose heterogeneous ``issues`` shapes (framework ``Issue``,
``VariableIssue``, semantic rules, etc.). The application layer normalizes them
into a single typed, serializable :class:`AnalysisFinding`; this module owns the
record itself so consumers that only read findings never depend on the analysis
pipeline.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TypeIs

from ..models.severity import SEVERITIES, Severity
from ..types import JsonValue
from ..utils.decoding import as_json_object, as_object_mapping, as_sequence

type FindingDataValue = JsonValue


def _empty_data() -> dict[str, FindingDataValue]:
    return {}


@dataclass(frozen=True, slots=True)
class AnalysisFinding:
    kind: str
    message: str
    module_path: tuple[str, ...] = ()
    rule_id: str | None = None
    severity: Severity | None = None
    explanation: str | None = None
    suggestion: str | None = None
    file: str | None = None
    line: int | None = None
    column: int | None = None
    end_line: int | None = None
    data: Mapping[str, FindingDataValue] = field(default_factory=_empty_data)

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "kind": self.kind,
            "message": self.message,
            "module_path": list(self.module_path),
            "rule_id": self.rule_id,
            "severity": self.severity,
            "explanation": self.explanation,
            "suggestion": self.suggestion,
            "file": self.file,
            "line": self.line,
            "column": self.column,
            "end_line": self.end_line,
            "data": dict(self.data),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, JsonValue]) -> AnalysisFinding:
        raw_module_path = payload.get("module_path")
        module_path = _module_path_value(raw_module_path)
        return cls(
            kind=str(payload.get("kind") or ""),
            message=str(payload.get("message") or ""),
            module_path=module_path,
            rule_id=optional_text(payload.get("rule_id")),
            severity=_severity_value(payload.get("severity")),
            explanation=optional_text(payload.get("explanation")),
            suggestion=optional_text(payload.get("suggestion")),
            file=optional_text(payload.get("file")),
            line=positive_int(payload.get("line")),
            column=positive_int(payload.get("column")),
            end_line=positive_int(payload.get("end_line")),
            data=_data_mapping(payload.get("data")),
        )


def _stable_data_repr(value: object) -> str:
    """A repr that never includes a memory address."""
    return f"<{type(value).__name__}>"


def finding_data_key(finding: AnalysisFinding) -> str:
    """A stable fingerprint of the finding payload.

    Two findings can share a message and site but carry different detail (for
    example different previous writes). Collapsing them would keep only the
    first payload, so the data payload is part of finding identity in both the
    CLI and the Results pane.
    """
    try:
        return json.dumps(finding.data, sort_keys=True, default=_stable_data_repr, separators=(",", ":"))
    except (TypeError, ValueError):
        return repr(finding.data)


def optional_text(value: JsonValue) -> str | None:
    """A stripped string, or ``None`` when the value carries no text."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def positive_int(value: JsonValue) -> int | None:
    """A one-based position, or ``None`` when the value is absent or unusable."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _is_severity(value: JsonValue) -> TypeIs[Severity]:
    return isinstance(value, str) and value in SEVERITIES


def _severity_value(value: JsonValue) -> Severity | None:
    """A known severity, or ``None`` when the stored value is absent or unusable."""
    return value if _is_severity(value) else None


def _module_path_value(value: object) -> tuple[str, ...]:
    """A stored module path; a bare string is corruption, recovered as one segment."""
    if isinstance(value, str):
        return (value,)
    if as_sequence(value):
        return tuple(str(segment) for segment in value)
    return ()


def sanitize_data_value(value: object) -> FindingDataValue:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if as_object_mapping(value):
        return {str(key): sanitize_data_value(item) for key, item in value.items()}
    if as_sequence(value):
        return [sanitize_data_value(item) for item in value]
    return str(value)


def _data_mapping(value: JsonValue) -> dict[str, FindingDataValue]:
    """Decode a stored ``data`` mapping into the JSON-safe finding payload."""
    if not as_json_object(value):
        return {}
    return {str(key): sanitize_data_value(item) for key, item in value.items()}


__all__ = [
    "AnalysisFinding",
    "FindingDataValue",
    "finding_data_key",
    "optional_text",
]
