"""Typed run-history records persisted by the runs store.

Mirrors the checks pipeline result shape (``application.checks``) without
importing it, keeping the persistence schema independent and versioned.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import chain
from typing import Literal, cast

from ..application.findings import AnalysisFinding, optional_text
from ..core.timings import NamedTimings, PhaseTiming
from .finding_identity import FindingIdentity, finding_identity_key

RUN_RECORD_SCHEMA_VERSION = 2

#: A run that completed and stored every selected analyzer's result.
RUN_STATUS_OK = "ok"
#: A run that stopped before it could produce a usable result set.
RUN_STATUS_FAILED = "failed"
#: A stored run that the user interrupted.
RUN_STATUS_CANCELLED = "cancelled"

type RunStatus = Literal["ok", "failed", "cancelled"]
#: Why a stored run file is listed but not readable by this build.
type RunSkipReason = Literal["unknown_schema", "unreadable"]
#: What a stored failure belongs to.
type RunFailureKind = Literal["target", "analyzer", "preflight"]

_RUN_STATUS_VALUES = frozenset({"ok", "failed", "cancelled"})
_RUN_FAILURE_KIND_VALUES = frozenset({"target", "analyzer", "preflight"})


def _status_field(payload: Mapping[str, object], key: str, *, default: str = RUN_STATUS_OK) -> RunStatus:
    value = _text_field(payload, key, default=default) or default
    if value not in _RUN_STATUS_VALUES:
        raise ValueError(f"run field {key!r} has an unsupported status {value!r}")
    return cast(RunStatus, value)


def _text_field(payload: Mapping[str, object], key: str, *, default: str = "") -> str:
    """A required text field; a corrupt value rejects the record."""
    value = payload.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"run field {key!r} must be a string")
    return value


def _bool_field(payload: Mapping[str, object], key: str, *, default: bool = False) -> bool:
    value = payload.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"run field {key!r} must be a boolean")
    return value


def _int_field(payload: Mapping[str, object], key: str, *, default: int = 0) -> int:
    value = payload.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"run field {key!r} must be an integer")
    return value


def _tuple_str(values: object) -> tuple[str, ...]:
    if values is None:
        return ()
    if not isinstance(values, (list, tuple)):
        raise ValueError("run field must be a list of strings")
    sequence = cast(Sequence[object], values)
    if not all(isinstance(item, str) for item in sequence):
        raise ValueError("run field must be a list of strings")
    return tuple(cast(Sequence[str], sequence))


def _phase_timings_value(values: object) -> tuple[PhaseTiming, ...]:
    if not isinstance(values, (list, tuple)):
        return ()
    result: list[PhaseTiming] = []
    for item in cast(Sequence[object], values):
        if not isinstance(item, Mapping):
            continue
        mapping = cast(Mapping[object, object], item)
        phase = mapping.get("phase")
        duration_ms = mapping.get("duration_ms")
        if not isinstance(phase, str) or not phase or isinstance(duration_ms, bool):
            continue
        if not isinstance(duration_ms, (int, float)):
            continue
        result.append(PhaseTiming(phase=phase, duration_ms=float(duration_ms)))
    return tuple(result)


def _timings_dict_value(values: object) -> NamedTimings | None:
    if not isinstance(values, Mapping):
        return None
    normalized: dict[str, float] = {}
    for key, value in cast(Mapping[object, object], values).items():
        if not isinstance(key, str) or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            normalized[key] = float(value)
    return NamedTimings.of(normalized) if normalized else None


@dataclass(frozen=True, slots=True)
class RunAnalyzerRecord:
    key: str
    name: str
    status: str
    summary: str | None = None
    report_kind: str | None = None
    issue_count: int | None = None
    findings: tuple[AnalysisFinding, ...] = ()
    duration_ms: float | None = None
    phase_timings_ms: tuple[PhaseTiming, ...] = ()
    skip_reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        # A stored run keeps what the Results view renders plus the small
        # identity and count fields the CLI reports for a stored run. Session
        # output text, module trees, and stage timings stay in the live run. A
        # failed analyzer keeps its message because it explains the run status.
        payload: dict[str, object] = {
            "key": self.key,
            "name": self.name,
            "status": self.status,
            "skip_reason": self.skip_reason,
            "issue_count": self.issue_count,
            "duration_ms": self.duration_ms,
            "findings": [finding.to_dict() for finding in self.findings],
        }
        if self.status == "failed" and self.summary:
            payload["summary"] = self.summary
        return payload

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> RunAnalyzerRecord:
        raw_findings = payload.get("findings")
        findings = (
            tuple(
                AnalysisFinding.from_dict(cast(Mapping[str, object], finding))
                for finding in cast(Sequence[object], raw_findings)
                if isinstance(finding, Mapping)
            )
            if isinstance(raw_findings, (list, tuple))
            else ()
        )
        return cls(
            key=_text_field(payload, "key"),
            name=_text_field(payload, "name"),
            status=_text_field(payload, "status"),
            summary=optional_text(payload.get("summary")),
            report_kind=optional_text(payload.get("report_kind")),
            issue_count=_optional_int_field(payload, "issue_count"),
            findings=findings,
            duration_ms=_optional_float_field(payload, "duration_ms"),
            phase_timings_ms=_phase_timings_value(payload.get("phase_timings_ms")),
            skip_reason=optional_text(payload.get("skip_reason")),
        )


def _optional_int_field(payload: Mapping[str, object], key: str) -> int | None:
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"run field {key!r} must be an integer or null")
    return value


def _optional_float_field(payload: Mapping[str, object], key: str) -> float | None:
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"run field {key!r} must be a number or null")
    return float(value)


@dataclass(frozen=True, slots=True)
class RunModuleRecord:
    name: str
    kind: str = ""
    moduletype_name: str | None = None
    children: tuple[RunModuleRecord, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "kind": self.kind,
            "moduletype_name": self.moduletype_name,
            "children": [child.to_dict() for child in self.children],
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> RunModuleRecord:
        raw_children = payload.get("children")
        children = (
            tuple(
                cls.from_dict(cast(Mapping[str, object], child))
                for child in cast(Sequence[object], raw_children)
                if isinstance(child, Mapping)
            )
            if isinstance(raw_children, (list, tuple))
            else ()
        )
        return cls(
            name=_text_field(payload, "name"),
            kind=_text_field(payload, "kind"),
            moduletype_name=optional_text(payload.get("moduletype_name")),
            children=children,
        )


@dataclass(frozen=True, slots=True)
class RunTargetRecord:
    target_name: str
    is_library: bool = False
    analyzers: tuple[RunAnalyzerRecord, ...] = ()
    stage_timings_ms: NamedTimings | None = None
    graphics_timings_ms: NamedTimings | None = None
    module: RunModuleRecord | None = None
    load_duration_ms: float | None = None

    def to_dict(self) -> dict[str, object]:
        # The module tree and load timings stay in memory while the run is
        # produced; the Results view rebuilds the tree from finding module
        # paths, so neither belongs in the stored record.
        return {
            "target_name": self.target_name,
            "is_library": self.is_library,
            "analyzers": [analyzer.to_dict() for analyzer in self.analyzers],
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> RunTargetRecord:
        raw_analyzers = payload.get("analyzers")
        analyzers = (
            tuple(
                RunAnalyzerRecord.from_dict(cast(Mapping[str, object], analyzer))
                for analyzer in cast(Sequence[object], raw_analyzers)
                if isinstance(analyzer, Mapping)
            )
            if isinstance(raw_analyzers, (list, tuple))
            else ()
        )
        return cls(
            target_name=_text_field(payload, "target_name"),
            is_library=_bool_field(payload, "is_library"),
            analyzers=analyzers,
            stage_timings_ms=_timings_dict_value(payload.get("stage_timings_ms")),
            graphics_timings_ms=_timings_dict_value(payload.get("graphics_timings_ms")),
            module=RunModuleRecord.from_dict(cast(Mapping[str, object], payload["module"]))
            if isinstance(payload.get("module"), Mapping)
            else None,
            # Records written before target load timing was recorded have no value.
            load_duration_ms=_optional_float_field(payload, "load_duration_ms"),
        )


@dataclass(frozen=True, slots=True)
class RunFailure:
    """One reason a run did not complete, stored beside the run record."""

    kind: RunFailureKind
    message: str
    target: str = ""
    analyzer: str = ""
    path: str | None = None
    line: int | None = None
    column: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "message": self.message,
            "target": self.target,
            "analyzer": self.analyzer,
            "path": self.path,
            "line": self.line,
            "column": self.column,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> RunFailure:
        kind = _text_field(payload, "kind", default="preflight") or "preflight"
        if kind not in _RUN_FAILURE_KIND_VALUES:
            raise ValueError(f"run failure has an unsupported kind {kind!r}")
        return cls(
            kind=cast(RunFailureKind, kind),
            message=_text_field(payload, "message"),
            target=_text_field(payload, "target"),
            analyzer=_text_field(payload, "analyzer"),
            path=optional_text(payload.get("path")),
            line=_optional_int_field(payload, "line"),
            column=_optional_int_field(payload, "column"),
        )


def _failure_tuple(values: object) -> tuple[RunFailure, ...]:
    if values is None:
        return ()
    if not isinstance(values, (list, tuple)):
        raise ValueError("run field 'failures' must be a list of objects")
    return tuple(
        RunFailure.from_dict(cast(Mapping[str, object], failure))
        for failure in cast(Sequence[object], values)
        if isinstance(failure, Mapping)
    )


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    started_at: str
    finished_at: str
    project_tag: str
    project_path: str = ""
    selected_analyzers: tuple[str, ...] = ()
    cancelled: bool = False
    targets: tuple[RunTargetRecord, ...] = ()
    project_analyzers: tuple[RunAnalyzerRecord, ...] = ()
    output_lines: tuple[str, ...] = ()
    #: The live run keeps its lines; a stored record keeps only this count.
    output_line_count: int = 0
    truncated: bool = False
    truncation_note: str | None = None
    # Records written before failure visibility existed load as a completed run.
    status: RunStatus = RUN_STATUS_OK
    failures: tuple[RunFailure, ...] = ()
    failure_message: str | None = None

    @property
    def target_count(self) -> int:
        return len(self.targets)

    @property
    def analyzer_count(self) -> int:
        return sum(len(target.analyzers) for target in self.targets) + len(self.project_analyzers)

    @property
    def occurrence_count(self) -> int:
        """Every issue the analyzers reported, before repeated findings collapse."""
        return sum(len(analyzer.findings) for target in self.targets for analyzer in target.analyzers) + sum(
            len(analyzer.findings) for analyzer in self.project_analyzers
        )

    @property
    def issue_count(self) -> int:
        """Deprecated alias for :attr:`occurrence_count`, kept for one release."""
        return self.occurrence_count

    @property
    def finding_count(self) -> int:
        """Distinct findings after repeated identical issues collapse."""
        identities: set[FindingIdentity] = set()
        for target in self.targets:
            for analyzer in target.analyzers:
                for finding in analyzer.findings:
                    identities.add(
                        finding_identity_key(
                            target=target.target_name,
                            analyzer_key=analyzer.key,
                            finding=finding,
                        )
                    )
        for analyzer in self.project_analyzers:
            for finding in analyzer.findings:
                identities.add(finding_identity_key(target="", analyzer_key=analyzer.key, finding=finding))
        return len(identities)

    @property
    def failed_analyzers(self) -> tuple[RunAnalyzerRecord, ...]:
        return tuple(
            analyzer
            for analyzer in chain(
                (analyzer for target in self.targets for analyzer in target.analyzers),
                self.project_analyzers,
            )
            if analyzer.status == "failed"
        )

    @property
    def effective_status(self) -> RunStatus:
        """The status to report, deriving a failure a stored record implies.

        An explicit status wins. Otherwise a cancelled run, or one whose
        analyzer recorded a failure, is reported as such even when the record
        was written by a build that had no run-level status.
        """
        if self.status != RUN_STATUS_OK:
            return self.status
        if self.cancelled:
            return RUN_STATUS_CANCELLED
        if self.failed_analyzers:
            return RUN_STATUS_FAILED
        return RUN_STATUS_OK

    def to_dict(self) -> dict[str, object]:
        # A stored record carries the run identity and status, the targets and
        # findings the Results view renders, the failure detail that explains an
        # incomplete run, and the small counts the CLI reports. Session output
        # text, module trees, and per-stage timings stay in the live run.
        return {
            "schema_version": RUN_RECORD_SCHEMA_VERSION,
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "project_tag": self.project_tag,
            "project_path": self.project_path,
            "selected_analyzers": list(self.selected_analyzers),
            "cancelled": self.cancelled,
            "targets": [target.to_dict() for target in self.targets],
            "project_analyzers": [analyzer.to_dict() for analyzer in self.project_analyzers],
            "output_line_count": self.output_line_count or len(self.output_lines),
            "truncated": self.truncated,
            "truncation_note": self.truncation_note,
            "status": self.status,
            "failures": [failure.to_dict() for failure in self.failures],
            "failure_message": self.failure_message,
        }

    @classmethod
    def from_v1(cls, payload: Mapping[str, object]) -> RunRecord:
        """Read a schema-1 record.

        Schema 1 predates the project-level analyzer bucket and every later
        field: ``project_analyzers``, the truncation bounds, and the failure
        status. All of them are additive with a default, so the same field
        reader applies. The record is rewritten with the current schema only
        when a later save writes it again.
        """
        return cls.from_dict(payload)

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> RunRecord:
        raw_project_analyzers = payload.get("project_analyzers")
        project_analyzers = (
            tuple(
                RunAnalyzerRecord.from_dict(cast(Mapping[str, object], analyzer))
                for analyzer in cast(Sequence[object], raw_project_analyzers)
                if isinstance(analyzer, Mapping)
            )
            if isinstance(raw_project_analyzers, (list, tuple))
            else ()
        )
        raw_targets = payload.get("targets")
        targets = (
            tuple(
                RunTargetRecord.from_dict(cast(Mapping[str, object], target))
                for target in cast(Sequence[object], raw_targets)
                if isinstance(target, Mapping)
            )
            if isinstance(raw_targets, (list, tuple))
            else ()
        )
        status = _status_field(payload, "status", default=RUN_STATUS_OK)
        output_lines = _tuple_str(payload.get("output_lines"))
        stored_line_count = _optional_int_field(payload, "output_line_count")
        return cls(
            run_id=_text_field(payload, "run_id"),
            started_at=_text_field(payload, "started_at"),
            finished_at=_text_field(payload, "finished_at"),
            project_tag=_text_field(payload, "project_tag"),
            project_path=_text_field(payload, "project_path"),
            selected_analyzers=_tuple_str(payload.get("selected_analyzers")),
            cancelled=_bool_field(payload, "cancelled"),
            targets=targets,
            project_analyzers=project_analyzers,
            output_lines=output_lines,
            # A record written before the count existed reports the lines it kept.
            output_line_count=stored_line_count if stored_line_count is not None else len(output_lines),
            # Records written before record bounds existed carry neither field.
            truncated=_bool_field(payload, "truncated"),
            truncation_note=optional_text(payload.get("truncation_note")),
            status=status,
            failures=_failure_tuple(payload.get("failures")),
            failure_message=optional_text(payload.get("failure_message")),
        )


@dataclass(frozen=True, slots=True)
class SkippedRun:
    """A run file that this build lists but cannot load."""

    run_id: str
    reason: RunSkipReason
    detail: str = ""
    project_path: str = ""


@dataclass(frozen=True, slots=True)
class RunScan:
    """Readable run summaries and the files that were skipped, both newest-first."""

    summaries: tuple[RunSummary, ...] = ()
    skipped: tuple[SkippedRun, ...] = ()


@dataclass(frozen=True, slots=True)
class RunSummary:
    run_id: str
    started_at: str
    finished_at: str
    project_tag: str
    target_count: int
    analyzer_count: int
    #: Every issue the analyzers reported. ``issue_count`` remains the sidecar
    #: name for this value so a note can be added without breaking readers.
    issue_count: int
    cancelled: bool
    project_path: str = ""
    status: RunStatus = RUN_STATUS_OK
    failure_count: int = 0
    truncated: bool = False
    #: Distinct findings after repeated identical issues collapse.
    finding_count: int = 0

    @classmethod
    def from_record(cls, record: RunRecord) -> RunSummary:
        return cls(
            run_id=record.run_id,
            started_at=record.started_at,
            finished_at=record.finished_at,
            project_tag=record.project_tag,
            target_count=record.target_count,
            analyzer_count=record.analyzer_count,
            issue_count=record.occurrence_count,
            cancelled=record.cancelled,
            project_path=record.project_path,
            status=record.effective_status,
            failure_count=len(record.failures) + len(record.failed_analyzers),
            truncated=record.truncated,
            finding_count=record.finding_count,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "project_tag": self.project_tag,
            "target_count": self.target_count,
            "analyzer_count": self.analyzer_count,
            "finding_count": self.finding_count,
            "occurrences": self.issue_count,
            # Kept as an alias for one release; new readers use "occurrences".
            "issue_count": self.issue_count,
            "cancelled": self.cancelled,
            "project_path": self.project_path,
            "status": self.status,
            "failure_count": self.failure_count,
            "truncated": self.truncated,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> RunSummary:
        status = _status_field(payload, "status", default=RUN_STATUS_OK)
        issue_count = (
            _int_field(payload, "occurrences") if "occurrences" in payload else _int_field(payload, "issue_count")
        )
        return cls(
            run_id=_text_field(payload, "run_id"),
            started_at=_text_field(payload, "started_at"),
            finished_at=_text_field(payload, "finished_at"),
            project_tag=_text_field(payload, "project_tag"),
            target_count=_int_field(payload, "target_count"),
            analyzer_count=_int_field(payload, "analyzer_count"),
            issue_count=issue_count,
            cancelled=_bool_field(payload, "cancelled"),
            # Older records and sidecars predate the field; an empty path means unknown.
            project_path=_text_field(payload, "project_path"),
            # Sidecars written before failure visibility existed describe a completed run.
            status=status,
            failure_count=_int_field(payload, "failure_count"),
            truncated=_bool_field(payload, "truncated"),
            # A payload with no collapsed count predates it; the raw count is the
            # best available answer until the record beside it is read again.
            finding_count=_int_field(payload, "finding_count") if "finding_count" in payload else issue_count,
        )


__all__ = [
    "RUN_RECORD_SCHEMA_VERSION",
    "RUN_STATUS_CANCELLED",
    "RUN_STATUS_FAILED",
    "RUN_STATUS_OK",
    "RunAnalyzerRecord",
    "RunFailure",
    "RunFailureKind",
    "RunRecord",
    "RunScan",
    "RunSkipReason",
    "RunStatus",
    "RunSummary",
    "RunTargetRecord",
    "SkippedRun",
]
